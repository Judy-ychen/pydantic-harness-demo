"""Check AG-UI identity across stale receipts, same-text retries and local SQLite restarts."""

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from ag_ui.core import UserMessage
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.ui.ag_ui import AGUIAdapter

from workbench.history import transcript
from tests.check_interactions import chat_request, workbench


def time_at(second):
    return datetime.fromtimestamp(second, timezone.utc)


async def check(state):
    directory = state / "runs"
    directory.mkdir()
    runs = [
        dict(
            id="A", started=1, prompt="start",
            steering=[
                dict(id="missed", received_at=2, text="retry", status="not_delivered"),
                # Same words as the original request, no proof this second action was delivered.
                dict(id="uncertain", received_at=2.5, text="start", status="unknown"),
            ],
        ),
        dict(id="B", started=4, prompt="retry"),
        # Same text but a different run. A content-only match would drop C.
        dict(id="C", started=6, prompt="choice"),
        dict(id="D", started=7, prompt="choice"),
        # Legacy receipts have no SDK run ID. Prefer the wire ID, then nearest time.
        dict(id="E", started=10, message={"role":"user", "id":"wire", "content":"echo"}),
        dict(id="F", started=11, prompt="echo"),
        dict(id="G", started=15, prompt="old"),
        dict(id="H", started=18, prompt="old"),
    ]
    for run in runs:
        (directory / (run["id"] + ".json")).write_text(json.dumps(run))

    def prompt(text, second, run_id=None):
        return ModelRequest(parts=[UserPromptPart(content=text)], timestamp=time_at(second), run_id=run_id)

    wire, = AGUIAdapter.load_messages([UserMessage(id="wire", content="echo")])
    wire.timestamp = time_at(12)
    messages = [
        prompt("start", 1, "A"),
        ModelResponse(parts=[TextPart(content="complete")], timestamp=time_at(3)),
        prompt("retry", 5, "B"),
        prompt("choice", 8, "D"),
        wire,
        prompt("old", 19),
    ]

    async def saved():
        return SimpleNamespace(messages=messages)

    runtime = SimpleNamespace(STATE=state, SESSION="check", saved=saved)
    result = await transcript(runtime, None)
    assert result.body == (await transcript(runtime, None)).body
    rows = json.loads(result.body)
    assert [row["metadata"]["createdAt"] for row in rows] == [1, 2, 2.5, 3, 5, 6, 8, 11, 12, 15, 19]
    assert [row["content"] for row in rows[:5]] == ["start", "retry", "start", "complete", "retry"]
    assert len({row["id"] for row in rows}) == len(rows)
    print("PASS: undelivered retry, repeated text, run/message IDs and legacy receipt timestamps")


async def queued_at_restart(state):
    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def reply(messages, info):
        calls.append([p.content for m in messages for p in m.parts if isinstance(p, UserPromptPart)])
        if len(calls) == 1:
            started.set()
            await release.wait()
        yield "Updated"

    request = chat_request("Start")
    supplement = chat_request("Adjust the title", run_id=request["runId"])
    receipt = state / "runs" / (request["runId"] + ".json")
    async with workbench(state, reply) as (r, client):
        r.checkpoint = AsyncMock(return_value="offline")
        r.sync_source = AsyncMock(return_value={"status": "disabled"})
        task = asyncio.create_task(client.post("/api/ag-ui", json=request))
        try:
            await asyncio.wait_for(started.wait(), 10)
            assert (await client.post("/spike/steer", json=supplement)).status_code == 202
        finally:
            # SQLite commits normally while the JSON receipt stays at "queued".
            with patch.object(r, "write_json", side_effect=OSError), patch("harness.runtime.logger.warning"):
                release.set()
                await asyncio.wait_for(task, 10)
        assert (await r.saved()).summary.outcome == "completed"
        assert r.active["steering"][0]["status"] == "delivered"
        assert json.loads(receipt.read_text())["steering"][0]["status"] == "queued"

    async with workbench(state, reply) as (_, client):
        snapshot = (await client.get("/spike/workbench-state")).json()
        assert snapshot["runs"][0]["steering"][0]["status"] == "delivered"
        rows = (await client.get("/spike/transcript")).json()
        assert [row["content"] for row in rows if row["role"] == "user"] == ["Start", "Adjust the title"]
    assert calls == [["Start"], ["Start", "Adjust the title"]]
    print("PASS: restart recovers a delivered supplement from SQLite once without replay")


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        asyncio.run(check(Path(tmp)))
        asyncio.run(queued_at_restart(Path(tmp) / "restart"))
