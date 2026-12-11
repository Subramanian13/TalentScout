"""Slice 6 executor guarantees: atomic admission, fairness, shutdown, fencing, budgets, DB recovery."""
import asyncio
import concurrent.futures as cf
import threading
import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from talentscout.agent.graph import RecruitingAgent
from talentscout.application.executor import JobQueue
from talentscout.application.runner import JobRunner
from talentscout.domain.errors import LostLease
from talentscout.persistence import models as m
from talentscout.persistence.repositories import ExecutionRepository
from tests.integration.conftest import ALICE, BOB, Env, key, wait_for
from tests.integration.fakes import scripted_factory


def start_raw(client, sid, headers=ALICE):
    return client.post(f"/api/v1/sessions/{sid}/executions", json={}, headers={**headers, **key()})


def pending(container):
    with container.db.read() as s:
        return s.scalar(select(func.count()).select_from(m.ExecutionJob).where(
            m.ExecutionJob.status == "PENDING"))


def test_queue_admission_is_atomic_under_concurrent_requests(tmp_path):
    """50 simultaneous start requests against capacity 5: exactly 5 admitted, 45 explicit 503s."""
    env = Env(tmp_path, executor_enabled=False, max_pending_jobs=5)
    with TestClient(env.app()) as client:
        container = client.app.state.container
        sids = [env.create_session(client)["id"] for _ in range(50)]
        with cf.ThreadPoolExecutor(25) as pool:
            responses = list(pool.map(lambda sid: start_raw(client, sid), sids))
        codes = sorted(r.status_code for r in responses)
        assert codes.count(202) == 5 and codes.count(503) == 45, codes
        assert pending(container) == 5  # the database never exceeded the bound
        rejected = next(r for r in responses if r.status_code == 503)
        assert rejected.json()["error"]["code"] == "overloaded"
        assert int(rejected.headers["Retry-After"]) >= 1
        # rejected sessions were not half-created: they remain startable
        losers = [sid for sid, r in zip(sids, responses, strict=True) if r.status_code == 503]
        assert all(client.get(f"/api/v1/sessions/{sid}", headers=ALICE).json()["state"] == "CREATED"
                   for sid in losers[:5])


def test_per_recruiter_pending_cap_protects_other_recruiters(tmp_path):
    env = Env(tmp_path, executor_enabled=False, max_pending_jobs=10, max_pending_jobs_per_recruiter=2)
    with TestClient(env.app()) as client:
        alice = [env.create_session(client, ALICE)["id"] for _ in range(4)]
        bob = env.create_session(client, BOB)["id"]
        codes = [start_raw(client, sid).status_code for sid in alice]
        assert codes == [202, 202, 503, 503]
        assert start_raw(client, bob, BOB).status_code == 202  # Bob unaffected by Alice's flood


def test_claim_is_fair_across_recruiters(tmp_path):
    env = Env(tmp_path, executor_enabled=False, max_pending_jobs=20)
    with TestClient(env.app()) as client:
        queue = JobQueue(client.app.state.container.db, env.settings)
        alice = [env.create_session(client, ALICE)["id"] for _ in range(3)]
        for sid in alice:
            env.start(client, sid, ALICE)
        bob = env.create_session(client, BOB)["id"]
        env.start(client, bob, BOB)  # enqueued LAST
        order = []
        for _ in range(4):
            job = queue.claim("w")
            order.append(job.session_id)
        # FIFO would serve Bob 4th; fair scheduling serves him right after Alice's first running job
        assert order[0] == alice[0] and order[1] == bob


def test_max_active_jobs_per_recruiter_is_enforced_at_claim(tmp_path):
    env = Env(tmp_path, executor_enabled=False, max_active_jobs_per_recruiter=1)
    with TestClient(env.app()) as client:
        queue = JobQueue(client.app.state.container.db, env.settings)
        a1, a2 = (env.create_session(client, ALICE)["id"] for _ in range(2))
        for sid in (a1, a2):
            env.start(client, sid, ALICE)
        assert queue.claim("w1").session_id == a1
        assert queue.claim("w2") is None  # Alice already has her one active job
        b = env.create_session(client, BOB)["id"]
        env.start(client, b, BOB)
        assert queue.claim("w3").session_id == b


def test_second_active_execution_for_a_session_is_rejected(tmp_path):
    env = Env(tmp_path, executor_enabled=False)
    with TestClient(env.app()) as client:
        sid = env.create_session(client)["id"]
        assert start_raw(client, sid).status_code == 202
        second = start_raw(client, sid)
        assert second.status_code == 409  # session no longer startable: one active execution only


def test_graceful_shutdown_releases_running_job_and_a_new_process_finishes_it(tmp_path):
    env = Env(tmp_path, worker_count=1, shutdown_grace_seconds=0.5)
    env.script.block = threading.Event()  # the job never finishes by itself
    with TestClient(env.app()) as client:
        sid = env.create_session(client)["id"]
        ex = env.start(client, sid)
        wait_for(lambda: client.get(f"/api/v1/sessions/{sid}/executions/{ex['id']}",
                                    headers=ALICE).json()["status"] == "RUNNING")
        container = client.app.state.container
        container.executor.stop()  # SIGTERM-equivalent: grace expires, job is released not abandoned
        with container.db.read() as s:
            job = s.scalars(select(m.ExecutionJob)).one()
            assert job.status == "PENDING" and job.claimed_by is None and job.attempt == 0
        view = client.get(f"/api/v1/sessions/{sid}", headers=ALICE).json()
        assert view["state"] == "QUEUED"
        traces = client.get(f"/api/v1/sessions/{sid}/traces?limit=100", headers=ALICE).json()["items"]
        assert any(t["event_type"] == "JOB_RELEASED" for t in traces)
    # "restart": a fresh app on the same database finishes the work with no lease wait
    env.script.block = None
    with TestClient(env.app()) as client:
        env.wait_session(client, sid, "AWAITING_SHORTLIST_APPROVAL")
        final = client.get(f"/api/v1/sessions/{sid}/executions/{ex['id']}", headers=ALICE).json()
        assert final["status"] == "SUCCEEDED" and final["job"]["attempt"] == 1  # shutdown cost no attempt


def test_fenced_writes_reject_a_worker_whose_lease_was_reassigned(tmp_path):
    env = Env(tmp_path, executor_enabled=False, job_lease_seconds=0.3)
    with TestClient(env.app()) as client:
        container = client.app.state.container
        sid = env.create_session(client)["id"]
        env.start(client, sid)
        queue = JobQueue(container.db, env.settings)
        zombie = queue.claim("zombie")
        time.sleep(0.5)
        assert queue.recover_expired() == 1
        healthy = queue.claim("healthy")
        assert healthy.attempt == 2
        runner = JobRunner(container.db, env.settings, scripted_factory(env.script))
        progress = runner._load(healthy)
        with pytest.raises(LostLease):
            runner._persist(zombie, progress, "interpret")  # stale attempt: no write
        with pytest.raises(LostLease):
            runner._heartbeat(zombie)
        runner._persist(healthy, progress, "interpret")  # the legitimate owner is unaffected


def test_model_call_reservation_survives_a_crash_so_budgets_cannot_reset(tmp_path):
    env = Env(tmp_path, executor_enabled=False)
    with TestClient(env.app()) as client:
        container = client.app.state.container
        sid = env.create_session(client)["id"]
        ex = env.start(client, sid)
        job = JobQueue(container.db, env.settings).claim("w")
        runner = JobRunner(container.db, env.settings, scripted_factory(env.script))

        class Boom(Exception):
            pass

        class CrashingProvider:
            model_id = "fake"

            async def complete_json(self, *a, **k):
                raise Boom()  # the process "dies" after the reservation was durably recorded
        agent = RecruitingAgent(None, tmp_path, model=CrashingProvider(),
                                encoder=type("E", (), {"model_version": "v", "dimensions": 4,
                                                       "encode": lambda s, t: None})())
        agent.on_reserve = lambda usage: runner._reserve(job, usage)
        state = runner._load(job).state
        state["limits"] = {**state["limits"], "max_model_calls": 5}

        async def go():
            with pytest.raises(Boom):
                await agent._model_json(state, [{"role": "user", "content": "x" * 400}], 100)
        asyncio.run(go())
        with container.db.read() as s:
            persisted = ExecutionRepository(s).by_id(ex["id"]).usage
        assert persisted["model_calls"] == 1 and persisted["estimated_input_tokens"] >= 100
        reloaded = runner._load(job)  # a recovered worker starts from the reservation, not from zero
        assert reloaded.state["usage"]["model_calls"] == 1
        assert reloaded.state["usage"]["estimated_output_tokens"] == 100


def test_transient_database_errors_are_retried_but_permanent_ones_are_not(tmp_path):
    env = Env(tmp_path)
    with TestClient(env.app()) as client:
        db = client.app.state.container.db
        calls = {"n": 0}

        def flaky(session):
            calls["n"] += 1
            if calls["n"] < 3:
                raise OperationalError("stmt", {}, Exception("database is locked"))
            return "ok"
        assert db.transact(flaky, attempts=3, base=0.01) == "ok" and calls["n"] == 3
        calls["n"] = 0

        def always(session):
            calls["n"] += 1
            raise OperationalError("stmt", {}, Exception("database is locked"))
        with pytest.raises(OperationalError):
            db.transact(always, attempts=3, base=0.01)
        assert calls["n"] == 3  # bounded
        calls["n"] = 0

        def permanent(session):
            calls["n"] += 1
            raise OperationalError("stmt", {}, Exception("no such table: nope"))
        with pytest.raises(OperationalError):
            db.transact(permanent, attempts=3, base=0.01)
        assert calls["n"] == 1  # permanent: no retry


def test_executor_reports_peak_active_workers_and_never_exceeds_the_bound(tmp_path):
    env = Env(tmp_path, worker_count=2)
    env.script.delay = 0.2
    with TestClient(env.app()) as client:
        sids = [env.create_session(client)["id"] for _ in range(6)]
        for sid in sids:
            env.start(client, sid)
        for sid in sids:
            env.wait_session(client, sid, "AWAITING_SHORTLIST_APPROVAL", timeout=60)
        stats = client.app.state.container.executor.stats()
        assert stats["peak_active"] <= 2 and stats["jobs_finished"] == 6


def test_resource_health_endpoint_requires_authentication_and_exposes_no_secrets(tmp_path):
    env = Env(tmp_path)
    with TestClient(env.app()) as client:
        assert client.get("/health/resources").status_code == 401
        body = client.get("/health/resources", headers=ALICE).json()
        assert "executor" in body and "queue" in body
        assert "alice-token" not in str(body) and "Bearer" not in str(body)
        ready = client.get("/health/ready").json()
        assert ready["status"] == "ready"
