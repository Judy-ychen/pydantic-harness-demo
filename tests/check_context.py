"""Check that one turn can combine page references, an attachment and a real instruction."""

import base64
import json
import uuid

from harness.context import SESSION, message_text, user_input


def request(refs, *, document=False, text="把 #1 和 #3 左对齐"):
    content = text
    if document:
        content = [
            {"type": "text", "text": text},
            {
                "type": "document",
                "source": {
                    "type": "data",
                    "mimeType": "text/plain",
                    "value": base64.b64encode(b"brief").decode(),
                },
                "metadata": {"filename": "brief.md"},
            },
        ]
    body = {
        "threadId": SESSION,
        "runId": str(uuid.uuid4()),
        "messages": [
            {
                "role": "user",
                "id": "m",
                "content": content,
                "metadata": {"pageReferences": refs, "ignore": "outside"},
            }
        ],
        "tools": [],
        "state": {},
        "context": [],
        "forwardedProps": {"ignore": True},
    }
    return user_input(json.dumps(body).encode())


def check():
    first = dict(number=1, tag="h1", text="春茶", path="/", selector="#home > h1")
    third = dict(number=3, tag="a", text="详细信息", path="/", selector="#home > a")
    for document in (False, True):
        turn, message = request([{**first, "html": "outside"}, third], document=document)
        context, instruction = message_text(message).split("\n我的问题或修改：")
        assert json.loads(context.removeprefix("【页面上下文】")) == [first, third]
        assert instruction == "把 #1 和 #3 左对齐"
        assert turn.messages == [message] and not turn.forwarded_props
        assert "outside" not in turn.model_dump_json()
        if document:
            assert message.content[1].text == "[附件文件：brief.md]\nbrief"
    assert message_text(request([], text="普通消息")[1]) == "普通消息"
    for refs in (
        [first, first],
        [first, {**third, "number": 1}],
        [dict(first, number=True)],
        [dict(first, path="/?token=secret")],
        [dict(first, tag="h1\n")],
        [dict(first, selector="")],
        [dict(first, text="a" * 97)],
        {},
        [None],
    ):
        try:
            request(refs)
        except ValueError:
            continue
        raise AssertionError("Invalid selection was accepted")
    print("PASS: server-rendered numbered references, attachment boundaries and malformed picks")


if __name__ == "__main__":
    check()
