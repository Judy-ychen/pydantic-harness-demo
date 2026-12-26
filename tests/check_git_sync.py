"""Only disposable local remotes are used here."""

import asyncio
import json
import threading
import tempfile
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from integrations import git_sync as sync
from integrations.workspace import E2BWorkspace, WorkspaceUnavailableError, checkpoint


async def check_stopped_sync(state, bundle, head, remote):
    """A new checkpoint can reach the local bare remote without re-enabling model commands."""
    state.mkdir()
    workspace = E2BWorkspace(state, state / "runtime")
    workspace.ready = True
    backend = workspace.backend = SimpleNamespace(
        run=AsyncMock(return_value=SimpleNamespace(exit_code=0, stdout=head))
    )
    with patch("integrations.workspace.stop_shell_jobs", new=AsyncMock()):
        await workspace.stop()
    commit = await checkpoint(workspace, state, str(uuid.uuid4()))
    assert commit == head

    config = state / "config.json"
    config.write_text(json.dumps({"enabled": True, "remote": str(remote), "branch": sync.BRANCH}))
    files = SimpleNamespace(
        stat=AsyncMock(return_value=SimpleNamespace(size=bundle.stat().st_size)),
        read_bytes=AsyncMock(return_value=bundle.read_bytes()),
        remove=AsyncMock(),
    )
    with patch.object(sync, "REMOTE", str(remote)), patch("pydantic_ai.workspaces.Workspace", return_value=files):
        result = await sync.sync_source(workspace, state, commit, config)
    assert result["remote_saved"] and result["remote_head"] == head
    assert backend.run.await_count == 2 and "bundle" in backend.run.await_args.args[0]
    try:
        await workspace.run(["echo", "still stopped"])
    except WorkspaceUnavailableError:
        assert backend.run.await_count == 2
    else:
        raise AssertionError("host sync reopened model commands")


def self_check():
    """Real Git, local remotes only. Public production target validation stays strict."""
    with tempfile.TemporaryDirectory(prefix="next-git-sync-check-") as temporary:
        root = Path(temporary)
        work = root / "work"
        sync._git(None, "init", "-q", "-b", "main", str(work))
        sync._git(work / ".git", "config", "user.name", "Local sync check")
        sync._git(work / ".git", "config", "user.email", "sync@example.invalid")
        remote = root / "remote.git"
        sync._git(None, "init", "--bare", "-q", str(remote))

        def revision(text):
            (work / "page.txt").write_text(text)
            sync._git(work / ".git", "--work-tree=" + str(work), "add", "page.txt")
            sync._git(work / ".git", "--work-tree=" + str(work), "commit", "-qm", text)
            return sync._git(work / ".git", "rev-parse", "HEAD").stdout.decode().strip()

        heads = [revision(text) for text in ("first", "second", "third")]
        bundle = root / "source.bundle"
        sync._git(work / ".git", "bundle", "create", str(bundle), "HEAD")
        assert sync._bundle_head(bundle) == heads[-1]
        asyncio.run(check_stopped_sync(root / "after-stop", bundle, heads[-1], remote))
        assert sync._publish(bundle, heads[-1], root, str(remote))["remote_saved"]
        assert sync._git(remote, "rev-list", sync.REF).stdout.decode().splitlines() == list(reversed(heads))
        older = root / "older.bundle"
        sync._git(work / ".git", "update-ref", "refs/heads/older", heads[0])
        sync._git(work / ".git", "symbolic-ref", "HEAD", "refs/heads/older")
        sync._git(work / ".git", "bundle", "create", str(older), "HEAD")
        try:
            sync._publish(older, heads[0], root, str(remote))
            raise AssertionError("non-fast-forward accepted")
        except sync.SyncFailure as exc:
            assert str(exc) == "NonFastForwardRejected"
        sync._git(work / ".git", "symbolic-ref", "HEAD", "refs/heads/main")
        sync._git(work / ".git", "update-ref", "refs/heads/main", heads[-1])
        (work / ".env.local").write_text("unimportant fixture\n")
        sync._git(work / ".git", "--work-tree=" + str(work), "add", ".env.local")
        sync._git(work / ".git", "--work-tree=" + str(work), "commit", "-qm", "forbidden historical path")
        sync._git(work / ".git", "--work-tree=" + str(work), "rm", "-q", ".env.local")
        sync._git(work / ".git", "--work-tree=" + str(work), "commit", "-qm", "delete forbidden file")
        unsafe = root / "unsafe.bundle"
        sync._git(work / ".git", "bundle", "create", str(unsafe), "HEAD")
        unsafe_head = sync._bundle_head(unsafe)
        try:
            sync._publish(unsafe, unsafe_head, root, str(remote))
            raise AssertionError("deleted historical credential path accepted")
        except sync.SyncFailure as exc:
            assert str(exc) == "HistoryPathRejected"
        assert sync._remote_head(remote, str(remote)) == heads[-1]
        # Only HEAD is exported: the forbidden-path commits above are deliberately
        # unreachable here. A secret in a deleted historical blob still must fail.
        sync._git(work / ".git", "update-ref", "refs/heads/main", heads[-1])
        revision('const token = "ghp_' + "X" * 36 + '";')
        secret_head = revision("removed token")
        secret_bundle = root / "secret.bundle"
        sync._git(work / ".git", "bundle", "create", str(secret_bundle), "HEAD")
        try:
            sync._publish(secret_bundle, secret_head, root, str(remote))
            raise AssertionError("deleted historical secret accepted")
        except sync.SyncFailure as exc:
            assert str(exc) == "HistorySecretRejected"
        assert sync._remote_head(remote, str(remote)) == heads[-1]
        assert sync._SECRET.search(b"-----BEGIN PRIVATE KEY-----")
        assert sync._SECRET.search(b"github_pat_" + b"X" * 40)
        assert sync._SECRET.search(b"postgresql://user:short@localhost/database")
        assert sync._SECRET.search(b'{"aws_secret_access_key":"ExampleOnly123456789012345678901234567890"}')
        assert not sync._allowed_path(b"credentials.yml", b"100644")
        assert not sync._allowed_path(b".aws/config", b"100644")
        assert not sync._SECRET.search(b"const api_key = process.env.API_KEY;")

        class NoCloud:
            ready = True

            def __init__(self):
                self.backend = self

            async def run(self, *args, **kwargs):
                raise AssertionError("production validation reached cloud")

        config = root / "config.json"
        config.write_text(json.dumps({"enabled": True, "remote": str(remote), "branch": sync.BRANCH}))
        result = asyncio.run(sync.sync_source(NoCloud(), root, heads[-1], config))
        assert not result["remote_saved"] and result["error_type"] == "ConfigRejected"
        config.write_text(json.dumps({"enabled": True, "remote": sync.REMOTE, "branch": "wrong"}))
        result = asyncio.run(sync.sync_source(NoCloud(), root, heads[-1], config))
        assert result["error_type"] == "ConfigRejected"
        config.write_text(json.dumps({"enabled": True, "remote": sync.REMOTE, "branch": sync.BRANCH}))
        sync._save(root, sync._value("confirmed", heads[-1], heads[-1]))
        result = asyncio.run(sync.sync_source(NoCloud(), root, heads[-1], config))
        assert result["remote_saved"] and result["local_head"] == heads[-1]

        async def cancellation_checks():

            original_publish, original_cloud = sync._publish, sync._cloud_bundle
            original_wrap = asyncio.wrap_future
            wrappers = []

            def capture_wrap(*args, **kwargs):
                result = original_wrap(*args, **kwargs)
                wrappers.append(result)
                return result

            asyncio.wrap_future = capture_wrap
            directory = root / "git-sync"
            directory.mkdir(exist_ok=True)
            (directory / "source.bundle").write_bytes(bundle.read_bytes())
            try:
                for failure in (False, True):
                    entered, release = threading.Event(), threading.Event()

                    def blocked_publish(source, commit, target, url):
                        assert url == sync.REMOTE
                        entered.set()
                        assert release.wait(5), "self-check did not release publisher"
                        if failure:
                            raise sync.SyncFailure("GitPushFailed", heads[0])
                        return sync._value("confirmed", commit, commit)

                    sync._publish = blocked_publish
                    sync._save(root, sync._value("confirmed", heads[0], heads[0]))
                    task = asyncio.create_task(sync.sync_source(NoCloud(), root, heads[-1], config))
                    try:
                        for _ in range(500):
                            if entered.is_set():
                                break
                            await asyncio.sleep(0.01)
                        assert entered.is_set()
                        pending = sync.sync_status(root, config)
                        assert pending["status"] == "pending" and pending["local_head"] == heads[-1]
                        assert not pending["remote_saved"] and pending["remote_head"] == heads[0]
                        task.cancel()
                        await asyncio.sleep(0.01)
                        task.cancel()
                        await asyncio.sleep(0.01)
                        wrappers[-1].cancel()
                        await asyncio.sleep(0.01)
                        assert not task.done() and sync._LOCKS[str(root.resolve())].locked()
                    finally:
                        release.set()
                    try:
                        await task
                        raise AssertionError("real cancellation swallowed")
                    except asyncio.CancelledError:
                        pass
                    final = sync.sync_status(root, config)
                    assert (
                        final["local_head"] == heads[-1] and not sync._LOCKS[str(root.resolve())].locked()
                    )
                    assert final["remote_saved"] != failure
                    if failure:
                        assert final["status"] == "failed" and final["error_type"] == "GitPushFailed"
                        # Same-SHA failure remains retryable, using the existing bundle.
                        failure = False
                        assert (await sync.sync_source(NoCloud(), root, heads[-1], config))["remote_saved"]
                forced_calls = []

                def forced_publish(source, commit, target, url):
                    assert url == sync.REMOTE
                    forced_calls.append(commit)
                    return sync._value("confirmed", commit, commit)

                sync._publish = forced_publish
                assert (await sync.sync_source(NoCloud(), root, heads[-1], config, force=True))[
                    "remote_saved"
                ]
                assert forced_calls == [heads[-1]]
                entered_cloud = asyncio.Event()

                async def blocked_cloud(*args):
                    entered_cloud.set()
                    await asyncio.Event().wait()

                sync._cloud_bundle = blocked_cloud
                task = asyncio.create_task(sync.sync_source(NoCloud(), root, secret_head, config))
                await asyncio.wait_for(entered_cloud.wait(), 5)
                assert sync.sync_status(root, config)["status"] == "pending"
                task.cancel()
                try:
                    await task
                    raise AssertionError("cloud cancellation swallowed")
                except asyncio.CancelledError:
                    pass
                assert sync.sync_status(root, config)["error_type"] == "SyncCancelled"
            finally:
                sync._publish, sync._cloud_bundle = original_publish, original_cloud
                asyncio.wrap_future = original_wrap

        asyncio.run(cancellation_checks())
        assert sync.sync_status(root, root / "missing-config.json")["status"] == "disabled"
        return {
            "passed": True,
            "checks": [
                "three-commit history retained",
                "host saves an uncached checkpoint after stop while model commands remain blocked",
                "repeat push adds no commit",
                "non-fast-forward refused",
                "deleted historical credential path refused",
                "deleted historical secret refused",
                "explicit secret patterns",
                "production remote/branch cannot be overridden",
                "confirmed same-HEAD fast path",
                "pending is truthful during sync",
                "repeated cancellation drains publisher and persists outcome",
                "failed same-HEAD retry",
                "manual force rechecks same HEAD",
                "cloud cancellation records failure",
            ],
            "cloud_called": False,
            "github_called": False,
        }


if __name__ == "__main__":
    print(json.dumps(self_check(), ensure_ascii=False, indent=2))
