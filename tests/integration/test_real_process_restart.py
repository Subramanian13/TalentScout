"""Real OS processes: uvicorn server + real LangGraph agent + MCP stdio + SIGKILL crash + restart.

Deterministic mode (no live LLM). Slow (~1-2 min): loads MiniLM in the server and MCP processes.
"""
import json
import time
from pathlib import Path

import pytest

from scripts.slice5_common import ALICE, Api, Server

ROOT = Path(__file__).resolve().parents[2]
HF = Path.home() / ".cache/huggingface/hub/models--sentence-transformers--all-MiniLM-L6-v2"
BRIEF = {b["id"]: b["text"] for b in json.loads((ROOT / "data/briefs.json").read_text())}["B003"]

pytestmark = [pytest.mark.slow,
              pytest.mark.skipif(not HF.exists() or not (ROOT / "outputs/retrieval_index/CURRENT").exists(),
                                 reason="needs cached MiniLM model and built retrieval index")]


def test_sigkill_mid_execution_then_restart_recovers_approves_and_persists(tmp_path):
    # Crash recovery is independent of the assessment engine. The frozen V1 baseline qualifies B003 candidates in
    # deterministic mode, which keeps this test about recovery (V2 deterministic is deliberately conservative and
    # qualifies none, which makes the agent keep searching; the V2 runtime has its own end-to-end test).
    server = Server(tmp_path / "real.db", tmp_path / "server.log", assessment_engine="v1")
    api = Api(server)
    try:
        server.start(debug_step_delay_seconds=2.0, job_lease_seconds=4)
        sid = api.post("/api/v1/sessions", {"brief_text": BRIEF}).json()["id"]
        ex = api.post(f"/api/v1/sessions/{sid}/executions", {}).json()
        assert ex["status"] == "QUEUED"
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:  # at least one checkpointed agent step, still running
            traces = api.get(f"/api/v1/sessions/{sid}/traces?event_type=AGENT_STEP").json()["items"]
            if traces and api.get(f"/api/v1/sessions/{sid}").json()["state"] == "RUNNING":
                break
            time.sleep(0.3)
        else:
            pytest.fail("execution never reached a checkpointed step")
        server.kill()  # SIGKILL: a genuine crash
        server.start(debug_step_delay_seconds=0, job_lease_seconds=4)
        state = api.wait(sid, {"AWAITING_SHORTLIST_APPROVAL", "FAILED"}, timeout=240)
        assert state["state"] == "AWAITING_SHORTLIST_APPROVAL", state
        execution = api.get(f"/api/v1/sessions/{sid}/executions/{ex['id']}").json()
        assert execution["status"] == "SUCCEEDED" and execution["job"]["attempt"] >= 2
        assert execution["usage"]["search_calls"] == 1  # the search was not repeated after recovery
        events = api.get(f"/api/v1/sessions/{sid}/traces?limit=200").json()["items"]
        assert any(e["event_type"] == "RECOVERY" for e in events)
        proposal = api.get(f"/api/v1/sessions/{sid}/proposals/{state['active_proposal_id']}").json()
        qualified = [c for c in proposal["candidates"] if c["category"] == "QUALIFIED"]
        assert qualified and all(c["requirement_assessments"][0]["evidence"] for c in qualified[:1])
        # approve + MCP save, then restart gracefully and verify the persisted result
        body = {"proposal_version": proposal["version"], "content_hash": proposal["content_hash"],
                "requirement_version": proposal["requirement_version"]}
        approved = api.post(f"/api/v1/sessions/{sid}/proposals/{proposal['id']}/approve", body)
        assert approved.status_code == 200 and approved.json()["save_status"] == "SAVED"
        before = api.get(f"/api/v1/sessions/{sid}/results").json()
        server.stop()
        server.start()
        after = api.get(f"/api/v1/sessions/{sid}/results").json()
        assert after["session_state"] == "COMPLETED"
        assert after["approved_shortlists"][0]["id"] == before["approved_shortlists"][0]["id"]
        assert api.get(f"/api/v1/sessions/{sid}", headers={"Authorization": "Bearer nope"}).status_code == 401
        assert ALICE  # tokens are the demo tokens configured by the helper
    finally:
        server.stop()
