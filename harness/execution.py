"""Run the upstream agent loop. A disconnected client never cancels work."""

import asyncio
import json
import time
from dataclasses import replace
from ag_ui.core import RunErrorEvent
from pydantic_ai import CancellationToken
from pydantic_ai.messages import repair_messages, ModelRequest, ToolReturnPart
from pydantic_ai.usage import UsageLimits
from pydantic_ai.exceptions import UserError
from pydantic_ai.ui.ag_ui import AGUIAdapter
from . import checkpoints, recovery
from .context import message_text


def emit(run, chunk):
    queue = run.get("chunks")
    if queue is not None:
        queue.put_nowait(chunk)


async def events_for(run):
    queue = run["chunks"]
    try:
        while (chunk := await queue.get()) is not None:
            yield chunk
    finally:
        run.pop("chunks", None)


def begin(r, adapter, incoming, message, deferred):
    run = {
        "id": incoming.run_id,
        "status": "running",
        "started": time.time(),
        "done": False,
        "protocol": "ag-ui",
        "prompt": message_text(message),
        "message": message.model_dump(mode="json", by_alias=True, exclude_none=True),
        "chunks": asyncio.Queue(),
        "token": CancellationToken(),
        "model": r.MODEL,
        "auth": "existing ChatGPT subscription",
    }
    if deferred is not None:
        run["retryable_answer_for"] = r.pending_run_id
    r.record(run)
    r.active = run
    run["task"] = asyncio.create_task(r.drive(adapter, run, deferred))
    run["task"].add_done_callback(lambda _: emit(run, None))
    return run


async def drive(r, adapter, run, deferred):
    before = None

    async def completed(result):
        await r.persist(result, run, "completed")

    async def cancelled(result):
        await r.persist(result, run, "cancelled")

    try:
        await r.workspace.resume(start_preview=False)
        run["base_commit"] = await r.save_code(run, "before run")
        before = await checkpoints.refresh_view(r)
        if before is None:
            run["diff_error"] = r.view_error
        old = await r.saved()
        history = old.messages if old else []
        if old and old.summary.outcome in ("cancelled", "failed"):
            history = repair_messages(history)
        if deferred is not None:
            # Cross this boundary durably before any model or tool can consume the answer.
            # Later failures have an unknown outcome and must not invite a replay.
            r.record({key: value for key, value in run.items() if key != "retryable_answer_for"})
            del run["retryable_answer_for"]
        stream = adapter.run_stream(
            message_history=history,
            deferred_tool_results=deferred,
            conversation_id=r.SESSION,
            run_id=run["id"],
            workspace=r.workspace,
            cancellation_token=run["token"],
            usage_limits=UsageLimits(request_limit=24, tool_calls_limit=65),
            on_complete=completed,
            on_cancel=cancelled,
        )
        async for chunk in stream:
            payload = chunk.model_dump(mode="json", by_alias=True, exclude_none=True)
            if payload["type"] == "RUN_ERROR":
                # The adapter converts exceptions into SSE errors; surface that
                # failure to the same persistence path as ordinary exceptions.
                raise RuntimeError("Agent stream failed")
            # Show public actions/results, not private model reasoning.
            if payload["type"].startswith(("REASONING", "THINKING")):
                continue
            if run.get("first_event_seconds") is None and payload["type"] in (
                "TEXT_MESSAGE_CONTENT",
                "TOOL_CALL_START",
            ):
                run["first_event_seconds"] = round(time.time() - run["started"], 3)
                r.events.notify(run)
            emit(run, chunk)
            # This diagnostic trace is optional. Its failure cannot invalidate
            # a conversation already committed by the adapter callback.
            if "event_log_error" not in run:
                try:
                    with (r.STATE / "runs" / (run["id"] + ".jsonl")).open("a") as log:
                        event = {"elapsed": round(time.time() - run["started"], 3), **payload}
                        log.write(json.dumps(event, ensure_ascii=False) + "\n")
                except OSError as exc:
                    run["event_log_error"] = type(exc).__name__
    except Exception as exc:
        # Decide whether replay is safe before touching diagnostics or the snapshot store.
        run["status"] = "failed"
        can_retry = bool(run.get("retryable_answer_for"))
        if not can_retry:
            r.set_pending({})
        run.update(await r.failure_details(run["id"], type(exc).__name__))
        if can_retry:
            run["error_reason"] += "回答尚未送出，请重新回答原问题。"
        emit(run, RunErrorEvent(message=run["error_reason"] + "请查看右侧记录中的文件改动与保存状态。"))
        if not can_retry:
            await recovery.save_failure_snapshot(r, run["id"])
        import traceback

        # Stack locations only, no exception body (model HTTP details may be sensitive).
        print("Run failed:", type(exc).__name__, flush=True)
        print("".join(traceback.format_list(traceback.extract_tb(exc.__traceback__))), flush=True)
    finally:
        run.pop("context", None)
        for item in run.get("steering", []):
            if item["status"] == "queued":
                item["status"] = "not_delivered"
        # Cancelling the model can finish before the last shell write. Join the
        # cleanup task directly; stop() holds the request gate while waiting for us.
        if cleanup := run.get("stop_cleanup"):
            await asyncio.shield(cleanup)
        await _final_save(r, run, before)
        run["seconds"] = round(time.time() - run["started"], 3)
        recovery.finish_run(r, run)


async def _final_save(r, run, before):
    """Checkpoint after the last job exits, including cancellation while waiting for an answer."""
    if run.get("stop_error") or (r.workspace.remote and not r.workspace.ready):
        run.update(code_saved=False, save_error="FinalSaveUnconfirmed", diff_error="WorkspaceUnavailable")
        return
    if "base_commit" not in run:
        return
    try:
        await r.save_code(run, "run " + run["status"])
    except Exception as exc:
        run.update(save_error=type(exc).__name__, code_saved=False, diff_error="FinalSaveFailed")
        return
    try:
        changes = await r.version(run, before)
        if changes is None:
            run.setdefault("diff_error", r.view_error or "DiffUnavailable")
        else:
            run["changed_files"] = changes
    except Exception as exc:
        run["diff_error"] = type(exc).__name__


def enqueue(r, run_id, message):
    active = r.active
    if not active or active["id"] != run_id:
        return {"error": "任务已切换。这条补充尚未接收，请核对当前任务后重新发送。"}, 409
    if active["done"] or active["status"] != "running" or "context" not in active:
        return {"error": "当前任务已结束或正在停止。这条补充尚未接收，请直接重新发送。"}, 409
    payload = message.model_dump(mode="json", by_alias=True, exclude_none=True)
    previous = active.get("steering", [])
    for item in previous:
        if item["id"] == message.id:
            if item["message"] != payload:
                return {"error": "补充消息编号已用于其他内容，请核对后重新发送。"}, 409
            if item["status"] == "not_delivered":
                return {"error": "这条补充未执行，请核对后重新发送。"}, 409
            return item, 200
    messages = AGUIAdapter.load_messages([message])
    receipt = {
        "id": message.id,
        "text": message_text(message),
        "message": payload,
        "received_at": time.time(),
        "status": "queued",
    }
    # Only publish a deduplication key once the initial receipt is durable.
    pending = [*previous, receipt]
    try:
        r.record({**active, "steering": pending})
    except OSError:
        return {"error": "无法保存补充，尚未送入任务。请检查本机存储后重试。"}, 503
    active["steering"] = pending
    try:
        receipt["enqueue_id"] = active["context"].enqueue(*messages, priority="asap")
    except UserError:
        receipt["status"] = "not_delivered"
        r.record(active, best_effort=True)
        return {"error": "本轮已结束，补充已留存但未执行。请重新发送。"}, 409
    # A failed acknowledgement cannot undo a message already in the SDK queue.
    r.record(active, best_effort=True)
    return receipt, 202


async def stop(r, run_id=None):
    """Serialize stop with starting/resuming another run."""
    async with r.gate:
        if r.control_busy or r.maintenance_mode:
            return {"error": "工作区正在操作中，请稍后重试停止。"}, 409
        target = r.active["id"] if r.active else None
        if r.pending and (not r.active or r.active["done"]):
            target = r.pending_run_id
        if run_id is not None and run_id != target:
            return {"error": "任务已切换，没有停止当前任务。"}, 409
        return await _stop(r)


async def _stop_jobs(r, run):
    try:
        await r.workspace.stop()
    except Exception as exc:
        run["stop_error"] = type(exc).__name__
    else:
        # SQLite may already say "cancelled". Only the adapter confirms job exit.
        run["jobs_stopped"] = True
    r.record(run, best_effort=True)


async def _stop(r):
    requested = time.time()
    if r.active and not r.active["done"] and r.active["status"] not in ("running", "cancelling"):
        # The response is already durable. Interrupting this final save would
        # otherwise replace a real waiting/completed outcome with "cancelling".
        return {"status": r.active["status"], "final_save_status": r.active.get("final_save_status")}, 202
    if r.pending and (not r.active or r.active["done"]):
        old = await r.saved()
        if not old or old.summary.run_id != r.pending_run_id:
            return {"error": "待回答的问题与当前对话不一致，请重新加载。"}, 409
        run = r.receipt(old.summary.run_id)
        try:
            await r.workspace.stop()
        except Exception:
            r.events.notify()  # The adapter may now require an explicit reconnect.
            return {"status": "waiting", "error": "停止未确认，待回答的问题仍然保留。"}, 503
        returns = [
            ToolReturnPart(
                tool_name="ask_user_question",
                tool_call_id=i,
                content="用户取消了整个任务；不要继续执行，等待新的明确请求。",
            )
            for i in r.pending
        ]
        await r.conversations.save(
            summary=replace(old.summary, outcome="cancelled"),
            messages=[*old.messages, ModelRequest(parts=returns)],
        )
        # The saved waiting turn predates the job's last write. Its SHA remains
        # available in the checkpoint list, but its diff is no longer authoritative.
        for key in ("changed_files", "diff_error", "save_error"):
            run.pop(key, None)
        run.update(
            status="cancelled", wait_cancelled=True, stop_requested=requested, jobs_stopped=True,
            done=False, code_saved=False, final_save_status="pending",
        )
        r.active = run
        r.set_pending({})
        r.record(run)
        await _final_save(r, run, before=None)
        run["stop_seconds"] = round(time.time() - requested, 3)
        recovery.finish_run(r, run)
    if r.active and r.active["done"] and getattr(r.workspace, "recovery_required", False):
        # Token cancellation can finish before the sandbox confirms process cleanup.
        return {"status": r.active["status"], "error": "任务已结束，沙箱停止尚未确认，请重新连接。"}, 503
    if r.active and not r.active["done"]:
        run = r.active
        if "stop_cleanup" not in run:
            run.update(status="cancelling", stop_requested=requested, jobs_stopped=False)
            run["stop_cleanup"] = asyncio.create_task(_stop_jobs(r, run))
            run["token"].cancel()
            r.record(run, best_effort=True)
        await asyncio.shield(run["stop_cleanup"])
        if run.get("stop_error"):
            return {
                "status": run["status"],
                "error": "停止未完全确认；请查看沙箱状态，当前不能开始新任务。",
            }, 503
        try:
            await asyncio.wait_for(asyncio.shield(run["task"]), 20)
        except asyncio.TimeoutError:
            return {"status": "cancelling", "error": "Still waiting for model cleanup"}, 202
        run["stop_seconds"] = round(time.time() - run["stop_requested"], 3)
        r.record(run, best_effort=True)
    return {"status": r.active["status"] if r.active else "idle"}, 200
