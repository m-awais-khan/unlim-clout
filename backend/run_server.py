import sys
import os
import logging
import argparse
import json
import secrets
import socket
from pathlib import Path

# If running as a PyInstaller frozen bundle or standalone
if getattr(sys, "frozen", False):
    # Set default data dir in AppData if not specified
    if not os.environ.get("UNLIM_CLOUT_DATA_DIR"):
        app_data_root = os.environ.get("APPDATA") or os.path.expanduser("~")
        clout_dir = os.path.join(app_data_root, "UnlimClout")
        os.makedirs(clout_dir, exist_ok=True)
        os.environ["UNLIM_CLOUT_DATA_DIR"] = clout_dir

    # Keep existing user settings/env files; never seed credentials from a build.
    os.makedirs(os.environ["UNLIM_CLOUT_DATA_DIR"], exist_ok=True)

    # Ensure backend.log is written in the user's AppData directory
    log_dir = os.environ["UNLIM_CLOUT_DATA_DIR"]
    log_file = os.path.join(log_dir, "backend.log")
    logging.basicConfig(
        filename=log_file,
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

# Add directory to path
base_dir = os.path.dirname(os.path.abspath(__file__))
if base_dir not in sys.path:
    sys.path.insert(0, base_dir)

import uvicorn

def main():
    parser = argparse.ArgumentParser(description="Unlim Clout Backend Server")
    parser.add_argument("--host", type=str, default="127.0.0.1", help="Host interface to bind")
    parser.add_argument("--port", type=int, default=8000, help="Port to listen on")
    parser.add_argument("--log-level", type=str, default="info", help="Uvicorn log level")
    parser.add_argument("--runtime-file", help="Private startup handshake file for the owning launcher")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("Port must be between 0 and 65535 (0 selects an available port).")
    if args.runtime_file and args.host != "127.0.0.1":
        parser.error("Managed backend must bind to 127.0.0.1.")

    # Keep the socket open from allocation through serving: no probe/rebind race.
    sock = socket.socket(socket.AF_INET6 if ":" in args.host else socket.AF_INET, socket.SOCK_STREAM)
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    try:
        sock.bind((args.host, args.port))
    except OSError:
        sock.close()
        parser.exit(1, f"Cannot listen on {args.host}:{args.port}. Choose another port or use --port 0. No other process was stopped.\n")

    runtime_path = Path(args.runtime_file) if args.runtime_file else None
    token = secrets.token_urlsafe(32) if runtime_path else ""
    catalog_lock = None
    if runtime_path:
        from src.instance_lock import acquire_catalog_lock
        try:
            catalog_lock = acquire_catalog_lock(os.environ.get("UNLIM_CLOUT_DATA_DIR") or base_dir)
        except RuntimeError as exc:
            sock.close()
            parser.exit(1, str(exc) + "\n")
    from src.main import app
    app.state.launch_token = token
    runtime = {"apiBase": f"http://127.0.0.1:{sock.getsockname()[1]}/api", "token": token}

    class ManagedServer(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets=sockets)
            if self.started and runtime_path:
                temporary = runtime_path.with_suffix(".tmp")
                with open(temporary, "w", encoding="utf-8") as stream:
                    os.chmod(temporary, 0o600)
                    json.dump(runtime, stream)
                os.replace(temporary, runtime_path)

    try:
        # Windowed PyInstaller apps have no stdout/stderr. Keep the file handler
        # above instead of Uvicorn's console formatter (which calls isatty()).
        logging_options = {"log_config": None} if getattr(sys, "frozen", False) else {}
        server = ManagedServer(uvicorn.Config(app, log_level=args.log_level, access_log=False, **logging_options))
        server.run(sockets=[sock])
        if not server.started:
            raise SystemExit(1)
    finally:
        sock.close()
        if catalog_lock:
            catalog_lock.close()
        if runtime_path:
            runtime_path.unlink(missing_ok=True)

if __name__ == "__main__":
    main()
