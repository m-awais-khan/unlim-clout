import test from 'node:test';
import assert from 'node:assert/strict';
import { fileClipboardShortcut, pasteFileClipboard } from '../src/utils/fileClipboard.js';

for (const modifier of ['ctrlKey', 'metaKey']) {
  for (const [key, operation] of [['c', 'copy'], ['x', 'cut'], ['v', 'paste']]) {
    test(`${modifier} + ${key} resolves to ${operation}`, () => {
      assert.equal(fileClipboardShortcut({ key, [modifier]: true }, true, true), operation);
      assert.equal(fileClipboardShortcut({ key: key.toUpperCase(), [modifier]: true }, true, true), operation);
    });
  }
}

test('plain keys, modified alternatives, and unavailable actions stay untouched', () => {
  for (const key of ['c', 'x', 'v']) {
    assert.equal(fileClipboardShortcut({ key }, true, true), null);
    assert.equal(fileClipboardShortcut({ key, ctrlKey: true, altKey: true }, true, true), null);
    assert.equal(fileClipboardShortcut({ key, ctrlKey: true, shiftKey: true }, true, true), null);
    assert.equal(fileClipboardShortcut({ key, ctrlKey: true }, false, false), null);
  }
});

const entry = (id, type = 'file', operation = 'copy') => ({ type, item: { id }, operation });

test('copy paste uses destination copy endpoint, retains clipboard, and permits repeated paste', async () => {
  const entries = [entry(1), entry(2)];
  const calls = [];
  const api = { post: async (...args) => calls.push(args), put: () => assert.fail('Copy must not move') };
  for (const destination of [42, null]) {
    assert.deepEqual(await pasteFileClipboard(entries, destination, api, '/api'), { successCount: 2, failures: [], firstError: '' });
  }
  assert.deepEqual(calls, [
    ['/api/files/1/copy', { new_folder_id: 42 }], ['/api/files/2/copy', { new_folder_id: 42 }],
    ['/api/files/1/copy', { new_folder_id: null }], ['/api/files/2/copy', { new_folder_id: null }],
  ]);
  assert.deepEqual(entries, [entry(1), entry(2)]);
});

test('cut paste moves both files and folders', async () => {
  const calls = [];
  const api = { put: async (...args) => calls.push(args), post: () => assert.fail('Cut must not copy') };
  const outcome = await pasteFileClipboard([entry(3, 'file', 'cut'), entry(4, 'folder', 'cut')], null, api, '/api');
  assert.equal(outcome.successCount, 2);
  assert.deepEqual(calls, [['/api/files/3/move', { new_folder_id: null }], ['/api/folders/4/move', { new_folder_id: null }]]);
});

test('mixed file and folder copying routes each type without moving the originals', async () => {
  const entries = [entry(3), entry(4, 'folder')];
  const calls = [];
  const api = { post: async (...args) => calls.push(args), put: () => assert.fail('Copy must not move') };
  assert.equal((await pasteFileClipboard(entries, 10, api, '/api')).successCount, 2);
  assert.equal((await pasteFileClipboard(entries, null, api, '/api')).successCount, 2);
  assert.deepEqual(calls, [
    ['/api/files/3/copy', { new_folder_id: 10 }], ['/api/folders/4/copy', { new_folder_id: 10 }],
    ['/api/files/3/copy', { new_folder_id: null }], ['/api/folders/4/copy', { new_folder_id: null }],
  ]);
  assert.equal(entries.length, 2);
});

test('a rejected folder copy reports the failure while allowing other selected items to finish', async () => {
  const entries = [entry(1, 'folder'), entry(2)];
  const api = { post: async (path) => {
    if (path.includes('/folders/')) throw { response: { data: { detail: 'Cannot copy a folder into itself or its descendants.' } } };
  } };
  const result = await pasteFileClipboard(entries, 1, api, '/api');
  assert.equal(result.successCount, 1);
  assert.deepEqual(result.failures, [entries[0]]);
  assert.match(result.firstError, /descendants/);
});

test('partial failure waits for all items and returns only failed cuts for retry', async () => {
  const entries = [entry(1, 'file', 'cut'), entry(2, 'file', 'cut'), entry(3, 'folder', 'cut')];
  const calls = [];
  let active = 0;
  const api = { put: async (path) => {
    assert.equal(active++, 0, 'Do not overlap item requests');
    await new Promise(resolve => setImmediate(resolve));
    calls.push(path);
    active--;
    if (path.includes('/2/')) throw { response: { data: { detail: 'Name conflict' } } };
  } };
  assert.deepEqual(await pasteFileClipboard(entries, 8, api, '/api'), { successCount: 2, failures: [entries[1]], firstError: 'Name conflict' });
  assert.equal(calls.length, 3);
});

test('network errors produce a useful failure and do not count as success', async () => {
  const entries = [entry(1)];
  const result = await pasteFileClipboard(entries, null, { post: async () => { throw new Error('Network Error'); } }, '/api');
  assert.equal(result.successCount, 0);
  assert.deepEqual(result.failures, entries);
  assert.match(result.firstError, /try again/);
});
