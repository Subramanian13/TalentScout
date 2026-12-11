"""Slice 5 demo 2: recruiter feedback and mandatory requirement-change approval over HTTP.

Execution mode: DETERMINISTIC (real LangGraph agent + real retrieval/assessment over MCP; no live LLM).

Run:  PYTHONPATH=.:src .venv/bin/python -m scripts.demo_slice5_feedback
"""
import json
import os
import shutil
import sys

from scripts.slice5_common import ROOT, Api, Server, Transcript

OUT = ROOT / os.environ.get("TALENTSCOUT_DEMO_OUT", "outputs/slice5_demo_feedback")  # Slice 8 reruns write to outputs/slice8/ (historical outputs are kept)
BRIEF = {b["id"]: b["text"] for b in json.loads((ROOT / "data/briefs.json").read_text())}["B003"]


def approve_body(p):
    return {"proposal_version": p["version"], "content_hash": p["content_hash"],
            "requirement_version": p["requirement_version"]}


def main() -> int:
    shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir(parents=True)
    server = Server(OUT / "demo.db", OUT / "server.log")
    api = Api(server)
    t = Transcript("Slice 5 feedback + mandatory requirement change (deterministic agent)")
    try:
        server.start()
        s = api.post("/api/v1/sessions", {"brief_text": BRIEF}).json()
        sid = s["id"]
        api.post(f"/api/v1/sessions/{sid}/executions", {"limits": {"max_search_calls": 6, "max_steps": 20}})
        s = api.wait(sid, {"AWAITING_SHORTLIST_APPROVAL"})
        p1 = api.get(f"/api/v1/sessions/{sid}/proposals/{s['active_proposal_id']}").json()
        ids1 = [c["profile_id"] for c in p1["candidates"] if c["category"] == "QUALIFIED"]
        reqs1 = api.get(f"/api/v1/sessions/{sid}/requirements").json()
        t.step("1. initial proposal", version=p1["version"], requirement_version=p1["requirement_version"],
               qualified=ids1, requirements=[(r["id"], r["text"], r["classification"])
                                             for r in reqs1[-1]["requirements"]])

        fb = api.post(f"/api/v1/sessions/{sid}/feedback",
                      {"text": "Prefer candidates with demonstrated production depth"})
        refine = fb.json()["execution"]
        t.step("2. preference feedback -> refinement execution (budget inherited, not reset)",
               http=fb.status_code, kind=refine["kind"], parent=refine["parent_execution_id"],
               inherited_usage=refine["usage"], limits=refine["limits"])
        s = api.wait(sid, {"AWAITING_SHORTLIST_APPROVAL"})
        p2 = api.get(f"/api/v1/sessions/{sid}/proposals/{s['active_proposal_id']}").json()
        old = api.get(f"/api/v1/sessions/{sid}/proposals/{p1['id']}").json()
        done = api.get(f"/api/v1/sessions/{sid}/executions/{refine['id']}").json()
        t.step("2b. refinement finished", new_proposal_version=p2["version"], old_proposal_status=old["status"],
               usage_after=done["usage"], stop_reason=done["stop_reason"],
               qualified=[c["profile_id"] for c in p2["candidates"] if c["category"] == "QUALIFIED"])

        fb = api.post(f"/api/v1/sessions/{sid}/feedback", {"text": "Make Apache Iceberg mandatory"})
        change = fb.json()["change"]
        t.step("3. mandatory change proposed; NOT applied; recruiter approval required", http=fb.status_code,
               operation=change["operation"], effect=change["effect"],
               session_state=api.get(f"/api/v1/sessions/{sid}").json()["state"],
               requirement_versions=[v["version"] for v in api.get(f"/api/v1/sessions/{sid}/requirements").json()])
        blocked = api.post(f"/api/v1/sessions/{sid}/proposals/{p2['id']}/approve", approve_body(p2))
        t.step("3b. shortlist approval is blocked while a requirement change is pending",
               http=blocked.status_code, error=blocked.json()["error"]["code"])
        rej = api.post(f"/api/v1/sessions/{sid}/requirement-changes/{change['id']}/reject")
        after = api.get(f"/api/v1/sessions/{sid}").json()
        t.step("4. recruiter REJECTS the change: version unchanged, proposal still current",
               http=rej.status_code, state=after["state"], requirement_version=after["requirement_version"])

        fb = api.post(f"/api/v1/sessions/{sid}/feedback", {"text": "Make Apache Iceberg mandatory"})
        change = fb.json()["change"]
        approved = api.post(f"/api/v1/sessions/{sid}/requirement-changes/{change['id']}/approve")
        t.step("5. recruiter APPROVES a second identical proposal", http=approved.status_code,
               resulting_version=approved.json()["change"]["resulting_version"],
               reassessment_execution=approved.json()["execution"]["id"])
        s = api.wait(sid, {"AWAITING_SHORTLIST_APPROVAL", "FAILED"})
        p3 = api.get(f"/api/v1/sessions/{sid}/proposals/{s['active_proposal_id']}").json()
        ids3 = [c["profile_id"] for c in p3["candidates"] if c["category"] == "QUALIFIED"]
        stale = api.get(f"/api/v1/sessions/{sid}/proposals/{p2['id']}").json()
        versions = api.get(f"/api/v1/sessions/{sid}/requirements").json()
        t.step("6. new requirement version created; old proposal invalidated; candidates reassessed",
               requirement_versions=[(v["version"], v["source"]) for v in versions],
               iceberg_classification={v["version"]: next(r["classification"] for r in v["requirements"]
                                                         if "iceberg" in r["text"].lower())
                                       for v in versions},
               old_proposal_status=stale["status"], new_proposal=(p3["version"], p3["requirement_version"]),
               qualified_before=len(ids1), qualified_after=len(ids3), summary=p3["summary"])
        late = api.post(f"/api/v1/sessions/{sid}/proposals/{p2['id']}/approve", approve_body(p2))
        t.step("7. approving the invalidated proposal is rejected as stale", http=late.status_code,
               error=late.json()["error"]["message"])
        if ids3:
            ok = api.post(f"/api/v1/sessions/{sid}/proposals/{p3['id']}/approve", approve_body(p3))
            t.step("8. approve the new proposal; saved through MCP", http=ok.status_code,
                   save_status=ok.json()["save_status"], requirement_version=ok.json()["requirement_version"])
        traces = api.get(f"/api/v1/sessions/{sid}/traces?limit=200").json()["items"]
        t.step("9. audit trail", event_types=sorted({x["event_type"] for x in traces}),
               requirement_events=[x["summary"] for x in traces if x["event_type"].startswith("REQUIREMENT")])
        t.save(OUT / "transcript.json", mode="deterministic (no live LLM)")
        return 0
    finally:
        server.stop()


if __name__ == "__main__":
    sys.exit(main())
