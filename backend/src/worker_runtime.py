"""Discover only this catalog's Docker worker; never assume a host port."""
import hashlib
import json
import os
import subprocess
import sys
import threading


class WorkerUnavailable(RuntimeError):
    pass


class WorkerRuntime:
    def __init__(self, catalog_path):
        self.owner = hashlib.sha256(os.path.normcase(os.path.abspath(catalog_path)).encode()).hexdigest()[:20]
        self.name = f"clout_worker_{self.owner}"
        self.label = "com.unlimclout.catalog"
        self.last_url = None
        self.lock = threading.RLock()

    def command(self, *args, timeout=15):
        try:
            return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout,
                                  creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise WorkerUnavailable("Docker is unavailable. Start Docker Desktop and try again.") from exc

    def inspect(self):
        result = self.command("container", "inspect", self.name, timeout=5)
        if result.returncode:
            self.last_url = None
            if "No such" in result.stderr:
                return None
            raise WorkerUnavailable("Cannot inspect the Unlim Clout worker. Check Docker Desktop.")
        try:
            info = json.loads(result.stdout)[0]
            if info.get("Config", {}).get("Labels", {}).get(self.label) != self.owner:
                raise WorkerUnavailable("A container with this name belongs to another application. It was not changed.")
            if not info.get("Id"):
                raise ValueError("Missing container ID")
            return info
        except (ValueError, IndexError, TypeError) as exc:
            raise WorkerUnavailable("Docker returned invalid worker information.") from exc

    def url_from_info(self, info):
        self.last_url = None
        if not info or not info.get("State", {}).get("Running"):
            raise WorkerUnavailable("Connect Google Drive first; its worker is not running.")
        ports = info.get("NetworkSettings", {}).get("Ports", {}).get("8001/tcp") or []
        for binding in ports:
            if binding.get("HostIp") == "127.0.0.1":
                try:
                    port = int(binding["HostPort"])
                    if 1 <= port <= 65535:
                        self.last_url = f"http://127.0.0.1:{port}"
                        return self.last_url
                except (ValueError, TypeError, KeyError):
                    pass
        raise WorkerUnavailable("Worker has no valid local port. Check its Docker configuration.")

    def url(self):
        with self.lock:
            return self.url_from_info(self.inspect())

    def running(self):
        try:
            self.url()
            return True
        except WorkerUnavailable:
            return False

    def start(self):
        with self.lock:
            info = self.inspect()
            if info:
                if not info.get("State", {}).get("Running"):
                    result = self.command("start", info["Id"])
                    if result.returncode:
                        raise WorkerUnavailable("Could not start the existing worker. Check Docker; no other container was changed.")
            else:
                result = self.command("run", "-d", "--name", self.name,
                                      "--label", f"{self.label}={self.owner}",
                                      "-p", "127.0.0.1::8001",
                                      "-v", f"clout_colab_config_{self.owner}:/root/.config/colab-cli",
                                      "-v", f"clout_worker_data_{self.owner}:/app/data",
                                      "unlimclout-clout-colab-worker", timeout=30)
                if result.returncode:
                    raise WorkerUnavailable("Could not create the worker. Check Docker and build the worker image first.")
            return self.url()

    def stop(self, before_stop=None):
        with self.lock:
            info = self.inspect()
            if not info:
                return
            if info.get("State", {}).get("Running"):
                if before_stop:
                    before_stop(self.url_from_info(info))
                result = self.command("stop", info["Id"], timeout=20)
                if result.returncode:
                    raise WorkerUnavailable("Docker could not stop the Unlim Clout worker. Try again.")
            self.last_url = None
