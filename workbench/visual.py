"""Serve only visual options owned by the active workspace."""

import re
import json
from starlette.responses import Response, JSONResponse, RedirectResponse
from integrations.storage import StorageUnavailable, database, read_asset
from integrations.visual_materials import public_manifest, candidate


def visual_set(r, *, call_id=None, set_id=None):
    db = r.STATE / "visual.db"
    if not db.exists():
        return None
    with database(db) as conn:
        if call_id is not None:
            row = conn.execute(
                "SELECT payload FROM visual_sets WHERE json_extract(payload,'$.tool_call_id')=? ORDER BY rowid DESC LIMIT 1",
                (call_id,),
            ).fetchone()
        elif set_id is not None:
            row = conn.execute("SELECT payload FROM visual_sets WHERE id=?", (set_id,)).fetchone()
        else:
            row = conn.execute("SELECT payload FROM visual_sets ORDER BY rowid DESC LIMIT 1").fetchone()
    value = json.loads(row[0]) if row else None
    return value if value and value["owner"] == r.workspace.reference["owner"] else None


async def visual_for_question(r, request):
    value = visual_set(r, call_id=request.path_params["call_id"])
    if not value:
        return JSONResponse({"candidates": []}, 404)
    public = public_manifest(value, getattr(r, "visual_storage", None))
    for item in public["candidates"]:
        for kind in ("html", "image"):
            if item[kind]:
                item[kind]["url"] = f"/spike/visual-material/{value['id']}/{item['id']}/{kind}"
    return JSONResponse(public, headers={"Cache-Control": "no-store"})


async def visual_material(r, request):
    p = request.path_params
    if (
        not re.fullmatch("[0-9a-f]{32}", p["set_id"])
        or p["candidate_id"] not in ("A", "B", "C")
        or p["kind"] not in ("html", "image")
    ):
        return Response(status_code=404)
    value = visual_set(r, set_id=p["set_id"])
    if not value:
        return Response(status_code=404)
    item = candidate(value, p["candidate_id"])[p["kind"]]
    if not item:
        return Response(status_code=404)
    headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
    if p["kind"] == "html":
        headers["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'none'; style-src 'unsafe-inline'; img-src data:; connect-src 'none'; frame-src 'none'; object-src 'none'; form-action 'none'; base-uri 'none'; frame-ancestors 'self'; sandbox"
        )
    try:
        data = await read_asset(r.STATE / "visual.db", item, getattr(r, "visual_storage", None))
    except StorageUnavailable as exc:
        return JSONResponse({"error": str(exc)}, 503, headers=headers)
    return Response(data, media_type=item["content_type"], headers=headers)


async def visual_design_link(r, request):
    # Legacy relative links use the latest set; cards retain stable set IDs.
    value = visual_set(r)
    if value:
        for item in value["candidates"]:
            if item["html"].get("imported_filename") == request.path_params["name"]:
                return RedirectResponse(f"/spike/visual-material/{value['id']}/{item['id']}/html")
    return Response(status_code=404)
