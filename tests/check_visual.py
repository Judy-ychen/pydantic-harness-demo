"""One offline, no-model/no-cloud check: official media reopen + choices + loopback boundaries."""

import asyncio
import base64
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import subprocess
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, build_opener, ProxyHandler

import visual_materials as cli
from integrations import storage, visual_materials as visual

urlopen = build_opener(ProxyHandler({})).open


class MemoryStorage:
    def __init__(self):
        self.objects = {}
        self.offline = False

    def scoped_key(self, path):
        return "private-test/" + path

    async def put(self, key, data):
        if self.offline:
            raise ConnectionError("private provider diagnostic")
        self.objects[key] = data

    async def get(self, key):
        if key in self.objects:
            return SimpleNamespace(data=self.objects[key])


def check_cli(root):
    state = root / "separate"
    owner = "local-visual-demo-01"
    with patch.dict(os.environ, SPIKE_STATE_DIR=str(state)):
        for args in (["init"], ["init", "--owner", "short"]):
            errors = io.StringIO()
            with redirect_stderr(errors):
                try:
                    cli.main(args)
                except SystemExit as exc:
                    message = errors.getvalue()
                    assert exc.code == 2 and "init requires --owner" in message and "TOS" not in message
                else:
                    raise AssertionError("invalid owner accepted")
        assert not state.exists()
        with redirect_stdout(io.StringIO()) as output:
            cli.main(["init", "--owner", owner])
        manifest = json.loads(output.getvalue())
        assert manifest["remote_sync"] == "disabled" and "missing_tos_fields" not in manifest
        assert storage.load(state / "visual.db")["id"] == manifest["id"] and (state / ".gitignore").exists()
        with redirect_stdout(io.StringIO()):
            cli.main(["init", "--owner", owner, "--db", str(root / "explicit.db")])
        assert (root / "explicit.db").is_file() and not (root / ".gitignore").exists()


async def check_catalog_updates(db, image):
    remote = MemoryStorage()
    set_id = (await visual.initialize(db, "visual-revision-check"))["id"]
    put = remote.put
    clicked = False

    async def interleave(key, data):
        nonlocal clicked
        if key.endswith("/manifest.json") and not clicked:
            clicked = True
            record = await visual.choose(db, set_id, "B", storage=remote)
            assert record["local_saved"]
        await put(key, data)

    with patch.object(remote, "put", interleave):
        uploaded = await storage.upload_tos(db, set_id, storage=remote)
    key = uploaded["remote_catalog_key"]
    assert [row["candidate_id"] for row in uploaded["choices"]] == ["B"]
    assert storage.load(db, set_id) == uploaded == json.loads(remote.objects[key])

    attached = await visual.attach(db, set_id, "A", image)
    assert visual.public_manifest(attached, remote)["remote_sync"] == "pending"
    get = remote.get

    async def missing_image(key):
        return None if key.endswith(".image") else await get(key)

    with patch.object(remote, "get", missing_image):
        choice = await visual.choose(db, set_id, "A", storage=remote)
    assert choice["local_saved"] and choice["remote_sync"] == "failed"
    assert visual.public_manifest(storage.load(db, set_id), remote)["remote_sync"] == "pending"
    assert json.loads(remote.objects[key]) == uploaded
    assert (await visual.choose(db, set_id, "A", storage=remote))["remote_sync"] == "synced"
    final = storage.load(db, set_id)
    assert final == json.loads(remote.objects[key]) and len(final["choices"]) == 2
    assert remote.objects[final["candidates"][0]["image"]["remote"]["key"]] == image.read_bytes()
    print("PASS: upload preserves a concurrent choice and verifies a later screenshot before confirming sync")


async def check(db):
    manifest = await visual.initialize(db, "visual-check-owner-20261014")
    set_id = manifest["id"]
    assert len(manifest["candidates"]) == 3 and not manifest["bound_to_model"]
    for option in manifest["candidates"]:
        original = await storage.read_asset(db, option["html"])
        assert b"<!doctype html>" in original and option["html"]["sha256"] in option["html"]["uri"]
    image = db.parent / "shot.png"
    image.write_bytes(
        base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+b9WQAAAAASUVORK5CYII="
        )
    )
    await visual.attach(db, set_id, "A", image)
    await check_catalog_updates(db, image)
    await visual.choose(db, set_id, "A")
    record = await visual.choose(db, set_id, "B", "A 的布局，加 B 的配色")
    assert record["tool_result"] == {"视觉方向": ["A 的布局，加 B 的配色"]}
    reopened = storage.load(db, set_id)
    assert len(reopened["candidates"]) == 3 and len(reopened["choices"]) == 2
    assert await storage.media(db).get(reopened["candidates"][0]["image"]["uri"]) == image.read_bytes()
    assert await storage.media(db).public_url(reopened["candidates"][0]["html"]["uri"]) is None
    assert all(option["html"]["persistence"] == "same-host-sqlite" for option in reopened["candidates"])
    assert reopened["choices"][-1]["agent_delivery"] == "not-sent"
    remote = MemoryStorage()
    get = remote.get

    async def missing_catalog(key):
        return None if key.endswith("/manifest.json") else await get(key)

    with patch.object(remote, "get", missing_catalog):
        try:
            await storage.upload_tos(db, set_id, storage=remote)
        except RuntimeError as exc:
            assert "catalog-readback" in str(exc) and storage.load(db, set_id) == reopened
        else:
            raise AssertionError("unverified upload replaced local read paths")
    try:
        await visual.choose(db, set_id, "wrong")
    except ValueError:
        pass
    else:
        raise AssertionError("unknown-candidate-accepted")
    # Supplied bytes must replace the presets; labels still map to the original a/b/c direction.
    sources = tuple(db.parent / name for name in ("a.html", "b.html", "c.html"))
    for index, path in enumerate(sources):
        path.write_text(
            f'<!doctype html><meta charset="utf-8"><h1>提供的真实材料 {index} · 茶</h1>', encoding="utf-8"
        )
    request = json.loads(json.dumps(visual.DEFAULT_REQUEST))
    request["questions"][0]["options"].reverse()
    supplied = await visual.initialize(
        db, "visual-import-owner-20261014", request, "original-cloud-question", html_paths=sources
    )
    assert supplied["generator"] == "agent-cloud-html-readback"
    for option, source in zip(supplied["candidates"], reversed(sources)):
        assert await storage.read_asset(db, option["html"]) == source.read_bytes()
        assert option["html"]["imported_filename"] == source.name
    try:
        await visual.initialize(db, "visual-import-owner-20261014", html_paths=(sources[0], None, None))
    except ValueError:
        pass
    else:
        raise AssertionError("partial-import-accepted")
    link = db.parent / "linked.html"
    link.symlink_to(sources[0])
    try:
        await visual.initialize(
            db, "visual-import-owner-20261014", html_paths=(link, sources[1], sources[2])
        )
    except ValueError:
        pass
    else:
        raise AssertionError("symlink-import-accepted")
    try:
        storage.configured_tos()
    except RuntimeError as error:
        assert "not included" in str(error)
    else:
        raise AssertionError("standalone-demo-must-not-load-a-TOS-adapter")
    return set_id


async def check_workbench_routes(state):
    """Real Starlette routes, isolated SQLite material bytes; no live state or network."""
    import httpx

    state.mkdir()
    # Importing server otherwise opens the live pending/reference paths.
    with patch.dict(
        os.environ, {"SPIKE_STATE_DIR": str(state), "SPIKE_SEED": "0", "PYDANTIC_AI_NO_BANNER": "1"}
    ):
        from server import runtime as server, app
    assert server.STATE == state.resolve()
    owner = "workbench-visual-check-20261014"
    db = state / "visual.db"
    files = tuple(state / name for name in ("a.html", "b.html", "c.html"))
    for index, path in enumerate(files):
        path.write_text(
            f'<!doctype html><meta charset="utf-8"><style>h1{{color:green}}</style><h1>候选 {index}</h1>',
            encoding="utf-8",
        )
    foreign = await visual.initialize(
        db, "other-workbench-owner-20261014", tool_call_id="foreign-choice", html_paths=files
    )
    call_id = "workbench-pending-visual-choice"
    bound = await visual.initialize(db, owner, tool_call_id=call_id, html_paths=files)
    image = state / "candidate.png"
    image.write_bytes(
        base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+b9WQAAAAASUVORK5CYII="
        )
    )
    for candidate_id in ("A", "B", "C"):
        await visual.attach(db, bound["id"], candidate_id, image)
    original_state, original_workspace, original_pending = server.STATE, server.workspace, server.pending
    server.workspace = SimpleNamespace(reference={"owner": owner})
    server.pending = {call_id: bound["request"]}
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://offline"
        ) as client:
            response = await client.get("/spike/visual/" + call_id)
            assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
            manifest = response.json()
            assert manifest["tool_call_id"] == call_id and len(manifest["candidates"]) == 3
            assert [item["label"] for item in manifest["candidates"]] == [
                "东方雅致",
                "轻盈极简",
                "明快品牌",
            ]
            for item in manifest["candidates"]:
                for kind in ("html", "image"):
                    part = item[kind]
                    assert part["url"] == f"/spike/visual-material/{bound['id']}/{item['id']}/{kind}"
                    material = await client.get(part["url"])
                    expected = await storage.read_asset(
                        db, visual.candidate(storage.load(db, bound["id"]), item["id"])[kind]
                    )
                    assert material.status_code == 200 and material.content == expected
                    assert hashlib.sha256(material.content).hexdigest() == part["sha256"]
                    assert (
                        material.headers["cache-control"] == "no-store"
                        and material.headers["x-content-type-options"] == "nosniff"
                    )
                    if kind == "html":
                        policy = material.headers["content-security-policy"]
                        for directive in (
                            "default-src 'none'",
                            "script-src 'none'",
                            "connect-src 'none'",
                            "img-src data:",
                            "frame-ancestors 'self'",
                            "sandbox",
                        ):
                            assert directive in policy
                        assert "allow-scripts" not in policy and "allow-same-origin" not in policy
            for missing in ("prior-unmapped-choice", "wrong-choice", "foreign-choice"):
                assert (await client.get("/spike/visual/" + missing)).status_code == 404
            assert (await client.get(f"/spike/visual-material/{foreign['id']}/A/html")).status_code == 404
            for set_id, candidate_id, kind in (
                (bound["id"], "D", "html"),
                (bound["id"], "A", "invalid"),
                ("invalid", "A", "html"),
            ):
                assert (
                    await client.get(f"/spike/visual-material/{set_id}/{candidate_id}/{kind}")
                ).status_code == 404
            alias = await client.get("/designs/a.html")
            stable = f"/spike/visual-material/{bound['id']}/A/html"
            assert alias.status_code == 307 and alias.headers["location"] == stable
            followed = await client.get("/designs/a.html", follow_redirects=True)
            assert followed.status_code == 200 and followed.content == files[0].read_bytes()
            assert (await client.get("/designs/unknown.html")).status_code == 404
            remote = MemoryStorage()
            uploaded = await storage.upload_tos(db, bound["id"], storage=remote)
            unavailable = await client.get(stable)
            assert unavailable.status_code == 503 and "adapter" in unavailable.json()["error"]
            with patch.object(server, "visual_storage", remote):
                assert (await client.get(stable)).content == files[0].read_bytes()
                assert (await client.get(stable.replace("/html", "/image"))).content == image.read_bytes()
                catalog = await client.get("/spike/visual/" + call_id)
                assert catalog.json()["remote_sync"] == "synced" and "private-test/" not in catalog.text
                key = uploaded["candidates"][0]["html"]["remote"]["key"]
                remote.objects[key] = b"wrong bytes"
                assert (await client.get(stable)).status_code == 503
                del remote.objects[key]
                assert (await client.get(stable)).status_code == 503
        print(
            "PASS: workbench pending-call manifest exposes three byte/hash-matching HTML/PNG candidates; owner/path rejection, restrictive HTML CSP and stable relative-link redirect pass"
        )
    finally:
        server.STATE, server.workspace, server.pending = (
            original_state,
            original_workspace,
            original_pending,
        )


def check_remote_choices(db, host, origin, manifest):
    remote = MemoryStorage()
    set_id = manifest["id"]
    uploaded = asyncio.run(storage.upload_tos(db, set_id, storage=remote))
    material = origin + manifest["candidates"][0]["html"]["url"]
    try:
        urlopen(material)
    except HTTPError as error:
        assert error.code == 503 and "adapter" in json.load(error)["error"]
    else:
        raise AssertionError("remote preview fell back to SQLite")

    def submit(status):
        body = json.dumps({"set_id": set_id, "candidate_id": "A", "custom_answer": "保持布局"}).encode()
        request = Request(origin + "/api/choose", data=body, headers={"Content-Type": "application/json"})
        try:
            response = urlopen(request)
        except HTTPError as error:
            response = error
        with response:
            assert response.status == status
            result = json.load(response)
            assert result["local_saved"] and result["agent_delivery"] == "not-sent"
            assert "private" not in str(result)
            return result["remote_sync"]

    assert submit(503) == "unavailable"
    host.storage = remote
    with urlopen(material) as response:
        assert response.status == 200 and b"<!doctype html>" in response.read()
    remote.offline = True
    assert submit(503) == "failed"
    assert len(storage.load(db, set_id)["choices"]) == 4
    remote.offline = False
    assert submit(200) == submit(200) == "synced"
    local = storage.load(db, set_id)
    synced = json.loads(remote.objects[uploaded["remote_catalog_key"]])
    assert local["choices"] == synced["choices"] and len(local["choices"]) == 4


def main():
    markup = (cli.ROOT / "visual-check.html").read_text()
    script = markup.split("<script>", 1)[1].split("</script>", 1)[0]
    subprocess.run(["node", "--check"], input=script, text=True, check=True, capture_output=True)
    with tempfile.TemporaryDirectory(prefix="visual-offline-check-") as temp:
        check_cli(Path(temp))
        db = Path(temp) / "visual.db"
        set_id = asyncio.run(check(db))
        asyncio.run(check_workbench_routes(Path(temp) / "workbench-state"))
        host = cli.server(db, 0)
        worker = threading.Thread(target=host.serve_forever, daemon=True)
        worker.start()
        origin = f"http://127.0.0.1:{host.server_port}"
        try:
            with urlopen(origin + "/api/manifest?set=" + set_id) as response:
                manifest = json.load(response)
            assert len(manifest["candidates"]) == 3 and len(manifest["choices"]) == 2
            with urlopen(origin + manifest["candidates"][1]["html"]["url"]) as response:
                assert response.status == 200 and b"<!doctype html>" in response.read()
                policy = response.headers["Content-Security-Policy"]
                assert (
                    "script-src 'none'" in policy
                    and "default-src 'none'" in policy
                    and "connect-src 'none'" in policy
                )
            body = json.dumps({"set_id": set_id, "candidate_id": "C"}).encode()
            with urlopen(
                Request(
                    origin + "/api/choose",
                    data=body,
                    headers={"Content-Type": "application/json", "Origin": origin},
                )
            ) as response:
                assert json.load(response)["agent_delivery"] == "not-sent"
            try:
                urlopen(
                    Request(
                        origin + "/api/choose",
                        data=body,
                        headers={"Content-Type": "application/json", "Origin": "https://untrusted.invalid"},
                    )
                )
            except HTTPError as error:
                assert error.code == 400
            else:
                raise AssertionError("cross-origin-choice-accepted")
            assert len(storage.load(db, set_id)["choices"]) == 3
            check_remote_choices(db, host, origin, manifest)
            print("PASS: visual CLI, optional adapter reads, local save and idempotent remote retry")
        finally:
            host.shutdown()
            host.server_close()
            worker.join()
    print(
        json.dumps(
            {
                "offline_check": "passed",
                "model_calls": 0,
                "cloud_calls": 0,
                "sqlite_same_host_recovery": True,
                "TOS_verified": False,
            }
        )
    )


if __name__ == "__main__":
    main()
