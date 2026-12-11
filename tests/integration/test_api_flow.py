"""End-to-end API tests: real FastAPI, real SQLite (migrated by Alembic), real worker threads and
real MCP stdio transport for approved-shortlist persistence. Only the *agent* is scripted here."""
import asyncio
import json
import threading

from fastapi.testclient import TestClient

from talentscout.application.agent_factory import make_save_client_factory
from tests.integration.conftest import ALICE, BOB, key, wait_for
from tests.integration.fakes import IDS


def test_session_creation_inspection_and_validation(client, env):
    s = env.create_session(client)
    assert s["state"] == "CREATED" and s["state_version"] == 1 and s["requirement_version"] == 0
    assert s["allowed_actions"] == ["start_execution", "cancel"]
    got = client.get(f"/api/v1/sessions/{s['id']}", headers=ALICE)
    assert got.status_code == 200 and got.json()["id"] == s["id"]
    # validation: sanitized 422, no echo of submitted values
    bad = client.post("/api/v1/sessions", json={"brief_text": "x", "owner": "mallory"},
                      headers={**ALICE, **key()})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "validation_error"
    assert "mallory" not in bad.text
    assert client.get("/api/v1/sessions/not-an-id", headers=ALICE).status_code == 422
    assert client.get(f"/api/v1/sessions/ses_{'0' * 32}", headers=ALICE).status_code == 404
    assert client.get(f"/api/v1/sessions/{s['id']}").status_code == 401
    assert client.get(f"/api/v1/sessions/{s['id']}",
                      headers={"Authorization": "Bearer wrong"}).status_code == 401
    missing_key = client.post("/api/v1/sessions", json={"brief_text": "Python engineer needed"},
                              headers=ALICE)
    assert missing_key.json()["error"]["code"] == "idempotency_key_required"
    assert client.get("/health/live").status_code == 200
    ready = client.get("/health/ready").json()
    assert ready["status"] == "ready"
    assert "/api/v1/sessions/{session_id}/proposals/{proposal_id}/approve" in client.get(
        "/openapi.json").json()["paths"]


def test_oversized_body_rejected(client):
    r = client.post("/api/v1/sessions", content=b"{" + b" " * 70_000 + b"}",
                    headers={**ALICE, **key(), "Content-Type": "application/json"})
    assert r.status_code == 413 and r.json()["error"]["code"] == "payload_too_large"


def test_async_execution_returns_202_then_proposal(client, env):
    env.script.delay = 0.3
    s = env.create_session(client)
    r = client.post(f"/api/v1/sessions/{s['id']}/executions", json={}, headers={**ALICE, **key()})
    assert r.status_code == 202
    execution = r.json()
    assert execution["status"] in {"QUEUED", "RUNNING"} and execution["job"]["status"] in {"PENDING", "RUNNING"}
    mid = client.get(f"/api/v1/sessions/{s['id']}", headers=ALICE).json()
    assert mid["state"] in {"QUEUED", "RUNNING"}  # request did not block until completion
    done = env.wait_session(client, s["id"], "AWAITING_SHORTLIST_APPROVAL")
    assert done["requirement_version"] == 1 and done["active_proposal_id"]
    final = client.get(f"/api/v1/sessions/{s['id']}/executions/{execution['id']}", headers=ALICE).json()
    assert final["status"] == "SUCCEEDED" and final["job"]["status"] == "SUCCEEDED"
    assert final["usage"]["active_seconds"] > 0 and final["steps"] >= 1
    reqs = client.get(f"/api/v1/sessions/{s['id']}/requirements", headers=ALICE).json()
    assert [r["version"] for r in reqs] == [1] and reqs[0]["source"] == "INTERPRETATION"


def test_proposal_retrieval_and_evidence(client, env):
    session, proposal = env.to_proposal(client)
    assert proposal["status"] == "PROPOSED" and proposal["version"] == 1
    qualified = [c for c in proposal["candidates"] if c["category"] == "QUALIFIED"]
    assert 1 <= len(qualified) <= 5
    ev = qualified[0]["requirement_assessments"][0]["evidence"][0]
    assert ev["field_path"] == "title" and ev["exact_text"]
    listing = client.get(f"/api/v1/sessions/{session['id']}/proposals", headers=ALICE).json()
    assert [p["id"] for p in listing["items"]] == [proposal["id"]]
    page = client.get(f"/api/v1/sessions/{session['id']}/proposals/{proposal['id']}?limit=2",
                      headers=ALICE).json()
    assert len(page["candidates"]) == 2 and page["next_cursor"] == "2"
    assert page["total_candidates"] == len(proposal["candidates"])


def test_clarification_pause_and_resume(client, env):
    s = env.create_session(client, brief="AMBIGUOUS brief for an engineer role please")
    ex = env.start(client, s["id"])
    paused = env.wait_session(client, s["id"], "AWAITING_CLARIFICATION")
    assert paused["allowed_actions"][0] == "submit_clarifications"
    detail = client.get(f"/api/v1/sessions/{s['id']}/executions/{ex['id']}", headers=ALICE).json()
    assert detail["status"] == "AWAITING_CLARIFICATION"
    questions = detail["clarification_questions"]
    assert questions and questions[0]["status"] == "OPEN"
    # invalid: unanswered / unknown question
    bad = client.post(f"/api/v1/sessions/{s['id']}/clarifications", headers={**ALICE, **key()},
                      json={"answers": [{"question_id": "clq_" + "0" * 32, "answer": "x"}]})
    assert bad.status_code == 422
    before_usage = detail["usage"]
    ok = client.post(f"/api/v1/sessions/{s['id']}/clarifications", headers={**ALICE, **key()},
                     json={"answers": [{"question_id": questions[0]["id"], "answer": "No minimum"}]})
    assert ok.status_code == 202 and ok.json()["id"] == ex["id"]
    env.wait_session(client, s["id"], "AWAITING_SHORTLIST_APPROVAL")
    after = client.get(f"/api/v1/sessions/{s['id']}/executions/{ex['id']}", headers=ALICE).json()
    assert after["status"] == "SUCCEEDED"
    assert after["usage"]["search_calls"] >= before_usage["search_calls"]  # budgets carried, not reset
    # second submission now invalid: state transition rejected
    again = client.post(f"/api/v1/sessions/{s['id']}/clarifications", headers={**ALICE, **key()},
                        json={"answers": [{"question_id": questions[0]["id"], "answer": "again"}]})
    assert again.status_code == 409 and again.json()["error"]["code"] == "invalid_state_transition"


def test_full_approval_and_mcp_persistence(client, env):
    session, proposal = env.to_proposal(client)
    sid, pid = session["id"], proposal["id"]
    r = client.post(f"/api/v1/sessions/{sid}/proposals/{pid}/approve", json=env.approve_body(proposal),
                    headers={**ALICE, **key()})
    assert r.status_code == 200, r.text
    approval = r.json()
    assert approval["save_status"] == "SAVED" and approval["approver_id"] == "alice@example.test"
    assert approval["approved_shortlist_id"] and approval["status"] == "ACTIVE"
    done = client.get(f"/api/v1/sessions/{sid}", headers=ALICE).json()
    assert done["state"] == "COMPLETED"
    results = client.get(f"/api/v1/sessions/{sid}/results", headers=ALICE).json()
    assert len(results["approved_shortlists"]) == 1
    shortlist = results["approved_shortlists"][0]
    assert shortlist["candidate_ids"] == approval["candidate_ids"] and shortlist["saved_via"] == "mcp"
    assert shortlist["approver_id"] == "alice@example.test" and shortlist["content_hash"] == proposal["content_hash"]
    assert results["pending_approval"] is None
    traces = client.get(f"/api/v1/sessions/{sid}/traces?limit=200", headers=ALICE).json()["items"]
    types = [t["event_type"] for t in traces]
    for expected in ("SESSION_CREATED", "STATE_TRANSITION", "AGENT_STEP", "PROPOSAL_CREATED",
                     "APPROVAL_CREATED", "SHORTLIST_SAVED"):
        assert expected in types, expected
    saved = next(t for t in traces if t["event_type"] == "SHORTLIST_SAVED")
    assert saved["correlation_id"]  # correlation id crossed HTTP -> MCP -> database


def test_request_body_cannot_supply_approver_identity(client, env):
    session, proposal = env.to_proposal(client)
    body = {**env.approve_body(proposal), "approver_id": "mallory"}
    r = client.post(f"/api/v1/sessions/{session['id']}/proposals/{proposal['id']}/approve",
                    json=body, headers={**ALICE, **key()})
    assert r.status_code == 422


def _mcp_save(env, **args):
    async def go():
        async with make_save_client_factory(env.settings)() as c:
            return await c.call("save_approved_shortlist", args)
    return asyncio.run(go())


def test_unauthorized_and_stale_saves_are_rejected_over_real_mcp(client, env):
    session, proposal = env.to_proposal(client)
    sid, pid = session["id"], proposal["id"]
    ids = [c["profile_id"] for c in proposal["candidates"] if c["category"] == "QUALIFIED"]
    base = {"session_id": sid, "proposal_id": pid, "requirement_version": 1,
            "candidate_ids": ids, "idempotency_key": "attack-0001"}
    # 1) no approval exists / forged reference
    for reference in ("forged", "apr_" + "A" * 32):
        try:
            _mcp_save(env, approval_reference=reference, **base)
        except RuntimeError as exc:
            assert "APPROVAL_REJECTED" in str(exc)
        else:
            raise AssertionError("forged approval accepted")
    assert client.get(f"/api/v1/sessions/{sid}/results", headers=ALICE).json()["approved_shortlists"] == []
    # Approve through HTTP but make the *save* fail by pointing the backend at an unavailable MCP.
    class Boom:
        async def __aenter__(self):
            raise ConnectionError("MCP unavailable")
        async def __aexit__(self, *a):
            return False
    client.app.state.container.saver.mcp_factory = lambda: Boom()
    r = client.post(f"/api/v1/sessions/{sid}/proposals/{pid}/approve", json=env.approve_body(proposal),
                    headers={**ALICE, **key()})
    assert r.status_code == 202 and r.json()["save_status"] == "PENDING"
    state = client.get(f"/api/v1/sessions/{sid}", headers=ALICE).json()
    assert state["state"] == "APPROVED_PENDING_SAVE"  # NOT silently completed
    reference = None
    from talentscout.persistence import models as m
    with client.app.state.container.db.read() as s:
        row = s.query(m.ApprovalRecord).filter_by(session_id=sid).one()
        reference = row.approval_reference
    # 2) valid reference but modified candidate list
    try:
        _mcp_save(env, approval_reference=reference, **{**base, "candidate_ids": ids[:-1] or ["P-X"],
                                                       "idempotency_key": "attack-0002"})
    except RuntimeError as exc:
        assert "candidate list" in str(exc)
    else:
        raise AssertionError("modified list accepted")
    # 3) valid reference but wrong session/proposal binding
    for patch, text in (({"session_id": "ses_" + "1" * 32}, "different session"),
                        ({"proposal_id": "prp_" + "1" * 32}, "different proposal")):
        try:
            _mcp_save(env, approval_reference=reference, **{**base, **patch, "idempotency_key": "attack-0003"})
        except RuntimeError as exc:
            assert text in str(exc) or "not found" in str(exc).lower() or "APPROVAL_REJECTED" in str(exc)
        else:
            raise AssertionError("mis-bound approval accepted")
    # 4) profile changed since approval -> stale at the MCP boundary (independent validation)
    profiles = json.loads(env.profiles.read_text())
    for p in profiles:
        if p["id"] == ids[0]:
            p["profile_version"] = p.get("profile_version", 1) + 1
    env.profiles.write_text(json.dumps(profiles))
    try:
        _mcp_save(env, approval_reference=reference, **base)
    except RuntimeError as exc:
        assert "changed version" in str(exc)
    else:
        raise AssertionError("stale profile accepted")
    denials = client.get(f"/api/v1/sessions/{sid}/traces?event_type=MCP_SAVE_DENIED", headers=ALICE).json()
    assert len(denials["items"]) >= 3  # rejected attempts are audited
    assert client.get(f"/api/v1/sessions/{sid}/results", headers=ALICE).json()["approved_shortlists"] == []


def test_failure_between_approval_and_save_is_reconciled(client, env):
    session, proposal = env.to_proposal(client)
    sid, pid = session["id"], proposal["id"]
    real = client.app.state.container.saver.mcp_factory
    calls = {"n": 0}

    class Flaky:
        def __init__(self):
            self.inner = real()

        async def __aenter__(self):
            calls["n"] += 1
            if calls["n"] == 1:
                raise ConnectionError("MCP unavailable")
            return await self.inner.__aenter__()

        async def __aexit__(self, *a):
            return await self.inner.__aexit__(*a)
    client.app.state.container.saver.mcp_factory = Flaky
    r = client.post(f"/api/v1/sessions/{sid}/proposals/{pid}/approve", json=env.approve_body(proposal),
                    headers={**ALICE, **key()})
    assert r.status_code == 202 and r.json()["save_status"] == "PENDING"
    assert r.json()["save_attempts"] == 1
    # the sweeper's durable reconciliation retries and completes the save
    done = env.wait_session(client, sid, "COMPLETED", timeout=40)
    assert done["state"] == "COMPLETED"
    results = client.get(f"/api/v1/sessions/{sid}/results", headers=ALICE).json()
    assert len(results["approved_shortlists"]) == 1 and calls["n"] >= 2


def test_stale_approvals_rejected_at_http(client, env):
    session, proposal = env.to_proposal(client)
    sid, pid = session["id"], proposal["id"]
    url = f"/api/v1/sessions/{sid}/proposals/{pid}/approve"
    good = env.approve_body(proposal)
    cases = [({**good, "proposal_version": 7}, "proposal version"),
             ({**good, "content_hash": "0" * 64}, "content hash"),
             ({**good, "requirement_version": 2}, "requirement version"),
             ({**good, "candidate_ids": ["P-FAKE"]}, "candidate list")]
    for body, text in cases:
        r = client.post(url, json=body, headers={**ALICE, **key()})
        assert r.status_code == 409 and r.json()["error"]["code"] == "stale_approval", (text, r.text)
        assert text in r.json()["error"]["message"]
    # approval of a different session's proposal id: indistinguishable from not found
    other = env.create_session(client)
    r = client.post(f"/api/v1/sessions/{other['id']}/proposals/{pid}/approve", json=good,
                    headers={**ALICE, **key()})
    assert r.status_code == 404
    # profile changed after the proposal -> stale
    profiles = json.loads(env.profiles.read_text())
    first = next(c["profile_id"] for c in proposal["candidates"] if c["category"] == "QUALIFIED")
    for p in profiles:
        if p["id"] == first:
            p["profile_version"] = 99
    env.profiles.write_text(json.dumps(profiles))
    r = client.post(url, json=good, headers={**ALICE, **key()})
    assert r.status_code == 409 and "profile versions changed" in r.json()["error"]["message"]
    assert client.get(f"/api/v1/sessions/{sid}", headers=ALICE).json()["state"] == "AWAITING_SHORTLIST_APPROVAL"


def test_reject_and_invalid_transitions(client, env):
    session, proposal = env.to_proposal(client)
    sid, pid = session["id"], proposal["id"]
    r = client.post(f"/api/v1/sessions/{sid}/proposals/{pid}/reject", json={"reason": "not enough"},
                    headers={**ALICE, **key()})
    assert r.status_code == 200 and r.json()["status"] == "REJECTED"
    assert client.get(f"/api/v1/sessions/{sid}", headers=ALICE).json()["state"] == "REJECTED"
    # approving a rejected proposal / re-executing a terminal session -> meaningful 409s
    a = client.post(f"/api/v1/sessions/{sid}/proposals/{pid}/approve", json=env.approve_body(proposal),
                    headers={**ALICE, **key()})
    assert a.status_code == 409 and a.json()["error"]["details"]["allowed_states"]
    e = client.post(f"/api/v1/sessions/{sid}/executions", json={}, headers={**ALICE, **key()})
    assert e.status_code == 409 and e.json()["error"]["code"] == "invalid_state_transition"
    created = env.create_session(client)
    bad = client.post(f"/api/v1/sessions/{created['id']}/clarifications", headers={**ALICE, **key()},
                      json={"answers": [{"question_id": "clq_" + "0" * 32, "answer": "x"}]})
    assert bad.status_code == 409
    fb = client.post(f"/api/v1/sessions/{created['id']}/feedback", headers={**ALICE, **key()},
                     json={"text": "prefer production depth"})
    assert fb.status_code == 409


def test_preference_feedback_creates_refinement_with_inherited_budget(client, env):
    session, proposal = env.to_proposal(client)
    sid = session["id"]
    first = client.get(f"/api/v1/sessions/{sid}/executions/{session['current_execution_id']}",
                       headers=ALICE).json()
    r = client.post(f"/api/v1/sessions/{sid}/feedback", headers={**ALICE, **key()},
                    json={"text": "Prefer demonstrated production depth"})
    assert r.status_code == 202 and r.json()["kind"] == "PREFERENCE"
    refinement = r.json()["execution"]
    assert refinement["kind"] == "REFINEMENT" and refinement["parent_execution_id"] == first["id"]
    assert refinement["limits"] == first["limits"]
    assert refinement["usage"]["search_calls"] == first["usage"]["search_calls"]  # not reset
    done = env.wait_session(client, sid, "AWAITING_SHORTLIST_APPROVAL")
    assert done["active_proposal_id"] != proposal["id"]
    new = client.get(f"/api/v1/sessions/{sid}/proposals/{done['active_proposal_id']}", headers=ALICE).json()
    assert new["version"] == 2
    old = client.get(f"/api/v1/sessions/{sid}/proposals/{proposal['id']}", headers=ALICE).json()
    assert old["status"] == "SUPERSEDED"
    # approving the superseded proposal is stale
    r = client.post(f"/api/v1/sessions/{sid}/proposals/{proposal['id']}/approve",
                    json=env.approve_body(proposal), headers={**ALICE, **key()})
    assert r.status_code == 409 and r.json()["error"]["code"] == "stale_approval"


def test_mandatory_requirement_change_flow(client, env):
    session, proposal = env.to_proposal(client)
    sid = session["id"]
    ids_before = [c["profile_id"] for c in proposal["candidates"] if c["category"] == "QUALIFIED"]
    r = client.post(f"/api/v1/sessions/{sid}/feedback", headers={**ALICE, **key()},
                    json={"text": "Make Kafka mandatory"})
    assert r.status_code == 201 and r.json()["kind"] == "MANDATORY_CHANGE"
    change = r.json()["change"]
    assert change["status"] == "PENDING" and change["operation"]["operation"] == "PROMOTE_TO_MANDATORY"
    assert change["effect"]["eligibility_transitions"] and change["effect"]["summary"]
    paused = client.get(f"/api/v1/sessions/{sid}", headers=ALICE).json()
    assert paused["state"] == "AWAITING_REQUIREMENT_APPROVAL" and paused["requirement_version"] == 1
    # previous version preserved; no new version before approval; proposal cannot be approved now
    assert [v["version"] for v in client.get(f"/api/v1/sessions/{sid}/requirements",
                                             headers=ALICE).json()] == [1]
    blocked = client.post(f"/api/v1/sessions/{sid}/proposals/{proposal['id']}/approve",
                          json=env.approve_body(proposal), headers={**ALICE, **key()})
    assert blocked.status_code == 409
    # approval happens only through the recruiter endpoint (idempotent)
    k = key()
    a = client.post(f"/api/v1/sessions/{sid}/requirement-changes/{change['id']}/approve",
                    headers={**ALICE, **k})
    assert a.status_code == 202 and a.json()["change"]["resulting_version"] == 2
    a2 = client.post(f"/api/v1/sessions/{sid}/requirement-changes/{change['id']}/approve",
                     headers={**ALICE, **k})
    assert a2.status_code == 202 and a2.headers["Idempotent-Replay"] == "true"
    done = env.wait_session(client, sid, "AWAITING_SHORTLIST_APPROVAL")
    assert done["requirement_version"] == 2
    versions = client.get(f"/api/v1/sessions/{sid}/requirements", headers=ALICE).json()
    assert [v["version"] for v in versions] == [1, 2] and versions[1]["source"] == "APPROVED_CHANGE"
    kafka = lambda v: next(r for r in v["requirements"] if r["id"] == "REQ-02")["classification"]
    assert kafka(versions[0]) == "PREFERRED" and kafka(versions[1]) == "MANDATORY"
    old = client.get(f"/api/v1/sessions/{sid}/proposals/{proposal['id']}", headers=ALICE).json()
    assert old["status"] == "INVALIDATED"
    new = client.get(f"/api/v1/sessions/{sid}/proposals/{done['active_proposal_id']}", headers=ALICE).json()
    ids_after = [c["profile_id"] for c in new["candidates"] if c["category"] == "QUALIFIED"]
    assert new["requirement_version"] == 2 and set(ids_after) < set(ids_before) | set(IDS)
    assert set(ids_after) != set(ids_before)  # reassessment changed eligibility
    ex = client.get(f"/api/v1/sessions/{sid}/executions/{done['current_execution_id']}", headers=ALICE).json()
    assert ex["kind"] == "REFINEMENT"
    # the stale proposal approval is rejected
    stale = client.post(f"/api/v1/sessions/{sid}/proposals/{proposal['id']}/approve",
                        json=env.approve_body(proposal), headers={**ALICE, **key()})
    assert stale.status_code == 409


def test_requirement_change_reject_keeps_proposal_and_version(client, env):
    session, proposal = env.to_proposal(client)
    sid = session["id"]
    change = client.post(f"/api/v1/sessions/{sid}/feedback", headers={**ALICE, **key()},
                         json={"text": "Make Kafka mandatory"}).json()["change"]
    r = client.post(f"/api/v1/sessions/{sid}/requirement-changes/{change['id']}/reject",
                    headers={**ALICE, **key()})
    assert r.status_code == 200 and r.json()["change"]["status"] == "REJECTED"
    s = client.get(f"/api/v1/sessions/{sid}", headers=ALICE).json()
    assert s["state"] == "AWAITING_SHORTLIST_APPROVAL" and s["requirement_version"] == 1
    assert client.get(f"/api/v1/sessions/{sid}/proposals/{proposal['id']}",
                      headers=ALICE).json()["status"] == "PROPOSED"
    # unmapped mandatory change is refused rather than guessed
    bad = client.post(f"/api/v1/sessions/{sid}/feedback", headers={**ALICE, **key()},
                      json={"text": "Make Haskell mandatory"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "requirement_change_unmapped"


def test_duplicate_requests_and_idempotency_conflicts(client, env):
    env.script.block = threading.Event()  # hold the first execution open
    k = key()
    body = {"brief_text": "Python backend engineer, Bengaluru."}
    a = client.post("/api/v1/sessions", json=body, headers={**ALICE, **k})
    b = client.post("/api/v1/sessions", json=body, headers={**ALICE, **k})
    assert a.status_code == b.status_code == 201 and a.json()["id"] == b.json()["id"]
    assert b.headers["Idempotent-Replay"] == "true" and a.headers["Idempotent-Replay"] == "false"
    c = client.post("/api/v1/sessions", json={"brief_text": "A different brief for a role."},
                    headers={**ALICE, **k})
    assert c.status_code == 409 and c.json()["error"]["code"] == "idempotency_key_reuse"
    # same key by another recruiter is a different scope
    d = client.post("/api/v1/sessions", json=body, headers={**BOB, **k})
    assert d.status_code == 201 and d.json()["id"] != a.json()["id"]
    sid = a.json()["id"]
    ek = key()
    e1 = client.post(f"/api/v1/sessions/{sid}/executions", json={}, headers={**ALICE, **ek})
    e2 = client.post(f"/api/v1/sessions/{sid}/executions", json={}, headers={**ALICE, **ek})
    assert e1.status_code == e2.status_code == 202 and e1.json()["id"] == e2.json()["id"]
    conflict = client.post(f"/api/v1/sessions/{sid}/executions", json={"mode": "live"},
                           headers={**ALICE, **ek})
    assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "idempotency_key_reuse"
    # a new key while an execution is active -> invalid state (no simultaneous executions)
    third = client.post(f"/api/v1/sessions/{sid}/executions", json={}, headers={**ALICE, **key()})
    assert third.status_code == 409
    env.script.block.set()
    env.wait_session(client, sid, "AWAITING_SHORTLIST_APPROVAL")
    proposal_id = client.get(f"/api/v1/sessions/{sid}", headers=ALICE).json()["active_proposal_id"]
    proposal = client.get(f"/api/v1/sessions/{sid}/proposals/{proposal_id}", headers=ALICE).json()
    ak = key()
    url = f"/api/v1/sessions/{sid}/proposals/{proposal_id}/approve"
    r1 = client.post(url, json=env.approve_body(proposal), headers={**ALICE, **ak})
    r2 = client.post(url, json=env.approve_body(proposal), headers={**ALICE, **ak})
    assert r1.status_code == r2.status_code == 200 and r1.json()["id"] == r2.json()["id"]
    assert r2.headers["Idempotent-Replay"] == "true"
    r3 = client.post(url, json=env.approve_body(proposal), headers={**ALICE, **key()})
    assert r3.status_code == 409  # a different key cannot approve twice
    assert len(client.get(f"/api/v1/sessions/{sid}/results", headers=ALICE).json()["approved_shortlists"]) == 1


def test_concurrent_approvals_create_one_approval_and_one_shortlist(client, env):
    import concurrent.futures as cf
    session, proposal = env.to_proposal(client)
    sid, pid = session["id"], proposal["id"]
    url = f"/api/v1/sessions/{sid}/proposals/{pid}/approve"
    body = env.approve_body(proposal)

    def attempt(_):
        c = TestClient(client.app)  # separate client per thread (no lifespan re-entry)
        return c.post(url, json=body, headers={**ALICE, **key()}).status_code
    with cf.ThreadPoolExecutor(6) as pool:
        codes = sorted(pool.map(attempt, range(6)))
    assert codes.count(200) + codes.count(202) == 1, codes
    assert all(c == 409 for c in codes if c not in (200, 202)), codes
    from talentscout.persistence import models as m
    with client.app.state.container.db.read() as s:
        assert s.query(m.ApprovalRecord).filter_by(session_id=sid).count() == 1
        assert s.query(m.ApprovedShortlist).filter_by(session_id=sid).count() == 1


def test_concurrent_session_updates_are_serialised_by_version(client, env):
    import concurrent.futures as cf

    from talentscout.domain.errors import ConcurrencyConflict
    from talentscout.persistence import models as m
    from talentscout.persistence.repositories import SessionRepository
    env.script.block = threading.Event()
    s = env.create_session(client)
    db = client.app.state.container.db
    # Two writers both read version 1; compare-and-swap lets exactly one win.
    with db.read() as session:
        stale = session.get(m.RecruitingSession, s["id"])
        version = stale.state_version

    def writer(name):
        try:
            with db.write() as session:
                row = session.get(m.RecruitingSession, s["id"])
                SessionRepository(session).cas_update(row, expected_version=version, title=name)
            return "ok"
        except ConcurrencyConflict:
            return "conflict"
    with cf.ThreadPoolExecutor(2) as pool:
        results = sorted(pool.map(writer, ["a", "b"]))
    assert results == ["conflict", "ok"]
    # concurrent execution starts and cancel: only one active job per session
    start_codes = []

    def starter(_):
        c = TestClient(client.app)
        return c.post(f"/api/v1/sessions/{s['id']}/executions", json={},
                      headers={**ALICE, **key()}).status_code
    with cf.ThreadPoolExecutor(4) as pool:
        start_codes = list(pool.map(starter, range(4)))
    env.script.block.set()
    assert start_codes.count(202) == 1 and start_codes.count(409) == 3, start_codes


def test_session_isolation_between_recruiters(client, env):
    session, proposal = env.to_proposal(client)
    sid, pid = session["id"], proposal["id"]
    attempts = [("get", f"/api/v1/sessions/{sid}", None),
                ("get", f"/api/v1/sessions/{sid}/proposals", None),
                ("get", f"/api/v1/sessions/{sid}/proposals/{pid}", None),
                ("get", f"/api/v1/sessions/{sid}/results", None),
                ("get", f"/api/v1/sessions/{sid}/traces", None),
                ("get", f"/api/v1/sessions/{sid}/executions/{session['current_execution_id']}", None),
                ("post", f"/api/v1/sessions/{sid}/proposals/{pid}/approve", env.approve_body(proposal)),
                ("post", f"/api/v1/sessions/{sid}/proposals/{pid}/reject", {}),
                ("post", f"/api/v1/sessions/{sid}/feedback", {"text": "hello there"}),
                ("post", f"/api/v1/sessions/{sid}/cancel", None)]
    for method, url, body in attempts:
        headers = {**BOB, **key()}
        r = (client.get(url, headers=headers) if method == "get" else
             client.post(url, json=body, headers=headers))
        assert r.status_code == 404, (url, r.status_code)
    assert client.get(f"/api/v1/sessions/{sid}", headers=ALICE).json()["state"] == "AWAITING_SHORTLIST_APPROVAL"


def test_cancellation_of_running_execution(client, env):
    env.script.delay = 0.4
    s = env.create_session(client)
    ex = env.start(client, s["id"])
    wait_for(lambda: client.get(f"/api/v1/sessions/{s['id']}/executions/{ex['id']}",
                                headers=ALICE).json()["status"] == "RUNNING", message="running")
    r = client.post(f"/api/v1/sessions/{s['id']}/cancel", headers=ALICE)
    assert r.status_code == 200 and r.json()["state"] == "CANCELLED"
    def cancelled():
        view = client.get(f"/api/v1/sessions/{s['id']}/executions/{ex['id']}", headers=ALICE).json()
        return view if view["status"] == "CANCELLED" else None
    final = wait_for(cancelled, message="execution cancelled")
    assert final["job"]["status"] == "CANCELLED" and final["stop_reason"] == "USER_CANCELLED"
    assert client.post(f"/api/v1/sessions/{s['id']}/cancel", headers=ALICE).status_code == 200  # idempotent
    # a queued (not yet running) execution is cancelled without ever running
    s2 = env.create_session(client)
    r = client.post(f"/api/v1/sessions/{s2['id']}/cancel", headers=ALICE)
    assert r.json()["state"] == "CANCELLED"
    no = client.post(f"/api/v1/sessions/{s2['id']}/executions", json={}, headers={**ALICE, **key()})
    assert no.status_code == 409


def test_trace_pagination(client, env):
    session, _ = env.to_proposal(client)
    sid = session["id"]
    everything = client.get(f"/api/v1/sessions/{sid}/traces?limit=200", headers=ALICE).json()
    total = len(everything["items"])
    assert total > 5 and everything["next_cursor"] is None
    seen, cursor = [], None
    while True:
        url = f"/api/v1/sessions/{sid}/traces?limit=3" + (f"&cursor={cursor}" if cursor else "")
        page = client.get(url, headers=ALICE).json()
        assert len(page["items"]) <= 3
        seen += [t["id"] for t in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert seen == [t["id"] for t in everything["items"]] and seen == sorted(seen)
    steps = [t for t in everything["items"] if t["event_type"] == "AGENT_STEP"]
    assert steps and {"step", "action", "summary", "candidate_counts", "requirement_version",
                      "usage", "latency_ms", "correlation_id", "execution_id"} <= set(steps[0])
    assert client.get(f"/api/v1/sessions/{sid}/traces?cursor=abc", headers=ALICE).status_code == 422
    assert client.get(f"/api/v1/sessions/{sid}/traces?limit=1000", headers=ALICE).status_code == 422
