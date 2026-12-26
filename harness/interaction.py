"""Bind a single AG-UI submission to all outstanding AskUser calls."""

from pydantic_ai import DeferredToolResults
from pydantic_ai.messages import ToolCallPart
from pydantic_ai_harness.ask_user import (
    AskUserAnswer,
    AskUserRequest,
    AskUserResponse,
    ask_user_result,
)


class AnswerError(ValueError):
    """A rejected answer leaves the original questions available for retry."""


def resolve_answers(pending: dict, forwarded_props: dict, text: str) -> DeferredToolResults | None:
    """Validate {call_id: {header: [labels]}} against the server's own questions.

    A null value explicitly binds the composer's text to a single question.
    Older clients omit askUser entirely when sending free text or an attachment.
    """
    supplied = "askUser" in forwarded_props
    if not pending and not supplied:
        return None
    replies = forwarded_props.get("askUser")
    if supplied and (not pending or not isinstance(replies, dict) or replies.keys() != pending.keys()):
        raise AnswerError("问题卡片已更新或回答不完整，请检查当前所有卡片后重试。")

    calls = {}
    for call_id, args in pending.items():
        request = AskUserRequest.from_tool_call(
            ToolCallPart(
                tool_name="ask_user_question",
                args=args,
                tool_call_id=call_id,
            )
        )
        single = len(pending) == len(request.questions) == 1
        if not supplied and not single:
            raise AnswerError("有多个问题待回答，请在卡片中逐题选择后一起提交。")
        group = replies[call_id] if supplied else {request.questions[0].header: None}
        if not isinstance(group, dict) or group.keys() != {q.header for q in request.questions}:
            raise AnswerError("回答与当前问题不匹配，请检查每道题的选择。")
        answers = []
        for q in request.questions:
            labels = group[q.header]
            if labels is None and single:
                answers.append(AskUserAnswer(header=q.header, custom_answer=text))
            elif isinstance(labels, list) and all(isinstance(label, str) for label in labels):
                answers.append(AskUserAnswer(header=q.header, selected=tuple(labels)))
            else:
                raise AnswerError("请为每道题单独选择选项。")
        try:
            # The SDK checks membership, duplicates, cardinality and blank answers.
            calls[call_id] = ask_user_result(request, AskUserResponse(answers=tuple(answers)))
        except ValueError as exc:
            raise AnswerError("选项或回答无效，请检查是否漏选、重复选择或在单选题中多选。") from exc
    return DeferredToolResults(calls=calls)
