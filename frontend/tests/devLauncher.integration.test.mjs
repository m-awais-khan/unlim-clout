import test from 'node:test';
import assert from 'node:assert/strict';
import { fork } from 'node:child_process';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import net from 'node:net';
import http from 'node:http';
import path from 'node:path';
import { once } from 'node:events';
import { fileURLToPath } from 'node:url';

const script = fileURLToPath(new URL('../scripts/dev.mjs', import.meta.url));
const pause = ms => new Promise(resolve => setTimeout(resolve, ms).unref());

test('occupied frontend port falls forward; API is authenticated; shutdown leaves other listeners alive', { timeout: 90000 }, async () => {
  const directory = await mkdtemp(path.join(tmpdir(), 'clout-dev-test-'));
  const foreign = net.createServer(socket => socket.end('foreign project'));
  foreign.listen(0, '127.0.0.1');
  await once(foreign, 'listening');
  const occupiedPort = foreign.address().port;
  const child = fork(script, ['--port', String(occupiedPort)], {
    silent: true,
    env: { ...process.env, UNLIM_CLOUT_DATA_DIR: directory, PYTHON_DOTENV_DISABLED: '1', BOT_TOKEN: '', TARGET_CHAT_ID: '', UNLIM_CLOUT_BACKEND_PORT: '0' },
  });
  let output = '';
  for (const stream of [child.stdout, child.stderr]) stream.on('data', data => { output += data; });
  let apiBase;
  try {
    const ready = await new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error('Startup timed out: ' + output)), 60000);
      child.once('message', value => { clearTimeout(timer); resolve(value); });
      child.once('exit', () => { clearTimeout(timer); reject(new Error('Launcher exited: ' + output)); });
    });
    assert.equal(ready.type, 'ready');
    assert.notEqual(new URL(ready.url).port, String(occupiedPort));
    const response = await fetch(`${ready.url}/__unlim_runtime`);
    assert.equal(response.headers.get('cache-control'), 'no-store');
    const runtime = await response.json();
    apiBase = runtime.apiBase;
    assert.ok(runtime.token.length >= 32);
    assert.equal((await fetch(`${apiBase}/folders`)).status, 401);
    assert.equal((await fetch(`${apiBase}/health`, { headers: { 'X-Unlim-Clout-Token': 'wrong' } })).status, 401);
    const headers = { 'X-Unlim-Clout-Token': runtime.token, 'Content-Type': 'application/json' };
    assert.equal((await (await fetch(`${apiBase}/health`, { headers })).json()).app, 'unlim-clout');
    assert.equal((await fetch(`${apiBase}/folders`, { method: 'POST', headers, body: JSON.stringify({ name: 'isolated' }) })).status, 200);
    assert.equal((await (await fetch(`${apiBase}/folders`, { headers })).json()).folders[0].name, 'isolated');
    assert.equal((await fetch(`${ready.url}/__unlim_runtime`, { headers: { Origin: 'https://another-project.example' } })).status, 403);
    // Fetch normalizes Host; use an actual HTTP request to test a forged header.
    const forgedHostStatus = await new Promise((resolve, reject) => {
      http.get(`${ready.url}/__unlim_runtime`, { headers: { Host: 'another-project.example' } }, response => {
        response.resume(); resolve(response.statusCode);
      }).on('error', reject);
    });
    assert.equal(forgedHostStatus, 403);
    assert.equal((await fetch(ready.url)).status, 200);
    const exited = once(child, 'exit');
    child.send('shutdown');
    await exited;
    await assert.rejects(fetch(`${apiBase}/health`, { signal: AbortSignal.timeout(1000) }));
    const connection = net.createConnection(occupiedPort, '127.0.0.1');
    const [data] = await once(connection, 'data');
    assert.equal(data.toString(), 'foreign project');
    connection.destroy();
  } finally {
    if (child.exitCode === null && child.connected) {
      const exited = once(child, 'exit');
      child.send('shutdown');
      await Promise.race([exited, pause(10000)]);
    }
    foreign.close();
    await rm(directory, { recursive: true, force: true });
  }
});
