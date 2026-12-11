"""Worker, queue, recovery, failure-handling and persistence tests (real SQLite, real threads)."""
import asyncio
import concurrent.futures as cf
import threading
import time

import pytest
from fastapi.testclient import TestClient

from talentscout.application.executor import JobQueue
from talentscout.application.logging_utils import redact_text
from talentscout.application.runner import JobRunner
from talentscout.domain.errors import LostLease, StaleCheckpoint
from talentscout.persistence import models as m
from talentscout.persistence.repositories import CheckpointRepository, SessionRepository
from tests.integration.conftest import ALICE, Env, key, wait_for
from tests.integration.fakes import ScriptedAgent, scripted_factory


def get_execution(client, sid, eid):
    return client.get(f"/api/v1/sessions/{sid}/executions/{eid}", headers=ALICE).json()


def test_queue_overload_returns_503_and_recovers(tmp_path):
    env = Env(tmp_path, worker_count=1, max_pending_jobs=2)
    env.script.block = threading.Event()
    with TestClient(env.app()) as client:
        ids = [env.create_session(client)["id"] for _ in range(5)]
        first = env.start(client, ids[0])
        wait_for(lambda: get_execution(client, ids[0], first["id"])["status"] == "RUNNING")
        env.start(client, ids[1])
        env.start(client, ids[2])  # 2 pending: queue full
        r = client.post(f"/api/v1/sessions/{ids[3]}/executions", json={}, headers={**ALICE, **key()})
        assert r.status_code == 503 and r.json()["error"]["code"] == "overloaded"
        assert r.headers["Retry-After"] and r.json()["error"]["details"]["max_pending_jobs"] == 2
        # nothing was persisted for the rejected request: session still startable
        assert client.get(f"/api/v1/sessions/{ids[3]}", headers=ALICE).json()["state"] == "CREATED"
        env.script.block.set()
        for sid in ids[:3]:
            env.wait_session(client, sid, "AWAITING_SHORTLIST_APPROVAL")
        env.start(client, ids[3])  # capacity returned
        env.wait_session(client, ids[3], "AWAITING_SHORTLIST_APPROVAL")


def test_worker_concurrency_is_bounded(tmp_path):
    env = Env(tmp_path, worker_count=2)
    env.script.delay = 0.2
    with TestClient(env.app()) as client:
        sids = [env.create_session(client)["id"] for _ in range(5)]
        for sid in sids:
            env.start(client, sid)
        for sid in sids:
            env.wait_session(client, sid, "AWAITING_SHORTLIST_APPROVAL", timeout=60)
    assert 1 <= env.script.max_active <= 2


def test_only_one_worker_can_claim_a_job(tmp_path):
    env = Env(tmp_path, executor_enabled=False)
    with TestClient(env.app()) as client:
        sid = env.create_session(client)["id"]
        env.start(client, sid)
        queue = JobQueue(client.app.state.container.db, env.settings)
        with cf.ThreadPoolExecutor(8) as pool:
            claims = list(pool.map(lambda i: queue.claim(f"w{i}"), range(8)))
        winners = [c for c in claims if c is not None]
        assert len(winners) == 1 and winners[0].attempt == 1


def test_interrupted_worker_is_recovered_from_checkpoint_without_budget_reset(tmp_path):
    env = Env(tmp_path, executor_enabled=False, job_lease_seconds=0.4)
    with TestClient(env.app()) as client:
        container = client.app.state.container
        sid = env.create_session(client)["id"]
        ex = env.start(client, sid)
        queue = JobQueue(container.db, env.settings)
        job = queue.claim("doomed-worker")
        assert job and client.get(f"/api/v1/sessions/{sid}", headers=ALICE).json()["state"] == "RUNNING"
        runner = JobRunner(container.db, env.settings, scripted_factory(env.script))
        progress = runner._load(job)

        async def partial():  # the doomed worker completes interpret + search, then dies
            agent = ScriptedAgent(env.script)
            async for node, state in agent.stream(progress.state):
                progress.state = state
                runner._persist(job, progress, node)
                if node == "search":
                    return
        asyncio.run(partial())
        seq_before = progress.sequence
        assert seq_before >= 3
        time.sleep(0.6)  # lease expires: nobody renews it
        assert queue.recover_expired() == 1
        s = client.get(f"/api/v1/sessions/{sid}", headers=ALICE).json()
        assert s["state"] == "QUEUED"
        # the zombie worker's late write is fenced off
        with pytest.raises(LostLease):
            runner._persist(job, progress, "observe")
        # a healthy worker resumes from the persisted checkpoint
        env.script.runs = 0
        container.executor = None
        from talentscout.application.executor import LocalExecutor
        executor = LocalExecutor(container.db, env.settings, runner, container.saver, container.sessions)
        executor.start()
        try:
            done = env.wait_session(client, sid, "AWAITING_SHORTLIST_APPROVAL")
        finally:
            executor.stop()
        final = get_execution(client, sid, ex["id"])
        assert final["status"] == "SUCCEEDED" and final["job"]["attempt"] == 2
        assert final["usage"]["search_calls"] == 1  # search was NOT repeated and budget not reset
        traces = client.get(f"/api/v1/sessions/{sid}/traces?limit=200", headers=ALICE).json()["items"]
        assert any(t["event_type"] == "RECOVERY" and t["action"] == "job_requeued" for t in traces)
        assert done["active_proposal_id"]


def test_attempts_exhausted_after_repeated_worker_loss(tmp_path):
    env = Env(tmp_path, executor_enabled=False, job_lease_seconds=0.2, job_max_attempts=2)
    with TestClient(env.app()) as client:
        container = client.app.state.container
        sid = env.create_session(client)["id"]
        ex = env.start(client, sid)
        queue = JobQueue(container.db, env.settings)
        for _ in range(2):
            assert queue.claim("w")
            time.sleep(0.3)
            assert queue.recover_expired() == 1
        s = client.get(f"/api/v1/sessions/{sid}", headers=ALICE).json()
        assert s["state"] == "FAILED"
        e = get_execution(client, sid, ex["id"])
        assert e["status"] == "FAILED" and e["stop_reason"] == "WORKER_LOST"


def test_stale_checkpoint_cannot_overwrite_newer_state(tmp_path):
    env = Env(tmp_path, executor_enabled=False)
    with TestClient(env.app()) as client:
        db = client.app.state.container.db
        sid = env.create_session(client)["id"]
        ex = env.start(client, sid)
        with db.write() as s:
            repo = CheckpointRepository(s)
            seq, state = repo.load_latest(ex["id"])
            repo.save(execution_id=ex["id"], session_id=sid, state=state, expected_sequence=seq,
                      node="a")
        # a writer still holding the old sequence is rejected
        with pytest.raises(StaleCheckpoint), db.write() as s:
            CheckpointRepository(s).save(execution_id=ex["id"], session_id=sid, state=state,
                                         expected_sequence=seq, node="stale")
        with db.read() as s:
            assert CheckpointRepository(s).latest_sequence(ex["id"]) == seq + 1


def test_checkpoints_store_references_not_profiles(tmp_path):
    env = Env(tmp_path)
    with TestClient(env.app()) as client:
        session, _ = env.to_proposal(client)
        db = client.app.state.container.db
        with db.read() as s:
            rows = s.query(m.AgentCheckpoint).filter_by(session_id=session["id"]).all()
            latest = max(rows, key=lambda r: r.sequence)
            assert "assessments" not in latest.state and latest.state["assessment_refs"]
            ref = next(iter(latest.state["assessment_refs"].values()))
            assert set(ref) == {"hash", "profile_version"}
            raw = str(latest.state)
            assert "summary" not in raw and "jobs" not in raw  # no embedded candidate profiles
            assert s.query(m.AssessmentResult).filter_by(session_id=session["id"]).count() >= 5


def test_transient_failure_is_retried_and_secrets_are_redacted(tmp_path):
    env = Env(tmp_path)
    env.script.fail_first = 1
    with TestClient(env.app()) as client:
        sid = env.create_session(client)["id"]
        ex = env.start(client, sid)
        env.wait_session(client, sid, "AWAITING_SHORTLIST_APPROVAL", timeout=40)
        e = get_execution(client, sid, ex["id"])
        assert e["status"] == "SUCCEEDED" and e["job"]["attempt"] == 2
        traces = client.get(f"/api/v1/sessions/{sid}/traces?limit=200", headers=ALICE).json()["items"]
        retry = [t for t in traces if t["event_type"] == "EXECUTION_RETRY"]
        assert retry and retry[0]["error"]
    assert redact_text("Authorization: Bearer sk-abcdef123456789 api_key=sk-zzzzzzzzzzzz") \
        .count("sk-") == 0


def test_execution_failure_marks_session_failed_and_allows_new_execution(tmp_path):
    env = Env(tmp_path, job_max_attempts=2)
    env.script.fail_first = 2
    with TestClient(env.app()) as client:
        sid = env.create_session(client)["id"]
        ex = env.start(client, sid)
        env.wait_session(client, sid, "FAILED", timeout=40)
        e = get_execution(client, sid, ex["id"])
        assert e["status"] == "FAILED" and "scripted transient failure" in e["error"]
        assert "Traceback" not in str(e)
        second = env.start(client, sid)  # recruiter-authorised retry with fresh budget
        assert second["kind"] in {"NEW", "INITIAL"}
        env.wait_session(client, sid, "AWAITING_SHORTLIST_APPROVAL")


def test_execution_deadline_times_out(tmp_path):
    env = Env(tmp_path)
    env.script.delay = 1.5
    with TestClient(env.app()) as client:
        sid = env.create_session(client)["id"]
        ex = env.start(client, sid, deadline_seconds=0.5)
        env.wait_session(client, sid, "FAILED", timeout=30)
        e = get_execution(client, sid, ex["id"])
        assert e["status"] == "TIMED_OUT" and e["stop_reason"] == "DEADLINE_EXCEEDED"


def test_live_mode_unavailable_is_a_clear_error(tmp_path):
    env = Env(tmp_path)
    with TestClient(env.app(live_available=lambda: False)) as client:
        sid = env.create_session(client)["id"]
        r = client.post(f"/api/v1/sessions/{sid}/executions", json={"mode": "live"},
                        headers={**ALICE, **key()})
        assert r.status_code == 422 and r.json()["error"]["code"] == "live_model_unavailable"
        assert client.get(f"/api/v1/sessions/{sid}", headers=ALICE).json()["state"] == "CREATED"


def test_session_expiry(tmp_path):
    env = Env(tmp_path, session_ttl_hours=0.0001)
    with TestClient(env.app()) as client:
        sid = env.create_session(client)["id"]
        time.sleep(0.5)
        assert client.get(f"/api/v1/sessions/{sid}", headers=ALICE).json()["state"] == "EXPIRED"
        r = client.post(f"/api/v1/sessions/{sid}/executions", json={}, headers={**ALICE, **key()})
        assert r.status_code == 409


def test_state_survives_application_restart_and_resumes(tmp_path):
    """Two application instances on the same database file = a restart of the API process."""
    env = Env(tmp_path)
    with TestClient(env.app()) as client:
        sid = env.create_session(client, brief="AMBIGUOUS brief for an engineer role please")["id"]
        env.start(client, sid)
        paused = env.wait_session(client, sid, "AWAITING_CLARIFICATION")
        execution_id = paused["current_execution_id"]
        question = get_execution(client, sid, execution_id)["clarification_questions"][0]
    with TestClient(env.app()) as client:  # fresh engine, fresh executor, same database
        again = client.get(f"/api/v1/sessions/{sid}", headers=ALICE).json()
        assert again["state"] == "AWAITING_CLARIFICATION" and again["state_version"] == paused["state_version"]
        r = client.post(f"/api/v1/sessions/{sid}/clarifications", headers={**ALICE, **key()},
                        json={"answers": [{"question_id": question["id"], "answer": "none"}]})
        assert r.status_code == 202
        env.wait_session(client, sid, "AWAITING_SHORTLIST_APPROVAL")
        proposal = client.get(f"/api/v1/sessions/{sid}/proposals", headers=ALICE).json()["items"][0]
    with TestClient(env.app()) as client:
        full = client.get(f"/api/v1/sessions/{sid}/proposals/{proposal['id']}", headers=ALICE).json()
        assert full["content_hash"] == proposal["content_hash"] and full["candidates"]
        approve = client.post(f"/api/v1/sessions/{sid}/proposals/{proposal['id']}/approve",
                              json=env.approve_body(full), headers={**ALICE, **key()})
        assert approve.status_code == 200 and approve.json()["save_status"] == "SAVED"
    with TestClient(env.app()) as client:
        results = client.get(f"/api/v1/sessions/{sid}/results", headers=ALICE).json()
        assert results["session_state"] == "COMPLETED" and len(results["approved_shortlists"]) == 1


def test_transaction_failure_leaves_no_partial_state(tmp_path, monkeypatch):
    env = Env(tmp_path)
    with TestClient(env.app(), raise_server_exceptions=False) as client:
        from talentscout.persistence import repositories

        def boom(*a, **k):
            raise RuntimeError("disk full while storing idempotency record")
        monkeypatch.setattr(repositories.IdempotencyRepository, "store", boom)
        r = client.post("/api/v1/sessions", json={"brief_text": "Python engineer with Kafka."},
                        headers={**ALICE, **key()})
        assert r.status_code == 500 and r.json()["error"]["code"] == "internal_error"
        assert "disk full" not in r.text  # internals are not exposed
        monkeypatch.undo()
        with client.app.state.container.db.read() as s:
            assert s.query(m.RecruitingSession).count() == 0  # session insert rolled back


def test_revoked_and_requirement_stale_approvals_are_rejected_by_mcp(tmp_path):
    from tests.integration.test_api_flow import _mcp_save

    env = Env(tmp_path)
    with TestClient(env.app()) as client:
        container = client.app.state.container
        session, proposal = env.to_proposal(client)
        sid, pid = session["id"], proposal["id"]
        ids = [c["profile_id"] for c in proposal["candidates"] if c["category"] == "QUALIFIED"]

        class Down:
            async def __aenter__(self):
                raise ConnectionError("down")

            async def __aexit__(self, *a):
                return False
        container.saver.mcp_factory = lambda: Down()
        r = client.post(f"/api/v1/sessions/{sid}/proposals/{pid}/approve", json=env.approve_body(proposal),
                        headers={**ALICE, **key()})
        assert r.status_code == 202
        with container.db.read() as s:
            reference = s.query(m.ApprovalRecord).filter_by(session_id=sid).one().approval_reference
        args = {"session_id": sid, "proposal_id": pid, "requirement_version": 1,
                "approval_reference": reference, "candidate_ids": ids, "idempotency_key": "k-stale-0001"}
        # requirement changed behind the approval's back -> stale
        with container.db.write() as s:
            row = s.get(m.RecruitingSession, sid)
            SessionRepository(s).cas_update(row, requirement_version=2)
        with pytest.raises(RuntimeError, match="requirement"):
            _mcp_save(env, **args)
        with container.db.write() as s:
            SessionRepository(s).cas_update(s.get(m.RecruitingSession, sid), requirement_version=1)
        # cancelling the session revokes the unsaved approval -> MCP refuses
        client.post(f"/api/v1/sessions/{sid}/cancel", headers=ALICE)
        with pytest.raises(RuntimeError, match="revoked"):
            _mcp_save(env, **{**args, "idempotency_key": "k-revoked-0002"})
        results = client.get(f"/api/v1/sessions/{sid}/results", headers=ALICE).json()
        assert results["approved_shortlists"] == [] and results["session_state"] == "CANCELLED"


def test_mcp_save_is_idempotent_and_key_reuse_conflicts(tmp_path):
    from tests.integration.test_api_flow import _mcp_save

    env = Env(tmp_path)
    with TestClient(env.app()) as client:
        session, proposal = env.to_proposal(client)
        sid, pid = session["id"], proposal["id"]
        r = client.post(f"/api/v1/sessions/{sid}/proposals/{pid}/approve", json=env.approve_body(proposal),
                        headers={**ALICE, **key()})
        approval = r.json()
        with client.app.state.container.db.read() as s:
            reference = s.query(m.ApprovalRecord).filter_by(session_id=sid).one().approval_reference
        args = {"session_id": sid, "proposal_id": pid, "requirement_version": 1,
                "approval_reference": reference, "candidate_ids": approval["candidate_ids"]}
        first = _mcp_save(env, idempotency_key="replay-key-0001", **args)
        again = _mcp_save(env, idempotency_key="replay-key-0001", **args)
        other_key = _mcp_save(env, idempotency_key="replay-key-0002", **args)
        assert first["shortlist_id"] == again["shortlist_id"] == other_key["shortlist_id"]
        assert again["idempotent_replay"] is True and other_key["idempotent_replay"] is True
        with pytest.raises(RuntimeError, match="IDEMPOTENCY_CONFLICT"):
            _mcp_save(env, idempotency_key="replay-key-0001", **{**args, "candidate_ids": args["candidate_ids"][:1]})
        with client.app.state.container.db.read() as s:
            assert s.query(m.ApprovedShortlist).filter_by(session_id=sid).count() == 1
