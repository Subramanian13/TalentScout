"""Slice 7: one LIVE-model agent execution through the real persistent HTTP job workflow, then recruiter
approval and MCP shortlist persistence. Never approves a proposal without qualified candidates.

Sends only synthetic TalentScout briefs/profiles to the configured provider (user-authorised).
Run:  PYTHONPATH=.:src HF_HUB_OFFLINE=1 .venv/bin/python -m scripts.slice7_live_http [--brief B003]
"""
import argparse
import json
import shutil
import sys
import time

from scripts.slice5_common import BOB, ROOT, Api, Server, Transcript

OUT = ROOT / "outputs/slice7/live_http"
BRIEFS = {b["id"]: b["text"] for b in json.loads((ROOT / "data/briefs.json").read_text())}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--brief", default="B003")
    parser.add_argument("--max-model-calls", type=int, default=24)
    args = parser.parse_args()
    shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir(parents=True)
    server = Server(OUT / "live.db", OUT / "server.log")
    api = Api(server)
    t = Transcript(f"Slice 7 LIVE execution over HTTP ({args.brief}); simulated recruiter responses labelled")
    try:
        server.start()
        s = api.post("/api/v1/sessions", {"brief_text": BRIEFS[args.brief], "title": f"live {args.brief}"}).json()
        t.step("1. create session", session_id=s["id"], brief_id=args.brief)
        started = time.monotonic()
        ex = api.post(f"/api/v1/sessions/{s['id']}/executions",
                      {"mode": "live", "limits": {"max_model_calls": args.max_model_calls,
                                                  "max_search_calls": 4,
                                                  "max_output_tokens": 15000, "max_input_tokens": 60000,
                                                  "max_seconds": 300}})
        t.step("2. start LIVE execution (HTTP 202)", http=ex.status_code, status=ex.json()["status"],
               mode=ex.json().get("mode"))
        exid = ex.json()["id"]
        state = api.wait(s["id"], {"AWAITING_CLARIFICATION", "AWAITING_SHORTLIST_APPROVAL", "FAILED"}, timeout=900)
        if state["state"] == "AWAITING_CLARIFICATION":
            view = api.get(f"/api/v1/sessions/{s['id']}/executions/{exid}").json()
            qs = view["clarification_questions"]
            t.step("2b. clarification requested", questions=[q["question"] for q in qs])
            api.post(f"/api/v1/sessions/{s['id']}/clarifications", {"answers": [
                {"question_id": qs[0]["id"], "answer": "SIMULATED recruiter response: no further constraints."}]})
            state = api.wait(s["id"], {"AWAITING_SHORTLIST_APPROVAL", "FAILED"}, timeout=900)
        view = api.get(f"/api/v1/sessions/{s['id']}/executions/{exid}").json()
        t.step("3. execution finished", state=state["state"], status=view["status"], steps=view["steps"],
               stop_reason=view["stop_reason"], usage=view["usage"],
               wall_seconds=round(time.monotonic() - started, 1))
        traces = api.get(f"/api/v1/sessions/{s['id']}/traces?limit=200&event_type=AGENT_STEP").json()["items"]
        t.step("4. agent trace (source = live_model vs deterministic policy)",
               steps=[{"action": x["action"], "source": (x["payload"].get("detail") or {}).get("source"),
                       "fallback": (x["payload"].get("detail") or {}).get("planner_fallback")}
                      for x in traces])
        if state["state"] != "AWAITING_SHORTLIST_APPROVAL":
            t.step("STOP: no proposal to approve", state=state["state"])
            t.save(OUT / "transcript.json", mode="live", result="no_proposal")
            return 1
        proposal = api.get(f"/api/v1/sessions/{s['id']}/proposals/{state['active_proposal_id']}").json()
        qualified = [c for c in proposal["candidates"] if c["category"] == "QUALIFIED"]
        t.step("5. proposal", proposal_id=proposal["id"], qualified=[c["profile_id"] for c in qualified],
               provisional=proposal["summary"]["provisional"],
               first_evidence=[{"requirement": r["requirement_id"], "status": r["status"],
                                "evidence": r["evidence"][:1]}
                               for r in (qualified[0]["requirement_assessments"][:3] if qualified else [])])
        isolated = api.get(f"/api/v1/sessions/{s['id']}", headers=BOB)
        t.step("5b. another recruiter cannot read the session", http=isolated.status_code)
        if not qualified:
            t.step("STOP: no QUALIFIED candidate; nothing is approved or saved (no provisional save)")
            t.save(OUT / "transcript.json", mode="live", result="no_qualified")
            return 1
        ok = api.post(f"/api/v1/sessions/{s['id']}/proposals/{proposal['id']}/approve",
                      {"proposal_version": proposal["version"], "content_hash": proposal["content_hash"],
                       "requirement_version": proposal["requirement_version"]},
                      key="slice7-live-approve-" + proposal["id"])
        a = ok.json()
        t.step("6. recruiter approval (the human step is performed by this script as the demo recruiter, "
               "SIMULATED)", http=ok.status_code, save_status=a.get("save_status"),
               shortlist_id=a.get("approved_shortlist_id"))
        results = api.get(f"/api/v1/sessions/{s['id']}/results").json()
        t.step("7. persisted shortlist (saved via MCP)", state=results["session_state"],
               candidates=[c["profile_id"] for c in results["approved_shortlists"][0]["candidates"]],
               saved_via=results["approved_shortlists"][0]["saved_via"])
        t.save(OUT / "transcript.json", mode="live_openai_compatible", result="approved_and_saved",
               model="from .env (gpt-5-mini)")
        return 0
    finally:
        server.stop()


if __name__ == "__main__":
    sys.exit(main())
