"""One runtime owns one workspace, one conversation and at most one active run."""

import asyncio
import json
import logging
import os
from pathlib import Path
from pydantic_ai_harness.step_persistence import SqliteStepStore
from pydantic_ai_harness.step_persistence.conversations import SqliteConversationStore
from integrations import git_sync
from integrations import workspace as workspace_adapter
from integrations.state import prepare_state_dir
from . import agent, checkpoints, context, execution, recovery
from .events import WorkbenchEvents

logger = logging.getLogger(__name__)


def write_json(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2))
    temp.replace(path)


def public_run(run):
    return {k: v for k, v in run.items() if k not in ("task", "token", "chunks", "context", "stop_cleanup")}


class Runtime:
    SESSION = context.SESSION
    MODEL = "gpt-6.1-sol"
    write_json = staticmethod(write_json)
    public_run = staticmethod(public_run)
    checkpoint = staticmethod(workspace_adapter.checkpoint)
    sync_source = staticmethod(git_sync.sync_source)
    sync_status = staticmethod(git_sync.sync_status)
    files = checkpoints.files
    version = checkpoints.version
    save_code = checkpoints.save_code
    persist = recovery.persist
    drive = execution.drive

    def __init__(self, root, *, state=None, workspace=None, model=None, visual_storage=None):
        self.ROOT = Path(root).resolve()
        self.STATE = Path(state or os.getenv("SPIKE_STATE_DIR") or self.ROOT / "state-next").resolve()
        if self.STATE.is_relative_to((self.ROOT.parent / "pydantic-spike").resolve()):
            raise ValueError("Next experiment cannot use the original Spike state")
        if self.STATE == self.ROOT:
            raise ValueError("Choose a dedicated data directory, not the source directory.")
        prepare_state_dir(self.STATE, root=self.ROOT)
        self.visual_storage = visual_storage
        for folder in ("runs", "versions", "exports"):
            (self.STATE / folder).mkdir(parents=True, exist_ok=True)
        os.chmod(self.STATE, 0o700)
        self.GIT_CONFIG = self.STATE / "git-sync-config.json"
        self.PENDING = self.STATE / "pending.json"
        # Rebuild the cache from the SQLite conversation at startup. A missing,
        # stale or truncated cache must not prevent a worker from recovering.
        self.pending = {}
        self._pending_dirty = True
        self._dirty_receipt = None
        self.pending_run_id = None  # Recovered from the same SQLite turn as the questions.
        self.view_error = None
        self.file_view = {}
        self.active = None
        self.control_busy = False
        self.maintenance_mode = os.getenv("SPIKE_MAINTENANCE", "0") == "1"
        self.gate = asyncio.Lock()
        self.save_gate = asyncio.Lock()
        self.events = WorkbenchEvents()
        self.workspace = (
            workspace
            if workspace is not None
            else workspace_adapter.E2BWorkspace(
                self.STATE,
                self.ROOT / "runtime",
                seed=self.ROOT / "next-app",
                seed_allowed=os.getenv("SPIKE_SEED", "1") == "1",
            )
        )
        self.steps = SqliteStepStore(database=self.STATE / "agent.sqlite", max_snapshots_per_run=12)
        self.conversations = SqliteConversationStore(database=self.STATE / "agent.sqlite")
        self.interaction = agent.build_hooks(self)
        self.agent = agent.build_agent(self, model)

    def receipt(self, run_id):
        if self._dirty_receipt and self._dirty_receipt["id"] == run_id:
            return self._dirty_receipt.copy()
        return json.loads((self.STATE / "runs" / (run_id + ".json")).read_text())

    def flush_receipt(self):
        # A new turn will replace the only SQLite summary that can repair this receipt.
        if self._dirty_receipt:
            path = self.STATE / "runs" / (self._dirty_receipt["id"] + ".json")
            self.write_json(path, self._dirty_receipt)
            self._dirty_receipt = None

    def record(self, run, *, best_effort=False):
        receipt = public_run(run)
        try:
            self.write_json(self.STATE / "runs" / (run["id"] + ".json"), receipt)
        except OSError as exc:
            # Handoff writes are mandatory. Once an action has taken effect,
            # keep its latest state and retry on the next save.
            if not best_effort and run["status"] not in ("waiting", "completed", "cancelling", "cancelled"):
                raise
            self._dirty_receipt = receipt
            logger.warning("Could not refresh run receipt (%s)", type(exc).__name__)
        else:
            if self._dirty_receipt and self._dirty_receipt["id"] == run["id"]:
                self._dirty_receipt = None
        self.events.notify(run)

    def set_pending(self, questions, run_id=None):
        self.pending_run_id = run_id if questions else None
        self._pending_dirty |= questions != self.pending
        self.pending = questions
        self.flush_pending()

    def flush_pending(self):
        if not self._pending_dirty:
            return
        try:
            self.write_json(self.PENDING, self.pending)
        except OSError as exc:
            logger.warning("Could not refresh pending question cache (%s)", type(exc).__name__)
        else:
            self._pending_dirty = False

    async def saved(self):
        try:
            return await self.conversations.get(conversation_id=self.SESSION)
        except LookupError:
            return None

    async def failure_details(self, run_id, fallback="RuntimeError"):
        # Reuse the official execution log; never send raw model HTTP bodies to the UI.
        try:
            events = await self.steps.list_events(run_id=run_id)
            failure = next((e.error for e in reversed(events) if e.kind == "run_failed" and e.error), fallback)
        except Exception as exc:
            logger.warning("Run diagnostics unavailable (%s)", type(exc).__name__)
            failure = fallback
        kind = failure.partition("(")[0]
        if not kind.isidentifier():
            kind = fallback
        if kind == "ModelAPIError" and "Connection error." in failure:
            reason = "与模型服务的连接中断，本轮未完成。"
        elif kind in ("ModelAPIError", "ModelHTTPError"):
            reason = "模型服务请求失败，本轮未完成。"
        elif kind == "UsageLimitExceeded":
            reason = "本轮达到执行用量上限，任务尚未完成。"
        else:
            reason = "执行中发生错误（" + kind + "），本轮未完成。"
        return {"error": kind, "error_reason": reason}
