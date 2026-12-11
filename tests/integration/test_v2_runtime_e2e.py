"""End-to-end V2 runtime through the real HTTP API, LangGraph agent and MCP servers (deterministic V2 mode, no network model).

Verifies: the default engine is V2; traces identify the assessment configuration actually used; no shortlist is
fabricated when the evidence supports no qualified candidate; human approval is required before MCP persistence."""
import json
from pathlib import Path

import pytest

from scripts.slice5_common import Api, Server

ROOT = Path(__file__).resolve().parents[2]
HF = Path.home() / ".cache/huggingface/hub/models--sentence-transformers--all-MiniLM-L6-v2"
BRIEFS = {b["id"]: b["text"] for b in json.loads((ROOT / "data/briefs.json").read_text())}
# A deliberately demanding brief (production depth, ownership) that deterministic V2 cannot satisfy from the data...
DEMANDING = BRIEFS["B003"]
# ...and a basic one whose mandatory requirements are plain skills, which a skills listing legitimately satisfies.
BASIC = "We need a data engineer based in Bengaluru. Must have Python and SQL."

pytestmark = [pytest.mark.slow,
              pytest.mark.skipif(not HF.exists() or not (ROOT / "outputs/retrieval_index/CURRENT").exists(),
                                 reason="needs cached MiniLM model and built retrieval index")]


@pytest.mark.parametrize("brief_name", ["demanding", "basic"])
def test_v2_default_runtime_http_mcp_traces_and_human_approval(tmp_path, brief_name):
    BRIEF = DEMANDING if brief_name == "demanding" else BASIC
    server = Server(tmp_path / "v2.db", tmp_path / "server.log")  # no engine override: the default must be V2
    api = Api(server)
    try:
        server.start()
        sid = api.post("/api/v1/sessions", {"brief_text": BRIEF}).json()["id"]
        ex = api.post(f"/api/v1/sessions/{sid}/executions", {}).json()
        state = api.wait(sid, {"AWAITING_SHORTLIST_APPROVAL", "AWAITING_REQUIREMENT_APPROVAL", "AWAITING_CLARIFICATION", "FAILED"}, timeout=300)
        assert state["state"] != "FAILED", state
        traces = api.get(f"/api/v1/sessions/{sid}/traces?limit=200").json()["items"]
        configs = [json.dumps(t).count("assessment-v2") for t in traces]
        text = json.dumps(traces)
        assert '"engine": "v2"' in text and '"mode": "deterministic"' in text, "traces must identify V2 and its mode"
        assert "config_fingerprint" in text and "candidate-evidence-v2" in text
        execution = api.get(f"/api/v1/sessions/{sid}/executions/{ex['id']}").json()
        assert execution["status"] == "SUCCEEDED"
        assert configs  # at least one trace was emitted
        if state["state"] == "AWAITING_SHORTLIST_APPROVAL":
            proposal = api.get(f"/api/v1/sessions/{sid}/proposals/{state['active_proposal_id']}").json()
            qualified = [c for c in proposal["candidates"] if c["category"] == "QUALIFIED"]
            # no fabricated qualification: every qualified candidate has every mandatory requirement MET with evidence
            for candidate in qualified:
                mandatory = [r for r in candidate["requirement_assessments"] if r["classification"] == "MANDATORY"]
                assert mandatory and all(r["status"] == "MET" and r["evidence"] for r in mandatory)
            if brief_name == "basic":
                assert qualified, "plain-skill mandatory requirements must be satisfiable by skill listings"
            # nothing is persisted before a human approves
            assert api.get(f"/api/v1/sessions/{sid}/results").json()["approved_shortlists"] == []
            body = {"proposal_version": proposal["version"], "content_hash": proposal["content_hash"],
                    "requirement_version": proposal["requirement_version"]}
            approved = api.post(f"/api/v1/sessions/{sid}/proposals/{proposal['id']}/approve", body)
            if not qualified:  # the evidence supports no qualified candidate: nothing may be fabricated or persisted
                assert approved.status_code == 422 and approved.json()["error"]["code"] == "nothing_to_approve"
                assert api.get(f"/api/v1/sessions/{sid}/results").json()["approved_shortlists"] == []
            else:
                assert approved.status_code == 200 and approved.json()["save_status"] == "SAVED"
                assert len(api.get(f"/api/v1/sessions/{sid}/results").json()["approved_shortlists"]) == 1
    finally:
        server.stop()
