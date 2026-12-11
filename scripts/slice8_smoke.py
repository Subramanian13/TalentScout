"""Slice 8 final smoke test of the V2.3.1 runtime through the real HTTP API + LangGraph agent + MCP shortlist persistence.

`--mode deterministic`: no credentials, no model call. `--mode live`: bounded live run (spend ceiling $0.05, synthetic data only).

Original description (Slice 7.4):


Run 1 (full workflow): brief with supportable candidates, live model; checks V2.2 semantic assessment in the trace, qualified /
provisional separation, explicit approval, MCP persistence, idempotent retry, session isolation.
Run 2 (budget enforcement): same brief with max_model_calls=2; the execution must stop inside the limit and must not produce an
approvable fabricated candidate.
A total provider-spend ceiling of $0.05 is enforced by checking each run's reported usage; run 2 is skipped if run 1 used > $0.025.
Only synthetic TalentScout data is sent to the provider. Never approves a proposal without qualified candidates."""
import shutil
import sys
import time

from scripts.slice5_common import BOB, ROOT, Api, Server, Transcript

MODE = "live" if "--mode=live" in sys.argv or ("--mode" in sys.argv and sys.argv[sys.argv.index("--mode") + 1] == "live") else "deterministic"
OUT = ROOT / f"outputs/slice8/smoke_{MODE}"
BRIEF = ("We need a data engineer based in Bengaluru with at least 3 years of experience. Must have Python and SQL, "
         "and must have run data pipelines in production.") if MODE == "live" else (
    "We need a data engineer based in Bengaluru. Must have Python and SQL.")
CAP = 0.05


def run(api: Api, t: Transcript, label: str, limits: dict, approve: bool) -> dict:
    s = api.post("/api/v1/sessions", {"brief_text": BRIEF, "title": label}).json()
    t.step(f"{label}: create session", session_id=s["id"])
    started = time.monotonic()
    ex = api.post(f"/api/v1/sessions/{s['id']}/executions", {"mode": MODE, "limits": limits})
    t.step(f"{label}: start execution", http=ex.status_code, mode=ex.json().get("mode"))
    exid = ex.json()["id"]
    state = api.wait(s["id"], {"AWAITING_CLARIFICATION", "AWAITING_SHORTLIST_APPROVAL", "FAILED", "COMPLETED", "NO_RESULTS"},
                     timeout=600)
    if state["state"] == "AWAITING_CLARIFICATION":
        qs = api.get(f"/api/v1/sessions/{s['id']}/executions/{exid}").json()["clarification_questions"]
        api.post(f"/api/v1/sessions/{s['id']}/clarifications", {"answers": [
            {"question_id": qs[0]["id"], "answer": "SIMULATED recruiter response: no further constraints."}]})
        state = api.wait(s["id"], {"AWAITING_SHORTLIST_APPROVAL", "FAILED", "COMPLETED", "NO_RESULTS"}, timeout=600)
    view = api.get(f"/api/v1/sessions/{s['id']}/executions/{exid}").json()
    t.step(f"{label}: execution finished", state=state["state"], status=view["status"], steps=view["steps"],
           stop_reason=view["stop_reason"], usage=view["usage"], wall_seconds=round(time.monotonic() - started, 1))
    traces = api.get(f"/api/v1/sessions/{s['id']}/traces?limit=200&event_type=AGENT_STEP").json()["items"]
    steps = [{"action": x["action"], "source": (x["payload"].get("detail") or {}).get("source")} for x in traces]
    cfg = next(((x["payload"].get("detail") or {}) for x in traces if x["action"] == "assess_new_candidates"), {})
    t.step(f"{label}: agent trace", steps=steps, assessment_config=cfg.get("assessment"),
           assessment_stats={k: v for k, v in (cfg.get("assessment_stats") or {}).items() if k != "verification"},
           verification={k: v for k, v in ((cfg.get("assessment_stats") or {}).get("verification") or {}).items() if k != "records"},
           verification_records=[{k: r[k] for k in ("profile_id", "unresolved", "proposed", "accepted", "rejected", "skipped")}
                                 for r in ((cfg.get("assessment_stats") or {}).get("verification") or {}).get("records", [])])
    return {"session": s, "state": state, "view": view, "cfg": cfg}


def main() -> int:
    shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir(parents=True)
    server = Server(OUT / "live.db", OUT / "server.log")
    api = Api(server)
    t = Transcript(f"Slice 8 final {MODE} smoke test of V2.3.1 over HTTP; simulated recruiter responses are labelled")
    code = 0
    try:
        server.start()
        r1 = run(api, t, "run1", {"max_model_calls": 30, "max_search_calls": 4, "max_output_tokens": 20000,
                                  "max_input_tokens": 80000, "max_seconds": 300}, True)
        s, state, view = r1["session"], r1["state"], r1["view"]
        spent = view["usage"]["estimated_cost_usd"]
        if state["state"] != "AWAITING_SHORTLIST_APPROVAL":
            t.step("STOP: no proposal to approve", state=state["state"])
            code = 1
        else:
            proposal = api.get(f"/api/v1/sessions/{s['id']}/proposals/{state['active_proposal_id']}").json()
            q = [c for c in proposal["candidates"] if c["category"] == "QUALIFIED"]
            pv = [c for c in proposal["candidates"] if c["category"] == "PROVISIONAL"]
            t.step("run1: proposal", qualified=[c["profile_id"] for c in q], provisional=[c["profile_id"] for c in pv],
                   qualified_all_mandatory_met=all(
                       all(r["status"] == "MET" for r in c["requirement_assessments"] if r.get("classification") == "MANDATORY")
                       for c in q),
                   provisional_have_unknown_mandatory=all(
                       any(r["status"] == "UNKNOWN" for r in c["requirement_assessments"] if r.get("classification") == "MANDATORY")
                       for c in pv))
            t.step("run1: session isolation", other_recruiter_http=api.get(f"/api/v1/sessions/{s['id']}", headers=BOB).status_code)
            if not q:
                t.step("STOP: no QUALIFIED candidate; nothing approved or saved")
                code = 1
            else:
                body = {"proposal_version": proposal["version"], "content_hash": proposal["content_hash"],
                        "requirement_version": proposal["requirement_version"]}
                key = "slice8-approve-" + proposal["id"]
                ok = api.post(f"/api/v1/sessions/{s['id']}/proposals/{proposal['id']}/approve", body, key=key)
                again = api.post(f"/api/v1/sessions/{s['id']}/proposals/{proposal['id']}/approve", body, key=key)
                t.step("run1: explicit approval (SIMULATED recruiter) and idempotent retry", http=ok.status_code,
                       save_status=ok.json().get("save_status"), shortlist_id=ok.json().get("approved_shortlist_id"),
                       retry_http=again.status_code, retry_same_shortlist=again.json().get("approved_shortlist_id")
                       == ok.json().get("approved_shortlist_id"))
                res = api.get(f"/api/v1/sessions/{s['id']}/results").json()
                t.step("run1: persisted shortlist", shortlists=len(res["approved_shortlists"]),
                       candidates=[c["profile_id"] for c in res["approved_shortlists"][0]["candidates"]],
                       saved_via=res["approved_shortlists"][0]["saved_via"])
        if spent <= CAP * 0.5:
            r2 = run(api, t, "run2-budget", {"max_model_calls": 2, "max_search_calls": 4, "max_output_tokens": 20000,
                                             "max_input_tokens": 80000, "max_seconds": 300}, False)
            u2 = r2["view"]["usage"]
            spent += u2["estimated_cost_usd"]
            t.step("run2-budget: enforcement", model_calls=u2["model_calls"], limit=2,
                   within_limit=u2["model_calls"] <= 2, state=r2["state"]["state"], stop_reason=r2["view"]["stop_reason"])
        t.step("total provider spend (reported usage)", usd=round(spent, 5), cap_usd=CAP, within_cap=spent <= CAP)
        t.save(OUT / "transcript.json", model="from .env", result="done" if code == 0 else "incomplete")
        return code
    finally:
        server.stop()


if __name__ == "__main__":
    sys.exit(main())
