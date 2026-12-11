"""Slice 5 end-to-end demonstration over HTTP against a REAL server process.

Execution mode: DETERMINISTIC (real LangGraph agent, real retrieval/assessment over MCP stdio,
deterministic planner/parser). NO live LLM call is made. Approval and saving use the real HTTP API and
real MCP persistence role. Includes a SIGKILL crash during an execution and a restart.

Run:  PYTHONPATH=.:src .venv/bin/python -m scripts.demo_slice5
"""
import asyncio
import json
import os
import shutil
import sys
import time

from scripts.slice5_common import BOB, ROOT, Api, Server, Transcript

OUT = ROOT / os.environ.get("TALENTSCOUT_DEMO_OUT", "outputs/slice5_demo")  # Slice 8 reruns write to outputs/slice8/ (historical outputs are kept)
BRIEFS = {b["id"]: b["text"] for b in json.loads((ROOT / "data/briefs.json").read_text())}


def unauthorized_mcp_save(server: Server, session_id: str, proposal_id: str, ids: list[str]):
    """Step 8: call the MCP tool directly with forged/absent approval and prove it refuses."""
    from talentscout.agent.mcp_client import MCPToolClient

    async def go():
        results = {}
        env = {"TALENTSCOUT_DATABASE_URL": f"sqlite:///{server.db_path}"}
        async with MCPToolClient(ROOT, role="persistence", extra_env=env,
                                 allowed_tools={"save_approved_shortlist"}) as client:
            for label, reference in (("forged_reference", "apr_forged_reference_value"),
                                     ("empty_reference_style", "not-an-approval")):
                try:
                    await client.call("save_approved_shortlist", {
                        "session_id": session_id, "proposal_id": proposal_id, "requirement_version": 1,
                        "approval_reference": reference, "candidate_ids": ids,
                        "idempotency_key": f"unauth-{label}"})
                    results[label] = "SAVED (BUG)"
                except RuntimeError as exc:
                    results[label] = str(exc)[:160]
        return results
    return asyncio.run(go())


def main() -> int:
    shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir(parents=True)
    db = OUT / "demo.db"
    server = Server(db, OUT / "server.log", debug_step_delay_seconds=0)
    api = Api(server)
    t = Transcript("Slice 5 end-to-end demo (deterministic agent, real server, real MCP)")
    try:
        # ------------------------------------------------------------------ Session A: crash
        server.start(debug_step_delay_seconds=2.0, job_lease_seconds=4)
        a = api.post("/api/v1/sessions", {"brief_text": BRIEFS["B005"], "title": "B005 transferable"}).json()
        t.step("1. create session (A, B005 brief)", session_id=a["id"], state=a["state"])
        ex = api.post(f"/api/v1/sessions/{a['id']}/executions",
                      {"limits": {"max_search_calls": 4}}).json()
        t.step("2. start asynchronous execution", execution_id=ex["id"], http="202",
               status=ex["status"], job=ex["job"])
        while True:  # wait until at least one agent step is durably checkpointed
            traces = api.get(f"/api/v1/sessions/{a['id']}/traces?event_type=AGENT_STEP").json()["items"]
            if traces and api.get(f"/api/v1/sessions/{a['id']}").json()["state"] == "RUNNING":
                break
            time.sleep(0.5)
        before = api.get(f"/api/v1/sessions/{a['id']}/executions/{ex['id']}").json()
        server.kill()  # SIGKILL: no cleanup, no graceful shutdown
        t.step("2b. SIGKILL server mid-execution", steps_checkpointed=before["steps"],
               status_before_kill=before["status"], persisted_trace_events=len(traces))
        server.start(debug_step_delay_seconds=1.0, job_lease_seconds=4)
        s = api.wait(a["id"], {"AWAITING_CLARIFICATION", "AWAITING_SHORTLIST_APPROVAL"}, timeout=180)
        after = api.get(f"/api/v1/sessions/{a['id']}/executions/{ex['id']}").json()
        ttraces = api.get(f"/api/v1/sessions/{a['id']}/traces?limit=200").json()["items"]
        recovery = [x["summary"] for x in ttraces if x["event_type"] == "RECOVERY"]
        t.step("2c. restart recovered the interrupted job", state=s["state"],
               job_attempt=after["job"]["attempt"], recovery_events=recovery,
               usage_search_calls=after["usage"]["search_calls"])
        assert after["job"]["attempt"] >= 2 and recovery, "recovery did not happen"
        # ------------------------------------------------------ 4/5 clarification and resume
        if s["state"] == "AWAITING_CLARIFICATION":
            questions = after["clarification_questions"]
            t.step("4. clarification required", questions=[q["question"] for q in questions])
            resumed = api.post(f"/api/v1/sessions/{a['id']}/clarifications", {"answers": [
                {"question_id": questions[0]["id"],
                 "answer": "RabbitMQ and Kotlin are transferable only; mandatory depth remains"}]})
            t.step("5. resume execution after clarification", http=resumed.status_code,
                   same_execution=resumed.json()["id"] == ex["id"])
            s = api.wait(a["id"], {"AWAITING_SHORTLIST_APPROVAL", "FAILED"})
        pa = api.get(f"/api/v1/sessions/{a['id']}/proposals/{s['active_proposal_id']}").json()
        t.step("6a. session A proposal", summary=pa["summary"], status=pa["status"])
        refused = api.post(f"/api/v1/sessions/{a['id']}/proposals/{pa['id']}/approve",
                           {"proposal_version": pa["version"], "content_hash": pa["content_hash"],
                            "requirement_version": pa["requirement_version"]})
        t.step("6b. proposal with no QUALIFIED candidates cannot be approved",
               http=refused.status_code, error=refused.json()["error"]["code"])

        # ------------------------------------------------------ Session C: crash after progress
        c = api.post("/api/v1/sessions", {"brief_text": BRIEFS["B004"], "title": "B004 hard-to-fill"}).json()
        ec = api.post(f"/api/v1/sessions/{c['id']}/executions", {"limits": {"max_search_calls": 4}}).json()
        while True:  # wait until two searches have been durably checkpointed, then crash
            view = api.get(f"/api/v1/sessions/{c['id']}/executions/{ec['id']}").json()
            if view["usage"].get("search_calls", 0) >= 2 and view["status"] == "RUNNING":
                break
            time.sleep(0.3)
        server.kill()
        t.step("C1. SIGKILL after two searches were checkpointed", usage_at_kill=view["usage"],
               steps=view["steps"])
        server.start(debug_step_delay_seconds=0, job_lease_seconds=4)
        api.wait(c["id"], {"AWAITING_SHORTLIST_APPROVAL", "FAILED"}, timeout=240)
        done = api.get(f"/api/v1/sessions/{c['id']}/executions/{ec['id']}").json()
        ctr = api.get(f"/api/v1/sessions/{c['id']}/traces?limit=200&event_type=AGENT_STEP").json()["items"]
        fingerprints = [x["payload"]["detail"].get("query_fingerprint") for x in ctr
                        if x["action"] == "search_candidates"]
        t.step("C2. recovered execution resumed from checkpoint (no repeated search, no budget reset)",
               status=done["status"], job_attempt=done["job"]["attempt"], search_calls=done["usage"]["search_calls"],
               max_search_calls=done["limits"]["max_search_calls"], steps=done["steps"],
               search_fingerprints_unique=len(fingerprints) == len(set(fingerprints)),
               searches_executed=len(fingerprints))
        assert done["status"] == "SUCCEEDED" and done["job"]["attempt"] >= 2
        assert done["usage"]["search_calls"] <= done["limits"]["max_search_calls"]
        assert len(fingerprints) == len(set(fingerprints))

        # ------------------------------------------------------------------ Session B: success
        b = api.post("/api/v1/sessions", {"brief_text": BRIEFS["B003"], "title": "B003 data platform"}).json()
        t.step("1. create session (B, B003 brief)", session_id=b["id"])
        isolated = api.get(f"/api/v1/sessions/{b['id']}", headers=BOB)
        t.step("isolation: another recruiter cannot read it", http=isolated.status_code)
        e2 = api.post(f"/api/v1/sessions/{b['id']}/executions", {})
        t.step("2. start asynchronous execution", http=e2.status_code, status=e2.json()["status"])
        polls = []
        while True:
            ex_view = api.get(f"/api/v1/sessions/{b['id']}/executions/{e2.json()['id']}").json()
            polls.append(ex_view["status"])
            if ex_view["status"] not in {"QUEUED", "RUNNING"}:
                break
            time.sleep(0.5)
        t.step("3. polled execution status", distinct_statuses=sorted(set(polls)), final=ex_view["status"],
               steps=ex_view["steps"], usage=ex_view["usage"], stop_reason=ex_view["stop_reason"])
        sb = api.get(f"/api/v1/sessions/{b['id']}").json()
        proposal = api.get(f"/api/v1/sessions/{b['id']}/proposals/{sb['active_proposal_id']}").json()
        qualified = [c for c in proposal["candidates"] if c["category"] == "QUALIFIED"]
        t.step("6. retrieved proposed shortlist", proposal_id=proposal["id"], version=proposal["version"],
               content_hash=proposal["content_hash"], qualified=[c["profile_id"] for c in qualified],
               provisional=proposal["summary"]["provisional"])
        first = qualified[0]
        t.step("7. candidate evidence", profile_id=first["profile_id"], explanation=first["explanation"],
               evidence=[{"requirement": r["requirement_id"], "status": r["status"],
                          "evidence": r["evidence"][:1]} for r in first["requirement_assessments"][:3]])
        denied = unauthorized_mcp_save(server, b["id"], proposal["id"], [c["profile_id"] for c in qualified])
        shortlist_now = api.get(f"/api/v1/sessions/{b['id']}/results").json()
        t.step("8. unauthorized save attempt rejected by the MCP server", responses=denied,
               shortlists_persisted=len(shortlist_now["approved_shortlists"]))
        assert not shortlist_now["approved_shortlists"] and all("APPROVAL_REJECTED" in v for v in denied.values())
        stale = api.post(f"/api/v1/sessions/{b['id']}/proposals/{proposal['id']}/approve",
                         {"proposal_version": 9, "content_hash": proposal["content_hash"],
                          "requirement_version": 1})
        t.step("8b. stale approval rejected over HTTP", http=stale.status_code,
               error=stale.json()["error"]["message"])
        key = "demo-approve-" + proposal["id"]
        ok = api.post(f"/api/v1/sessions/{b['id']}/proposals/{proposal['id']}/approve",
                      {"proposal_version": proposal["version"], "content_hash": proposal["content_hash"],
                       "requirement_version": proposal["requirement_version"]}, key=key)
        approval = ok.json()
        t.step("9+10. approve via HTTP; approval persisted; saved through MCP", http=ok.status_code,
               approver=approval["approver_id"], approval_id=approval["id"],
               save_status=approval["save_status"], shortlist_id=approval["approved_shortlist_id"])
        replay = api.post(f"/api/v1/sessions/{b['id']}/proposals/{proposal['id']}/approve",
                          {"proposal_version": proposal["version"], "content_hash": proposal["content_hash"],
                           "requirement_version": proposal["requirement_version"]}, key=key)
        t.step("idempotent replay of the approval", http=replay.status_code,
               same_approval=replay.json()["id"] == approval["id"])
        results = api.get(f"/api/v1/sessions/{b['id']}/results").json()
        t.step("11. approved shortlist from results endpoint", state=results["session_state"],
               candidates=[c["profile_id"] for c in results["approved_shortlists"][0]["candidates"]],
               saved_via=results["approved_shortlists"][0]["saved_via"])
        traces = api.get(f"/api/v1/sessions/{b['id']}/traces?limit=200").json()
        kinds = sorted({x["event_type"] for x in traces["items"]})
        t.step("12. execution traces", event_count=len(traces["items"]), event_types=kinds,
               sample=[{k: x[k] for k in ("step", "action", "summary", "candidate_counts")}
                       for x in traces["items"] if x["event_type"] == "AGENT_STEP"][:4])
        server.stop()
        server.start()
        again = api.get(f"/api/v1/sessions/{b['id']}/results").json()
        same = (again["approved_shortlists"][0]["id"] == results["approved_shortlists"][0]["id"]
                and again["session_state"] == "COMPLETED")
        t.step("13. application restarted; persisted results verified", same_shortlist=same,
               session_state=again["session_state"],
               content_hash_equal=again["approved_shortlists"][0]["content_hash"] == proposal["content_hash"])
        assert same
        t.save(OUT / "transcript.json", mode="deterministic (no live LLM)",
               server_log=str((OUT / "server.log").relative_to(ROOT)))
        return 0
    finally:
        server.stop()


if __name__ == "__main__":
    sys.exit(main())
