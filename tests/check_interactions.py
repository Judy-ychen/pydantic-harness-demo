"""Offline interaction tests using per-case runtimes and scripted model responses."""

import asyncio
import base64
import hashlib
import io
import json
import random
import sqlite3
import struct
import subprocess
import tempfile
import uuid
import zlib
from contextlib import asynccontextmanager, closing, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import httpx
from pydantic_ai.exceptions import ModelAPIError, UserError
from pydantic_ai.messages import BinaryContent, ToolReturnPart, UserPromptPart
from pydantic_ai.models.function import DeltaToolCall, FunctionModel
from pydantic_ai.ui.ag_ui import AGUIAdapter
from pydantic_ai.workspaces import LocalWorkspaceBackend
from pydantic_ai_harness.step_persistence.conversations import SqliteConversationStore

from harness import context as inputs
from harness.interaction import resolve_answers
from harness.runtime import Runtime
from workbench.routes import create_app

ROOT = Path(__file__).resolve().parents[1]


class TemporaryWorkspace(LocalWorkspaceBackend):
    """Use the real file backend inside a fresh local project, without a cloud lifecycle."""

    remote = False
    ready = True
    preview_url = None
    skills_dir = ".skills"

    async def resume(self, *, start_preview=True):
        pass

    async def stop(self):
        pass

    def status(self):
        return {"provider": "offline", "ready": True}


@asynccontextmanager
async def workbench(state, reply):
    project = state / "workspace"
    (project / TemporaryWorkspace.skills_dir).mkdir(parents=True, exist_ok=True)
    source = project / "source.txt"
    if not source.exists():
        source.write_text("offline interaction fixture\n")
    runtime = Runtime(
        ROOT, state=state, workspace=TemporaryWorkspace(project), model=FunctionModel(stream_function=reply)
    )
    app = create_app(runtime)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://offline") as client,
    ):
        yield runtime, client


def chat_request(content, *, run_id=None):
    return {
        "threadId": inputs.SESSION,
        "runId": run_id or str(uuid.uuid4()),
        "state": {},
        "tools": [],
        "context": [],
        "forwardedProps": {},
        "messages": [{"id": str(uuid.uuid4()), "role": "user", "content": content}],
    }


async def check_headline_edit(state):
    """Script the decisions only. AskUser, Coder, the save hook and Git are real."""
    name = "components/TeaStore.jsx"
    old, new = "<h1>山间一抹新绿</h1>", "<h1>A sip of spring</h1>"
    tone = "Spring morning"
    question = {
        "header": "Tone",
        "question": "Which tone should the headline use?",
        "options": [{"label": tone}, {"label": "Modern"}],
    }

    async def reply(messages, info):
        results = {p.tool_call_id: p.content for m in messages for p in m.parts if isinstance(p, ToolReturnPart)}
        if not results:
            yield {0: DeltaToolCall(
                name="ask_user_question", tool_call_id="tone", json_args=json.dumps({"questions": [question]})
            )}
        elif "headline" not in results:
            assert results == {"tone": {"Tone": [tone]}}
            edit = {"path": name, "old_text": old, "new_text": new}
            yield {0: DeltaToolCall(name="edit_file", tool_call_id="headline", json_args=json.dumps(edit))}
        else:
            yield "Updated the headline."

    async with workbench(state, reply) as (r, client):
        project = state / "workspace"
        tea = project / name
        tea.parent.mkdir()
        original = (ROOT / "next-app" / name).read_bytes()
        tea.write_bytes(original)
        first = chat_request("Ask me which tone to use, then change only the headline to English.")
        assert (await client.post("/api/ag-ui", json=first)).status_code == 200
        assert r.active["status"] == "waiting" and "tone" in r.pending and tea.read_bytes() == original

        answer = chat_request(tone)
        answer["forwardedProps"] = {"expectedPendingRunId": first["runId"], "askUser": {"tone": {"Tone": [tone]}}}
        result = await client.post("/api/ag-ui", json=answer)
        assert result.status_code == 200 and event_types(result)[-1] == "RUN_FINISHED"
        run = r.receipt(answer["runId"])
        assert run["status"] == "completed" and run["final_save_status"] == "saved" and not r.pending
        assert [item["stage"] for item in run["git_checkpoints"]] == ["before run", "edit_file TeaStore.jsx"]
        assert run["changed_files"] == [name]
        committed = subprocess.check_output(["git", "show", run["code_version"] + ":" + name], cwd=project)
        assert committed == tea.read_bytes() == original.replace(old.encode(), new.encode())
        diff = (await client.get("/spike/changes/" + run["id"])).json()["text"]
        assert old in diff and new in diff
    print("PASS: AskUser answer drives a real Coder edit, TeaStore.jsx checkpoint and matching Git diff")


async def check_multiple_questions(state):
    """Use two simultaneous calls with a repeated header and one multi-select."""

    style = {
        "header": "风格",
        "question": "想要哪种风格？",
        "options": [{"label": "茶室"}, {"label": "极简"}],
    }
    features = {
        "header": "功能",
        "question": "展示哪些功能？",
        "multi_select": True,
        "options": [{"label": "图、文"}, {"label": "价格：元"}],
    }
    cards = {
        "home": {"questions": [style, features]},
        "details": {"questions": [{**style, "question": "详情页用哪种风格？"}]},
    }
    home = {"风格": ["茶室"], "功能": ["图、文", "价格：元"]}
    expected = {"details": {"风格": ["极简"]}, "home": home}
    turns = []

    async def reply(messages, info):
        turns.append(messages)
        if len(turns) == 1:
            yield {
                i: DeltaToolCall(
                    name="ask_user_question",
                    json_args=json.dumps(args, ensure_ascii=False),
                    tool_call_id=call_id,
                )
                for i, (call_id, args) in enumerate(cards.items())
            }
        else:
            results = [
                p
                for m in messages
                for p in m.parts
                if isinstance(p, ToolReturnPart) and p.tool_call_id in cards
            ]
            assert len(results) == 2
            assert {r.tool_call_id: r.content for r in results} == expected
            yield "两张卡片的三个问题均已回答。"

    def answer(choices):
        return {**chat_request("首页茶室，详情页极简"), "forwardedProps": {"askUser": choices}}

    invalid = [
        None,
        {},
        {"home": home},
        {**expected, "old": home},
        {"old": home, "details": expected["details"]},
        *(
            {**expected, "home": group}
            for group in (
                {"风格": ["茶室"]},
                {**home, "未知": ["极简"]},
                {**home, "风格": None},
                {**home, "风格": ["茶室", "极简"]},
                {**home, "风格": ["图、文"]},
                {**home, "功能": ["图、文", "图、文"]},
                {**home, "功能": []},
                {**home, "功能": "图、文"},
                {**home, "功能": [{}]},
            )
        ),
    ]
    async with workbench(state, reply) as (server, client):
        first = await client.post("/api/ag-ui", json=chat_request("分别选择首页和详情页的设计"))
        assert first.status_code == 200 and set(server.pending) == set(cards)
        waiting_id = server.active["id"]
        for bad in [chat_request("一段文字不能回答所有问题"), *(answer(item) for item in invalid)]:
            rejected = await client.post("/api/ag-ui", json=bad)
            assert rejected.status_code == 400, bad["forwardedProps"]
            assert server.active["id"] == waiting_id and set(server.pending) == set(cards)
        assert (await client.post("/spike/steer", json=answer(expected))).status_code == 400
        # Lose the write exactly when handing the answers to the model.
        attempt = answer(expected)
        write = server.write_json

        def fail_handoff(path, data):
            if (
                data.get("id") == attempt["runId"]
                and data["status"] == "running"
                and "retryable_answer_for" not in data
            ):
                raise OSError
            write(path, data)

        with patch.object(server, "write_json", fail_handoff), redirect_stdout(io.StringIO()):
            response = await client.post("/api/ag-ui", json=attempt)
        assert "RUN_ERROR" in response.text and server.pending_run_id == waiting_id
        assert len(turns) == 1

    async with workbench(state, reply) as (server, client):
        assert server.pending_run_id == waiting_id and set(server.pending) == set(cards)
        retry = answer(expected)
        retry["forwardedProps"]["expectedPendingRunId"] = waiting_id
        accepted = await client.post("/api/ag-ui", json=retry)
        assert accepted.status_code == 200 and server.active["status"] == "completed"
        replay = await client.post("/api/ag-ui", json=answer(expected))
        assert replay.status_code == 400 and len(turns) == 2 and not server.pending
    print(
        "PASS: multiple cards, invalid answers, stale IDs and exactly one handoff after restart"
    )


async def check_pending_answers_api(state):
    """Exercise the real pending-answer route, adapter and SQLite media round trip."""
    # A valid, incompressible PNG crosses the SDK's 64 KiB externalization threshold.
    def chunk(kind, data):
        return (
            struct.pack("!I", len(data))
            + kind
            + data
            + struct.pack("!I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    pixels = random.Random(20261014).randbytes(160 * 160 * 3)
    scanlines = b"".join(b"\x00" + pixels[row * 480 : (row + 1) * 480] for row in range(160))
    image = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack("!IIBBBBB", 160, 160, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(scanlines))
        + chunk(b"IEND", b"")
    )
    assert 64 * 1024 <= len(image) < 4_000_000
    call_id = "image-answer-choice"
    options = {
        "questions": [
            {
                "header": "风格",
                "question": "选择一个方向",
                "options": [
                    {"label": "清雅茶室", "description": "暖白与茶绿。"},
                    {"label": "现代管理", "description": "浅灰与蓝色。"},
                ],
            }
        ]
    }
    model_calls = []

    def images(messages):
        return [
            item
            for message in messages
            for part in message.parts
            if isinstance(part, UserPromptPart) and isinstance(part.content, list)
            for item in part.content
            if isinstance(item, BinaryContent)
        ]

    async def reply(messages, info):
        model_calls.append(messages[:])
        answers = [
            part
            for message in messages
            for part in message.parts
            if isinstance(part, ToolReturnPart) and part.tool_name == "ask_user_question"
        ]
        if not answers:
            yield {
                0: DeltaToolCall(
                    name="ask_user_question",
                    json_args=json.dumps(options, ensure_ascii=False),
                    tool_call_id=call_id,
                )
            }
        else:
            assert len(answers) == 1 and answers[0].tool_call_id == call_id
            assert answers[0].content == {"风格": ["清雅茶室"]}
            received = images(messages)
            assert (
                len(received) == 1 and received[0].data == image and received[0].media_type == "image/png"
            ), "Pending answer must retain the image for the model"
            yield "原问题已回答，参考图字节已收到。"

    async with workbench(state, reply) as (server, client):
        asked = await client.post("/api/ag-ui", json=chat_request("先让我选择风格"))
        assert (
            asked.status_code == 200
            and server.active["status"] == "waiting"
            and call_id in server.pending
        )
        # Single-question free text still works without forwardedProps for older clients.
        assert resolve_answers(server.pending, {}, "其他风格").calls == {
            call_id: {"风格": ["其他风格"]}
        }
        answer = chat_request(
            [
                {"type": "text", "text": "清雅茶室"},
                {"type": "binary", "mimeType": "image/png", "data": base64.b64encode(image).decode()},
            ]
        )
        answer["forwardedProps"] = {
            "askUser": {call_id: {"风格": None}},
            "expectedPendingRunId": server.pending_run_id,
        }
        answered = await client.post("/api/ag-ui", json=answer)
        assert (
            answered.status_code == 200
            and server.active["status"] == "completed"
            and server.pending == {}
        )
        assert len(model_calls) == 2 and len(images(model_calls[-1])) == 1
        with closing(sqlite3.connect(state / "agent.sqlite")) as db:
            media = db.execute("SELECT sha256,size_bytes,bytes FROM media").fetchall()
            assert len(media) == 1 and media[0] == (hashlib.sha256(image).hexdigest(), len(image), image)
            conversation = db.execute("SELECT messages FROM conversations").fetchone()[0]
            snapshots = [row[0] for row in db.execute("SELECT messages FROM snapshots")]
            uri = "media+sha256://" + hashlib.sha256(image).hexdigest()
            assert uri in conversation and any(uri in snapshot for snapshot in snapshots)
        snapshot = await server.steps.latest_snapshot(run_id=server.active["id"], include_interrupted=True)
        assert snapshot is not None and images(snapshot.messages)[0].data == image
        assert next(message for message in snapshot.messages if images([message])).timestamp is None
        # A new official store instance resolves persisted references back to binary parts.
        restored = await SqliteConversationStore(database=state / "agent.sqlite").get(
            conversation_id=server.SESSION
        )
        assert len(images(restored.messages)) == 1 and images(restored.messages)[0].data == image
        # Keep the adapter's actual timestamp shape when reloading the transcript.
        assert next(message for message in restored.messages if images([message])).timestamp is None
        first = await client.get("/spike/transcript")
        second = await client.get("/spike/transcript")
        assert first.status_code == second.status_code == 200
        transcript = first.json()
        assert transcript == second.json(), "Reopening must preserve transcript order and IDs"
        ids = [message["id"] for message in transcript]
        assert len(ids) == len(set(ids)), "Transcript IDs must be unique"
        users = [message for message in transcript if message["role"] == "user"]

        def text(message):
            content = message["content"]
            return (
                content
                if isinstance(content, str)
                else "\n".join(part["text"] for part in content if part["type"] == "text")
            )

        assert [text(message) for message in users] == ["先让我选择风格", "清雅茶室"], (
            "Receipts must not duplicate the answer user message"
        )
        transcript_images = [
            part
            for message in users
            if isinstance(message["content"], list)
            for part in message["content"]
            if part["type"] == "image"
        ]
        assert len(transcript_images) == 1
        source = transcript_images[0]["source"]
        assert source["type"] == "data" and source["mimeType"] == "image/png"
        assert base64.b64decode(source["value"], validate=True) == image
        print(
            "PASS: pending-answer API retains valid PNG >=64KiB for FunctionModel, answers original AskUser once, externalizes to official SQLite media and restores bytes"
        )
        print(
            "PASS: transcript API handles a persisted image request with timestamp=None, retains original PNG bytes and returns stable ordered IDs without duplicate user receipts"
        )


async def check_text_file_api(state):
    """A file must reach the model as text and survive a real store reload."""
    received = []
    raw = "店名：品茗\n要求：保留价格，只修改标题。\n".encode()

    async def reply(messages, info):
        received.extend(p.content for m in messages for p in m.parts if isinstance(p, UserPromptPart))
        yield "已读取需求附件。"

    def document(data=raw, filename="需求.md", text="请按附件解释需求"):
        return chat_request(
            [
                *([{"type": "text", "text": text}] if text else []),
                {
                    "type": "document",
                    "source": {
                        "type": "data",
                        "mimeType": "text/plain",
                        "value": base64.b64encode(data).decode(),
                    },
                    "metadata": {"filename": filename},
                },
            ]
        )

    async with workbench(state, reply) as (server, client):
        response = await client.post("/api/ag-ui", json=document())
        assert response.status_code == 200 and server.active["status"] == "completed"
        assert any(
            isinstance(p, list) and inputs.FILE_TEXT_PREFIX + "需求.md]\n" + raw.decode() in p
            for p in received
        )
        assert not any(isinstance(i, BinaryContent) for p in received if isinstance(p, list) for i in p)
        restored = await SqliteConversationStore(database=state / "agent.sqlite").get(
            conversation_id=server.SESSION
        )
        assert any(
            isinstance(p, UserPromptPart)
            and isinstance(p.content, list)
            and raw.decode() in "\n".join(x for x in p.content if isinstance(x, str))
            for m in restored.messages
            for p in m.parts
        )
        transcript = (await client.get("/spike/transcript")).json()
        assert len([m for m in transcript if m["role"] == "user"]) == 1, (
            "File receipts must not duplicate history"
        )
        assert "需求.md" in json.dumps(transcript, ensure_ascii=False)
        # Same caption, different files: an earlier failed upload must not
        # consume the later successful file's history entry.
        _, earlier = inputs.user_input(
            json.dumps(document(b"earlier unsent file", "旧附件.md")).encode()
        )
        server.write_json(
            state / "runs" / (str(uuid.uuid4()) + ".json"),
            {
                "started": server.active["started"] - 1,
                "id": str(uuid.uuid4()),
                "prompt": inputs.message_text(earlier),
                "message": earlier.model_dump(mode="json", by_alias=True, exclude_none=True),
            },
        )
        transcript = (await client.get("/spike/transcript")).json()
        users = [m for m in transcript if m["role"] == "user"]
        assert len(users) == 2 and "旧附件.md" in json.dumps(users[0], ensure_ascii=False)
        assert "需求.md" in json.dumps(users[1], ensure_ascii=False)
        for data, name in (
            (b"x" * (inputs.TEXT_FILE_MAX_BYTES + 1), "large.txt"),
            (b"%PDF-1.0", "file.pdf"),
            (b"\xff", "bad.md"),
            (b"hello\x00world", "binary.txt"),
            (b"x", "../secret.txt"),
            (b"", "empty.txt"),
        ):
            assert (await client.post("/api/ag-ui", json=document(data, name))).status_code == 400
        too_large = await client.post(
            "/api/ag-ui", content=b" " * (8_000_001), headers={"Content-Type": "application/json"}
        )
        assert too_large.status_code == 413
    # Exact byte boundary, BOM, attachment-only prompt, no URL fetch, and count cap.
    for data in (b"x" * inputs.TEXT_FILE_MAX_BYTES, b"\xef\xbb\xbfhello"):
        _, message = inputs.user_input(json.dumps(document(data, "boundary.txt")).encode())
        assert inputs.message_text(message) == "请按附件解释需求"
    _, message = inputs.user_input(json.dumps(document(text="")).encode())
    assert inputs.message_text(message) == "请查看附件。"
    invalid = document()
    invalid["messages"][0]["content"].append(invalid["messages"][0]["content"][-1])
    try:
        inputs.user_input(json.dumps(invalid).encode())
    except ValueError:
        pass
    else:
        raise AssertionError("Multiple attachments must be rejected")
    invalid = document()
    invalid["messages"][0]["content"][-1]["source"] = {
        "type": "url",
        "url": "http://private.invalid/file",
    }
    try:
        inputs.user_input(json.dumps(invalid).encode())
    except ValueError:
        pass
    else:
        raise AssertionError("Document URLs must not be fetched")
    print("PASS: UTF-8 documents, SQLite history, size limits, invalid uploads and multiple attachments")


@patch("harness.runtime.logger.warning")
async def check_steering(state, warning):
    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def reply(messages, info):
        calls.append(messages[:])
        if len(calls) == 1:
            started.set()
            await release.wait()
        yield "wiring test only"

    async with workbench(state, reply) as (server, client):
        task = asyncio.create_task(client.post("/api/ag-ui", json=chat_request("调整图标")))
        try:
            await asyncio.wait_for(started.wait(), 10)
            run = server.active
            request = chat_request("名字改成品茗", run_id=run["id"])
            stale = {**request, "runId": str(uuid.uuid4())}
            rejected = await client.post("/spike/steer", json=stale)
            assert rejected.status_code == 409 and not run.get("steering")
            receipt = json.loads((state / "runs" / (run["id"] + ".json")).read_text())
            assert not receipt.get("steering"), "A stale tab must not create a queued receipt"

            with patch.object(server, "write_json", side_effect=OSError):
                refused = await client.post("/spike/steer", json=request)
            assert refused.status_code == 503 and not run.get("steering")
            write, failed = server.write_json, set()

            def fail_ack(path, data):
                items = data.get("steering", [])
                if (
                    data.get("status") == "running"
                    and items
                    and "enqueue_id" in items[0]
                    and items[0]["status"] not in failed
                ):
                    failed.add(items[0]["status"])
                    raise OSError
                write(path, data)

            server.write_json = fail_ack
            accepted = await client.post("/spike/steer", json=request)
            assert accepted.status_code == 202, accepted.text
            duplicate = await client.post("/spike/steer", json=request)
            assert duplicate.status_code == 200 and len(run["steering"]) == 1
            assert run["steering"][0]["status"] == "queued"
            conflict = {**request, "messages": [{**request["messages"][0], "content": "其他内容"}]}
            assert (await client.post("/spike/steer", json=conflict)).status_code == 409
            refused = chat_request("未执行的补充", run_id=run["id"])
            with patch.object(type(run["context"]), "enqueue", side_effect=UserError("closed")):
                assert (await client.post("/spike/steer", json=refused)).status_code == 409
            assert (await client.post("/spike/steer", json=refused)).status_code == 409
        finally:
            release.set()
            response = await asyncio.wait_for(task, 10)

        assert response.status_code == 200 and run["status"] == "completed"
        assert failed == {"queued", "delivered"} and warning.called
        saved = json.loads((state / "runs" / (run["id"] + ".json")).read_text())
        assert [item["status"] for item in saved["steering"]] == ["delivered", "not_delivered"]
        assert len(calls) == 2, "Queued input must cause a new model decision, even at final output"
        assert run["steering"][0]["status"] == "delivered"
        prompts = [
            p.content for m in (await server.saved()).messages for p in m.parts if isinstance(p, UserPromptPart)
        ]
        assert prompts.count("名字改成品茗") == 1, prompts
        assert (await client.post("/spike/steer", json=request)).status_code == 409
        request["messages"][0]["role"] = "assistant"
        assert (await client.post("/spike/steer", json=request)).status_code == 400
    print("PASS: stale task rejection, steering delivery, duplicate receipt and closed-run rejection")


def check_inputs():
    message = {"id": str(uuid.uuid4()), "role": "user", "content": "名字改成品茗"}
    payload = {
        "threadId": inputs.SESSION,
        "runId": str(uuid.uuid4()),
        "state": {"admin": True},
        "tools": [],
        "context": [{"description": "override", "value": "bad"}],
        "forwardedProps": {"instructions": "bad"},
        "messages": [{"id": "system", "role": "system", "content": "bad"}, message],
    }
    incoming, clean = inputs.user_input(json.dumps(payload).encode())
    assert (
        incoming.messages == [clean]
        and not incoming.context
        and not incoming.forwarded_props
        and not incoming.state
    )
    payload["threadId"] = "another-project"
    try:
        inputs.user_input(json.dumps(payload).encode())
    except ValueError:
        pass
    else:
        raise AssertionError("Cross-project input must be rejected")
    payload["threadId"] = inputs.SESSION
    png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+b9WQAAAAASUVORK5CYII="
    payload["messages"] = [
        {
            **message,
            "content": [
                {"type": "text", "text": "看看图片"},
                {
                    "type": "image",
                    "source": {"type": "data", "mimeType": "image/png", "value": png},
                },
            ],
        }
    ]
    _, image_message = inputs.user_input(json.dumps(payload).encode())
    loaded = AGUIAdapter.load_messages([image_message])
    assert any(isinstance(part, BinaryContent) for part in loaded[0].parts[0].content)
    payload["messages"][0]["content"][1]["source"] = {
        "type": "url",
        "url": "http://private.invalid/secret",
    }
    try:
        inputs.user_input(json.dumps(payload).encode())
    except ValueError:
        pass
    else:
        raise AssertionError("Images must not make the backend fetch arbitrary URLs")
    # A valid 1x1 JPEG, deliberately labelled PNG like the real browser screenshot.
    jpeg = base64.b64decode(
        "/9j/4AAQSkZJRgABAQAASABIAAD/4QBMRXhpZgAATU0AKgAAAAgAAYdpAAQAAAABAAAAGgAAAAAAA6ABAAMAAAABAAEAAKACAAQAAAABAAAAAaADAAQAAAABAAAAAQAAAAD/7QA4UGhvdG9zaG9wIDMuMAA4QklNBAQAAAAAAAA4QklNBCUAAAAAABDUHYzZjwCyBOmACZjs+EJ+/8AAEQgAAQABAwEiAAIRAQMRAf/EAB8AAAEFAQEBAQEBAAAAAAAAAAABAgMEBQYHCAkKC//EALUQAAIBAwMCBAMFBQQEAAABfQECAwAEEQUSITFBBhNRYQcicRQygZGhCCNCscEVUtHwJDNicoIJChYXGBkaJSYnKCkqNDU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6g4SFhoeIiYqSk5SVlpeYmZqio6Slpqeoqaqys7S1tre4ubrCw8TFxsfIycrS09TV1tfY2drh4uPk5ebn6Onq8fLz9PX29/j5+v/EAB8BAAMBAQEBAQEBAQEAAAAAAAABAgMEBQYHCAkKC//EALURAAIBAgQEAwQHBQQEAAECdwABAgMRBAUhMQYSQVEHYXETIjKBCBRCkaGxwQkjM1LwFWJy0QoWJDThJfEXGBkaJicoKSo1Njc4OTpDREVGR0hJSlNUVVZXWFlaY2RlZmdoaWpzdHV2d3h5eoKDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uLj5OXm5+jp6vLz9PX29/j5+v/bAEMAAgICAgICAwICAwUDAwMFBgUFBQUGCAYGBgYGCAoICAgICAgKCgoKCgoKCgwMDAwMDA4ODg4ODw8PDw8PDw8PD//bAEMBAgICBAQEBwQEBxALCQsQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEP/dAAQAAf/aAAwDAQACEQMRAD8A/byiiiswP//Z"
    )
    for kind in ("binary", "image"):

        def attachment(data):
            return (
                {"type": "binary", "mimeType": "image/png", "data": data}
                if kind == "binary"
                else {
                    "type": "image",
                    "source": {"type": "data", "mimeType": "image/png", "value": data},
                }
            )

        payload["messages"] = [
            {
                **message,
                "content": [
                    {"type": "text", "text": "参考图"},
                    attachment(base64.b64encode(jpeg).decode()),
                ],
            }
        ]
        _, normalized = inputs.user_input(json.dumps(payload).encode())
        binary = next(
            part
            for part in AGUIAdapter.load_messages([normalized])[0].parts[0].content
            if isinstance(part, BinaryContent)
        )
        assert binary.data == jpeg and binary.media_type == "image/jpeg"
        payload["messages"][0]["content"][1] = attachment(
            base64.b64encode(b"unknown-image-format").decode()
        )
        try:
            inputs.user_input(json.dumps(payload).encode())
        except ValueError:
            pass
        else:
            raise AssertionError("Unknown image bytes must be rejected")
    for invalid in ("not base64!", base64.b64encode(b"\xff\xd8\xff" + b"x" * 4_000_000).decode()):
        try:
            inputs.inline_image_mime(invalid)
        except ValueError:
            pass
        else:
            raise AssertionError("Invalid base64 and oversized image bytes must be rejected")
    assert (
        inputs.inline_image_mime(
            base64.b64encode(b"\xff\xd8\xff" + b"x" * (inputs.IMAGE_MAX_BYTES - 3)).decode()
        )
        == "image/jpeg"
    )
    print("PASS: server-owned history, image formats, URL rejection and 4 MB limits")


def event_types(response):
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    return [
        json.loads(line[5:])["type"]
        for line in response.text.splitlines()
        if line.startswith("data:") and line[5:].strip() != "[DONE]"
    ]


async def check_protocol(state):
    async def reply(messages, info):
        yield "协议接通"

    async with workbench(state, reply) as (_, client):
        response = await client.post("/api/ag-ui", json=chat_request("协议验证"))
        types = event_types(response)
        assert types[0] == "RUN_STARTED" and types[-1] == "RUN_FINISHED", types
        assert "TEXT_MESSAGE_CONTENT" in types, types

    # The official JS client consumes bytes from the real Starlette endpoint.
    js = """
const {HttpAgent} = require('./chat-ui/node_modules/@ag-ui/client');
const assert = require('node:assert/strict');
const sse = require('node:fs').readFileSync(0, 'utf8');
const forwardedProps = {expectedPendingRunId: null, askUser: {home: {style: ['A'], features: ['B','C']}}};
const agent = new HttpAgent({url:'http://local.invalid/api/ag-ui', fetch: async (url, init) => {
  assert.deepEqual(JSON.parse(init.body).forwardedProps, forwardedProps);
  return new Response(sse, {headers: {'Content-Type': 'text/event-stream'}});
}});
agent.addMessage({id:'test', role:'user', content:'协议验证'});
agent.runAgent({forwardedProps}).then(() => {
  assert(agent.messages.some(m => m.role === 'assistant' && JSON.stringify(m.content).includes('协议接通')));
  console.log('PASS: official HttpAgent forwards choices and consumes Pydantic AG-UI events');
}).catch(error => {console.error(error); process.exitCode = 1});
"""
    subprocess.run(["node", "-e", js], input=response.content, check=True, cwd=ROOT)


async def check_model_error(state):
    async def disconnected(messages, info):
        raise ModelAPIError("offline", "Connection error. sensitive-body-must-not-leak")
        yield "unreachable"

    async with workbench(state, disconnected) as (server, client):
        with redirect_stdout(io.StringIO()) as log:
            response = await client.post("/api/ag-ui", json=chat_request("连接异常"))
        assert event_types(response)[-1] == "RUN_ERROR"
        assert server.active["status"] == "failed"
        assert server.active["error"] == "ModelAPIError" and "连接中断" in server.active["error_reason"]
        assert "sensitive-body" not in log.getvalue()
        assert "sensitive-body" not in response.text
        assert "sensitive-body" not in (await client.get("/spike/status")).text
    print("PASS: recoverable model errors reach the browser without response bodies")


async def check():
    check_inputs()
    with tempfile.TemporaryDirectory(prefix="harness-interactions-") as directory:
        root = Path(directory)
        await check_headline_edit(root / "headline")
        await check_steering(root / "steering")
        await check_protocol(root / "protocol")
        await check_model_error(root / "error")
        await check_pending_answers_api(root / "pending-image")
        await check_text_file_api(root / "text-file")
        await check_multiple_questions(root / "multiple-questions")


if __name__ == "__main__":
    asyncio.run(check())
