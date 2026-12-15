export const binItemKey = item => `${item.type}-${item.id}`;

// Keep the range anchor stable while Shift extends or shrinks a selection.
export function selectBinItem(keys, selected, anchor, key, event = {}) {
  if (!keys.includes(key)) return { selected, anchor };
  const additive = event.ctrlKey || event.metaKey;
  if (event.shiftKey && keys.includes(anchor)) {
    const from = keys.indexOf(anchor);
    const to = keys.indexOf(key);
    const range = keys.slice(Math.min(from, to), Math.max(from, to) + 1);
    return { selected: new Set(additive ? [...selected, ...range] : range), anchor };
  }
  const next = new Set(additive || event.toggle ? selected : []);
  if (event.toggle ? event.checked : !additive || !next.has(key)) next.add(key);
  else next.delete(key);
  return { selected: next, anchor: key };
}

export function moveBinSelection(keys, selected, anchor, focus, direction, event = {}) {
  if (!keys.length) return null;
  let current = keys.indexOf(focus);
  if (current === -1) current = keys.indexOf([...selected].filter(key => keys.includes(key)).at(-1));
  const index = current === -1 ? 0 : Math.max(0, Math.min(keys.length - 1, current + direction));
  const next = keys[index];
  const rangeAnchor = event.shiftKey && !keys.includes(anchor)
    ? keys[current] || next : anchor;
  return { ...selectBinItem(keys, selected, rangeAnchor, next, event), focus: next };
}
