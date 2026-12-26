"""Record file changes and Git checkpoints independently of the conversation."""

from pathlib import Path
import time
from pydantic_ai.workspaces import WorkspaceOutputLimitError
from integrations import source_policy
from integrations.workspace import checked, seed_files, snapshot_files


async def files(r, refresh=False):
    if r.workspace.remote:
        # A previous worker's snapshot cannot establish the state of a live sandbox.
        if not r.workspace.ready:
            return {}
        if refresh:
            r.file_view = await snapshot_files(r.workspace.backend)
        return r.file_view.copy()
    result = {}
    root = r.STATE / "workspace"
    for path in seed_files(root):
        if path.name.startswith(".") or path.stat().st_size > 500_000:
            continue
        try:
            result[path.relative_to(root).as_posix()] = path.read_text(encoding="utf-8")
        except UnicodeError:
            continue
    return result


async def refresh_view(r):
    """The text view is optional. Never compare an unavailable view with an empty tree."""
    try:
        view = await r.files(refresh=True)
    except Exception as exc:
        r.file_view = {}
        r.view_error = type(exc).__name__
        return None
    r.view_error = None
    return view


async def _changes(r, base, end, before, after):
    """Only Git determines membership. A missing text preview does not mean deletion."""
    if base == end:
        return [], ""
    backend = r.workspace.backend if r.workspace.remote else r.workspace
    if before is None:
        # A waiting turn may outlive its worker. Recover which original files
        # fit the text view from the base commit, without keeping source copies.
        listing = await checked(backend, ["git", "ls-tree", "-rlz", base])
        before = {}
        for entry in listing.split("\0"):
            if not entry:
                continue
            info, name = entry.split("\t", 1)
            mode, _, _, size = info.split()
            if not mode.startswith("100") or int(size) > 500_000:
                continue
            if not any(p.startswith(".") for p in name.split("/")):
                before[name] = ""
    git = [
        "git", "--literal-pathspecs", "-c", "core.quotePath=false", "-c", "core.fsmonitor=false",
        "diff", "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames",
    ]
    listing = await checked(backend, [*git, "--name-status", "-z", base, end, "--"])
    fields = listing.split("\0")
    if fields.pop() or len(fields) % 2:
        raise ValueError("Incomplete Git change list")
    labels = {"A": "新增", "M": "修改", "D": "删除", "T": "类型变化"}
    changed, visible, notes = [], [], []
    for code, name in zip(fields[::2], fields[1::2]):
        if not source_policy.allowed(name):
            continue
        changed.append(name)
        old = "" if code == "A" else before.get(name)
        new = "" if code == "D" else after.get(name)
        if old is None or new is None or "\0" in old or "\0" in new:
            notes.append(f"{labels.get(code, code)} {name} · 内容未展开（超限或不在文本视图中）\n")
        else:
            visible.append(name)
    if visible:
        try:
            notes.append(await checked(backend, [*git, base, end, "--", *visible]))
        except WorkspaceOutputLimitError:
            notes.extend(f"{name} · 内容未展开（差异过大）\n" for name in visible)
    return changed, "".join(notes)


async def version(r, run, before):
    # A repair may have brought the workspace back under the view limit.
    after = await refresh_view(r)
    if after is None or (before is None and not run.get("wait_cancelled")):
        return None
    changed, diff = await _changes(r, run["base_commit"], run.get("code_version"), before, after)
    target = r.STATE / "versions" / run["id"]
    target.mkdir(exist_ok=True)
    (target / "changes.diff").write_text(diff, encoding="utf-8")
    return changed


async def save_code(r, run, label):
    """Serialize snapshots of the whole workspace, including concurrent tool edits."""
    async with r.save_gate:
        # The label records what triggered the save, not ownership of every change.
        commit = await r.checkpoint(r.workspace, r.STATE, run["id"], label="trigger: " + label)
        run.update(code_version=commit, code_saved=True)
        versions = run.setdefault("git_checkpoints", [])
        if not versions or versions[-1]["commit"] != commit:
            versions.append({"commit": commit, "stage": label, "saved_at": time.time()})
        run["git_sync"] = await r.sync_source(r.workspace, r.STATE, commit, r.GIT_CONFIG)
        r.record(run)
        return commit


def register_save_hook(r, interaction):
    @interaction.on.after_tool_execute(tools=["write_file", "edit_file", "shell"])
    async def save_tool_stage(ctx, *, call, tool_def, args, result):
        if r.active and r.active["id"] == ctx.run_id and r.active["status"] == "running":
            name = Path(args.get("path", "")).name if isinstance(args, dict) else ""
            label = call.tool_name + (" " + name if name else "")
            try:
                await r.save_code(r.active, label)
            except Exception as exc:
                r.active["stage_save_error"] = type(exc).__name__
                r.record(r.active)
        return result  # Git failure never changes a successful tool's result or replays it.
