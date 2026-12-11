"""Helpers for the Slice 5 demonstrations: run the real server as a subprocess and call it over HTTP."""
import json
import os
import signal
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
TOKENS = {"demo-alice-token-7f3a9c": "alice@demo.test", "demo-bob-token-1d5e8b": "bob@demo.test"}
ALICE = {"Authorization": "Bearer demo-alice-token-7f3a9c"}
BOB = {"Authorization": "Bearer demo-bob-token-1d5e8b"}


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Server:
    """A real uvicorn process. ``kill()`` is SIGKILL (a crash); ``stop()`` is graceful."""

    def __init__(self, db_path: Path, log_path: Path, **env):
        self.db_path, self.log_path, self.extra = db_path, log_path, env
        self.proc: subprocess.Popen | None = None
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"

    def start(self, **env) -> "Server":
        full = {**os.environ, "PYTHONPATH": f"{ROOT}:{ROOT / 'src'}", "HF_HUB_OFFLINE": "1",
                "TRANSFORMERS_OFFLINE": "1", "TALENTSCOUT_DATABASE_URL": f"sqlite:///{self.db_path}",
                "TALENTSCOUT_RECRUITER_TOKENS": json.dumps(TOKENS),
                "TALENTSCOUT_SWEEP_INTERVAL_SECONDS": "1", "TALENTSCOUT_POLL_INTERVAL_SECONDS": "0.2",
                **{f"TALENTSCOUT_{k.upper()}": str(v) for k, v in {**self.extra, **env}.items()}}
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        with open(self.log_path, "ab") as log:
            self.proc = self._spawn(full, log)
        deadline = time.monotonic() + 60
        self._wait_ready(deadline)
        return self

    def _spawn(self, full, log):
        return subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "talentscout.api.main:app_factory", "--factory",
             "--host", "127.0.0.1", "--port", str(self.port), "--log-level", "warning"],
            cwd=ROOT, env=full, stdout=log, stderr=log)

    def _wait_ready(self, deadline: float) -> None:
        while time.monotonic() < deadline:
            try:
                if httpx.get(self.base + "/health/ready", timeout=2).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            if self.proc.poll() is not None:
                raise RuntimeError(f"server exited early; see {self.log_path}")
            time.sleep(0.3)
        raise RuntimeError("server did not become ready")

    def kill(self) -> None:
        if self.proc:
            self.proc.send_signal(signal.SIGKILL)
            self.proc.wait()
            self.proc = None

    def stop(self) -> None:
        if self.proc:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self.proc.kill()
            self.proc = None


class Api:
    def __init__(self, server: Server, headers=ALICE):
        self.server, self.headers = server, headers

    def call(self, method: str, path: str, body=None, *, key: str | None = None, headers=None):
        h = {**(headers or self.headers)}
        if method == "POST":
            h["Idempotency-Key"] = key or "demo-" + uuid.uuid4().hex
        r = httpx.request(method, self.server.base + path, json=body, headers=h, timeout=60)
        return r

    def get(self, path, **kw):
        return self.call("GET", path, **kw)

    def post(self, path, body=None, **kw):
        return self.call("POST", path, body if body is not None else {}, **kw)

    def wait(self, sid: str, states: set[str], timeout=240, poll=0.5):
        start = time.monotonic()
        while time.monotonic() - start < timeout:
            s = self.get(f"/api/v1/sessions/{sid}").json()
            if s["state"] in states:
                return s
            time.sleep(poll)
        raise TimeoutError(f"{sid} never reached {states}: {s['state']}")


class Transcript:
    def __init__(self, title: str):
        self.title, self.steps = title, []

    def step(self, name: str, **data):
        print(f"\n== {name}")
        for k, v in data.items():
            print(f"   {k}: {json.dumps(v, default=str)[:300] if not isinstance(v, str) else v[:300]}")
        self.steps.append({"step": name, **data})

    def save(self, path: Path, **extra):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"title": self.title, **extra, "steps": self.steps}, indent=2,
                                   default=str) + "\n")
        print(f"\nTranscript written to {path.relative_to(ROOT)}")
