"""Reconcile one workbench conversation with its run receipts after a restart."""

from dataclasses import asdict, replace
import json
import logging

from pydantic_ai import DeferredToolRequests
from pydantic_ai.messages import ModelRequest, ModelResponse, RetryPromptPart, ToolCallPart, ToolReturnPart
from pydantic_ai.ui.ag_ui import AGUIAdapter
from pydantic_ai_harness.step_persistence.conversations import ConversationSummary
from pydantic_core import to_jsonable_python


async def _save_history(runtime, run_id, outcome, messages):
    previous = await runtime.saved()
    summary = (
        previous.summary
        if previous
        else ConversationSummary(
            id=runtime.SESSION, workspace="/workspace", title="Pydantic Harness Demo", model=runtime.MODEL
        )
    )
    # SQLite commits the messages and their owning run ID in one transaction.
    await runtime.conversations.save(
        summary=replace(summary, outcome=outcome, run_id=run_id, owner_pid=None),
        messages=messages,
    )


async def persist(runtime, result, run, outcome):
    """Finish the conversation turn. The worker stays busy until its final save ends."""
    waiting = outcome == "completed" and isinstance(result.output, DeferredToolRequests)
    calls = result.output.calls if waiting else ()
    pending = {c.tool_call_id: c.args_as_dict() for c in calls if c.tool_name == "ask_user_question"}
    usage = to_jsonable_python(asdict(result.usage))
    await _save_history(runtime, run["id"], outcome, result.all_messages())
    run.update(status="waiting" if waiting else outcome, usage=usage, final_save_status="pending")
    runtime.set_pending(pending, run["id"])
    runtime.record(run)


def finish_run(runtime, run):
    """Report local checkpoint completion separately from the conversation and GitHub."""
    run["done"] = True
    if "changed_files" not in run:
        run.setdefault("diff_error", "DiffUnavailable")
    if run.get("save_error") == "FinalSaveUnconfirmed":
        run["final_save_status"] = "unconfirmed"
    elif run.get("save_error"):
        run["final_save_status"] = "failed"
    elif run.get("code_saved"):
        run["final_save_status"] = "saved"
    else:
        run["final_save_status"] = "unconfirmed"
    runtime.flush_pending()
    runtime.record(run, best_effort=True)


async def save_failure_snapshot(runtime, run_id):
    """Preserve the last messages for review without replaying any tool calls."""
    try:
        snapshot = await runtime.steps.latest_snapshot(run_id=run_id, include_interrupted=True)
        if snapshot:
            await _save_history(runtime, run_id, "failed", snapshot.messages)
            return snapshot.messages
    except Exception as exc:
        logging.getLogger(__name__).warning("Failed run snapshot unavailable (%s)", type(exc).__name__)
    return None


def _pending_questions(history):
    """Rebuild the pending.json cache even if the worker died just after SQLite commit."""
    if history.summary.outcome != "completed":
        return {}
    # Deferred calls are in the last response. Other tools in that same response
    # can already have results in a trailing request.
    resolved = set()
    for message in reversed(history.messages):
        if isinstance(message, ModelResponse):
            return {
                part.tool_call_id: part.args_as_dict()
                for part in message.parts
                if isinstance(part, ToolCallPart)
                and part.tool_name == "ask_user_question"
                and part.tool_call_id not in resolved
            }
        resolved.update(
            part.tool_call_id
            for part in message.parts
            if isinstance(part, (ToolReturnPart, RetryPromptPart))
        )
    return {}


def _recover_steering(run, messages):
    """A durable user message can outlive the acknowledgement in the JSON receipt."""
    items = [item for item in run.get("steering", []) if item["status"] != "delivered"]
    if not items:
        return False
    delivered = {
        item.id
        for message in messages
        if message.run_id == run["id"] and isinstance(message, ModelRequest)
        for item in AGUIAdapter.dump_messages([message])
        if item.role == "user"
    }
    changed = False
    for item in items:
        if item.get("id") in delivered:
            # Also correct older workers' blanket "not_delivered" on restart.
            item["status"] = "delivered"
        elif item["status"] == "queued":
            item["status"] = "unknown"
        else:
            continue
        changed = True
    return changed


async def recover(runtime):
    """Repair receipts from durable chat history; never run the model or retry a save."""
    history = await runtime.saved()
    summary = history.summary if history else None
    messages = history.messages if history else ()
    latest = None
    unfinished = []
    # Receipts can include large attachments. Retain only the turns to repair.
    for path in (runtime.STATE / "runs").glob("*.json"):
        run = json.loads(path.read_text())
        repaired = _recover_steering(run, messages)
        if latest is None or run.get("started", 0) > latest.get("started", 0):
            latest = run
        if not run.get("done") or run["status"] == "running":
            unfinished.append(run)
        elif (
            run["status"] == "waiting"
            and summary
            and summary.run_id == run["id"]
            and summary.outcome == "cancelled"
        ):
            # Job exit was confirmed before SQLite cancellation. The final checkpoint was not.
            run.pop("changed_files", None)
            run.update(
                status="cancelled", wait_cancelled=True, jobs_stopped=True, code_saved=False,
                final_save_status="unconfirmed", save_error="FinalSaveUnconfirmed", diff_error="DiffUnavailable",
            )
            runtime.record(run)
        elif run["status"] == "failed" and not run.get("error_reason"):
            run.update(await runtime.failure_details(run["id"], run.get("error", "RuntimeError")))
            runtime.record(run)
        elif repaired:
            runtime.record(run)

    pending = _pending_questions(history) if history else {}
    needs_cleanup = False
    for run in unfinished:
        ident = run["id"]
        # code_saved may refer to an earlier tool checkpoint. Only a completed
        # receipt confirms the final checkpoint. Keep its previous SHA for review.
        run.update(
            done=True, code_saved=False, final_save_status="unconfirmed", save_error="FinalSaveUnconfirmed"
        )
        if "changed_files" not in run or not (runtime.STATE / "versions" / ident / "changes.diff").is_file():
            run.setdefault("diff_error", "DiffUnavailable")
        stopping = "stop_requested" in run or run["status"] in ("cancelling", "cancelled")
        if summary and summary.run_id == ident and summary.outcome in ("completed", "cancelled"):
            run["status"] = "waiting" if pending else summary.outcome
        else:
            run.update(status="interrupted", error="Worker restarted; inspect workspace before continuing")
            # A stale run receipt must never replace a more recent conversation.
            if run is latest and not run.get("retryable_answer_for"):
                restored = await save_failure_snapshot(runtime, ident)
                if restored:
                    _recover_steering(run, restored)
        # A cancelled conversation can commit before the shell exits. Mark the
        # sandbox before closing this receipt so another restart cannot lose it.
        if (stopping or run["status"] in ("interrupted", "cancelled")) and run.get("jobs_stopped") is not True:
            if runtime.workspace.remote and not needs_cleanup:
                runtime.workspace.recovery_required = True
                runtime.workspace.save_reference(needs_recovery=True)
            needs_cleanup = True
        runtime.record(run)

    # A missing snapshot cannot prove that tools did not run. Restore the old
    # question only when the receipt explicitly proves we never handed it off.
    if latest and latest["status"] in ("interrupted", "failed"):
        if not summary or latest.get("retryable_answer_for") != summary.run_id:
            pending = {}
    runtime.set_pending(pending, summary.run_id if summary else None)
    if latest and latest.get("done"):
        runtime.events.remember_completion(latest)
    if not runtime.workspace.remote:
        if needs_cleanup:
            await runtime.workspace.stop()
        await runtime.workspace.resume()
