// Resolve against the current DOM, since a filter or React remount can replace
// a previously marked node. A filtered card has an explicit, stable identity.
export function locateMarkers(items, path, root, matchesPick) {
  const targets = new Map(), invalid = [];
  for (const item of items) {
    let matches;
    if (item.path === path) {
      try { matches = root.querySelectorAll(item.selector); } catch { /* invalid selector */ }
    }
    if (matches?.length === 1 && matchesPick(item, matches[0])) {
      targets.set(matches[0], item.number);
      continue;
    }
    const anchor = item.selector.match(/^#([a-zA-Z][\w-]*)(?: > |$)/)?.[1];
    if (matches?.length === 0 && anchor && !root.getElementById(anchor) &&
        root.querySelector(`[data-filtered-ids~="${anchor}"]`)) continue;
    invalid.push(item.number);
  }
  return {targets, invalid};
}
