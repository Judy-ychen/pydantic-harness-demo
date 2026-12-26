"""Single-operator workspace controls, gated against concurrent runs."""

import uuid
from starlette.responses import JSONResponse, Response, FileResponse
from integrations.workspace import export_source
from integrations.git_sync import SyncFailure
from harness.checkpoints import refresh_view
from .api import check_request


async def workspace_action(r, request, action):
    if error := check_request(request):
        return error
    async with r.gate:
        if r.maintenance_mode or r.control_busy or (r.active and not r.active["done"]):
            return JSONResponse({"error": "先等当前操作结束；执行中的任务可以点击停止。"}, 409)
        r.control_busy = True
        r.events.notify()
    try:
        value = await action()
        return value if isinstance(value, Response) else JSONResponse(value)
    except Exception as exc:
        return JSONResponse(
            {
                "error": (not r.workspace.ready and getattr(r.workspace, "error", None))
                or "工作区操作失败：" + type(exc).__name__ + "。请检查配置和沙箱状态。",
                "workspace": r.workspace.status(),
            },
            503,
        )
    finally:
        r.control_busy = False
        r.events.notify(files=True)


async def maintenance(r, request):
    if error := check_request(request):
        return error
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"error": "Invalid JSON"}, 400)
    if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
        return JSONResponse({"error": "enabled must be boolean"}, 400)
    async with r.gate:
        if r.control_busy or (r.active and not r.active["done"]):
            return JSONResponse({"error": "当前任务正在执行，拒绝维护；请等待任务结束。"}, 409)
        r.maintenance_mode = body["enabled"]
        r.events.notify()
    return JSONResponse({"maintenance": r.maintenance_mode})


async def sync_git(r, request):
    async def sync():
        await r.workspace.resume(start_preview=False)
        async with r.save_gate:
            commit = await r.checkpoint(r.workspace, r.STATE, str(uuid.uuid4()), label="manual save")
            result = await r.sync_source(r.workspace, r.STATE, commit, r.GIT_CONFIG, force=True)
        return {"code_version": commit, "git_sync": result}

    return await workspace_action(r, request, sync)


async def preview(r, request):
    async def connect():
        await r.workspace.resume(verify_preview=True)
        commit = await r.checkpoint(r.workspace, r.STATE, str(uuid.uuid4()), label="workspace connected")
        sync = await r.sync_source(r.workspace, r.STATE, commit, r.GIT_CONFIG)
        await refresh_view(r)
        return {
            "ok": True,
            "preview": r.workspace.preview_url,
            "view_error": r.view_error,
            "git_sync": sync,
            "code_version": commit,
            "workspace": r.workspace.status(),
        }

    return await workspace_action(r, request, connect)


async def pause_workspace(r, request):
    if not r.workspace.remote:
        return JSONResponse({"error": "暂停按钮用于云端 E2B 沙箱。"}, 400)

    async def pause():
        state = await r.workspace.refresh_state()
        if state in (None, "paused"):
            return {"ok": True, "already_paused": state == "paused", "workspace": r.workspace.status()}
        # A job can flush its last edit while exiting. Freeze writes before taking the checkpoint.
        await r.workspace.stop()
        if not r.workspace.ready:
            return JSONResponse(
                {
                    "error": "沙箱已暂停，未能确认最后一次保存。请恢复工作区后重新保存。",
                    "workspace": r.workspace.status(),
                    "final_save_status": "unconfirmed",
                },
                503,
            )
        async with r.save_gate:
            commit = await r.checkpoint(r.workspace, r.STATE, str(uuid.uuid4()), label="before pause")
            result = await r.sync_source(r.workspace, r.STATE, commit, r.GIT_CONFIG)
        if result.get("status") == "failed":
            return JSONResponse(
                {"error": "远端保存尚未确认，沙箱没有暂停；请查看同步状态并重试。", "git_sync": result}, 503
            )
        await r.workspace.pause(jobs_stopped=True)
        return {"ok": True, "code_version": commit, "workspace": r.workspace.status()}

    return await workspace_action(r, request, pause)


async def source_export(r, request):
    async def export():
        if r.workspace.remote and not r.workspace.ready:
            raise RuntimeError("Resume the sandbox before exporting.")
        try:
            value = await export_source(r.workspace, r.STATE)
        except SyncFailure as exc:
            if str(exc) in ("HistoryPathRejected", "HistorySecretRejected"):
                return JSONResponse({"error": "当前版本或历史提交包含受限路径或疑似凭据，已阻止导出。请检查完整 Git 历史。"}, 409)
            return JSONResponse({"error": "未能完成源码与 Git 历史校验，未生成下载文件。请检查工作区和导出大小。"}, 503)
        return {**value, "download": "/spike/source-export/" + value["id"]}

    return await workspace_action(r, request, export)


async def download_source(r, request):
    try:
        ident = str(uuid.UUID(request.path_params["id"]))
    except ValueError:
        return JSONResponse({"error": "Invalid export"}, 400)
    path = r.STATE / "exports" / (ident + ".tar.gz")
    if not path.exists():
        return JSONResponse({"error": "Export not found"}, 404)
    return FileResponse(path, filename="pydantic-harness-source-" + ident + ".tar.gz")
