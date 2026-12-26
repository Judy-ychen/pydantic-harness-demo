"""Offline workbench SSE checks. No sockets, credentials or model are needed."""

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from harness.events import WorkbenchEvents


async def read(stream):
    frame = await asyncio.wait_for(anext(stream), 3)
    assert frame.startswith("data: ") and frame.endswith("\n\n")
    assert "PRIVATE" not in frame and len(frame) < 8000
    return json.loads(frame[6:])


async def check(root):
    path = root / "runs"
    path.mkdir()
    files = {"app/page.jsx": "PRIVATE source"}
    entered, release = asyncio.Event(), asyncio.Event()

    async def list_files():
        entered.set()
        await release.wait()
        return files

    r = SimpleNamespace(
        STATE=root,
        GIT_CONFIG=None,
        files=list_files,
        control_busy=False,
        maintenance_mode=False,
        workspace=SimpleNamespace(
            preview_url=None, status=lambda: {"provider": "offline", "key": "PRIVATE"}
        ),
        sync_status=lambda *_: {"status": "disabled", "token": "PRIVATE"},
        events=WorkbenchEvents(),
        active=None,
        pending={},
    )

    def record(run):
        (path / (run["id"] + ".json")).write_text(json.dumps(run))
        r.events.notify(run)

    record(dict(id="past", started=1, done=True, status="completed", message="PRIVATE" * 50000))
    response = r.events.stream(r)
    assert response.media_type == "text/event-stream" and response.headers["x-accel-buffering"] == "no"
    stream = response.body_iterator
    # Hold the initial read open. The notification racing it must survive.
    initial = asyncio.create_task(read(stream))
    await asyncio.wait_for(entered.wait(), 3)
    r.active = run = dict(
        id="now",
        started=2,
        status="running",
        done=False,
        prompt="标题",
        auth="PRIVATE",
        message="PRIVATE",
        chunks=["PRIVATE"],
        token="PRIVATE",
        steering=[dict(text="按钮", status="queued", message="PRIVATE")],
    )
    record(run)
    release.set()
    assert (await initial)["runs"][0]["id"] == "past"
    delta = await read(stream)
    assert delta["active"]["id"] == "now" and "runs" not in delta and "files" not in delta

    other = r.events.stream(r).body_iterator
    assert len((await read(other))["runs"]) == 2
    with patch("harness.events._history", side_effect=AssertionError("Unexpected history scan")):
        with patch.object(r, "files", side_effect=AssertionError("Unexpected file scan")):
            state = json.loads((await r.events.snapshot(r, task_only=True)).body)
            assert "files" not in state and "runs" not in state and "PRIVATE" not in str(state)
            assert state["active"]["id"] == "now" and state["active"]["changed_count"] is None
            assert state["last_completed"] == {"id": "past", "status": "completed", "started": 1}
        run["steering"][0]["status"] = "delivered"
        for index in range(50):
            run["first_event_seconds"] = index
            r.events.notify(run)
        delta = await read(stream)
        assert delta["active"]["first_event_seconds"] == 49
        assert delta["active"]["steering"] == [{"status": "delivered", "text": "按钮"}]
        r.control_busy = True
        r.events.notify()
        assert (await read(stream))["workspace"]["busy"]
        r.control_busy = False
        r.workspace.preview_url = "http://localhost:3897"
        files["app/layout.jsx"] = "PRIVATE"
        r.events.notify(files=True)
        delta = await read(stream)
        assert delta["files"] == list(files) and delta["preview"] == r.workspace.preview_url
        assert not delta["workspace"]["busy"]
        r.pending = {
            "ask": {
                "questions": [
                    {
                        "header": "范围",
                        "question": "请选择需要修改的元素",
                        "options": [{"label": "标题"}, {"label": "按钮"}],
                        "multi_select": True,
                    }
                ]
            }
        }
        r.pending_run_id = run["id"]
        run.update(done=True, status="waiting", final_save_status="saved", changed_files=list(files))
        record(run)
        task = json.loads((await r.events.snapshot(r, task_only=True)).body)
        assert task["last_completed"]["status"] == "waiting" and task["pending_run_id"] == "now"
        assert task["pending"] == r.pending and "PRIVATE" not in str(task)
        for client in (stream, other):
            delta = await read(client)
            assert delta["pending"] == r.pending and delta["active"]["changed_count"] == 2
            assert delta["pending_run_id"] == run["id"]
            assert delta["files"] == list(files) and delta["active"]["final_save_status"] == "saved"

    # A slow listener can miss entire turns. A single catch-up must include all of them.
    r.pending = {}
    r.pending_run_id = None
    for index in (3, 4):
        r.active = dict(id=str(index), started=index, done=True, status="completed", diff_error="OSError", final_save_status="saved")
        record(r.active)
    catchup = await read(stream)
    assert catchup["active"]["changed_count"] is None
    assert catchup["active"]["diff_error"] == "OSError" and catchup["active"]["final_save_status"] == "saved"
    assert [row["id"] for row in catchup["runs"]] == ["past", "now", "3", "4"]
    assert json.loads((await r.events.snapshot(r)).body) == catchup
    await stream.aclose()
    await other.aclose()
    assert not r.events._listeners
    reconnected = r.events.stream(r).body_iterator
    assert await read(reconnected) == catchup
    waiting = asyncio.create_task(anext(reconnected))
    await asyncio.sleep(0)
    waiting.cancel()
    await asyncio.gather(waiting, return_exceptions=True)
    assert not r.events._listeners
    print("PASS: workbench snapshots, deltas, bounded catch-up, two tabs, disconnect and reconnect")


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        asyncio.run(check(Path(directory)))
