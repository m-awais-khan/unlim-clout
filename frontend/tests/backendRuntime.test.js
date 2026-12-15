import test from 'node:test';
import assert from 'node:assert/strict';
import { validateRuntime, verifyBackend, authenticatedDownloadUrl } from '../src/utils/backendRuntime.js';

test('accepts an assigned loopback port and rejects remote/ambiguous addresses', () => {
  assert.equal(validateRuntime({ apiBase: 'http://127.0.0.1:49153/api', token: 'session' }).apiBase, 'http://127.0.0.1:49153/api');
  for (const apiBase of ['https://example.com/api', 'http://127.0.0.1.evil/api', 'http://user@localhost:80/api', 'http://localhost:80/api?x=1', 'http://localhost/api/other']) {
    assert.throws(() => validateRuntime({ apiBase, token: '' }));
  }
});

test('verifies identity with the launch token before permitting use', async () => {
  const runtime = { apiBase: 'http://127.0.0.1:49153/api', token: 'session' };
  const result = await verifyBackend(runtime, async (url, options) => {
    assert.equal(url, `${runtime.apiBase}/health`);
    assert.equal(options.headers['X-Unlim-Clout-Token'], 'session');
    assert.equal(options.cache, 'no-store');
    return { ok: true, json: async () => ({ app: 'unlim-clout' }) };
  });
  assert.deepEqual(result, runtime);
});

test('wrong service or rejected token fails closed', async () => {
  const runtime = { apiBase: 'http://127.0.0.1:49153/api', token: 'session' };
  await assert.rejects(verifyBackend(runtime, async () => ({ ok: true, json: async () => ({ app: 'different-app' }) })));
  await assert.rejects(verifyBackend(runtime, async () => ({ ok: false })));
});

test('native downloads preserve the correct backend and session', () => {
  const url = new URL(authenticatedDownloadUrl('http://127.0.0.1:49153/api', 'session', 'download/id'));
  assert.equal(url.port, '49153');
  assert.equal(url.pathname, '/api/download/file/download%2Fid');
  assert.equal(url.searchParams.get('launch_token'), 'session');
  assert.equal(new URL(authenticatedDownloadUrl('http://localhost:8000/api', '', 'id')).search, '');
});
