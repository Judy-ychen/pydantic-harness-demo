"""One workbench feed per runtime. AG-UI owns the model's token stream."""

import asyncio
import json
from dataclasses import dataclass, field

from starlette.responses import JSONResponse, StreamingResponse


def _pick(record, names):
    return {key: record[key] for key in names.split() if key in record}


def _caption(text):
    # Receipts may contain long prompts. The complete input is in the transcript.
    if len(text) <= 4096:
        return text
    if text.startswith("【页面上下文】"):
        text = "页面批注 · " + text.partition("\n我的问题或修改：")[2]
    return text if len(text) <= 4096 else text[:4095] + "…"


def _summary(run):
    # Use an allowlist for both stored receipts and live objects. In particular
    # never copy message attachments, raw events, tokens or SDK context.
    row = _pick(
        run,
        "id started status done seconds first_event_seconds stop_seconds "
        "code_version code_saved final_save_status stage_save_error save_error diff_error error error_reason",
    )
    row["prompt"] = _caption(run.get("prompt", ""))
    row["usage"] = _pick(run.get("usage") or {}, "requests input_tokens output_tokens")
    row["changed_count"] = len(run["changed_files"]) if "changed_files" in run else None
    row["git_checkpoints"] = [_pick(item, "stage commit") for item in run.get("git_checkpoints", [])]
    row["steering"] = [
        {"status": item["status"], "text": _caption(item.get("text", ""))}
        for item in run.get("steering", [])
    ]
    return row


def _history(directory):
    # Only initial loads, reconnects and reconciliation read historical receipts.
    rows = [_summary(json.loads(path.read_text())) for path in directory.glob("*.json")]
    return sorted(rows, key=lambda run: run["started"])


def _pending(calls):
    result = {}
    for call_id, args in calls.items():
        questions = []
        for question in args.get("questions", []):
            entry = _pick(question, "header question multi_select")
            entry["options"] = [_pick(option, "label description") for option in question["options"]]
            questions.append(entry)
        result[call_id] = {"questions": questions}
    return result


@dataclass(eq=False)
class _Listener:
    """Coalesce rapid saves, keeping constant space even for a stalled browser."""

    wake: asyncio.Event = field(default_factory=asyncio.Event)
    run_id: str | None = None
    files: bool = False
    full: bool = True

    def mark(self, run, files):
        if run is not None:
            if self.run_id and self.run_id != run["id"]:
                self.full = True  # Another run ended before this tab caught up.
            self.run_id = run["id"]
        self.files |= files or bool(run and run.get("done"))
        self.wake.set()


async def _state(r, *, full, files):
    data = {}
    if full:
        data["runs"] = await asyncio.to_thread(_history, r.STATE / "runs")
    if full or files:
        data["files"] = list(await r.files())
    workspace = _pick(
        r.workspace.status(), "provider phase ready preview_ready configured missing sandbox_id error error_stage"
    )
    workspace["view_error"] = getattr(r, "view_error", None)
    workspace["recovery_required"] = bool(getattr(r.workspace, "recovery_required", False))
    workspace.update(busy=r.control_busy or r.maintenance_mode, maintenance=r.maintenance_mode)
    git = _pick(
        r.sync_status(r.STATE, r.GIT_CONFIG),
        "status remote_saved repo branch local_head remote_head url error_type",
    )
    data.update(
        active=_summary(r.active) if r.active else None,
        pending=_pending(r.pending),
        pending_run_id=getattr(r, "pending_run_id", None),
        workspace=workspace,
        preview=r.workspace.preview_url,
        git_sync=git,
    )
    return data


class WorkbenchEvents:
    def __init__(self):
        self._listeners = set()
        self.last_completed = None

    def remember_completion(self, run):
        # Keep only what a standalone chat needs, never attachments or SDK state.
        if not self.last_completed or run["started"] >= self.last_completed["started"]:
            self.last_completed = _pick(run, "id started status error_reason")

    def notify(self, run=None, *, files=False):
        """Call on the runtime loop after recording a run or changing controls."""
        if run and run.get("done"):
            self.remember_completion(run)
        for listener in self._listeners:
            listener.mark(run, files)

    async def snapshot(self, r, *, task_only=False):
        state = await _state(r, full=not task_only, files=not task_only)
        if task_only:
            state["last_completed"] = self.last_completed
        return JSONResponse(state, headers={"Cache-Control": "no-store"})

    def stream(self, r):
        return StreamingResponse(
            self._messages(r),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    async def _messages(self, r):
        # Subscribe before reading the first snapshot. Clear flags before each
        # await so changes that race the read are delivered on the next pass.
        listener = _Listener()
        self._listeners.add(listener)
        try:
            while True:
                if not listener.full:
                    try:
                        await asyncio.wait_for(listener.wake.wait(), timeout=15)
                    except asyncio.TimeoutError:
                        yield ": keep-alive\n\n"
                        continue
                active_id = r.active["id"] if r.active else None
                full = listener.full or listener.run_id not in (None, active_id)
                files = listener.files
                listener.wake.clear()
                listener.run_id = None
                listener.full = listener.files = False
                data = await _state(r, full=full, files=files)
                yield "data: " + json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n\n"
        finally:
            self._listeners.discard(listener)
