"""Use a dedicated, private directory for local workbench data."""

from pathlib import Path


# Scope patterns to the local artifacts even if the directory already contains
# other files. A pre-existing user ignore file is never silently overwritten.
_RULES = """/.gitignore
/runs/
/versions/
/exports/
/workspace/
/git-sync/
/agent.sqlite*
/visual.db*
/pending.json
/pending.tmp
/sandbox.json
/sandbox.tmp
/git-sync*.json*
/workspace-view.json
"""
_STATE_FILES = {"agent.sqlite", "visual.db", "git-sync-config.json", "git-sync-status.json", "workspace-view.json"}


def check_data_path(path: Path, *upload_roots: Path) -> None:
    """Keep local records out of both the app seed and the host runtime upload."""
    resolved = path.resolve()
    if any(resolved.is_relative_to(root.resolve()) for root in upload_roots):
        raise ValueError("Keep local data outside the next-app and runtime upload directories.")


def is_state_tree(folder: Path, dirs: list[str], files: list[str]) -> bool:
    """Recognize old workbench data even after the operator changes SPIKE_STATE_DIR."""
    if not _STATE_FILES.isdisjoint(files):
        return True
    if "runs" in dirs and ("versions" in dirs or "sandbox.json" in files or "pending.json" in files):
        return True
    ignore = folder / ".gitignore"
    if ".gitignore" in files and not ignore.is_symlink() and ignore.is_file():
        return ignore.read_bytes().replace(b"\r\n", b"\n").strip() in (b"*", _RULES.strip().encode())
    return False


def prepare_state_dir(directory: Path, *, root: Path = Path(__file__).resolve().parents[1]) -> Path:
    directory = directory.resolve()
    check_data_path(directory, root / "next-app", root / "runtime")
    if directory == Path.home() or directory == directory.parent or (directory / ".git").exists():
        raise ValueError("Use a dedicated state directory outside the repository root.")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    ignore = directory / ".gitignore"
    try:
        with ignore.open("x", encoding="utf-8") as out:
            out.write(_RULES)
    except FileExistsError:
        if ignore.is_symlink() or ignore.read_text(encoding="utf-8").strip() not in ("*", _RULES.strip()):
            raise ValueError("Existing .gitignore left untouched. Choose a dedicated state directory.")
    return directory
