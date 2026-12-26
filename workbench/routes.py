"""Application factory. Bind every route to the same explicit project runtime."""

import asyncio
from contextlib import asynccontextmanager
from functools import partial
from starlette.applications import Starlette
from starlette.responses import FileResponse
from starlette.routing import Route, Mount
from starlette.staticfiles import StaticFiles
from harness import execution, recovery
from . import api, controls, history, visual


class UIAssets(StaticFiles):
    """Revalidate stable URLs after upgrades. Hashed chunks keep their normal cache policy."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if path in {"chat.js", "chat.css", "ui.mjs", "state.mjs", "workbench.css"}:
            response.headers["Cache-Control"] = "no-cache"
        return response


def create_app(r):
    async def workbench(request):
        return FileResponse(r.ROOT / "workbench.html", headers={"Cache-Control": "no-store"})

    async def native_chat(request):
        return FileResponse(r.ROOT / "chat-ui/index.html", headers={"Cache-Control": "no-store"})

    @asynccontextmanager
    async def lifespan(app):
        await recovery.recover(r)
        try:
            yield
        finally:
            if r.active and not r.active["done"]:
                # A waiting cancellation finalizes under the request gate without a model task.
                task = r.active.get("task")
                await execution.stop(r, r.active["id"])
                if task is not None:
                    await asyncio.gather(task, return_exceptions=True)

    return Starlette(
        lifespan=lifespan,
        routes=[
            Route("/spike/events", partial(api.events, r)),
            Route("/spike/workbench-state", partial(api.snapshot, r)),
            Route("/spike/maintenance", partial(controls.maintenance, r), methods=["POST"]),
            Route("/spike/git-sync", partial(controls.sync_git, r), methods=["POST"]),
            Route("/api/ag-ui", partial(api.chat, r), methods=["POST"]),
            Route("/spike/workbench", workbench),
            Route("/spike/status", partial(api.status, r)),
            Route("/spike/visual/{call_id}", partial(visual.visual_for_question, r)),
            Route(
                "/spike/visual-material/{set_id}/{candidate_id}/{kind}", partial(visual.visual_material, r)
            ),
            Route("/designs/{name}", partial(visual.visual_design_link, r)),
            Route("/spike/stop", partial(api.stop, r), methods=["POST"]),
            Route("/spike/preview", partial(controls.preview, r), methods=["POST"]),
            Route("/spike/workspace/pause", partial(controls.pause_workspace, r), methods=["POST"]),
            Route("/spike/source-export", partial(controls.source_export, r), methods=["POST"]),
            Route("/spike/source-export/{id}", partial(controls.download_source, r)),
            Route("/spike/steer", partial(api.steer, r), methods=["POST"]),
            Route("/spike/file", partial(history.content, r)),
            Route("/spike/changes/{id}", partial(history.changes, r)),
            Route("/spike/transcript", partial(history.transcript, r)),
            Mount("/spike/workbench-assets", UIAssets(directory=r.ROOT / "workbench" / "assets")),
            Mount("/spike/chat-assets", UIAssets(directory=r.ROOT / "chat-ui/dist")),
            Route("/", native_chat),
            Route("/{id}", native_chat),
        ],
    )
