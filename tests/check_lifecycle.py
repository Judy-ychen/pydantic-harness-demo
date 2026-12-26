"""Offline lifecycle failures at the boundaries between SQLite, receipts and the sandbox."""

import asyncio
from contextlib import asynccontextmanager, closing, contextmanager, redirect_stdout
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import uuid

from pydantic_ai.messages import ToolReturnPart
from pydantic_ai.models.function import DeltaToolCall

from harness import checkpoints, recovery
from harness.runtime import Runtime
from integrations.workspace import E2BWorkspace, checkpoint
from tests.check_interactions import chat_request, workbench


ROOT = Path(__file__).resolve().parents[1]
QUESTION = {"header": "Style", "question": "Which style?", "options": [{"label": "A"}, {"label": "B"}]}


def answer():
    return {**chat_request("A"), "forwardedProps": {"askUser": {"pick": {"Style": ["A"]}}}}


@asynccontextmanager
async def session(state, calls):
    async def reply(messages, info):
        answers = [p for m in messages for p in m.parts if isinstance(p, ToolReturnPart)]
        calls.append([p.content for p in answers])
        if answers:
            yield "Done"
        else:
            yield {
                0: DeltaToolCall(
                    name="ask_user_question", tool_call_id="pick", json_args=json.dumps({"questions": [QUESTION]})
                )
            }

    async with workbench(state, reply) as (r, client):
        r.checkpoint = AsyncMock(return_value="offline")
        r.sync_source = AsyncMock(return_value={"status": "disabled"})
        yield r, client


async def failed_answer(state):
    calls = []
    async with session(state, calls) as (r, client):
        ask = chat_request("Ask me")
        await client.post("/api/ag-ui", json=ask)
        with patch.object(r.workspace, "resume", side_effect=OSError), redirect_stdout(io.StringIO()):
            await client.post("/api/ag-ui", json=answer())
        assert r.active["status"] == "failed" and r.pending_run_id == ask["runId"]
        assert "pick" in r.pending and calls == [[]]
        # The same choice is valid immediately, even if the first checkpoint also fails.
        with patch.object(r, "checkpoint", side_effect=OSError), redirect_stdout(io.StringIO()):
            retry = await client.post("/api/ag-ui", json=answer())
        assert retry.status_code == 200 and r.active["status"] == "failed" and calls == [[]]

    async with session(state, calls) as (r, client):
        assert "pick" in r.pending and r.pending_run_id == ask["runId"]
        with patch.object(r, "version", side_effect=OSError):
            await client.post("/api/ag-ui", json=answer())
        assert calls == [[], [{"Style": ["A"]}]] and not r.pending and not r.pending_run_id
        assert r.active["status"] == "completed" and r.active["diff_error"] == "OSError"
        assert r.active["final_save_status"] == "saved" and r.checkpoint.await_count == 2
    print("PASS: retry before and after restart, one answer, independent diff and Git outcomes")


async def failure_after_tool(state):
    """A broken conversation store must not invite replay of an answer already consumed."""
    effects = state / "workspace" / "actions.txt"

    async def reply(messages, info):
        tools = {p.tool_name for msg in messages for p in msg.parts if isinstance(p, ToolReturnPart)}
        if "append_line" in tools:
            yield "Done"
        elif "ask_user_question" in tools:
            yield {0: DeltaToolCall(name="append_line", tool_call_id="append", json_args="{}")}
        else:
            yield {0: DeltaToolCall(
                name="ask_user_question", tool_call_id="pick", json_args=json.dumps({"questions": [QUESTION]})
            )}

    ask = chat_request("Ask me before writing")

    def submission():
        body = answer()
        body["forwardedProps"]["expectedPendingRunId"] = ask["runId"]
        return body

    async with workbench(state, reply) as (r, client):
        @r.agent.tool_plain
        async def append_line() -> str:
            """Append one line to the temporary project."""
            with effects.open("a") as out:
                out.write("applied\n")
            return "Done"

        await client.post("/api/ag-ui", json=ask)
        with (
            patch.object(r.conversations, "save", side_effect=sqlite3.OperationalError("unavailable")),
            patch.object(r.steps, "list_events", side_effect=sqlite3.OperationalError("unavailable")),
            redirect_stdout(io.StringIO()),
        ):
            response = await client.post("/api/ag-ui", json=submission())
        assert "RUN_ERROR" in response.text and r.active["task"].exception() is None
        assert r.active["done"] and r.active["status"] == "failed" and not r.pending
        assert (await client.post("/api/ag-ui", json=submission())).status_code == 409
    async with workbench(state, reply) as (r, client):
        assert not r.pending and (await client.post("/api/ag-ui", json=submission())).status_code == 409
        assert effects.read_text() == "applied\n"
    print("PASS: one tool effect across failed persistence, broken diagnostics, retry and restart")


async def stop_pending(state):
    calls = []
    async with session(state, calls) as (r, client):
        ask = chat_request("Ask me")
        await client.post("/api/ag-ui", json=ask)
        target = {"runId": ask["runId"]}
        entered, release = asyncio.Event(), asyncio.Event()

        async def block_save(*args, **kwargs):
            entered.set()
            await release.wait()
            return "offline"

        r.checkpoint = block_save
        save = asyncio.create_task(client.post("/spike/git-sync", json={}))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            with patch.object(r.workspace, "stop") as stop:
                assert (await client.post("/spike/stop", json=target)).status_code == 409
                stop.assert_not_awaited()
        finally:
            release.set()
            await save

        # Keep the real adapter's state transitions. Neither fake operation contacts a sandbox.
        local = r.workspace
        cloud = r.workspace = E2BWorkspace(state, ROOT / "runtime")
        cloud.ready, cloud.backend = True, object()
        cloud.sandbox = SimpleNamespace(pause=AsyncMock(side_effect=OSError))
        with patch("integrations.workspace.stop_shell_jobs", side_effect=OSError):
            for _ in range(2):
                assert (await client.post("/spike/stop", json=target)).status_code == 503
                assert cloud.recovery_required and "pick" in r.pending

        # Simulate process loss after SQLite commits cancellation, before its receipt is replaced.
        r.workspace = local
        path = state / "runs" / (ask["runId"] + ".json")
        write = r.write_json
        with patch.object(r, "write_json", side_effect=lambda p, v: None if p == path else write(p, v)):
            await client.post("/spike/stop", json=target)
        assert (await r.saved()).summary.outcome == "cancelled"
        assert json.loads(path.read_text())["status"] == "waiting"

    async with session(state, calls) as (r, _):
        saved = json.loads(path.read_text())
        assert saved["status"] == "cancelled" and saved["final_save_status"] == "unconfirmed"
        assert "changed_files" not in saved and saved["diff_error"]
        assert not r.pending and not r.pending_run_id and calls == [[]]
    print("PASS: save/stop exclusion, unconfirmed sandbox stop on retry, durable waiting cancellation")


async def stop_waiting_write(state):
    ask = chat_request("Ask me")
    target = {"runId": ask["runId"]}
    project = state / "workspace"
    source = project / "source.txt"
    async with session(state, []) as (r, client):
        r.checkpoint = checkpoint
        source.write_text("v1")
        await client.post("/api/ag-ui", json=ask)
        assert r.active["status"] == "waiting" and r.active["changed_files"] == []

    # The original text view is gone. Compare the final write with the actual base commit.
    async with session(state, []) as (r, client):
        r.checkpoint = checkpoint
        r.workspace.stop = AsyncMock(side_effect=lambda: source.write_text("v2"))
        result = await client.post("/spike/stop", json=target)
        assert result.status_code == 200 and result.json()["status"] == "cancelled"
        commit = r.active["code_version"]
        assert r.sync_source.await_args.args[2] == commit
        assert subprocess.check_output(["git", "show", commit + ":source.txt"], cwd=project) == b"v2"
    async with session(state, []) as (r, client):
        stored = r.receipt(ask["runId"])
        assert stored["final_save_status"] == "saved" and stored["changed_files"] == ["source.txt"]
        diff = (await client.get("/spike/changes/" + ask["runId"])).json()["text"]
        assert "-v1\n" in diff and "+v2\n" in diff
    print("PASS: stopping a restored question checkpoints the last write and recomputes the full diff")


async def stop_waiting_paused(state):
    async with session(state, []) as (r, client):
        ask = chat_request("Ask me")
        await client.post("/api/ag-ui", json=ask)
        assert r.active["final_save_status"] == "saved"
        r.workspace.remote, r.workspace.ready = True, False
        r.workspace.resume = AsyncMock()
        r.checkpoint.reset_mock()
        response = await client.post("/spike/stop", json={"runId": ask["runId"]})
        assert response.status_code == 200 and not r.pending
        r.workspace.resume.assert_not_awaited()
        r.checkpoint.assert_not_awaited()
        assert r.active["final_save_status"] == "unconfirmed" and "changed_files" not in r.active
        diff = (await client.get("/spike/changes/" + ask["runId"])).json()["text"]
        assert diff == "No saved diff"
    print("PASS: cancelling while paused never wakes a workspace or advertises the previous diff")


async def double_restart(state):
    calls = []
    async with session(state, calls) as (r, client):
        await client.post("/api/ag-ui", json=chat_request("Ask me"))
        model = r.agent.model
    # A crash after handoff may have already produced side effects. No snapshot is available.
    r.record({"id": str(uuid.uuid4()), "started": r.active["started"] + 1, "status": "running", "done": False})
    for _ in range(2):
        r = Runtime(ROOT, state=state, model=model)
        await recovery.recover(r)
        assert r.workspace.recovery_required and not r.pending and calls == [[]]
        assert json.loads((state / "sandbox.json").read_text())["needs_recovery"]
    print("PASS: cleanup obligation survives two restarts, unknown answer outcome never reopens the card")


@contextmanager
def unavailable_receipt(r, request, status):
    receipt = r.STATE / "runs" / (request["runId"] + ".json")
    write = r.write_json

    def unavailable(path, data):
        if path == receipt and data["status"] == status:
            raise OSError
        write(path, data)

    with patch.object(r, "write_json", unavailable), patch("harness.runtime.logger.warning"):
        yield receipt


async def cache_failures(state):
    calls = []
    ask, reply = chat_request("Ask me"), answer()
    async with session(state, calls) as (r, client):
        receipt = state / "runs" / (ask["runId"] + ".json")
        receipt.with_suffix(".jsonl").mkdir()  # Simulate an unavailable diagnostic log.
        failures = {r.PENDING, receipt}
        write = r.write_json

        def transient(path, data):
            if path in failures and (path == r.PENDING or data["status"] == "waiting"):
                failures.remove(path)
                raise OSError
            write(path, data)

        with patch.object(r, "write_json", transient), patch("harness.runtime.logger.warning") as warn:
            response = await client.post("/api/ag-ui", json=ask)
        assert not failures and warn.call_count == 2 and "RUN_ERROR" not in response.text
        assert r.active["event_log_error"]
        assert (await r.saved()).summary.outcome == "completed" and r.pending_run_id == ask["runId"]
        assert json.loads(r.PENDING.read_text()) == r.pending and json.loads(receipt.read_text())["done"]
        r.PENDING.write_text("{")  # A damaged cache must not block the next startup.

    async with session(state, calls) as (r, client):
        assert "pick" in r.pending and json.loads(r.PENDING.read_text()) == r.pending
        with unavailable_receipt(r, reply, "completed") as receipt:
            response = await client.post("/api/ag-ui", json=reply)
            blocked = await client.post("/api/ag-ui", json=chat_request("Next task"))
            assert blocked.status_code == 503 and r.receipt(reply["runId"])["done"]
        assert "RUN_ERROR" not in response.text and r.active["status"] == "completed"
        assert (await r.saved()).summary.outcome == "completed" and not r.pending
        assert json.loads(receipt.read_text())["status"] == "running"

    async with session(state, calls) as (r, client):
        restored = json.loads(receipt.read_text())
        assert restored["status"] == "completed" and restored["final_save_status"] == "unconfirmed"
        assert (await client.post("/api/ag-ui", json=reply)).status_code == 409
        assert not r.pending and calls == [[], [{"Style": ["A"]}]]
    print("PASS: SQLite survives cache and receipt errors, truncated cache, restart and replay")


async def answer_binding(state):
    calls = []
    async with session(state, calls) as (r, client):
        ask = chat_request("Ask me")
        ask["forwardedProps"] = {"expectedPendingRunId": None}
        with patch.object(r, "write_json", side_effect=OSError):
            assert (await client.post("/api/ag-ui", json=ask)).status_code == 503
        assert r.active is None and not calls
        with unavailable_receipt(r, ask, "waiting") as receipt:
            await client.post("/api/ag-ui", json=ask)
        assert json.loads(receipt.read_text())["status"] == "running"
        for request, expected, code in (
            (chat_request("New task"), None, 409),
            (answer(), str(uuid.uuid4()), 409),
            (answer(), False, 400),
        ):
            request["forwardedProps"]["expectedPendingRunId"] = expected
            assert (await client.post("/api/ag-ui", json=request)).status_code == code
            assert r.pending_run_id == ask["runId"] and "pick" in r.pending and calls == [[]]
            assert not (state / "runs" / (request["runId"] + ".json")).exists()
        reply = answer()
        reply["forwardedProps"]["expectedPendingRunId"] = ask["runId"]
        assert (await client.post("/api/ag-ui", json=reply)).status_code == 200 and not r.pending
        assert json.loads(receipt.read_text())["status"] == "waiting"
        reply["runId"] = str(uuid.uuid4())
        assert (await client.post("/api/ag-ui", json=reply)).status_code == 409
        assert calls == [[], [{"Style": ["A"]}]]
    print("PASS: ordinary prompts never answer new questions, stale answers rejected before handoff")


async def stop_during_write(state):
    entered, cancelled = asyncio.Event(), asyncio.Event()
    snapshots = {}

    async def reply(messages, info):
        yield "Start"
        entered.set()
        await asyncio.Event().wait()

    async with workbench(state, reply) as (r, client):
        project = state / "workspace"
        source = project / "source.txt"
        source.write_text("v1")
        r.sync_source = AsyncMock(return_value={"status": "disabled"})
        persist = r.persist
        record = r.record

        def capture(run, **kwargs):
            record(run, **kwargs)
            if run["status"] == "cancelled" and not run["done"]:
                # Take the actual receipts on either side of shell cleanup, before the final save.
                snapshots.setdefault(run["jobs_stopped"], r.receipt(run["id"]))

        async def track_cancel(result, run, outcome):
            await persist(result, run, outcome)
            if outcome == "cancelled":
                cancelled.set()

        async def late_write():
            await asyncio.wait_for(cancelled.wait(), 5)
            assert r.active["token"].cancelled and not r.active["done"]
            source.write_text("v2")

        r.persist = track_cancel
        r.record = capture
        r.workspace.stop = late_write
        request = chat_request("Start a job")
        task = asyncio.create_task(client.post("/api/ag-ui", json=request))
        await asyncio.wait_for(entered.wait(), 10)
        with unavailable_receipt(r, request, "cancelling") as receipt:
            response = await client.post("/spike/stop", json={"runId": request["runId"]})
        await task
        assert response.status_code == 200 and response.json()["status"] == "cancelled"
        saved = json.loads(receipt.read_text())
        assert saved["final_save_status"] == "saved" and saved["code_version"] != saved["base_commit"]
        version = subprocess.check_output(["git", "show", saved["code_version"] + ":source.txt"], cwd=project)
        assert version == source.read_bytes() == b"v2"
    print("PASS: cancellation survives a failed receipt and saves the final background write")

    # Reopen the same cancelled conversation at three possible crash points.
    legacy = {k: v for k, v in snapshots[False].items() if k not in ("jobs_stopped", "stop_requested")}
    for case, receipt, needs_cleanup in (
        ("during", snapshots[False], True), ("after", snapshots[True], False), ("legacy", legacy, True)
    ):
        frozen = state / case
        worker = Runtime(ROOT, state=frozen, model=r.agent.model)
        worker.workspace.save_reference(sandbox_id="offline")
        with closing(sqlite3.connect(state / "agent.sqlite")) as db, closing(sqlite3.connect(frozen / "agent.sqlite")) as copy:
            db.backup(copy)
        worker.record(receipt)
        for _ in range(2):
            worker = Runtime(ROOT, state=frozen, model=r.agent.model)
            await recovery.recover(worker)
            assert worker.workspace.recovery_required is needs_cleanup
            status = json.loads((await worker.events.snapshot(worker, task_only=True)).body)
            assert status["workspace"]["recovery_required"] is needs_cleanup
            assert status["last_completed"]["status"] == "cancelled"
            restored = worker.receipt(saved["id"])
            assert restored["status"] == "cancelled" and restored["final_save_status"] == "unconfirmed"
            assert restored["diff_error"] and "changed_files" not in restored
    print("PASS: two restarts preserve pending cleanup, confirmed exit and unknown file changes")


async def file_boundaries(state):
    async with session(state, []) as (r, client):
        project = state / "workspace"
        data, note = project / "data.js", project / "memo.txt"
        data.write_bytes(b"x" * 500_000)
        note.write_text("v1")
        base = await checkpoint(r.workspace, state, str(uuid.uuid4()))
        before = await checkpoints.refresh_view(r)
        for index, value in enumerate((b"x", b"y", b"y")):
            data.write_bytes(value * 500_001)
            note.write_text("v2")
            ident = str(uuid.uuid4())
            end = await checkpoint(r.workspace, state, ident)
            run = dict(id=ident, base_commit=base, code_version=end)
            names = await r.version(run, before)
            diff = (await client.get("/spike/changes/" + ident)).json()["text"]
            if index < 2:
                assert names == (["data.js", "memo.txt"] if index == 0 else ["data.js"])
                assert "修改 data.js" in diff and "内容未展开" in diff and len(diff) < 1000
                if index == 0:
                    assert "-v1\n" in diff and "+v2\n" in diff
            else:
                assert names == [] and diff == ""
            base, before = end, await checkpoints.refresh_view(r)
        assert not list((state / "versions").glob("*/files.json"))
    print("PASS: Git tracks oversized edits, unterminated lines and empty turns without full copies")


async def unavailable_view(state):
    calls = []
    async with session(state, calls) as (r, client):
        # A live filesystem behind a failed preview, with a real over-limit text view.
        ws = r.workspace
        ws.remote, ws.backend = True, ws
        ws.resume = AsyncMock()
        ws.refresh_state = AsyncMock(return_value="running")
        ws.pause = AsyncMock()
        ws.status = lambda: {"provider": "e2b", "ready": True, "phase": "preview-error", "preview_ready": False}
        project = state / "workspace"
        assert "source.txt" in await checkpoints.refresh_view(r)
        (state / "workspace-view.json").write_text(json.dumps({"source.txt": "obsolete"}))
        for i in range(17):
            (project / f"part{i}.js").write_bytes(b"x" * 490_000)
        connected = await client.post("/spike/preview", json={})
        assert connected.status_code == 200 and connected.json()["preview"] is None
        assert connected.json()["view_error"] == "WorkspaceUnavailableError"
        assert (await client.post("/spike/git-sync", json={})).status_code == 200
        ws.resume.assert_awaited_with(start_preview=False)
        r.checkpoint.reset_mock()
        await client.post("/api/ag-ui", json=chat_request("Repair the preview"))
        ws.resume.assert_awaited_with(start_preview=False)
        assert calls == [[]] and r.checkpoint.await_count == 2
        assert r.active["final_save_status"] == "saved" and r.active["diff_error"]
        assert "changed_files" not in r.active
        snapshot = (await client.get("/spike/workbench-state")).json()
        assert snapshot["workspace"]["view_error"] and not snapshot["files"]
        assert not await r.files()
        restarted = Runtime(ROOT, state=state, model=r.agent.model)
        assert not restarted.workspace.ready and not await restarted.files()
        with patch.object(r, "files") as scan:
            assert (await client.post("/spike/workspace/pause", json={})).status_code == 200
            scan.assert_not_awaited()
        ws.pause.assert_awaited_once()
        assert r.checkpoint.await_count == 3
        (project / "part0.js").unlink()
        refreshed = await client.post("/spike/preview", json={})
        assert not refreshed.json()["view_error"] and "part1.js" in await r.files()
    print("PASS: broken preview and oversized text view allow repair, checkpoints, pause and recovery")


async def check():
    with tempfile.TemporaryDirectory(prefix="harness-lifecycle-") as directory:
        for scenario in (
            failed_answer, failure_after_tool, stop_pending, stop_waiting_write, stop_waiting_paused,
            double_restart, cache_failures, answer_binding,
            stop_during_write, file_boundaries, unavailable_view,
        ):
            await scenario(Path(directory) / scenario.__name__)


if __name__ == "__main__":
    asyncio.run(check())
