import test from 'node:test';
import assert from 'node:assert/strict';
import { performBinBatch } from '../src/utils/binOperations.js';

const targets = [1, 2, 3].map(id => ({ type: 'file', id, name: `Test ${id}` }));
const options = (api, overrides = {}) => ({ api, apiBase: '/api', controller: new AbortController(), isOnline: () => true, ...overrides });

test('offline deletion dispatches nothing and reconnecting does not start the discarded batch', async () => {
  let online = false;
  const calls = [];
  const config = options({ delete: async url => calls.push(url) }, { isOnline: () => online });
  const result = await performBinBatch('delete', targets, config);
  assert.equal(result.succeeded, 0);
  assert.match(result.failures[0], /No automatic retry/);
  online = true;
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(calls, []);
});

test('aborting an in-flight delete prevents later items and does not resume on reconnection', async () => {
  const controller = new AbortController();
  let online = true;
  const calls = [];
  let started;
  const entered = new Promise(resolve => { started = resolve; });
  const api = { delete: (url, { signal }) => new Promise((resolve, reject) => {
    calls.push(url);
    signal.addEventListener('abort', () => reject(Object.assign(new Error('aborted'), { code: 'ERR_CANCELED' })), { once: true });
    started();
  }) };
  const pending = performBinBatch('delete', targets, options(api, { controller, isOnline: () => online }));
  await entered;
  online = false;
  controller.abort();
  const result = await pending;
  online = true;
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(calls, ['/api/bin/file/1']);
  assert.equal(result.succeeded, 0);
  assert.match(result.failures[0], /No automatic retry/);
});

test('a remote outage after one success stops the batch and reports partial completion', async () => {
  const calls = [];
  const api = { delete: async url => {
    calls.push(url);
    if (calls.length === 2) throw { response: { status: 503, data: { detail: "You're offline; confirm again." } } };
    return { data: {} };
  } };
  const result = await performBinBatch('delete', targets, options(api));
  assert.equal(result.succeeded, 1);
  assert.equal(calls.length, 2);
  assert.match(result.failures[0], /offline/);
});

test('request timeout stops deletion without advancing to the next item', async () => {
  let calls = 0;
  const config = options({ delete: async () => { calls++; throw { code: 'ECONNABORTED' }; } });
  const result = await performBinBatch('delete', targets, config);
  assert.equal(calls, 1);
  assert.equal(config.controller.signal.aborted, true);
  assert.match(result.failures[0], /timed out/);
});

test('offline restore remains available and fresh explicit deletion uses a new request', async () => {
  const calls = [];
  const api = { post: async url => { calls.push(url); return { data: { restored_to_root: true } }; },
    delete: async url => { calls.push(url); return { data: {} }; } };
  const restored = await performBinBatch('restore', targets, options(api, { isOnline: () => false }));
  assert.equal(restored.succeeded, 3);
  assert.equal(restored.restoredToRoot, 3);
  const deleted = await performBinBatch('delete', targets.slice(0, 1), options(api));
  assert.equal(deleted.succeeded, 1);
  assert.equal(calls.length, 4);
});
