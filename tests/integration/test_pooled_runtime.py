"""Real pooled runtime: real LangGraph agent + MiniLM + MCP subprocesses behind worker slots.

Slow (loads MiniLM and the retrieval index). Proves resource reuse across jobs, isolation across
sessions and clean shutdown with the production wiring (not the scripted agent).
"""
import json
import os
import shutil
from pathlib import Path

import psutil
import pytest
from fastapi.testclient import TestClient

from talentscout.api.app import create_app
from talentscout.application.settings import AppSettings
from tests.integration.conftest import ALICE, BOB, TOKENS, key, wait_for

ROOT = Path(__file__).resolve().parents[2]
HF = Path.home() / ".cache/huggingface/hub/models--sentence-transformers--all-MiniLM-L6-v2"
BRIEFS = {b["id"]: b["text"] for b in json.loads((ROOT / "data/briefs.json").read_text())}
pytestmark = [pytest.mark.slow,
              pytest.mark.skipif(not HF.exists() or not (ROOT / "outputs/retrieval_index/CURRENT").exists(),
                                 reason="needs cached MiniLM and built retrieval index")]


def mcp_children():
    me = psutil.Process(os.getpid())
    return [p for p in me.children(recursive=True) if "talentscout.mcp_tools" in " ".join(p.cmdline())]


def settings(tmp_path, **kw):
    # These tests assert resource reuse/isolation on a brief the frozen V1 baseline qualifies in deterministic mode;
    # the V2 runtime is covered by tests/integration/test_v2_runtime_e2e.py.
    kw.setdefault("assessment_engine", "v1")
    profiles = tmp_path / "profiles.json"
    shutil.copy(ROOT / "data/profiles.json", profiles)
    return AppSettings(database_url=f"sqlite:///{tmp_path}/ts.db", recruiter_tokens=TOKENS,
                       profiles_path=profiles, poll_interval_seconds=0.05, sweep_interval_seconds=0.5,
                       job_lease_seconds=10, mcp_timeout_seconds=30, resource_start_timeout_seconds=120, **kw)


def run_session(client, brief_id, headers=ALICE):
    s = client.post("/api/v1/sessions", json={"brief_text": BRIEFS[brief_id]}, headers={**headers, **key()}).json()
    r = client.post(f"/api/v1/sessions/{s['id']}/executions", json={}, headers={**headers, **key()})
    assert r.status_code == 202, r.text
    def settled():
        v = client.get(f"/api/v1/sessions/{s['id']}", headers=headers).json()
        return v if v["state"] in {"AWAITING_SHORTLIST_APPROVAL", "FAILED"} else None
    view = wait_for(settled, timeout=180, interval=0.2)
    assert view["state"] == "AWAITING_SHORTLIST_APPROVAL", view
    proposal = client.get(f"/api/v1/sessions/{s['id']}/proposals/{view['active_proposal_id']}",
                          headers=headers).json()
    execution = client.get(f"/api/v1/sessions/{s['id']}/executions/{view['current_execution_id']}",
                           headers=headers).json()
    return {"sid": s["id"], "proposal": proposal, "execution": execution,
            "qualified": [(c["profile_id"], c["score"], c["rank"]) for c in proposal["candidates"]
                          if c["category"] == "QUALIFIED"]}


def wait_ready(client):
    wait_for(lambda: client.get("/health/ready").status_code == 200, timeout=180, interval=0.5,
             message="resources ready")


def test_resources_are_reused_across_jobs_and_sessions_are_isolated(tmp_path):
    with TestClient(create_app(settings(tmp_path, worker_count=1))) as client:
        wait_ready(client)
        container = client.app.state.container
        slot = container.resources.slot(0)
        pid = slot.mcp.pid
        assert pid and len(mcp_children()) == 2  # one search MCP (the slot) + one persistence MCP
        a1 = run_session(client, "B003")
        b = run_session(client, "B004")
        a2 = run_session(client, "B003")  # same brief as a1, after an unrelated session in between
        # reuse: the SAME process served every job; assessment machinery was reused, not rebuilt
        assert slot.mcp.pid == pid and slot.mcp.starts == 1 and slot.mcp.restarts == 0
        assert slot.jobs_run == 3 and slot.assessment.reuse_count == 3
        assert len(mcp_children()) == 2
        # isolation: nothing from session B leaked into the rerun of A (same candidates, same scores)
        assert a1["qualified"] == a2["qualified"] and a1["qualified"]
        assert a1["qualified"] != b["qualified"]
        # budgets are per execution: each execution counts its own single search, not a running total
        assert a1["execution"]["usage"]["search_calls"] == a2["execution"]["usage"]["search_calls"]
        # recruiter isolation holds on a shared slot
        assert client.get(f"/api/v1/sessions/{a1['sid']}", headers=BOB).status_code == 404
        health = client.get("/health/resources", headers=ALICE).json()
        assert health["resources"]["status"] == "ok" and health["resources"]["slots"][0]["jobs_run"] == 3
    assert wait_for(lambda: not mcp_children(), timeout=20, message="MCP processes stopped on shutdown")


def test_killed_search_mcp_is_replaced_and_the_job_still_completes(tmp_path):
    import signal
    with TestClient(create_app(settings(tmp_path, worker_count=1))) as client:
        wait_ready(client)
        slot = client.app.state.container.resources.slot(0)
        first = run_session(client, "B003")
        old_pid = slot.mcp.pid
        os.kill(old_pid, signal.SIGKILL)
        second = run_session(client, "B003")  # MCP died between jobs: replaced transparently
        assert slot.mcp.pid != old_pid and slot.mcp.restarts >= 1
        assert second["qualified"] == first["qualified"]
        assert second["execution"]["status"] == "SUCCEEDED" and second["execution"]["job"]["attempt"] == 1


def test_two_workers_run_concurrently_on_separate_resources_without_crosstalk(tmp_path):
    with TestClient(create_app(settings(tmp_path, worker_count=2))) as client:
        wait_ready(client)
        slots = client.app.state.container.resources.slots
        assert slots[0].mcp.pid != slots[1].mcp.pid
        solo = run_session(client, "B003")
        sessions = [client.post("/api/v1/sessions", json={"brief_text": BRIEFS[b]},
                                headers={**ALICE, **key()}).json()["id"] for b in ("B003", "B004", "B003", "B001")]
        for sid in sessions:
            assert client.post(f"/api/v1/sessions/{sid}/executions", json={},
                               headers={**ALICE, **key()}).status_code == 202
        for sid in sessions:
            wait_for(lambda sid=sid: client.get(f"/api/v1/sessions/{sid}", headers=ALICE).json()["state"]
                     == "AWAITING_SHORTLIST_APPROVAL", timeout=180, interval=0.2)
        got = []
        for sid in (sessions[0], sessions[2]):
            view = client.get(f"/api/v1/sessions/{sid}", headers=ALICE).json()
            p = client.get(f"/api/v1/sessions/{sid}/proposals/{view['active_proposal_id']}", headers=ALICE).json()
            got.append([(c["profile_id"], c["score"], c["rank"]) for c in p["candidates"]
                        if c["category"] == "QUALIFIED"])
        assert got[0] == got[1] == solo["qualified"]  # concurrent runs match the isolated run exactly
        assert client.app.state.container.executor.stats()["peak_active"] <= 2
