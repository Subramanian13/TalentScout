"""Slice 6 demo: recruiter preference feedback that MATERIALLY changes ranking and search.

Execution mode: DETERMINISTIC agent (real LangGraph agent, real MiniLM retrieval/assessment over MCP;
no live LLM). No candidate data, labels or scores are edited: the same assessments are re-ranked under
a recruiter-supplied preference weight, and the agent may spend remaining search budget looking for
candidates that evidence the emphasised preference.

Run:  PYTHONPATH=.:src .venv/bin/python -m scripts.demo_slice6_preferences
"""
import json
import os
import shutil
import sys

from scripts.slice5_common import ROOT, Api, Server, Transcript

OUT = ROOT / os.environ.get("TALENTSCOUT_DEMO_OUT", "outputs/slice6_demo_preferences")  # Slice 8 reruns write to outputs/slice8/ (historical outputs are kept)
BRIEF_ID = "B003"
BRIEF = {b["id"]: b["text"] for b in json.loads((ROOT / "data/briefs.json").read_text())}[BRIEF_ID]


def table(api, sid, proposal, focus_id, iceberg_id):
    rows = []
    for c in proposal["candidates"]:
        if c["category"] != "QUALIFIED":
            continue
        statuses = {a["requirement_id"]: a["status"] for a in c.get("requirement_assessments", [])}
        rows.append({"rank": c["rank"], "profile_id": c["profile_id"], "score": c["score"],
                     "focus_evidence_strength": c.get("requirement_scores", {}).get(focus_id),
                     "iceberg_status": statuses.get(iceberg_id),
                     "mandatory_met": sum(1 for a in c.get("requirement_assessments", [])
                                          if a["classification"] == "MANDATORY" and a["status"] == "MET")})
    return rows


def main() -> int:
    shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir(parents=True)
    server = Server(OUT / "demo.db", OUT / "server.log")
    api = Api(server)
    t = Transcript("Slice 6: preference feedback that changes ranking and search (deterministic agent)")

    def latest(sid):
        s = api.wait(sid, {"AWAITING_SHORTLIST_APPROVAL", "FAILED"})
        return api.get(f"/api/v1/sessions/{sid}/proposals/{s['active_proposal_id']}?limit=100").json()

    try:
        server.start()
        sid = api.post("/api/v1/sessions", {"brief_text": BRIEF}).json()["id"]
        first = api.post(f"/api/v1/sessions/{sid}/executions",
                         {"limits": {"max_search_calls": 6, "max_steps": 30}}).json()
        p1 = latest(sid)
        reqs = api.get(f"/api/v1/sessions/{sid}/requirements").json()[-1]["requirements"]
        kafka = next(r for r in reqs if r.get("required_skill") == "Kafka")
        iceberg = next(r for r in reqs if r["classification"] == "PREFERRED")
        rows1 = table(api, sid, p1, kafka["id"], iceberg["id"])
        t.step("1. original proposal", brief=BRIEF_ID, proposal_version=p1["version"],
               requirement_version=p1["requirement_version"],
               preference_version=p1["summary"]["preference_version"],
               mandatory_requirements=[(r["id"], r["text"]) for r in reqs if r["classification"] == "MANDATORY"],
               preferred_requirements=[(iceberg["id"], iceberg["text"])], qualified=rows1,
               qualified_count_in_pool=p1["summary"]["qualified"],
               search_calls=api.get(f"/api/v1/sessions/{sid}/executions/{first['id']}").json()["usage"]["search_calls"])

        # ---- Scenario A: emphasise evidence strength for a MANDATORY requirement (ordering only)
        text = "Kafka production evidence matters more than the other criteria"
        fb = api.post(f"/api/v1/sessions/{sid}/feedback", {"text": text})
        body = fb.json()
        t.step("2A. recruiter feedback: emphasise Kafka evidence (ordering weight, not a requirement change)",
               http=fb.status_code, text=text, kind=body["kind"], preference_effect=body["preference_effect"],
               refinement=body["execution"]["kind"], inherited_usage=body["execution"]["usage"])
        p2 = latest(sid)
        ex2 = api.get(f"/api/v1/sessions/{sid}/executions/{body['execution']['id']}").json()
        rows2 = table(api, sid, p2, kafka["id"], iceberg["id"])
        rr = p2["summary"]["rerank"]
        t.step("3A. updated proposal", proposal_version=p2["version"],
               previous_proposal_status=api.get(f"/api/v1/sessions/{sid}/proposals/{p1['id']}").json()["status"],
               preference_version=p2["summary"]["preference_version"],
               preference_fingerprint=p2["summary"]["preference_fingerprint"],
               preference_weights=p2["summary"]["preference_weights"], qualified=rows2,
               searches_total=ex2["usage"]["search_calls"], reads_total=ex2["usage"]["profile_reads"])
        t.step("4A. explanation of the change", order_before=rr["order_before"], order_after=rr["order_after"],
               order_changed=rr["order_changed"], scores_changed=rr["scores_changed"],
               entered_top5=rr["entered"], left_top5=rr["left"], moved=rr["moved"],
               explanation=("Kafka's weight is 3x, so candidates with stronger Kafka evidence outrank "
                            "candidates that were ahead only on other criteria. Every listed candidate "
                            "still satisfies every mandatory requirement: weights reorder, never re-qualify."))
        reqs2 = api.get(f"/api/v1/sessions/{sid}/requirements").json()
        t.step("5A. mandatory requirements preserved",
               requirement_versions=[v["version"] for v in reqs2],
               classifications_unchanged=[(r["id"], r["classification"]) for r in reqs] ==
               [(r["id"], r["classification"]) for r in reqs2[-1]["requirements"]],
               every_listed_candidate_meets_every_mandatory_requirement=all(
                   r["mandatory_met"] == len([x for x in reqs if x["classification"] == "MANDATORY"])
                   for r in rows2))

        # ---- Scenario B: emphasise a PREFERRED requirement nobody evidences -> search decision changes
        text_b = f"{iceberg['text']} matters more than the other preferences"
        fb = api.post(f"/api/v1/sessions/{sid}/feedback", {"text": text_b}).json()
        p3 = latest(sid)
        ex3 = api.get(f"/api/v1/sessions/{sid}/executions/{fb['execution']['id']}").json()
        traces = api.get(f"/api/v1/sessions/{sid}/traces?execution_id={ex3['id']}&limit=100").json()["items"]
        decisions = [(x["action"], x["summary"][:200]) for x in traces
                     if x["event_type"] == "AGENT_STEP" and x["action"].startswith("search")]
        rows3 = table(api, sid, p3, kafka["id"], iceberg["id"])
        def iceberg_met(category):
            return sum(1 for c in p3["candidates"] if c["category"] == category
                       for a in c.get("requirement_assessments", [])
                       if a["requirement_id"] == iceberg["id"] and a["status"] == "MET")
        met_qualified, met_provisional = iceberg_met("QUALIFIED"), iceberg_met("PROVISIONAL")
        t.step("2B. emphasise a PREFERRED requirement: the agent reconsiders SEARCH even with 5 qualified",
               preference_effect=fb["preference_effect"], search_decisions=decisions,
               searches_before=ex2["usage"]["search_calls"], searches_after=ex3["usage"]["search_calls"],
               candidates_assessed_before=ex2["usage"]["unique_assessments"],
               candidates_assessed_after=ex3["usage"]["unique_assessments"],
               iceberg_evidence_among_top5=[r["iceberg_status"] for r in rows3],
               qualified_candidates_with_iceberg_evidence=met_qualified,
               provisional_candidates_with_iceberg_evidence=met_provisional,
               stored_proposal_candidates=len(p3["candidates"]),
               order_changed=p3["summary"]["rerank"]["order_changed"], qualified=rows3,
               honest_outcome=(
                   f"{met_provisional} assessed candidate(s) evidence Iceberg but are only PROVISIONAL "
                   "(unknown/unmet on a mandatory requirement). A preference weight can reorder qualified "
                   "candidates; it can never promote someone past a mandatory requirement. Only a "
                   "recruiter-approved requirement change could do that (see step 7)."
                   if met_provisional and not met_qualified else
                   f"{met_qualified} qualified candidate(s) evidence Iceberg; see the ranking above."))

        weaker = api.post(f"/api/v1/sessions/{sid}/feedback",
                          {"text": "Kafka production evidence matters less"}).json()
        t.step("6. guard: a MANDATORY requirement can be emphasised but never de-emphasised",
               preference_effect=weaker["preference_effect"])
        api.wait(sid, {"AWAITING_SHORTLIST_APPROVAL", "FAILED"})
        mandatory = api.post(f"/api/v1/sessions/{sid}/feedback", {"text": f"Make {iceberg['text']} mandatory"})
        change = mandatory.json()["change"]
        t.step("7. a mandatory CHANGE still needs explicit approval (existing mechanism unchanged)",
               http=mandatory.status_code, kind=mandatory.json()["kind"], status=change["status"],
               effect_summary=change["effect"]["summary"],
               requirement_versions=[v["version"] for v in api.get(f"/api/v1/sessions/{sid}/requirements").json()],
               session_state=api.get(f"/api/v1/sessions/{sid}").json()["state"])
        rejected = api.post(f"/api/v1/sessions/{sid}/requirement-changes/{change['id']}/reject")
        t.step("8. recruiter rejects it; nothing changed", http=rejected.status_code,
               requirement_version=api.get(f"/api/v1/sessions/{sid}").json()["requirement_version"])
        t.save(OUT / "transcript.json", mode="deterministic (no live LLM)",
               honest_note="Same assessments; no data, labels or scores were edited to force a result.")
        return 0
    finally:
        server.stop()


if __name__ == "__main__":
    sys.exit(main())
