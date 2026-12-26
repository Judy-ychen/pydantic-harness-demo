"""Host-only GitHub synchronization of one cloud HEAD; no credentials enter the sandbox.

Configuration: {"enabled": true, "remote": REMOTE, "branch": BRANCH}.
Run the entirely local Git checks with: python git_sync.py --self-check
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import tarfile
from contextlib import contextmanager
from .source_policy import allowed
import uuid

REMOTE = "https://github.com/Judy-ychen/pydantic-harness-demo.git"
REPO = "Judy-ychen/pydantic-harness-demo"
# Keep generated application checkpoints separate from the workbench source.
BRANCH = "app-checkpoints"
REF = "refs/heads/" + BRANCH
URL = "https://github.com/" + REPO + "/tree/" + BRANCH
MAX_BUNDLE = 20_000_000
_HEAD = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_LOCKS = {}
_UNSET = object()
_SECRET = re.compile(
    rb"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----"
    rb"|(?<![A-Za-z0-9])(?:github_pat_[A-Za-z0-9_]{30,}|gh[pousr]_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9_-]{20,}|e2b_[A-Za-z0-9_-]{24,})"
    rb"|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"
    rb"|https?://[^\s/:@]+:[^\s/@]+@"
    rb"|(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis)://[^\s/:@]+:[^\s/@]+@"
    rb'|(?i:(?:api[_-]?key|secret[_-]?key|aws_secret_access_key|access[_-]?token|password)["\']?\s*[:=]\s*["\']?[A-Za-z0-9_+/=-]{20,})'
)


class SyncFailure(Exception):
    def __init__(self, code, remote_head=_UNSET):
        super().__init__(code)
        self.remote_head = remote_head


def _config(path):
    if path is None or not Path(path).exists():
        return False
    raw = Path(path).read_bytes()
    if len(raw) > 4096:
        raise SyncFailure("ConfigRejected")
    value = json.loads(raw)
    if not isinstance(value, dict) or type(value.get("enabled")) is not bool:
        raise SyncFailure("ConfigRejected")
    if value["enabled"] and (value.get("remote") != REMOTE or value.get("branch") != BRANCH):
        raise SyncFailure("ConfigRejected")
    return value["enabled"]


def _receipt(state):
    path = Path(state) / "git-sync-status.json"
    return json.loads(path.read_text()) if path.exists() else {}


def _value(status, commit=None, remote_head=None, error=None):
    commit = commit if isinstance(commit, str) and _HEAD.fullmatch(commit) else None
    remote_head = remote_head if isinstance(remote_head, str) and _HEAD.fullmatch(remote_head) else None
    confirmed = status == "confirmed" and commit == remote_head and bool(commit)
    return {
        "status": status,
        "repo": REPO,
        "branch": BRANCH,
        "url": URL,
        "local_head": commit,
        "remote_head": remote_head,
        "confirmed": confirmed,
        "remote_saved": confirmed,
        "error_type": error,
    }


def sync_status(state, config_path):
    """Read safe receipt metadata only; never connect, renew, scan source or authenticate."""
    try:
        enabled = _config(config_path)
        old = _receipt(state)
        status = old.get("status", "pending") if enabled else "disabled"
        if status not in ("pending", "confirmed", "failed", "disabled"):
            status = "failed"
        error = old.get("error_type") if enabled else None
        if error is not None and (
            not isinstance(error, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", error)
        ):
            error = "ReceiptInvalid"
        return _value(status, old.get("local_head"), old.get("remote_head"), error)
    except Exception as exc:
        return _value("failed", error=str(exc) if isinstance(exc, SyncFailure) else type(exc).__name__)


def _save(state, value):
    target = Path(state) / "git-sync-status.json"
    temp = target.with_name(target.name + "." + uuid.uuid4().hex + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2))
    os.chmod(temp, 0o600)
    temp.replace(target)


def _git(repo, *args, check=True):
    # Ignore inherited Git settings and all global/system configuration. gh reads its
    # own local authentication only when Git calls the fixed credential helper.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_TERMINAL_PROMPT="0",
        GIT_NO_REPLACE_OBJECTS="1",
    )
    command = [
        "git",
        "-c",
        "core.hooksPath=" + os.devnull,
        "-c",
        "transfer.fsckObjects=true",
        "-c",
        "credential.helper=",
        "-c",
        "credential.helper=!gh auth git-credential",
    ]
    if repo is not None:
        command += ["--git-dir=" + str(repo)]
    result = subprocess.run([*command, *args], env=env, capture_output=True, timeout=45)
    if check and result.returncode:
        raise SyncFailure("GitCommandFailed")
    return result


def _bundle_head(bundle):
    lines = _git(None, "bundle", "list-heads", str(bundle)).stdout.decode("ascii").splitlines()
    if len(lines) != 1:
        raise SyncFailure("BundleRefsRejected")
    fields = lines[0].split()
    if len(fields) != 2 or fields[1] != "HEAD" or not _HEAD.fullmatch(fields[0]):
        raise SyncFailure("BundleRefsRejected")
    return fields[0]


def _allowed_path(raw, mode):
    # Reject submodules and symlinks before making files visible on the host.
    return mode in (b"100644", b"100755") and allowed(raw.decode("utf-8"))


def _scan(repo, commit):
    if _git(repo, "rev-parse", "--is-shallow-repository").stdout.strip() != b"false":
        raise SyncFailure("IncompleteHistoryRejected")
    commits = _git(repo, "rev-list", commit).stdout.decode("ascii").splitlines()
    if not commits or len(commits) > 1000:
        raise SyncFailure("HistoryLimitExceeded")
    objects = set(commits)
    for revision in commits:
        entries = _git(repo, "ls-tree", "-r", "-z", revision).stdout.split(b"\0")
        for entry in filter(None, entries):
            metadata, path = entry.split(b"\t", 1)
            mode, kind, oid = metadata.split()
            if kind != b"blob" or not _allowed_path(path, mode):
                raise SyncFailure("HistoryPathRejected")
            objects.add(oid.decode("ascii"))
    if len(objects) > 10_000:
        raise SyncFailure("HistoryLimitExceeded")
    total = 0
    for oid in objects:
        size = int(_git(repo, "cat-file", "-s", oid).stdout)
        total += size
        if size > MAX_BUNDLE or total > 100_000_000:
            raise SyncFailure("ObjectLimitExceeded")
        if _SECRET.search(_git(repo, "cat-file", "-p", oid).stdout):
            raise SyncFailure("HistorySecretRejected")


def _remote_head(repo, remote):
    lines = _git(repo, "ls-remote", "--heads", remote, REF).stdout.decode("ascii").splitlines()
    if not lines:
        return None
    if len(lines) != 1:
        raise SyncFailure("RemoteRefsRejected")
    fields = lines[0].split()
    if len(fields) != 2 or fields[1] != REF or not _HEAD.fullmatch(fields[0]):
        raise SyncFailure("RemoteRefsRejected")
    return fields[0]


@contextmanager
def _verified_mirror(bundle, commit, directory):
    """Import exactly one HEAD without copying the workspace's Git config or unrelated refs."""
    if not 0 < bundle.stat().st_size <= MAX_BUNDLE:
        raise SyncFailure("BundleSizeRejected")
    with tempfile.TemporaryDirectory(prefix="mirror-", dir=directory) as temporary:
        repo = Path(temporary) / "mirror.git"
        _git(None, "init", "--bare", "--template=", "-q", str(repo))
        _git(repo, "bundle", "verify", str(bundle))
        if _bundle_head(bundle) != commit:
            raise SyncFailure("BundleHeadMismatch")
        _git(
            repo,
            "-c",
            "protocol.file.allow=always",
            "fetch",
            "--no-tags",
            str(bundle),
            "HEAD:refs/heads/source",
        )
        if _git(repo, "rev-parse", "refs/heads/source").stdout.decode().strip() != commit:
            raise SyncFailure("BundleHeadMismatch")
        _scan(repo, commit)
        yield repo


def _archive(bundle, commit, target):
    # Rebuild from the verified branch. Never copy arbitrary working files,
    # hooks, local refs, remote URLs, host credentials or the original .git directory.
    with _verified_mirror(bundle, commit, bundle.parent) as mirror:
        tree = bundle.parent / "source"
        _git(None, "init", "-q", "-b", "main", "--template=", str(tree))
        repo = tree / ".git"
        _git(
            repo,
            "-c",
            "protocol.file.allow=always",
            "-c",
            "core.logAllRefUpdates=false",
            "fetch",
            "--no-tags",
            "--no-write-fetch-head",
            "--update-head-ok",
            str(mirror),
            "refs/heads/source:refs/heads/main",
        )
        _git(repo, "read-tree", "HEAD")
        _git(repo, "checkout-index", "--all", "--prefix=" + str(tree) + "/")
        with tarfile.open(target, "w:gz") as archive:
            archive.add(tree, arcname=".")
    size = target.stat().st_size
    if size > 50_000_000:
        raise SyncFailure("SourceArchiveTooLarge")
    with target.open("rb") as stream:
        return size, hashlib.file_digest(stream, "sha256").hexdigest()


async def archive_source(workspace, state, commit, target):
    """No remote operations or GitHub configuration. Works with local or cloud workspaces."""
    with tempfile.TemporaryDirectory(prefix="export-", dir=target.parent) as tmp:
        bundle = Path(tmp).resolve() / "source.bundle"
        if workspace.remote:
            await _cloud_bundle(workspace.backend, commit, bundle)
        else:
            await asyncio.to_thread(
                _git, state / "workspace" / ".git", "bundle", "create", str(bundle), "HEAD"
            )
        archive = bundle.parent / "source.tar.gz"
        size, digest = await asyncio.to_thread(_archive, bundle, commit, archive)
        archive.replace(target)
        return size, digest


def _publish(bundle, commit, directory, remote):
    """Private Git primitive also used against disposable local self-check remotes.

    Production callers always pass REMOTE after strict public configuration validation.
    This function never imports configuration or checks out files from the cloud.
    """
    with _verified_mirror(bundle, commit, directory) as repo:
        before = _remote_head(repo, remote)
        if before:
            exists = _git(repo, "cat-file", "-e", before + "^{commit}", check=False)
            ancestor = (
                _git(repo, "merge-base", "--is-ancestor", before, commit, check=False)
                if exists.returncode == 0
                else None
            )
            if ancestor is None or ancestor.returncode != 0:
                raise SyncFailure("NonFastForwardRejected", before)
        pushed = _git(repo, "push", "--porcelain", remote, "refs/heads/source:" + REF, check=False)
        if pushed.returncode:
            code = (
                "NonFastForwardRejected"
                if b"non-fast-forward" in pushed.stderr or b"fetch first" in pushed.stderr
                else "GitPushFailed"
            )
            raise SyncFailure(code, before)
        after = _remote_head(repo, remote)
        if after != commit:
            raise SyncFailure("RemoteHeadMismatch", after)
        return _value("confirmed", commit, after)


async def _cloud_bundle(workspace, commit, target):
    from pydantic_ai.workspaces import Workspace

    facade = Workspace(workspace)
    remote = "/tmp/pydantic-harness-next-git-sync-" + uuid.uuid4().hex + ".bundle"
    try:
        # Fixed executable, repo and revision. No credentials, remote or model command.
        command = [
            "git",
            "-C",
            "/workspace",
            "-c",
            "core.hooksPath=/dev/null",
            "bundle",
            "create",
            remote,
            "HEAD",
        ]
        result = await workspace.run(command, timeout=45)
        if result.exit_code:
            raise SyncFailure("CloudBundleFailed")
        size = (await facade.stat(remote)).size
        if size is None or not 0 < size <= MAX_BUNDLE:
            raise SyncFailure("BundleSizeRejected")
        raw = await facade.read_bytes(remote)
        if not isinstance(raw, (bytes, bytearray)) or len(raw) != size:
            raise SyncFailure("BundleReadRejected")
        temp = target.with_name(target.name + "." + uuid.uuid4().hex + ".tmp")
        try:
            temp.write_bytes(bytes(raw))
            os.chmod(temp, 0o600)
            if _bundle_head(temp) != commit:
                raise SyncFailure("BundleHeadMismatch")
            temp.replace(target)
        finally:
            temp.unlink(missing_ok=True)
    finally:
        try:
            await facade.remove(remote)
        except Exception:
            # A paused/unavailable sandbox may prevent cleanup; preserve the original
            # failure instead of making the model believe its file write failed twice.
            pass


async def sync_source(workspace, state, commit, config_path, *, force=False):
    """Confirm one checkpoint remotely; never raise ordinary Git/config failures to a tool."""
    state = Path(state).resolve()
    lock = _LOCKS.setdefault(str(state), asyncio.Lock())
    async with lock:
        previous = sync_status(state, config_path)
        if previous["status"] == "disabled":
            return previous
        # This is the last confirmed receipt, not a fresh remote observation. A
        # changed HEAD takes the full path; failed same-HEAD attempts remain retryable.
        if not force and previous["confirmed"] and previous["local_head"] == commit:
            return previous
        value = _value("failed", commit, previous.get("remote_head"))
        cancelled = False
        try:
            if not _config(config_path):
                return _value("disabled")
            if not isinstance(commit, str) or not _HEAD.fullmatch(commit):
                raise SyncFailure("CommitRejected")
            directory = state / "git-sync"
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(directory, 0o700)
            value = _value("pending", commit, previous.get("remote_head"))
            _save(state, value)
            bundle = directory / "source.bundle"
            cached = False
            if bundle.exists() and 0 < bundle.stat().st_size <= MAX_BUNDLE:
                try:
                    cached = _bundle_head(bundle) == commit
                except Exception:
                    pass
            if not cached:
                # Stop blocks model tools. The host can still save a final checkpoint
                # on the same verified connection, just as it does for source export.
                if not workspace.ready:
                    raise SyncFailure("WorkspaceUnavailable")
                await _cloud_bundle(workspace.backend, commit, bundle)
            with ThreadPoolExecutor(max_workers=1) as publisher:
                thread = publisher.submit(_publish, bundle, commit, directory, REMOTE)
                publishing = asyncio.wrap_future(thread)
                while True:
                    try:
                        value = await asyncio.shield(publishing)
                        break
                    except asyncio.CancelledError:
                        # Keep the actual thread future: cancelling its asyncio wrapper
                        # cannot hide a running push or produce an immediate-error loop.
                        cancelled = True
                        if publishing.done():
                            if thread.cancelled():
                                raise SyncFailure("PublisherCancelled")
                            if thread.done():
                                try:
                                    value = thread.result()
                                except asyncio.CancelledError:
                                    raise SyncFailure("PublisherCancelled") from None
                                break
                            publishing = asyncio.wrap_future(thread)
            value["bundle_sha256"] = hashlib.sha256(bundle.read_bytes()).hexdigest()
        except asyncio.CancelledError:
            cancelled = True
            value = _value("failed", commit, previous.get("remote_head"), "SyncCancelled")
        except Exception as exc:
            observed = getattr(exc, "remote_head", _UNSET)
            value = _value(
                "failed",
                commit,
                previous.get("remote_head") if observed is _UNSET else observed,
                str(exc) if isinstance(exc, SyncFailure) else type(exc).__name__,
            )
        try:
            _save(state, value)
        except Exception:
            value["error_type"] = "ReceiptPersistFailed"
        if cancelled:
            raise asyncio.CancelledError
        return value
