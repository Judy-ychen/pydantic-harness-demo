"""Translate HTTP into harness operations. Do not accept caller-owned history or tools."""

import json
from starlette.requests import Request
from starlette.responses import JSONResponse
from pydantic_ai.ui.ag_ui import AGUIAdapter
from harness import execution
from harness.context import user_input, message_text
from harness.interaction import AnswerError, resolve_answers


def check_request(request):
    if request.method == "POST":
        if request.headers.get("content-type", "").split(";")[0] != "application/json":
            return JSONResponse({"error": "JSON required"}, 415)
        if request.headers.get("origin") not in (None, "http://127.0.0.1:7948", "http://localhost:7948"):
            return JSONResponse({"error": "Origin denied"}, 403)


def error(message, code=400):
    return JSONResponse({"error": message}, code)


INVALID_INPUT = (
    "消息、批注或附件无效。每次可添加一份附件：PNG/JPEG/WebP 图片不超过 4MB，UTF-8 文本文件不超过 256KB。"
)


async def chat(r, request: Request):
    if rejected := check_request(request):
        return rejected
    body = await request.body()
    if len(body) > 8_000_000:
        return error("Attachment too large", 413)
    try:
        incoming, message = user_input(body)
    except (ValueError, TypeError):
        return error(INVALID_INPUT)
    async with r.gate:
        if r.control_busy or r.maintenance_mode:
            return error("工作区正在连接、保存或暂停，请等操作完成再发送。", 409)
        if r.workspace.remote and not r.workspace.ready:
            return error("请先在右侧连接或恢复沙箱，再发送需求。", 409)
        if r.active and not r.active["done"]:
            return error("已有任务执行中；先停止，再提交新方向。", 409)
        if (r.STATE / "runs" / (incoming.run_id + ".json")).exists():
            return error("This run already exists; do not replay it", 409)
        # A new client sends null for an ordinary prompt. Older clients omit
        # the field and may answer a single outstanding question with text.
        if "expectedPendingRunId" in incoming.forwarded_props:
            expected = incoming.forwarded_props["expectedPendingRunId"]
            if expected is not None and not isinstance(expected, str):
                return error("Invalid expectedPendingRunId")
            if expected != r.pending_run_id:
                return error("待回答的问题已变化，消息尚未发送。请查看当前对话后重试。", 409)
        try:
            deferred = resolve_answers(r.pending, incoming.forwarded_props, message_text(message))
            incoming.forwarded_props = {}
            if deferred and isinstance(message.content, str):
                incoming.messages = []
            adapter = AGUIAdapter(agent=r.agent, run_input=incoming)
        except AnswerError as exc:
            return error(str(exc))
        except (ValueError, TypeError):
            return error(INVALID_INPUT)
        try:
            r.flush_receipt()
            run = execution.begin(r, adapter, incoming, message, deferred)
        except OSError:
            return error("无法保存本次请求，消息尚未发送。请检查本机存储后重试。", 503)
    return adapter.streaming_response(execution.events_for(run))


async def steer(r, request):
    if rejected := check_request(request):
        return rejected
    body = await request.body()
    if len(body) > 8_000_000:
        return error("Attachment too large", 413)
    try:
        incoming, message = user_input(body)
        if "askUser" in incoming.forwarded_props:
            return error("请在当前追问卡片中回答。")
        async with r.gate:
            value, code = execution.enqueue(r, incoming.run_id, message)
    except (ValueError, TypeError):
        return error(INVALID_INPUT)
    return JSONResponse(value, code)


async def stop(r, request):
    if rejected := check_request(request):
        return rejected
    try:
        body = json.loads(await request.body() or b"{}")
    except ValueError:
        return error("Invalid JSON")
    if not isinstance(body, dict) or ("runId" in body and not isinstance(body["runId"], str)):
        return error("Invalid runId")
    value, code = await execution.stop(r, body.get("runId"))
    return JSONResponse(value, code)


async def events(r, request):
    return r.events.stream(r)


async def snapshot(r, request):
    return await r.events.snapshot(r, task_only=request.query_params.get("view") == "task")


async def status(r, request):
    runs = [json.loads(p.read_text()) for p in (r.STATE / "runs").glob("*.json")]
    runs.sort(key=lambda r: r["started"])
    old = await r.saved()
    return JSONResponse(
        {
            "runs": runs,
            "pending": r.pending,
            "pending_run_id": r.pending_run_id,
            "message_count": len(old.messages) if old else 0,
            "active": r.public_run(r.active) if r.active else None,
            "files": list(await r.files()),
            "preview": r.workspace.preview_url,
            "workspace": {
                **r.workspace.status(),
                "view_error": r.view_error,
                "busy": r.control_busy or r.maintenance_mode,
                "maintenance": r.maintenance_mode,
            },
            "git_sync": r.sync_status(r.STATE, r.GIT_CONFIG),
            "platform_connected": False,
            "protocol": "ag-ui",
        }
    )
