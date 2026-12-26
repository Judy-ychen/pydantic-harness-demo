"""Validate AG-UI input. Only server-owned history and tools enter the agent."""

import base64
import json
import re
import uuid
from pathlib import Path
from ag_ui.core import RunAgentInput, UserMessage

SESSION = "pydantic-harness-workbench"
IMAGE_MAX_BYTES = 4_000_000
TEXT_FILE_MAX_BYTES = 256_000
FILE_TEXT_PREFIX = "[附件文件："
TEXT_FILE_EXTENSIONS = {
    ".txt",
    ".md",
    ".markdown",
    ".csv",
    ".json",
    ".log",
    ".yaml",
    ".yml",
    ".xml",
    ".html",
    ".css",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".py",
    ".sql",
    ".sh",
    ".toml",
    ".ini",
    ".cfg",
    ".svg",
}


def message_text(message):
    if isinstance(message.content, str):
        return message.content
    return "\n".join(
        p.text for p in message.content if p.type == "text" and not p.text.startswith(FILE_TEXT_PREFIX)
    )


def inline_image_mime(encoded):
    data = base64.b64decode(encoded, validate=True)
    if not data or len(data) > IMAGE_MAX_BYTES:
        raise ValueError("Image size invalid")
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    raise ValueError("Only PNG, JPEG or WebP images allowed")


def inline_text_file(filename, encoded):
    if (
        not isinstance(filename, str)
        or not filename
        or len(filename) > 180
        or any(c in filename for c in "/\\")
        or any(ord(c) < 32 for c in filename)
    ):
        raise ValueError("Invalid attachment filename")
    if Path(filename).suffix.lower() not in TEXT_FILE_EXTENSIONS:
        raise ValueError("Unsupported text file extension")
    data = base64.b64decode(encoded, validate=True)
    if not data or len(data) > TEXT_FILE_MAX_BYTES:
        raise ValueError("Text file size invalid")
    text = data.decode("utf-8-sig")
    if any(ord(c) < 32 and c not in "\t\r\n" for c in text):
        raise ValueError("File must contain UTF-8 text")
    return FILE_TEXT_PREFIX + filename + "]\n" + text


def page_references(metadata):
    """Use only the explicitly selected fields, never arbitrary message metadata."""
    if not isinstance(metadata, dict) or "pageReferences" not in metadata:
        return []
    raw = metadata["pageReferences"]
    if not isinstance(raw, list):
        raise ValueError("Invalid page references")
    result = []
    numbers = set()
    elements = set()
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("Invalid page reference")
        n = item.get("number")
        if type(n) is not int or not 0 < n <= 2**53 - 1 or n in numbers:
            raise ValueError("Invalid reference number")
        fields = {}
        for key, limit in (("tag", 32), ("text", 96), ("selector", 512), ("path", 256)):
            value = item.get(key)
            if not isinstance(value, str) or len(value) > limit or re.search(r"[\x00-\x1f\x7f]", value):
                raise ValueError("Invalid reference value")
            fields[key] = value
        if not re.fullmatch("[a-z][a-z0-9-]{0,31}", fields["tag"]) or not fields["selector"].strip():
            raise ValueError("Invalid reference element")
        path = fields["path"]
        if not path.startswith("/") or "?" in path or "#" in path:
            raise ValueError("Invalid reference path")
        element = (path, fields["selector"])
        if element in elements:
            raise ValueError("Duplicate page element")
        numbers.add(n)
        elements.add(element)
        result.append({**fields, "number": n})
    return result


def attach_references(content, references):
    """Render the model-facing context once, after validating the user prompt."""
    if not references:
        return content
    prefix = (
        "【页面上下文】"
        + json.dumps(references, ensure_ascii=False, separators=(",", ":"))
        + "\n我的问题或修改："
    )
    if isinstance(content, str):
        return prefix + content
    for part in content:
        if part["type"] == "text" and not part["text"].startswith(FILE_TEXT_PREFIX):
            part["text"] = prefix + part["text"]
            return content
    raise ValueError("Page references require an instruction")


def user_input(body):
    """Accept AG-UI on the wire, but keep identity, history and tools server-owned."""
    incoming = RunAgentInput.model_validate_json(body)
    if incoming.thread_id != SESSION or not incoming.messages or incoming.messages[-1].role != "user":
        raise ValueError("Invalid thread or user message")
    incoming.run_id = str(uuid.UUID(incoming.run_id))
    message = incoming.messages[-1]
    content = message.content
    if not isinstance(content, str):
        attachments = sum(part.type != "text" for part in content)
        if attachments > 1:
            raise ValueError("Only one attachment per message")
        content = []
        for part in message.content:
            if part.type == "text":
                content.append({"type": "text", "text": part.text})
            elif part.type == "binary":
                if not part.data or part.url:
                    raise ValueError("Only inline images allowed")
                content.append(
                    {"type": "binary", "mimeType": inline_image_mime(part.data), "data": part.data}
                )
            elif part.type == "image":
                src = part.source
                if src.type != "data":
                    raise ValueError("Only inline images allowed")
                content.append(
                    {
                        "type": "image",
                        "source": {
                            "type": "data",
                            "mimeType": inline_image_mime(src.value),
                            "value": src.value,
                        },
                    }
                )
            elif part.type == "document":
                src = part.source
                if src.type != "data":
                    raise ValueError("Only inline text files allowed")
                filename = part.metadata.get("filename") if isinstance(part.metadata, dict) else None
                content.append({"type": "text", "text": inline_text_file(filename, src.value)})
            else:
                raise ValueError("Unsupported user content")
        if attachments and not message_text(message).strip():
            content.insert(0, {"type": "text", "text": "请查看附件。"})
    clean = UserMessage(id=message.id, content=content)
    if not message_text(clean).strip():
        raise ValueError("User text required")
    refs = page_references(message.metadata)
    if refs:
        clean = UserMessage(id=message.id, content=attach_references(content, refs))
    incoming.messages = [clean]
    incoming.tools = []
    incoming.context = []
    incoming.state = {}
    props = incoming.forwarded_props
    incoming.forwarded_props = {}
    if isinstance(props, dict):
        for key in ("askUser", "expectedPendingRunId"):
            if key in props:
                incoming.forwarded_props[key] = props[key]
    incoming.resume = None
    return incoming, clean
