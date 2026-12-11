import shutil
import time
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from talentscout.api.app import create_app
from talentscout.application.agent_factory import make_save_client_factory
from talentscout.application.settings import AppSettings
from tests.integration.fakes import Script, scripted_factory

ROOT = Path(__file__).resolve().parents[2]
ALICE = {"Authorization": "Bearer alice-token-0123456789"}
BOB = {"Authorization": "Bearer bob-token-0123456789"}
TOKENS = {"alice-token-0123456789": "alice@example.test", "bob-token-0123456789": "bob@example.test"}


def key() -> dict:
    return {"Idempotency-Key": "k-" + uuid.uuid4().hex}


def wait_for(predicate, timeout=20.0, interval=0.05, message="condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    raise AssertionError(f"timed out waiting for {message}")


class Env:
    def __init__(self, tmp_path: Path, **overrides):
        self.tmp = tmp_path
        self.profiles = tmp_path / "profiles.json"
        shutil.copy(ROOT / "data/profiles.json", self.profiles)
        self.settings = AppSettings(
            database_url=f"sqlite:///{tmp_path}/ts.db", recruiter_tokens=TOKENS,
            profiles_path=self.profiles, poll_interval_seconds=0.05, sweep_interval_seconds=0.2,
            worker_count=overrides.pop("worker_count", 2),
            job_lease_seconds=overrides.pop("job_lease_seconds", 5.0),
            save_retry_base_seconds=0.2, mcp_timeout_seconds=20, **overrides)
        self.script = Script()

    def app(self, **kwargs):
        kwargs.setdefault("agent_factory", scripted_factory(self.script))
        kwargs.setdefault("mcp_factory", make_save_client_factory(self.settings))
        return create_app(self.settings, **kwargs)

    # --- API helpers (client is a TestClient) ---
    @staticmethod
    def create_session(client, headers=ALICE, brief="Senior Python engineer with Kafka experience."):
        r = client.post("/api/v1/sessions", json={"brief_text": brief}, headers={**headers, **key()})
        assert r.status_code == 201, r.text
        return r.json()

    @staticmethod
    def start(client, sid, headers=ALICE, **body):
        r = client.post(f"/api/v1/sessions/{sid}/executions", json=body, headers={**headers, **key()})
        assert r.status_code == 202, r.text
        return r.json()

    @staticmethod
    def wait_session(client, sid, states, headers=ALICE, timeout=30):
        states = {states} if isinstance(states, str) else set(states)
        def current():
            view = client.get(f"/api/v1/sessions/{sid}", headers=headers).json()
            return view if view["state"] in states else None
        return wait_for(current, timeout=timeout, message=f"session in {states}")

    def to_proposal(self, client, headers=ALICE, brief="Senior Python engineer with Kafka experience."):
        session = self.create_session(client, headers, brief)
        self.start(client, session["id"], headers)
        session = self.wait_session(client, session["id"], "AWAITING_SHORTLIST_APPROVAL", headers)
        proposal = client.get(f"/api/v1/sessions/{session['id']}/proposals/{session['active_proposal_id']}",
                              headers=headers).json()
        return session, proposal

    @staticmethod
    def approve_body(proposal):
        return {"proposal_version": proposal["version"], "content_hash": proposal["content_hash"],
                "requirement_version": proposal["requirement_version"]}


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


@pytest.fixture
def client(env):
    with TestClient(env.app()) as c:
        yield c
