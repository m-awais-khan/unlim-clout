import test from 'node:test';
import assert from 'node:assert/strict';
import { binItemKey, selectBinItem, moveBinSelection } from '../src/utils/binSelection.js';

const keys = ['folder-1', 'file-1', 'file-2', 'folder-2', 'file-3'];
const chosen = result => [...result.selected];

test('plain row click replaces selection and separates file/folder IDs', () => {
  const before = new Set(['file-1']);
  assert.equal(binItemKey({ type: 'folder', id: 1 }), 'folder-1');
  const result = selectBinItem(keys, before, 'file-1', 'folder-1');
  assert.deepEqual(chosen(result), ['folder-1']);
  assert.equal(result.anchor, 'folder-1');
  assert.deepEqual([...before], ['file-1']);
});

for (const modifier of ['ctrlKey', 'metaKey']) {
  test(`${modifier} adds and removes individual rows`, () => {
    const added = selectBinItem(keys, new Set(['folder-1']), 'folder-1', 'file-1', { [modifier]: true });
    assert.deepEqual(chosen(added), ['folder-1', 'file-1']);
    assert.deepEqual(chosen(selectBinItem(keys, added.selected, added.anchor, 'folder-1', { [modifier]: true })), ['file-1']);
  });
}

test('Shift range extends and shrinks from a stable anchor in display order', () => {
  const extended = selectBinItem(keys, new Set(['file-1']), 'file-1', 'file-3', { shiftKey: true });
  assert.deepEqual(chosen(extended), keys.slice(1));
  assert.equal(extended.anchor, 'file-1');
  const shrunk = selectBinItem(keys, extended.selected, extended.anchor, 'file-2', { shiftKey: true });
  assert.deepEqual(chosen(shrunk), ['file-1', 'file-2']);
  assert.deepEqual(chosen(selectBinItem(keys, shrunk.selected, shrunk.anchor, 'folder-1', { shiftKey: true })), ['folder-1', 'file-1']);
});

test('Ctrl/Meta plus Shift unions the range with existing rows', () => {
  for (const modifier of ['ctrlKey', 'metaKey']) {
    const result = selectBinItem(keys, new Set(['folder-1', 'file-2']), 'file-2', 'file-3', { shiftKey: true, [modifier]: true });
    assert.deepEqual(chosen(result), ['folder-1', 'file-2', 'folder-2', 'file-3']);
  }
});

test('checkboxes keep independent multi-selection and establish a range anchor', () => {
  const added = selectBinItem(keys, new Set(['file-1']), 'file-1', 'folder-2', { toggle: true, checked: true });
  assert.deepEqual(chosen(added), ['file-1', 'folder-2']);
  assert.equal(added.anchor, 'folder-2');
  assert.deepEqual(chosen(selectBinItem(keys, added.selected, added.anchor, 'file-1', { toggle: true, checked: false })), ['folder-2']);
  assert.deepEqual(chosen(selectBinItem(keys, added.selected, added.anchor, 'file-1', { toggle: true, checked: true, shiftKey: true })), ['file-1', 'file-2', 'folder-2']);
});

test('Shift with no valid anchor selects only the clicked row', () => {
  for (const anchor of [null, 'file-removed']) {
    assert.deepEqual(chosen(selectBinItem(keys, new Set(['file-3']), anchor, 'file-1', { shiftKey: true })), ['file-1']);
  }
});

test('a stale row event cannot add an item that is no longer displayed', () => {
  const before = new Set(['file-1']);
  const result = selectBinItem(keys, before, 'file-1', 'file-removed');
  assert.equal(result.selected, before);
  assert.equal(result.anchor, 'file-1');
});

test('plain Up/Down moves a single selection and resets its anchor', () => {
  const down = moveBinSelection(keys, new Set(keys.slice(0, 3)), keys[0], keys[2], 1);
  assert.deepEqual(chosen(down), [keys[3]]);
  assert.equal(down.anchor, keys[3]);
  assert.equal(down.focus, keys[3]);
  const up = moveBinSelection(keys, down.selected, down.anchor, down.focus, -1);
  assert.deepEqual(chosen(up), [keys[2]]);
});

test('Shift arrows extend, shrink, and reverse across the original anchor', () => {
  let result = { selected: new Set([keys[1]]), anchor: keys[1], focus: keys[1] };
  const step = direction => {
    result = moveBinSelection(keys, result.selected, result.anchor, result.focus, direction, { shiftKey: true });
    assert.equal(result.anchor, keys[1]);
    return chosen(result);
  };
  assert.deepEqual(step(1), keys.slice(1, 3));
  assert.deepEqual(step(1), keys.slice(1, 4));
  assert.deepEqual(step(-1), keys.slice(1, 3));
  assert.deepEqual(step(-1), [keys[1]]);
  assert.deepEqual(step(-1), keys.slice(0, 2));
});

test('keyboard range continues from the mouse endpoint, including upward ranges', () => {
  const mouse = selectBinItem(keys, new Set([keys[3]]), keys[3], keys[1], { shiftKey: true });
  const up = moveBinSelection(keys, mouse.selected, mouse.anchor, keys[1], -1, { shiftKey: true });
  assert.deepEqual(chosen(up), keys.slice(0, 4));
  assert.equal(up.focus, keys[0]);
  assert.equal(up.anchor, keys[3]);
});

test('arrow navigation stops at list boundaries and ignores empty lists', () => {
  assert.equal(moveBinSelection([], new Set(), null, null, 1, { shiftKey: true }), null);
  for (const [index, direction] of [[0, -1], [keys.length - 1, 1]]) {
    const result = moveBinSelection(keys, new Set([keys[index]]), keys[index], keys[index], direction, { shiftKey: true });
    assert.deepEqual(chosen(result), [keys[index]]);
    assert.equal(result.focus, keys[index]);
  }
});

test('navigation falls back safely after clearing selection or removing rows', () => {
  const empty = moveBinSelection(keys, new Set(), null, null, 1, { shiftKey: true });
  assert.deepEqual(chosen(empty), [keys[0]]);
  const stale = moveBinSelection(keys, new Set([keys[1], 'removed']), 'removed', 'removed', 1, { shiftKey: true });
  assert.deepEqual(chosen(stale), keys.slice(1, 3));
  assert.equal(stale.anchor, keys[1]);
});

test('Ctrl/Meta plus Shift arrows retain disjoint selected rows', () => {
  for (const modifier of ['ctrlKey', 'metaKey']) {
    const result = moveBinSelection(keys, new Set([keys[0], keys[2]]), keys[2], keys[2], 1, { shiftKey: true, [modifier]: true });
    assert.deepEqual(chosen(result), [keys[0], keys[2], keys[3]]);
  }
});
