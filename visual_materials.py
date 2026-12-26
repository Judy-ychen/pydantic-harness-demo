"""Three isolated visual samples, official media bytes and retained local choices.

No model calls, application edits, deletion or automatic Agent resumption.
init --owner local-visual-demo-01 creates an independent set.
Use the workspace owner with --pending-json PATH --tool-call-id ID to link a supported question.
Optional --html-a/--html-b/--html-c import the Agent cloud readback as materials, never as recovery seeds.
attach --set-id ID --candidate A --image screenshot.png adds a screenshot.
serve exposes the loopback comparison page. The CLI uses SQLite only.
Local SQLite proves same-host recovery only.
"""

import argparse
import asyncio
import json
import os
import re
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from integrations.state import check_data_path, prepare_state_dir
from integrations.storage import (
    load,
    read_asset,
    upload_tos as upload_tos,
    StorageUnavailable,
    configured_tos as configured_tos,
    media as media,
    database as database,
)
from integrations.visual_materials import (
    DEFAULT_REQUEST as DEFAULT_REQUEST,
    PURPOSE as PURPOSE,
    validate_owner,
    initialize,
    attach,
    choose,
    candidate,
    public_manifest,
)

ROOT = Path(__file__).resolve().parent


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass  # Never log a token, request body or private storage URL.

    def send(self, status, body, content_type="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if content_type.startswith("text/html"):
            policy = (
                "default-src 'none'; script-src 'none'; style-src 'unsafe-inline'; img-src data:; connect-src 'none'; frame-src 'none'; object-src 'none'; form-action 'none'; base-uri 'none'; frame-ancestors 'self'; sandbox"
                if urlsplit(self.path).path.startswith("/material/")
                else "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; frame-src 'self'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; frame-ancestors 'self'"
            )
            self.send_header("Content-Security-Policy", policy)
        self.end_headers()
        self.wfile.write(body)

    def dispatch(self):
        port = self.server.server_port
        hosts = (f"127.0.0.1:{port}", f"localhost:{port}")
        if self.headers.get("Host") not in hosts:
            raise ValueError("loopback-host-required")
        path = urlsplit(self.path)
        db = self.server.db
        if self.command == "GET" and path.path == "/":
            return 200, (ROOT / "visual-check.html").read_bytes(), "text/html; charset=utf-8"
        if self.command == "GET" and path.path == "/api/manifest":
            manifest = load(db, parse_qs(path.query).get("set", [None])[0])
            return (
                200,
                json.dumps(public_manifest(manifest, self.server.storage), ensure_ascii=False).encode(),
                "application/json",
            )
        match = re.fullmatch(r"/material/([0-9a-f]{32})/([ABC])/(html|image)", path.path)
        if self.command == "GET" and match:
            item = candidate(load(db, match[1]), match[2])[match[3]]
            if item is None:
                raise FileNotFoundError("screenshot-not-attached")
            return 200, asyncio.run(read_asset(db, item, self.server.storage)), item["content_type"]
        if self.command == "POST" and path.path == "/api/choose":
            if self.headers.get("Origin") not in (None, *(f"http://{h}" for h in hosts)):
                raise ValueError("same-origin-required")
            if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                raise ValueError("json-required")
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 8192:
                raise ValueError("choice-body-size")
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict) or set(payload) - {"set_id", "candidate_id", "custom_answer"}:
                raise ValueError("unexpected-choice-fields")
            record = asyncio.run(
                choose(
                    db, payload["set_id"], payload["candidate_id"], payload.get("custom_answer", ""),
                    storage=self.server.storage,
                )
            )
            failed = record["remote_sync"] in ("failed", "unavailable")
            return 503 if failed else 200, json.dumps(record, ensure_ascii=False).encode(), "application/json"
        raise FileNotFoundError("route-not-found")

    def do_GET(self):
        try:
            self.send(*self.dispatch())
        except StorageUnavailable as exc:
            self.send(503, json.dumps({"error": str(exc)}).encode())
        except FileNotFoundError:
            self.send(404, b'{"error":"not-found"}')
        except (ValueError, KeyError, TypeError):
            self.send(400, b'{"error":"invalid-request"}')
        except Exception:
            self.send(503, b'{"error":"storage-unavailable; no-local-fallback"}')

    do_POST = do_GET


def server(db, port=7950, *, storage=None):
    # ponytail: one loopback operator; platform auth and concurrent catalog writes come with multi-user integration.
    result = HTTPServer(("127.0.0.1", port), Handler)
    result.db = db
    result.storage = storage
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Use integrations.storage.upload_tos(db, set_id, storage=adapter) in the host for TOS.",
    )
    parser.add_argument("action", choices=("init", "attach", "serve", "manifest"))
    parser.add_argument("--db", type=Path, help="Override visual.db in SPIKE_STATE_DIR (default state-next)")
    parser.add_argument("--owner", help="Required for init. Use the sandbox.json owner for an existing workspace.")
    parser.add_argument("--set-id")
    parser.add_argument("--candidate", choices=("A", "B", "C"))
    parser.add_argument("--image", type=Path)
    parser.add_argument("--pending-json", type=Path)
    parser.add_argument("--tool-call-id")
    parser.add_argument("--html-a", type=Path)
    parser.add_argument("--html-b", type=Path)
    parser.add_argument("--html-c", type=Path)
    parser.add_argument("--port", type=int, default=7950)
    args = parser.parse_args(argv)
    try:
        if args.action == "init":
            validate_owner(args.owner)
            if bool(args.pending_json) != bool(args.tool_call_id):
                parser.error("Use --pending-json and --tool-call-id together.")
        if args.action == "attach" and not (args.set_id and args.candidate and args.image):
            parser.error("attach requires --set-id, --candidate and --image.")
        if args.db is None:
            state = Path(os.getenv("SPIKE_STATE_DIR") or ROOT / "state-next")
            args.db = prepare_state_dir(state, root=ROOT) / "visual.db"
        check_data_path(args.db, ROOT / "next-app", ROOT / "runtime")
        if args.action == "serve":
            with server(args.db, args.port) as host:
                print(f"Visual comparison at http://127.0.0.1:{host.server_port}/", flush=True)
                host.serve_forever()
            return
        if args.action == "init":
            request = None
            if args.pending_json:
                pending = json.loads(args.pending_json.read_text(encoding="utf-8"))
                request = pending.get(args.tool_call_id) if isinstance(pending, dict) else None
                if not isinstance(request, dict) or not request.get("questions"):
                    parser.error("No matching question in --pending-json. Check --tool-call-id.")
            manifest = asyncio.run(
                initialize(
                    args.db, args.owner, request, args.tool_call_id,
                    html_paths=(args.html_a, args.html_b, args.html_c),
                )
            )
        elif args.action == "attach":
            manifest = asyncio.run(attach(args.db, args.set_id, args.candidate, args.image))
        else:
            manifest = load(args.db, args.set_id)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(public_manifest(manifest), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
