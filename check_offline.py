"""Run the offline checks in separate temporary workspaces on Linux."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parent
SUITES = (
    ("workspace", sys.executable, "-B", "-m", "tests.check_next"),
    ("interactions", sys.executable, "-B", "-m", "tests.check_interactions"),
    ("context", sys.executable, "-B", "-m", "tests.check_context"),
    ("lifecycle", sys.executable, "-B", "-m", "tests.check_lifecycle"),
    ("history", sys.executable, "-B", "-m", "tests.check_history"),
    ("visual", sys.executable, "-B", "-m", "tests.check_visual"),
    ("restart", sys.executable, "-B", "-m", "tests.check_worker_restart"),
    ("git", sys.executable, "-B", "-m", "tests.check_git_sync"),
    ("events", sys.executable, "-B", "-m", "tests.check_events"),
    ("browser-state", "node", "tests/check_events.mjs"),
    (
        "chat",
        "node",
        "--test",
        "tests/detail.test.mjs",
        *sorted(str(p.relative_to(ROOT)) for p in (ROOT / "chat-ui").glob("*.test.mjs")),
    ),
)


def main():
    if not (ROOT / "chat-ui/dist/chat.js").is_file():
        sys.exit("Build the chat UI first. See the setup steps in README.md.")
    failures = []
    with tempfile.TemporaryDirectory(prefix="harness-checks-") as tmp:
        home = Path(tmp)
        codex = home / "codex"
        codex.mkdir()
        # OpenAICodexProvider reads this file during server import, even for
        # tests that replace the model. No real login is needed.
        fields = ("access_token", "refresh_token", "account_id")
        (codex / "auth.json").write_text(
            json.dumps({"tokens": dict.fromkeys(fields, "offline-only")}),
            encoding="utf-8",
        )
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("SPIKE_", "GIT_", "E2B_", "CODEX_", "OPENAI_", "GH_", "GITHUB_"))
        }
        env.update(
            HOME=tmp,
            TMPDIR=tmp,
            CODEX_HOME=str(codex),
            PYDANTIC_AI_NO_BANNER="1",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
            GIT_TERMINAL_PROMPT="0",
            NO_PROXY="localhost,127.0.0.1,::1",
            no_proxy="localhost,127.0.0.1,::1",
        )
        for script, *command in SUITES:
            print(f"\nRunning {script}", flush=True)
            env["SPIKE_STATE_DIR"] = str(home / Path(script).stem)
            result = subprocess.run(command, env=env, cwd=ROOT)
            if result.returncode:
                failures.append(script)
    print(f"\n{len(SUITES) - len(failures)}/{len(SUITES)} offline suites passed.")
    if failures:
        sys.exit("Failed suites: " + ", ".join(failures))


if __name__ == "__main__":
    main()
