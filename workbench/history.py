"""Render saved conversation messages, receipts, file text and run diffs."""

import hashlib
import json
import uuid
from collections import defaultdict
from pydantic_ai.ui.ag_ui import AGUIAdapter
from pydantic_ai.workspaces import Workspace
from starlette.responses import JSONResponse


async def content(r, request):
    name = request.query_params.get("name", "")
    current = await r.files()
    if name not in current:
        return JSONResponse({"error": "File not found"}, 404)
    if r.workspace.remote and r.workspace.ready:
        try:
            facade = Workspace(r.workspace.backend)
            path = "/workspace/" + name
            if await facade.realpath(path) != path or (await facade.stat(path)).size > 500_000:
                return JSONResponse({"error": "File outside text view"}, 400)
            current[name] = await facade.read_text(path)
        except Exception:
            return JSONResponse({"error": "远端文件读取失败；可查看已保存的版本差异。"}, 503)
    return JSONResponse({"name": name, "text": current[name]})


async def changes(r, request):
    try:
        ident = str(uuid.UUID(request.path_params["id"]))
    except ValueError:
        return JSONResponse({"error": "Invalid version"}, 400)
    path = r.STATE / "versions" / ident / "changes.diff"
    # A waiting turn can be cancelled later and require a new checkpoint.
    # Never return the old file while its replacement is pending or unconfirmed.
    if path.exists() and (r.STATE / "runs" / (ident + ".json")).exists():
        run = r.receipt(ident)
        if not run.get("done") or run.get("diff_error"):
            return JSONResponse({"text": "No saved diff"})
    return JSONResponse({"text": path.read_text() if path.exists() else "No saved diff"})


def receipt_message(message, ident, text):
    # Old receipts used Vercel's parts; keep them readable without touching SQLite.
    if message and "content" in message:
        return dict(message)
    content = []
    for part in (message or {}).get("parts", []):
        if part.get("type") == "text":
            content.append({"type": "text", "text": part["text"]})
        elif part.get("type") == "file" and part.get("url", "").startswith("data:image/"):
            content.append(
                {"type": "binary", "mimeType": part["mediaType"], "data": part["url"].split(",", 1)[1]}
            )
    return {"id": ident, "role": "user", "content": content or text}


def content_key(item):
    content = item.get("content", "")
    parts = [{"type": "text", "text": content}] if isinstance(content, str) else content
    normalized = []
    for part in parts:
        if part["type"] == "image" and part["source"]["type"] == "data":
            normalized.append(["image", part["source"]["mimeType"], part["source"]["value"]])
        elif part["type"] == "binary" and part.get("data"):
            normalized.append(["image", part["mimeType"], part["data"]])
        else:
            normalized.append(part)
    return hashlib.sha256(json.dumps(normalized, ensure_ascii=False, sort_keys=True).encode()).digest()


def user_receipts(directory):
    for path in sorted(directory.glob("*.json")):
        run = json.loads(path.read_text())
        item = receipt_message(run.get("message"), run["id"], run.get("prompt", ""))
        yield run["id"], run["started"], item, None
        for receipt in run.get("steering", []):
            item = receipt_message(receipt.get("message"), receipt["id"], receipt["text"])
            yield run["id"], receipt["received_at"], item, receipt["id"]


async def transcript(r, request):
    old = await r.saved()
    receipts = defaultdict(list)
    supplements = {}
    for run_id, timestamp, item, supplement_id in user_receipts(r.STATE / "runs"):
        item["metadata"] = {"createdAt": timestamp}
        if supplement_id is not None:
            # Match by identity, even when the receipt is stale. A same-text retry is distinct.
            supplements[run_id, supplement_id] = item
        else:
            receipts[content_key(item)].append((run_id, timestamp, item))

    history = []
    for index, msg in enumerate(old.messages if old else []):
        timestamp = msg.timestamp.timestamp() if msg.timestamp else (
            history[-1]["metadata"]["createdAt"] if history else 0
        )
        for offset, message in enumerate(AGUIAdapter.dump_messages([msg])):
            if message.role not in ("user", "assistant", "tool"):
                continue
            item = message.model_dump(mode="json", by_alias=True, exclude_none=True)
            if message.role == "user" and supplements.pop((msg.run_id, message.id), None) is None:
                candidates = receipts.get(content_key(item), [])
                # AG-UI preserves the original user ID when available. Some old
                # messages have only a run ID, or just content and a timestamp.
                match = min(
                    (row for row in candidates if not msg.run_id or row[0] == msg.run_id),
                    key=lambda row: (row[2].get("id") != message.id, abs(row[1] - timestamp)),
                    default=None,
                )
                if match:
                    candidates.remove(match)
            item["id"] = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{r.SESSION}/{index}/{offset}/{timestamp}"))
            item["metadata"] = {"createdAt": timestamp}
            history.append(item)

    # Deferred answers can live exclusively in tool results.
    value = history + list(supplements.values())
    value.extend(item for rows in receipts.values() for _, _, item in rows)
    value.sort(key=lambda m: m["metadata"]["createdAt"])
    return JSONResponse(value)
