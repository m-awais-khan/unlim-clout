// One owner starts the API and Vite, then passes Vite's actual URL to Tauri.
import { createServer } from 'vite';
import { spawn } from 'node:child_process';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const root = fileURLToPath(new URL('../../', import.meta.url));
const frontend = path.join(root, 'frontend');
const desktop = process.argv.includes('--desktop');
const requestedPort = process.argv.indexOf('--port');
const port = Number(requestedPort >= 0 ? process.argv[requestedPort + 1] : process.env.UNLIM_CLOUT_FRONTEND_PORT || 5273);
const apiPort = Number(process.env.UNLIM_CLOUT_BACKEND_PORT || 0);
if (![port, apiPort].every(p => Number.isInteger(p) && p >= 0 && p <= 65535)) {
  throw new Error('Ports must be integers between 0 and 65535.');
}
const directory = await mkdtemp(path.join(tmpdir(), 'unlim-clout-dev-'));
const runtimeFile = path.join(directory, 'runtime.json');
let api, vite, tauri, closing = false;

async function stopChild(child) {
  if (!child?.pid || child.exitCode !== null || child.signalCode !== null) return;
  if (process.platform === 'win32') {
    await new Promise(resolve => {
      const killer = spawn('taskkill', ['/F', '/T', '/PID', String(child.pid)], { windowsHide: true, stdio: 'ignore' });
      killer.once('exit', resolve);
      killer.once('error', resolve);
    });
  } else {
    child.kill('SIGTERM');
    await Promise.race([new Promise(resolve => child.once('exit', resolve)), new Promise(resolve => setTimeout(resolve, 3000))]);
    if (child.exitCode === null && child.signalCode === null) child.kill('SIGKILL');
  }
}
async function close(code = 0) {
  if (closing) return;
  closing = true;
  await stopChild(tauri);
  await vite?.close();
  await stopChild(api);
  await rm(directory, { recursive: true, force: true });
  process.exit(code);
}
for (const signal of ['SIGINT', 'SIGTERM']) process.on(signal, () => void close());
// An owning Node process can also close this launcher over its private IPC pipe.
if (process.send) {
  process.on('message', message => { if (message === 'shutdown') void close(); });
  process.on('disconnect', () => void close());
}

try {
  const python = process.env.UNLIM_CLOUT_PYTHON || path.join(root, 'backend', '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
  let launchError;
  api = spawn(python, [path.join(root, 'backend/run_server.py'), '--port', String(apiPort), '--runtime-file', runtimeFile], {
    cwd: root, env: process.env, windowsHide: true, stdio: ['ignore', 'inherit', 'inherit'],
  });
  api.once('error', error => { launchError = error; });
  api.once('exit', () => { if (vite && !closing) { console.error('Unlim Clout backend exited.'); void close(1); } });
  let runtime;
  for (let attempt = 0; attempt < 600; attempt++) {
    if (launchError || api.exitCode !== null || api.signalCode !== null) throw new Error('Backend did not start. Check the error above and your backend environment.');
    try { runtime = JSON.parse(await readFile(runtimeFile, 'utf8')); break; }
    catch (error) { if (error.code !== 'ENOENT') throw error; }
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  if (!runtime) throw new Error('Backend startup timed out.');
  vite = await createServer({
    root: frontend,
    configFile: path.join(frontend, 'vite.config.js'),
    // The desktop receives the actual listening URL, even after port fallback.
    server: { host: '127.0.0.1', port, strictPort: process.argv.includes('--strict-port') },
    plugins: [{
      name: 'unlim-clout-runtime',
      configureServer(server) {
        server.middlewares.use('/__unlim_runtime', (req, res) => {
          const origin = req.headers.origin;
          const expected = `http://${req.headers.host}`;
          const address = server.httpServer.address();
          const trustedHost = address && req.headers.host === `127.0.0.1:${address.port}`;
          if (!trustedHost || req.method !== 'GET' || (origin && origin !== expected) || req.headers['sec-fetch-site'] === 'cross-site') {
            res.writeHead(403).end(); return;
          }
          res.setHeader('Content-Type', 'application/json');
          res.setHeader('Cache-Control', 'no-store');
          res.end(JSON.stringify(runtime));
        });
      },
    }],
  });
  await vite.listen();
  const address = vite.httpServer.address();
  const url = `http://127.0.0.1:${address.port}`;
  console.log(`Unlim Clout: ${url}\nBackend: ${runtime.apiBase}`);
  if (process.send) process.send({ type: 'ready', url });
  if (desktop) {
    const config = JSON.stringify({ build: { devUrl: url, beforeDevCommand: '' } });
    tauri = spawn(process.execPath, [path.join(root, 'node_modules/@tauri-apps/cli/tauri.js'), 'dev', '--config', config], {
      cwd: root, windowsHide: true, stdio: 'inherit',
    });
    tauri.once('error', error => { console.error(error.message); void close(1); });
    tauri.once('exit', code => void close(code || 0));
  }
} catch (error) {
  console.error(error.message);
  await close(1);
}
