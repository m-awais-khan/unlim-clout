# Local startup and port isolation

## Development

From the repository root, use:

```powershell
rtk npm run dev
# Or, for the desktop development window:
rtk npm run tauri:dev
```

Install the root and frontend npm dependencies first. The launcher expects the
existing `backend/.venv` Python environment with the backend dependencies installed.
Set `UNLIM_CLOUT_PYTHON` to an absolute Python executable path to use another environment.

Both commands start a Python backend and Vite. The frontend prefers port 5273 and
automatically tries the next available port when necessary. The backend binds an
OS-assigned port on `127.0.0.1`. The actual frontend and API URLs are printed.
The desktop command passes Vite's actual listening URL to Tauri, so it cannot
accidentally open another project on the old default port.

Optional settings in the launching terminal:

```powershell
$env:UNLIM_CLOUT_FRONTEND_PORT = '5373' # preferred frontend port; 0 selects any free port
$env:UNLIM_CLOUT_BACKEND_PORT = '0'    # default; explicit occupied ports fail clearly
# Use a separate catalog if another Unlim Clout instance is already running:
$env:UNLIM_CLOUT_DATA_DIR = 'C:\path\to\separate\development-data'
rtk npm run dev
```

`npm run dev -- --port 0` is also supported. `--strict-port` requests an exact
frontend port and fails instead of falling forward. Direct `cargo tauri dev` or
`npm run tauri -- dev` intentionally gives guidance to use `npm run tauri:dev`:
a raw Tauri launch cannot safely infer a Vite fallback port. Production build
commands are unchanged.

The launcher owns its child processes and closes them on terminal shutdown.
Reloading or closing a browser tab does not shut down the backend. A managed
second backend for the same data folder fails with an already-running message;
it never kills the first instance. Different data folders can run concurrently.
If a launcher is forcibly killed rather than closed normally, an orphan backend
may require closing that exact process before reusing its data folder.

## Backend discovery and identity

The Python server binds and retains its socket, initializes the database, and
then writes a private readiness file containing its actual API URL and a random
per-launch token. It never probes a port, closes it, and later tries to rebind it.
Vite supplies the readiness data through a host/origin-checked, non-cacheable
local endpoint. The desktop release supplies it through a Tauri command.

Before rendering the file manager, the UI verifies `/api/health` with the token
and checks the application identity. Axios adds the token only to this API's
requests. Native download links carry it in the query string; the server accepts
query authentication only for the prepared-file download route. Other API calls
require the header. Tokens are not written into the frontend bundle or logs.

An unavailable or mismatched backend produces a visible startup error with Retry.
There is no silent fallback to `localhost:8000`. An explicitly configured
`VITE_API_BASE` remains supported for separately managed browser previews; its
application identity is checked, and it cannot override a managed launcher's URL.

## Telegram first connection

Keep the VPN connected where Telegram requires it, then click Retry once. The
backend allows up to **90 seconds** for bot login and channel resolution; repeated
Retry requests reuse that attempt. A new bot/session can take over 30 seconds
through a working VPN. The previous 15-second limit interrupted a real successful
36.45-second login on 24 October 2026.

The existing channel-discovery flow may send a temporary `Init Session` message
and then attempt to delete it. A saved bot token alone does not establish channel
access or prove file transfers work. An expired setup reports the 90-second
limit; it does not prove that Telegram's servers are unreachable.

Disconnect and graceful application shutdown cancel pending login before
cleanup. Partially initialized clients release their transport and SQLite session
storage without deleting saved credentials/session files. Source backend changes
require restarting the managed app; browser refresh alone does not reload Python.
The isolated test app was restarted on its existing ports for this fix.

Verification on 24 October 2026: **116 backend tests passed**, including eight
connection regressions. Read-only real bot identity/channel lookup and isolated
MTProto login passed. After the user authorized the temporary channel message,
live Retry, saved-session disconnect/reconnect and browser reload all passed in
the actual app and API, which were left connected. Temporary-message removal was
not independently established. The user subsequently verified one local Excel
file upload/download with matching SHA-256 on 25 October 2026 (START-07 and
TRANSFER-01). Broader file-type, multipart and Drive transfers remain pending. Current results
are tracked in `PENDING_VERIFICATION_CHECKLIST.md` under E10 and the Telegram
retest notes.

Manually running `backend/run_server.py` without `--runtime-file` preserves the
legacy standalone API behavior and defaults to port 8000. That mode has no launch
token and is not the supported managed desktop startup path.

## Installed desktop app

**8 November 2026:** fresh 0.1.1 Windows installers are available under
`dist-desktop/0.1.1`. Frozen startup with a disposable catalog passed, including
the no-console logging fix. See `desktop-build.md` for the correct installer,
build evidence and installed acceptance checks. Building does not install it.

Release builds use bundled frontend assets, so there is no frontend development
port. The desktop starts its adjacent bundled backend with `--port 0`, waits for
readiness, and passes the endpoint to the UI. Its cleanup retains and consumes
the specific child process handle; Windows cleanup targets that child's PID and
process tree. It does not kill by executable name. Build scripts likewise no
longer stop every process named `backend.exe`.

Both the desktop executable and backend must be rebuilt together to use this
handshake. Older installed binaries are not changed by editing the source.

## Drive worker

The app gives each catalog an owned, labelled Docker container. Docker publishes
internal port 8001 to an automatically assigned **loopback-only** host port.
The backend inspects the labelled container's actual port mapping before worker
requests and resolves it again after restart. It checks the worker service name
when reporting readiness. Start and stop use the verified container ID. A name
collision with an unowned container produces an error and leaves it untouched.

Old `clout_colab_worker` containers and authentication volumes are not deleted or
reconfigured. The new managed worker uses catalog-specific authentication and
data volumes, so Google Drive may require signing in again on first use. No
Google Drive or Telegram files are changed by this migration.

`docker compose -f docker-compose.worker.yml build` builds the expected worker
image. A manually started Compose worker is separate from the app-managed worker;
the app never adopts it by guessing its port. The Compose configuration also
uses an automatically assigned loopback port.

## Verification

Use disposable data; never point startup tests at the user's catalog.

```powershell
rtk proxy backend\.venv\Scripts\python.exe -u -m unittest discover -s backend/tests -v
rtk npm test --prefix frontend
rtk proxy node --test frontend/tests/devLauncher.integration.test.mjs
rtk npm run build --prefix frontend
rtk proxy cargo check --manifest-path src-tauri/Cargo.toml --offline
```

Coverage includes occupied ports, distinct launch tokens and catalogs, duplicate
data-folder rejection, native authenticated downloads, unrelated listeners
surviving cleanup, Docker ownership, and rediscovery of changed Docker mappings.
Docker lifecycle tests mock the Docker CLI; they do not authenticate live Drive
or Telegram accounts. A real browser check also verifies folder creation and
full page reload through an automatically assigned backend port.

Recorded on 18 October 2026: the full 82-test backend suite passed, followed by
five startup tests including one newly added frozen-data-directory regression.
All 17 frontend unit tests, the occupied-port launcher integration test, frontend
production build, targeted frontend lint, Rust `cargo check`, and diff whitespace
checks passed. Browser folder creation and full reload passed without console
warnings/errors. Docker Desktop's daemon was offline, so a live worker launch
was not tested. The installed desktop app/installer was not rebuilt or exercised.
