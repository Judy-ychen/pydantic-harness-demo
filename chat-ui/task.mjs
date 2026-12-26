// The action the user clicked belongs to the displayed run, even when a
// background tab starts or finishes another run during the preflight request.
function runningId(task) {
  const run = task?.active;
  if (!run || run.done) return null;
  if (run.final_save_status === 'pending') throw Error('正在保存最终版本，请稍后发送。');
  if (run.status !== 'running') throw Error('当前任务正在结束，请稍后再试。');
  return run.id;
}

export async function confirmTarget(shown, refresh) {
  const runId = runningId(shown);
  const current = await refresh();
  if (runningId(current) !== runId) {
    throw Error('当前任务已变化，消息尚未发送。请核对后重试。');
  }
  return {runId, current};
}

// Keep one unconfirmed submission per composer. Never silently redirect a
// retry to another run or convert it into a fresh request.
export function steeringSender(post) {
  let retry;
  const payload = message => JSON.stringify([message.content, message.metadata]);
  return async (runId, message) => {
    const previous = retry;
    retry = null;
    if (previous && payload(previous.message) === payload(message)) {
      if (previous.runId !== runId) {
        throw Error('原任务已变化，上次补充是否送达尚未确认。请先核对记录，确认需要重发时再点击发送。');
      }
      message = previous.message;
    }
    if (!runId) return null;
    try {
      await post(message, runId);
      return message;
    } catch (error) {
      if (error.status >= 400 && error.status < 500) throw error;
      retry = {runId, message};
      throw Error('未能确认补充是否送达，草稿已保留。可原样重试。');
    }
  };
}

export function stopRequest(task) {
  if (!task || task.workspace?.busy) return null;
  const run = task.active;
  if (run && !run.done) return run.status === 'running' ? {runId:run.id} : null;
  if (!Object.keys(task.pending || {}).length) return null;
  // After restart there can be a pending question without an active worker.
  const runId = task.pending_run_id ?? (run?.status === 'waiting' ? run.id : null);
  return runId ? {runId} : {};
}

export async function loadChat(history, status) {
  // Finish both requests before enabling retry. This keeps a late response
  // from a failed attempt from overwriting the next attempt's history.
  const results = await Promise.allSettled([history(), status()]);
  return results.every(r => r.status === 'fulfilled') ? 'ready' : 'failed';
}

// Completion events, startup and the local response stream can all request a
// transcript. A delayed response must not replace a newer one or a live stream.
export function transcriptSync(client, load) {
  let latest = 0;
  return async function sync() {
    const read = ++latest;
    if (client.isRunning) return false;
    try {
      const messages = await load();
      if (read !== latest || client.isRunning) return false;
      client.setMessages(messages);
      return true;
    } catch (error) {
      if (read !== latest || client.isRunning) return false;
      throw error;
    }
  };
}

// A standalone chat has no workbench parent to signal completed runs.
export function standalonePoll(refresh, sync) {
  let applied, busy = false;
  return async () => {
    if (busy) return;
    busy = true;
    try {
      const state = await refresh();
      const done = state.last_completed;
      const completion = done ? done.id + '/' + done.status : undefined;
      if (completion !== applied && await sync()) applied = completion;
    } finally {
      busy = false;
    }
  };
}
