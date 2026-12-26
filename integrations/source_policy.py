"""The same path policy applies to seeding, checkpoints and portable source history."""

from fnmatch import fnmatchcase

# Match complete path components, including root files, without relying on .gitignore.
BLOCKED = (
    ".git",
    ".gitmodules",
    ".ssh",
    ".aws",
    ".netrc",
    ".npmrc",
    ".pypirc",
    ".git-credentials",
    ".pydantic-ai-harness",
    ".pydantic-harness-workspace.json",
    ".pydantic-harness.json",
    ".owner.json",
    "node_modules",
    ".next",
    "__pycache__",
    ".cache",
    ".turbo",
    "coverage",
    "dist",
    "retention-probe",
    "cloud-git-probe",
    "state-private",
    "state-next",
    "late-write-probe.txt",
    "tsconfig.tsbuildinfo",
    "credentials.json",
    "credentials.yml",
    "credentials.yaml",
    ".env*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.sqlite",
    "*.sqlite3",
    "*.db",
    "*.sqlite-*",
    "*.sqlite3-*",
    "*.db-*",
)


def allowed(path):
    if any(ord(c) < 32 or c == "\\" for c in path):
        return False
    return not any(fnmatchcase(part, term) for part in path.lower().split("/") for term in BLOCKED)


def pathspecs(*, exclude=False):
    """Git's **/ also matches the repository root, including when the file is already staged."""
    prefix = ":(glob,icase,exclude)" if exclude else ":(glob,icase)"
    return [prefix + "**/" + term + suffix for term in BLOCKED for suffix in ("", "/**")]
