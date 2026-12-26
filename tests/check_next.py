"""Offline Next wiring check: no cloud/model calls, only temporary files/Git."""

import asyncio
import json
import os
import subprocess
import tarfile
import tempfile
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from integrations import workspace as wiring
from integrations.git_sync import SyncFailure
from integrations.state import prepare_state_dir
from pydantic_ai.workspaces import CommandResult

ROOT = Path(__file__).resolve().parents[1]


def check_job_exit():
    # Simulate /proc and signal delivery in an isolated Node process. Never signal a real PID.
    subprocess.run(["node", "--input-type=module", "-e", r"""
        import assert from 'node:assert/strict';
        import fs from 'node:fs';
        import path from 'node:path';
        process.argv[2] = 'project';
        const dir = path.join('project', '.pydantic-ai-harness/shell', 'job');
        fs.existsSync = name => !name.endsWith('status.json');
        fs.readdirSync = name => name === '/proc' ? ['123'] : [{name:'job',isDirectory:()=>true}];
        fs.writeFileSync = () => {};
        let signals, polls, stuck;
        process.kill = (_, signal) => signals.push(signal);
        const read = fs.readFileSync;
        fs.readFileSync = (name, ...args) => {
            if (typeof name !== 'string' || name.endsWith('.mjs')) return read(name, ...args);
            if (name.endsWith('cmdline')) return dir;
            if (name.endsWith('handle')) return '123 123';
            assert.equal(name, '/proc/123/stat');
            const zombie = signals.includes('SIGKILL') && ++polls > 1 && !stuck;
            return '123 (job) ' + (zombie ? 'Z' : 'S') + ' 1 123';
        };
        let now = 0;
        globalThis.performance = {now: () => now};
        globalThis.setTimeout = (done, delay) => {now += delay; done()};
        for (stuck of [false, true]) {
            signals = []; polls = 0;
            const run = import('./runtime/stop-jobs.mjs?' + stuck);
            if (stuck) await assert.rejects(run, /still running/);
            else await run;
            assert.deepEqual(signals, ['SIGTERM','SIGKILL']);
            assert.ok(polls >= 2);
        }
    """], cwd=ROOT, check=True, stdout=subprocess.PIPE, timeout=12)


def check_state_directory(repo):
    from harness.runtime import Runtime

    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / ".gitignore").write_bytes((ROOT / ".gitignore").read_bytes())
    for folder in ("state-next", "custom-run"):
        state = prepare_state_dir(repo / folder)
        for name in ("pending.json", "sandbox.json", "runs/a.json", "runs/a.jsonl",
                     "versions/a/changes.diff", "agent.sqlite-wal", "visual.db", "git-sync-status.json"):
            path = state / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_text("offline fixture")
        assert prepare_state_dir(state) == state
    (repo / "custom-run" / "note.txt").write_text("unrelated")
    visible = subprocess.check_output(
        ["git", "ls-files", "--others", "--exclude-standard"], cwd=repo, text=True
    ).splitlines()
    assert visible == [".gitignore", "custom-run/note.txt"]
    for name in ("next-app", "runtime"):
        target = repo / name / "private-state"
        with patch.dict(os.environ, SPIKE_STATE_DIR=str(target)):
            try:
                Runtime(repo)
            except ValueError as exc:
                assert "upload directories" in str(exc) and not target.exists()
            else:
                raise AssertionError("state accepted in an upload directory")


async def check():
    checks = []
    check_job_exit()
    checks.append("SIGKILL waits for process exit, skips zombies and fails on live groups at deadline")
    with tempfile.TemporaryDirectory(prefix="pydantic-harness-next-offline-") as directory:
        root = Path(directory)
        check_state_directory(root / "checkout")
        checks.append("default and custom runtime data stay out of Git without hiding unrelated files")
        seed = root / "seed"
        seed.mkdir()
        for name, text in {
            "package.json": "{}",
            "package-lock.json": "{}",
            ".gitignore": ".next/\nnode_modules/\n",
            "app/page.tsx": "seed page",
        }.items():
            p = seed / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        for name in (".env.local", ".next/cache", "node_modules/next/package.json", "app/credentials.json", "orders.sqlite", "backup.KEY"):
            p = seed / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("excluded test data")
        with patch.object(os, "scandir", wraps=os.scandir) as scan:
            selected = {p.relative_to(seed).as_posix() for p in wiring.seed_files(seed)}
        assert {Path(call.args[0]) for call in scan.call_args_list} == {seed, seed / "app"}
        assert selected == {
            "package.json",
            "package-lock.json",
            ".gitignore",
            "app/page.tsx",
        }
        checks.append("seed retains .gitignore and excludes credentials/dependencies/.next")

        runtime = root / "runtime"
        assets = {"stop-jobs.mjs": "stop", "skills/demo/SKILL.md": "skill"}
        for name, text in assets.items():
            file = runtime / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(text)
        # The current state has moved. Neither its old ignore file nor pre-ignore
        # receipts should be transferred, even inside an otherwise valid subtree.
        for tree in (seed, runtime):
            old = tree / "saved-run"
            old.mkdir()
            (old / ".gitignore").write_bytes((root / "checkout/custom-run/.gitignore").read_bytes())
            (old / "pending.json").write_text("private question")
            legacy = tree / "extra/legacy"
            (legacy / "runs").mkdir(parents=True)
            (legacy / "versions").mkdir()
            (legacy / "runs/task.json").write_text("private receipt")

        # Two independent fake SDK instances; actual filesystem data lives only in temp.
        class Facade:
            def __init__(self, backend):
                self.backend = backend

            def path(self, name):
                return self.backend.disk / name.lstrip("/")

            async def exists(self, name):
                return self.path(name).exists()

            async def read_text(self, name):
                return self.path(name).read_text()

            async def write_text(self, name, text):
                await self.write_bytes(name, text.encode())

            async def write_bytes(self, name, raw):
                self.backend.uploads.add(name)
                p = self.path(name)
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(raw)

            async def list_dir(self, name):
                p = self.path(name)
                return list(p.iterdir()) if p.exists() else []

        class Backend:
            def __init__(self, disk):
                self.disk = disk
                self.uploads = set()
                self.commands = []
                self.preview = False
                self.ref = SimpleNamespace(id=disk.name)

            async def working_dir(self):
                return "/workspace"

            async def write_bytes(self, path, data):
                await Facade(self).write_bytes(path, data)

            async def run(self, command, *, shell=False, env=None, timeout=None):
                self.commands.append((command, shell))
                if isinstance(command, list) and command[:3] == ["sh", "-c", wiring.GIT_SCRIPT]:
                    return CommandResult(exit_code=0, stdout="a" * 40, stderr="")
                if isinstance(command, list) and command[:2] == ["node", "-e"]:
                    return CommandResult(exit_code=0 if self.preview else 1, stdout="", stderr="")
                if isinstance(command, str) and "npm run dev" in command:
                    assert shell and "PORT=3000" in command and "NEXT_ALLOWED_DEV_ORIGINS=" in command
                    self.preview = True
                return CommandResult(exit_code=0, stdout="0\n", stderr="")

        sandboxes = {}

        async def create(**kwargs):
            name = "next-" + str(len(sandboxes) + 1)
            backend = Backend(root / name)
            sandbox = SimpleNamespace(
                sandbox_id=name,
                backend=backend,
                commands=SimpleNamespace(
                    run=AsyncMock(return_value=CommandResult(exit_code=0, stdout="", stderr=""))
                ),
                files=SimpleNamespace(write=AsyncMock()),
                state="running",
                get_host=lambda port: f"{port}-next.test.invalid",
                is_running=AsyncMock(return_value=True),
                set_timeout=AsyncMock(),
                pause=AsyncMock(return_value=True),
            )
            sandboxes[name] = sandbox
            sandbox.get_info = AsyncMock(
                side_effect=lambda: SimpleNamespace(metadata=kwargs["metadata"], state=sandbox.state)
            )

            async def pause(**kwargs):
                sandbox.state = "paused"
                return True

            sandbox.pause = AsyncMock(side_effect=pause)
            assert kwargs["lifecycle"]["on_timeout"] == {"action": "pause", "keep_memory": False}
            return sandbox

        async def connect(ident, **kwargs):
            sandboxes[ident].state = "running"
            return sandboxes[ident]

        async def get_info(ident, **kwargs):
            return await sandboxes[ident].get_info()

        env = {
            "E2B_API_URL": "https://control.test.invalid",
            "E2B_API_KEY": "offline-placeholder",
            "E2B_TEMPLATE_ID": "test-template",
            "E2B_SANDBOX_TIMEOUT": "1800",
        }
        state = root / "state-a"
        state.mkdir()
        with (
            patch.dict(os.environ, env, clear=True),
            patch("e2b.AsyncSandbox.create", new=AsyncMock(side_effect=create)) as created,
            patch("e2b.AsyncSandbox.connect", new=AsyncMock(side_effect=connect)) as connected,
            patch("e2b.AsyncSandbox.get_info", new=AsyncMock(side_effect=get_info)),
            patch(
                "pydantic_ai_harness.e2b_sandbox.E2BSandboxBackend",
                side_effect=lambda sandbox, working_dir: sandbox.backend,
            ),
            patch.object(wiring, "Workspace", Facade),
        ):
            a = wiring.E2BWorkspace(state, runtime, seed=seed)
            await a.resume()
            assert (
                a.preview_url == "https://3000-next.test.invalid"
                and a.reference["purpose"] == "pydantic-next-spike"
            )
            assert Facade(a.backend).path("/workspace/.gitignore").exists()
            assert a.backend.uploads == {a.marker} | {"/workspace/" + name for name in selected}
            assert {call.args[0] for call in a.sandbox.files.write.await_args_list} == {
                a.runtime_dir + "/" + name for name in assets
            }
            checks.append("state rejected before creation; app and runtime uploads omit old local records")
            # A cold health command may time out once while Next still starts normally.
            original_run = a.backend.run
            health_calls = 0

            async def cold_run(command, **kwargs):
                nonlocal health_calls
                if isinstance(command, list) and command[:2] == ["node", "-e"]:
                    health_calls += 1
                    if health_calls == 2:
                        raise wiring.WorkspaceTimeoutError("cold probe")
                return await original_run(command, **kwargs)

            a.backend.preview = False
            # The dev process exited, but the sandbox and its cached flag still look healthy.
            assert a.preview_ready
            with patch.object(a.backend, "run", side_effect=cold_run):
                await a.resume()
                assert health_calls == 0
                await a.resume(verify_preview=True)
            assert health_calls == 3 and a.preview_ready

            # A permanently unhealthy service must hit the overall readiness deadline.
            async def unhealthy_run(command, **kwargs):
                if isinstance(command, list) and command[:2] == ["node", "-e"]:
                    raise wiring.WorkspaceTimeoutError("still unavailable")
                return await original_run(command, **kwargs)

            clock = iter([0, 1, 90])
            fake_asyncio = SimpleNamespace(
                get_running_loop=lambda: SimpleNamespace(time=lambda: next(clock)), sleep=AsyncMock()
            )
            with (
                patch.object(a.backend, "run", side_effect=unhealthy_run),
                patch.object(wiring, "asyncio", fake_asyncio),
            ):
                try:
                    await a.start_preview()
                except wiring.WorkspaceUnavailableError:
                    pass
                else:
                    raise AssertionError("permanently-unhealthy-preview-accepted")
            checks.append(
                "cold preview timeout retries; connected fast path recovers; permanent failure stays bounded"
            )
            page = Facade(a.backend).path("/workspace/app/page.tsx")
            page.write_text("real remote edit")
            # Reproduce auto-pause with stale ready=True. Envd health must not block connect.
            cloud = a.sandbox
            cloud.state = "paused"
            cloud.backend.preview = False
            cloud.is_running.side_effect = RuntimeError("paused envd must not be probed")
            await a.resume()
            cloud.is_running.assert_not_awaited()
            assert a.ready and a.preview_ready and cloud.backend.preview
            assert created.await_count == 1 and page.read_text() == "real remote edit"
            # A pause preparation must not resume an instance which has already paused.
            cloud.state = "paused"
            count = connected.await_count
            await a.resume(start_preview=False, allow_resume=False)
            assert not a.ready and a.reference["phase"] == "paused" and connected.await_count == count
            await a.pause()
            assert connected.await_count == count
            detached = wiring.E2BWorkspace(state, ROOT / "runtime", seed=seed)
            with (
                patch.object(wiring, "stop_shell_jobs") as cleanup,
                patch.object(detached, "provision") as provision,
                patch.object(detached, "start_preview") as preview,
            ):
                await detached.stop()
                assert connected.await_count == count and cloud.state == "paused"
                cleanup.assert_not_awaited()
                cloud.state = "running"
                await detached.stop()
                assert connected.await_count == count + 1 and created.await_count == 1
                assert connected.await_args.args == (cloud.sandbox_id,)
                cleanup.assert_awaited_once_with(cloud.backend, detached.runtime_dir)
                provision.assert_not_awaited()
                preview.assert_not_awaited()
                await detached.pause(jobs_stopped=True)
                assert cloud.state == "paused" and cleanup.await_count == 1
                await detached.resume(start_preview=False)
                provision.assert_awaited_once()
            checks.append("cold stop checks cloud state, never wakes paused instances and cleans only the saved ID")
            await a.resume()
            from e2b import SandboxNotFoundException

            with patch(
                "e2b.AsyncSandbox.get_info",
                new=AsyncMock(side_effect=SandboxNotFoundException("offline missing")),
            ):
                count = connected.await_count
                for action in (a.resume, a.stop):
                    try:
                        await action()
                    except wiring.WorkspaceUnavailableError:
                        pass
                    else:
                        raise AssertionError("missing sandbox accepted")
                assert connected.await_count == count
            assert (
                not a.ready and not a.preview_ready and a.reference["last_error_stage"] == "checking-state"
            )
            assert a.reference["sandbox_id"] == cloud.sandbox_id and created.await_count == 1
            await a.resume()
            count = connected.await_count
            with patch(
                "e2b.AsyncSandbox.get_info",
                new=AsyncMock(
                    return_value=SimpleNamespace(
                        state="paused",
                        metadata={"owner": "another-owner", "purpose": "pydantic-next-spike"},
                    )
                ),
            ):
                try:
                    await a.resume()
                except wiring.WorkspaceUnavailableError:
                    pass
                else:
                    raise AssertionError("foreign sandbox accepted")
            assert connected.await_count == count and created.await_count == 1
            await a.resume()
            # An accepted pause RPC alone must not claim the cloud is paused.
            with patch.object(cloud, "pause", new=AsyncMock(return_value=True)):
                try:
                    await a.pause()
                except wiring.WorkspaceUnavailableError:
                    pass
                else:
                    raise AssertionError("unconfirmed pause accepted")
            assert a.reference["phase"] == "error" and not a.ready and not a.preview_ready
            await a.resume()
            checks.append(
                "auto-paused stale handle resumes via control plane; repeated pause never resumes; missing instance retains ID"
            )
            checks.append(
                "foreign ownership refuses connect; pause RPC without paused cloud state stays unconfirmed"
            )
            await a.stop()
            assert a.backend.preview and a.ready, "Stop must preserve the fixed dev server"
            # An accepted fallback RPC with a still-running sandbox must not turn
            # into success when the operator clicks Stop a second time.
            with (
                patch.object(wiring, "stop_shell_jobs", side_effect=OSError),
                patch.object(cloud, "pause", new=AsyncMock(return_value=True)) as pause,
            ):
                for _ in range(2):
                    try:
                        await a.stop()
                    except wiring.WorkspaceUnavailableError:
                        assert a.recovery_required and a.reference["needs_recovery"]
                        assert not a.ready and not a.preview_ready and a.reference["phase"] == "error"
                    else:
                        raise AssertionError("unconfirmed stop fallback accepted")
                pause.assert_awaited_once()
            await a.resume()
            cloud.pause.reset_mock()
            with patch.object(wiring, "stop_shell_jobs", side_effect=OSError):
                await a.pause()
            cloud.pause.assert_awaited_once()
            assert cloud.state == a.reference["phase"] == "paused" and not a.ready and not a.preview_ready
            assert not a.recovery_required and page.read_text() == "real remote edit"
            checks.append("fallback pause requires control-plane confirmation and never pauses twice")

            for mode in ("cold", "warm"):
                cloud.backend.preview = False
                with patch.object(a, "start_preview", side_effect=OSError) as broken:
                    await a.resume(verify_preview=True)
                    await a.resume(start_preview=False)
                    broken.assert_awaited_once()
                    status = a.status()
                    assert status["ready"] and not status["preview_ready"] and a.preview_url is None
                    assert status["phase"] == "preview-error" and status["error"]
                    assert status["error_stage"] == "starting-preview" and status["error_type"] == "OSError"
                    await a.write_bytes("/workspace/app/page.tsx", mode.encode())
                    assert page.read_text() == mode
                    assert await wiring.checkpoint(a, state, str(uuid.uuid4())) == "a" * 40
                await a.resume(verify_preview=True)
                assert a.preview_url and a.reference["phase"] == "ready" and not a.error
                assert a.reference["last_error_stage"] is None and a.reference["last_error_type"] is None
            assert created.await_count == 1
            checks.append("cold and warm preview failures permit edits and checkpoints before a successful retry")
            bstate = root / "state-b"
            bstate.mkdir()
            b = wiring.E2BWorkspace(
                bstate, ROOT / "runtime", seed=root / "MUST_NOT_READ", seed_allowed=False
            )
            await b.resume(start_preview=False)
            assert b.ready and b.preview_url is None and b.reference["seed_allowed"] is False
            assert not Facade(b.backend).path("/workspace/package.json").exists()
            assert b.reference["sandbox_id"] != a.reference["sandbox_id"]
            # Seed permission stays disabled when the recovery Worker restarts.
            restarted = wiring.E2BWorkspace(bstate, ROOT / "runtime", seed=seed, seed_allowed=True)
            assert not restarted.seed_allowed
            checks.append(
                "independent A/B refs; first A seed; no-seed B; host-owned Next lifecycle; stop/pause/resume"
            )

        # Real Git/export behavior is tested in disposable local files.
        local = root / "git-check"
        (local / "workspace").mkdir(parents=True)
        for name, text in {
            "kept.txt": "source",
            ".gitignore": "# intentionally no exclusions\n",
            ".npmrc": "fixture",
            "credentials.json": "{}",
            "orders.sqlite": "fixture",
            "history.db": "fixture",
            "backup.key": "fixture",
            "app/hidden.PEM": "fixture",
            "data/orders.sqlite-wal": "fixture",
            "nested/credentials.YAML": "fixture",
            "app/.env.local": "fixture",
            ".next/cache": "cache",
            "node_modules/pkg/file": "dependency",
            "retention-probe/marker.txt": "isolated retention probe",
            "cloud-git-probe/marker.txt": "isolated Git probe",
        }.items():
            p = local / "workspace" / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        backend = SimpleNamespace(remote=False)
        commit = await wiring.checkpoint(backend, local, str(uuid.uuid4()))
        tracked = subprocess.check_output(
            ["git", "-C", str(local / "workspace"), "ls-files"], text=True
        ).splitlines()
        assert tracked == [".gitignore", "kept.txt"] and len(commit) == 40
        def local_git(*args):
            return subprocess.check_output(["git", "-C", str(local / "workspace"), *args], text=True).strip()

        local_git("config", "review.marker", "original-metadata")
        (local / "workspace/kept.txt").write_text("updated")
        manifest = await wiring.export_source(backend, local)
        assert manifest["code_version"] == local_git("rev-parse", "HEAD") != commit
        assert "checks" in manifest and "excludes" not in manifest
        with tarfile.open(local / "exports" / (manifest["id"] + ".tar.gz")) as package:
            names = package.getnames()
            assert "./.git/HEAD" in names and "./.gitignore" in names
            assert {n for n in names if not n.startswith("./.git/")} == {".", "./.git", "./.gitignore", "./kept.txt"}
            assert b"original-metadata" not in package.extractfile("./.git/config").read()
            assert package.extractfile("./kept.txt").read() == b"updated"
            package.extractall(local / "restored", filter="data")
        history = subprocess.check_output(["git", "-C", str(local / "restored"), "rev-list", "HEAD"],text=True)
        assert history.splitlines() == [manifest["code_version"], commit]
        # An earlier, manually committed database must block export even after deletion.
        local_git("add", "orders.sqlite")
        for message in ("old data", "remove data"):
            if message == "remove data":
                local_git("rm", "-q", "orders.sqlite")
            local_git("-c", "user.name=Test", "-c", "user.email=offline@example.invalid", "commit", "-qm", message)
        try:
            await wiring.export_source(backend, local)
        except SyncFailure as exc:
            assert str(exc) == "HistoryPathRejected"
        else:
            raise AssertionError("Unverified history exported")
        assert len(list((local / "exports").glob("*.tar.gz"))) == 1
        checks.append(
            "clean archive restores both revisions, excludes credentials and database samples, refuses unsafe history"
        )

        # Reproduce the real provider's Decimal cost at the JSON trust boundary.
        # Import with temporary STATE so the live state-next is never opened.
        from decimal import Decimal
        from pydantic_ai import Agent
        from pydantic_ai.models.function import FunctionModel
        from pydantic_ai.messages import ModelResponse, TextPart

        usage_state = root / "usage-state"
        with patch.dict(
            os.environ,
            {
                "SPIKE_STATE_DIR": str(usage_state),
                "SPIKE_SEED": "0",
                "SPIKE_MAINTENANCE": "0",
                "PYDANTIC_AI_NO_BANNER": "1",
            },
        ):
            from server import runtime as server, app
            from workbench import api

            assert server.STATE == usage_state.resolve()

            def completed(messages, info):
                return ModelResponse(parts=[TextPart("offline completed result")])

            result = await Agent(FunctionModel(completed)).run("check usage serialization")
            expected = Decimal("0.1234567890123456789")
            result.usage.cost = expected
            run = {"id": str(uuid.uuid4()), "started": 0, "done": True, "status": "running"}
            await server.persist(result, run, "completed")
            server.active = run
            response = await api.status(server, None)
            restored = json.loads((usage_state / "runs" / (run["id"] + ".json")).read_text())
            status = json.loads(response.body)
            assert run["status"] == "completed" and response.status_code == 200
            for value in (run, restored, status["runs"][0], status["active"]):
                assert Decimal(str(value["usage"]["cost"])) == expected
            assert (await server.saved()).messages
            checks.append(
                "FunctionModel Decimal cost survives real persist/record/status JSON without precision loss"
            )

            # Actual ASGI routes, with no socket, lifespan startup or cloud backend.
            import httpx
            from ag_ui.core import RunAgentInput, UserMessage

            fake_workspace = SimpleNamespace(
                remote=False,
                ready=True,
                preview_url=None,
                stop=AsyncMock(),
                pause=AsyncMock(),
                refresh_state=AsyncMock(return_value="running"),
                resume=AsyncMock(),
                status=lambda: {"ready": True},
            )
            with patch.object(server, "workspace", fake_workspace):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:7948"
                ) as client:
                    for asset in ("workbench-assets/ui.mjs", "chat-assets/chat.js"):
                        url = "/spike/" + asset
                        current = await client.head(url)
                        assert current.status_code == 200 and current.headers["cache-control"] == "no-cache"
                        same = await client.head(url, headers={"If-None-Match": current.headers["etag"]})
                        assert same.status_code == 304
                    denied = await client.post("/spike/preview", json={}, headers={"origin": "https://other.invalid"})
                    assert denied.status_code == 403
                    with patch("harness.events._history", side_effect=AssertionError("Unexpected history read")):
                        task = (await client.get("/spike/workbench-state?view=task")).json()
                        assert "last_completed" in task and "files" not in task and "runs" not in task
                    fake_workspace.resume.assert_not_awaited()
                    with patch.object(server, "checkpoint", new=AsyncMock(return_value="a" * 40)):
                        connected = await client.post("/spike/preview", json={}, headers={"origin": "http://127.0.0.1:7948"})
                        assert connected.status_code == 200
                        fake_workspace.resume.assert_awaited_once_with(verify_preview=True)
                        fake_workspace.resume.reset_mock()
                    server.active = {
                        "id": str(uuid.uuid4()),
                        "status": "running",
                        "started": 0,
                        "done": False,
                    }
                    response = await client.post("/spike/maintenance", json={"enabled": True})
                    assert response.status_code == 409 and not server.maintenance_mode
                    server.active = run
                    response = await client.post("/spike/maintenance", json={"enabled": True})
                    assert response.status_code == 200 and server.maintenance_mode
                    proposed = RunAgentInput(
                        thread_id=server.SESSION,
                        run_id=str(uuid.uuid4()),
                        state={},
                        messages=[
                            UserMessage(id=str(uuid.uuid4()), content="offline maintenance rejection")
                        ],
                        tools=[],
                        context=[],
                        forwarded_props={},
                    )
                    receipts = set((usage_state / "runs").glob("*.json"))
                    with patch.object(server, "drive", new=AsyncMock()) as drive:
                        response = await client.post(
                            "/api/ag-ui", json=proposed.model_dump(mode="json", by_alias=True)
                        )
                        assert response.status_code == 409 and server.active is run
                        assert set((usage_state / "runs").glob("*.json")) == receipts
                        drive.assert_not_called()
                    status = (await client.get("/spike/status")).json()
                    assert status["workspace"]["busy"] and status["workspace"]["maintenance"]
                    response = await client.post("/spike/maintenance", json={"enabled": False})
                    assert response.status_code == 200 and not server.maintenance_mode
                    status = (await client.get("/spike/status")).json()
                    assert not status["workspace"]["busy"] and not status["workspace"]["maintenance"]
                    fake_workspace.remote = True
                    project = usage_state / "workspace"
                    project.mkdir(exist_ok=True)
                    source = project / "source.txt"
                    source.write_text("v1")

                    async def checkpoint(_, state, ident, *, label):
                        return await wiring.checkpoint(backend, state, ident, label=label)

                    with (
                        patch.object(fake_workspace, "stop", side_effect=lambda: source.write_text("v2")) as stop,
                        patch.object(server, "checkpoint", side_effect=checkpoint),
                        patch.object(server, "sync_source", return_value={"status": "saved"}) as sync,
                    ):
                        response = await client.post("/spike/workspace/pause", json={})
                        assert response.status_code == 200
                        commit = response.json()["code_version"]
                        saved = subprocess.check_output(["git", "-C", str(project), "show", commit + ":source.txt"])
                        assert saved == source.read_bytes() == b"v2" and sync.await_args.args[2] == commit
                        stop.assert_awaited_once()
                        fake_workspace.pause.assert_awaited_once_with(jobs_stopped=True)
                        fake_workspace.pause.reset_mock()
                    checks.append("pause includes the exiting writer's last edit in both Git and the synced commit")
                    with (
                        patch.object(fake_workspace, "stop", side_effect=lambda: setattr(fake_workspace, "ready", False)),
                        patch.object(server, "checkpoint") as save,
                        patch.object(server, "sync_source") as sync,
                    ):
                        response = await client.post("/spike/workspace/pause", json={})
                        assert response.status_code == 503 and response.json()["final_save_status"] == "unconfirmed"
                        save.assert_not_awaited()
                        sync.assert_not_awaited()
                        fake_workspace.pause.assert_not_awaited()
                        fake_workspace.ready = True
                    checks.append("fallback pause without a final save cannot report success")
                    with (
                        patch.object(server, "files", new=AsyncMock(return_value={})),
                        patch.object(server, "checkpoint", new=AsyncMock(return_value="b" * 40)),
                        patch.object(
                            server,
                            "sync_source",
                            new=AsyncMock(
                                return_value={
                                    "status": "failed",
                                    "remote_saved": False,
                                    "error_type": "GitPushFailed",
                                }
                            ),
                        ),
                    ):
                        response = await client.post("/spike/workspace/pause", json={})
                        assert (
                            response.status_code == 503
                            and response.json()["git_sync"]["status"] == "failed"
                        )
                        assert "没有暂停" in response.json()["error"]
                        fake_workspace.pause.assert_not_awaited()
                        assert not server.control_busy
                    # A real pause route on an already-paused cloud must do no file/Git/resume IO.
                    fake_workspace.resume.reset_mock()
                    fake_workspace.stop.reset_mock()
                    fake_workspace.refresh_state.return_value = "paused"
                    with (
                        patch.object(server, "files", new=AsyncMock()) as read_files,
                        patch.object(server, "checkpoint", new=AsyncMock()) as save_git,
                        patch.object(server, "sync_source", new=AsyncMock()) as push_git,
                    ):
                        response = await client.post("/spike/workspace/pause", json={})
                        assert response.status_code == 200 and response.json()["already_paused"]
                        read_files.assert_not_awaited()
                        save_git.assert_not_awaited()
                        push_git.assert_not_awaited()
                        fake_workspace.pause.assert_not_awaited()
                        fake_workspace.resume.assert_not_awaited()
                        fake_workspace.stop.assert_not_awaited()
                        assert not server.control_busy
            checks.append(
                "ASGI maintenance rejects running tasks/new Runs; completed task permits entry; busy clears on exit"
            )
            checks.append("ASGI pause refuses unconfirmed Git save with 503 and never pauses sandbox")
            checks.append("ASGI already-paused confirmation skips resume, files, Git and cloud pause")

            # Dispatch through the real official Hooks filter, preserving the exact
            # successful tool result even when the subsequent fixed Git stage fails.
            from pydantic_ai.messages import ToolCallPart
            from pydantic_ai.tools import ToolDefinition

            hook_run = {"id": str(uuid.uuid4()), "status": "running", "started": 0, "done": False}
            server.active = hook_run
            ctx = SimpleNamespace(run_id=hook_run["id"])
            successful_result = object()
            written = usage_state / "written.txt"
            written.write_text("successful file tool effect")
            with patch.object(
                server, "save_code", new=AsyncMock(side_effect=RuntimeError("offline save failure"))
            ) as save:
                for name in ("write_file", "edit_file", "shell"):
                    returned = await server.interaction.after_tool_execute(
                        ctx,
                        call=ToolCallPart(
                            tool_name=name, args={"path": str(written)}, tool_call_id=str(uuid.uuid4())
                        ),
                        tool_def=ToolDefinition(name=name),
                        args={"path": str(written)},
                        result=successful_result,
                    )
                    assert (
                        returned is successful_result
                        and written.read_text() == "successful file tool effect"
                    )
                    save.assert_awaited_with(hook_run, name + " written.txt")
                assert save.await_count == 3 and hook_run["stage_save_error"] == "RuntimeError"
                returned = await server.interaction.after_tool_execute(
                    ctx,
                    call=ToolCallPart(tool_name="read_file", args={}, tool_call_id=str(uuid.uuid4())),
                    tool_def=ToolDefinition(name="read_file"),
                    args={},
                    result=successful_result,
                )
                assert returned is successful_result and save.await_count == 3
            assert (
                json.loads((usage_state / "runs" / (hook_run["id"] + ".json")).read_text())[
                    "stage_save_error"
                ]
                == "RuntimeError"
            )
            checks.append(
                "official Hooks saves write/edit/shell only; failed Git stage preserves successful result and file effect"
            )

            # The real host sync entry point must stay inert when this temporary
            # STATE has no explicit fixed-target configuration.
            assert not server.GIT_CONFIG.exists()
            with patch.object(server, "checkpoint", new=AsyncMock(return_value="a" * 40)):
                assert await server.save_code(hook_run, "offline disabled sync") == "a" * 40
            assert hook_run["git_sync"]["status"] == "disabled" and not hook_run["git_sync"]["remote_saved"]
            assert not (usage_state / "git-sync").exists()
            checks.append(
                "missing temporary Git config leaves real sync disabled without cloud or repository access"
            )

    html = (ROOT / "workbench.html").read_text()
    assert "pydantic-harness-workbench" in html
    assert "/spike/workbench-assets/ui.mjs" in html
    bundle = (ROOT / "chat-ui/dist/chat.js").read_text()
    assert "pydantic-harness-workbench" in bundle and "pydantic-legacy-workbench" not in bundle
    checks.append("workbench and built chat session; cross-origin preview rejection; explicit preview recheck")
    print(
        json.dumps(
            {"passed": checks, "model_called": False, "cloud_called": False}, ensure_ascii=False, indent=2
        )
    )


if __name__ == "__main__":
    asyncio.run(check())
