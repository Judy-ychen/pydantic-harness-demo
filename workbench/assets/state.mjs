// The first message of each connection is authoritative. Later messages contain
// the current run, plus a new file list only when the workspace may have changed.
export function mergeState(previous, packet) {
  const runs = packet.runs ?? previous.runs;
  const next = {...previous, ...packet, runs};
  if (!packet.active) return next;
  const index = runs.findLastIndex(row => row.id === packet.active.id);
  next.runs = runs.slice();
  if (index < 0) next.runs.push(packet.active);
  else next.runs[index] = packet.active;
  return next;
}

export function watchWorkbench(render, offline) {
  let source, timer, firstRead, request;
  let state = null;
  let received = 0;

  function apply(packet) {
    const next = mergeState(state, packet);
    render(next, packet);
    state = next;
    received++;
  }

  // Repair missed notifications or a stalled proxy. A slow HTTP response
  // must not overwrite a newer event that arrived while the fetch was in flight.
  async function reconcile() {
    if (request) return;
    const before = received;
    const controller = request = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 15000);
    try {
      const response = await fetch('/spike/workbench-state', {signal: controller.signal, cache:'no-store'});
      if (!response.ok) throw Error(response.status);
      const data = await response.json();
      if (before === received && !controller.signal.aborted) apply(data);
    } catch {
      if (before === received && request === controller) offline();
    } finally {
      clearTimeout(timeout);
      if (request === controller) request = null;
    }
  }

  function connect() {
    if (!window.EventSource) return;
    source = new EventSource('/spike/events');
    source.onmessage = event => {
      clearTimeout(firstRead);
      try { apply(JSON.parse(event.data)); }
      catch { reconcile(); }
    };
    // EventSource retries a broken connection by itself. A fatal response
    // leaves it CLOSED, so the recovery timer will create a fresh connection.
    source.onerror = () => {
      offline();
      if (!state) reconcile();
    };
  }

  function start() {
    connect();
    firstRead = setTimeout(reconcile, source ? 4000 : 0);
    timer = setInterval(() => {
      if (source && source.readyState === EventSource.CLOSED) connect();
      reconcile();
    }, source ? 60000 : 10000);
  }
  function stop() {
    clearTimeout(firstRead);
    clearInterval(timer);
    source?.close();
    request?.abort();
    request = null;
  }
  window.addEventListener('pagehide', stop);
  window.addEventListener('pageshow', e => { if (e.persisted) start(); });
  start();
  return () => {
    if (!source || source.readyState !== EventSource.OPEN) reconcile();
  };
}
