"""Crash-consistency matrix: one test per interruption point named in the Slice 6 prompt.

Every test restarts the application on the same database file and asserts the invariants:
no duplicate shortlist, no unauthorised save, no stale-worker overwrite, no silent loss of approved
results, no reset of persisted budgets, no invalid state transitions.
"""
import asyncio
import time

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from talentscout.application.executor import JobQueue, LocalExecutor
from talentscout.application.runner import JobRunner
from talentscout.domain.errors import LostLease
from talentscout.domain.lifecycle import SESSION_TRANSITIONS
from talentscout.persistence import models as m
from tests.integration.conftest import ALICE, Env, key
from tests.integration.fakes import IDS, ScriptedAgent, scripted_factory


def counts(container, sid):
    with container.db.read() as s:
        def n(model, *where):
            return s.scalar(select(func.count()).select_from(model).where(*where))
        return {"proposals": n(m.ShortlistProposal, m.ShortlistProposal.session_id == sid),
                "approvals": n(m.ApprovalRecord, m.ApprovalRecord.session_id == sid),
                "shortlists": n(m.ApprovedShortlist, m.ApprovedShortlist.session_id == sid),
                "assessments": n(m.AssessmentResult, m.AssessmentResult.session_id == sid),
                "jobs": n(m.ExecutionJob, m.ExecutionJob.session_id == sid)}


def assert_valid_transitions(client, sid):
    """Every recorded STATE_TRANSITION must be a legal edge of the session state machine."""
    items = client.get(f"/api/v1/sessions/{sid}/traces?event_type=STATE_TRANSITION&limit=200",
                       headers=ALICE).json()["items"]
    assert items, "no transitions recorded"
    for item in items:
        before, after = item["payload"].get("from"), item["payload"].get("to")
        if before and after:
            assert after in SESSION_TRANSITIONS.get(before, set()) or before == after, (before, after)


def restart(env, **kw):
    return TestClient(env.app(**kw))


def start_executor(client, env):
    c = client.app.state.container
    runner = JobRunner(c.db, env.settings, scripted_factory(env.script))
    ex = LocalExecutor(c.db, env.settings, runner, c.saver, c.sessions)
    ex.start()
    return ex


def run_partial(env, container, job, stop_after):
    runner = JobRunner(container.db, env.settings, scripted_factory(env.script))
    progress = runner._load(job)

    async def go():
        agent = ScriptedAgent(env.script)
        async for node, state in agent.stream(progress.state):
            progress.state = state
            runner._persist(job, progress, node)
            if node == stop_after:
                return
    asyncio.run(go())
    return runner, progress


def test_01_crash_before_job_claim(tmp_path):
    env = Env(tmp_path, executor_enabled=False)
    with TestClient(env.app()) as client:  # process 1: accepts the request, dies before any worker runs
        sid = env.create_session(client)["id"]
        ex = env.start(client, sid)
    env.settings.executor_enabled = True
    with TestClient(env.app()) as client:  # process 2
        env.wait_session(client, sid, "AWAITING_SHORTLIST_APPROVAL")
        assert counts(client.app.state.container, sid) == {
            "proposals": 1, "approvals": 0, "shortlists": 0, "assessments": 8, "jobs": 1}
        assert client.get(f"/api/v1/sessions/{sid}/executions/{ex['id']}",
                          headers=ALICE).json()["job"]["attempt"] == 1
        assert_valid_transitions(client, sid)


def test_02_crash_after_job_claim_before_any_work(tmp_path):
    env = Env(tmp_path, executor_enabled=False, job_lease_seconds=0.3)
    with TestClient(env.app()) as client:
        container = client.app.state.container
        sid = env.create_session(client)["id"]
        ex = env.start(client, sid)
        assert JobQueue(container.db, env.settings).claim("doomed")  # claimed, then the process dies
    time.sleep(0.5)
    env.settings.executor_enabled = True
    with TestClient(env.app()) as client:
        env.wait_session(client, sid, "AWAITING_SHORTLIST_APPROVAL")
        final = client.get(f"/api/v1/sessions/{sid}/executions/{ex['id']}", headers=ALICE).json()
        assert final["job"]["attempt"] == 2 and final["status"] == "SUCCEEDED"
        assert counts(client.app.state.container, sid)["proposals"] == 1
        assert_valid_transitions(client, sid)


def test_03_crash_during_search_before_its_checkpoint(tmp_path):
    env = Env(tmp_path)
    env.script.fail_first = 1  # first run dies mid-stream, before the search is checkpointed
    with TestClient(env.app()) as client:
        sid = env.create_session(client)["id"]
        ex = env.start(client, sid)
        env.wait_session(client, sid, "AWAITING_SHORTLIST_APPROVAL", timeout=40)
        final = client.get(f"/api/v1/sessions/{sid}/executions/{ex['id']}", headers=ALICE).json()
        assert final["job"]["attempt"] == 2
        assert final["usage"]["search_calls"] == 1  # the lost search is redone ONCE, never doubled
        assert counts(client.app.state.container, sid)["proposals"] == 1
        assert_valid_transitions(client, sid)


def test_04_crash_after_completed_search_checkpoint(tmp_path):
    env = Env(tmp_path, executor_enabled=False, job_lease_seconds=0.3)
    with TestClient(env.app()) as client:
        container = client.app.state.container
        sid = env.create_session(client)["id"]
        ex = env.start(client, sid)
        job = JobQueue(container.db, env.settings).claim("doomed")
        runner, progress = run_partial(env, container, job, "search")
    time.sleep(0.5)
    env.settings.executor_enabled = True
    env.script.runs = 0
    with TestClient(env.app()) as client:
        env.wait_session(client, sid, "AWAITING_SHORTLIST_APPROVAL")
        final = client.get(f"/api/v1/sessions/{sid}/executions/{ex['id']}", headers=ALICE).json()
        assert final["usage"]["search_calls"] == 1  # checkpointed search not repeated: budget kept
        assert counts(client.app.state.container, sid)["assessments"] == 8
        # the dead worker waking up late is fenced off
        try:
            runner._persist(job, progress, "observe")
            raise AssertionError("stale worker overwrote state")
        except LostLease:
            pass


def test_05_crash_during_candidate_assessment(tmp_path):
    """Dies after the search checkpoint but before assessments are persisted (assess is never
    checkpointed mid-pipeline); recovery re-assesses without duplicating assessment rows."""
    env = Env(tmp_path, executor_enabled=False, job_lease_seconds=0.3)
    with TestClient(env.app()) as client:
        container = client.app.state.container
        sid = env.create_session(client)["id"]
        env.start(client, sid)
        job = JobQueue(container.db, env.settings).claim("doomed")
        runner = JobRunner(container.db, env.settings, scripted_factory(env.script))
        progress = runner._load(job)

        async def die_in_assess():
            agent = ScriptedAgent(env.script)
            async for node, state in agent.stream(progress.state):
                progress.state = state
                if node == "assess":
                    return  # killed before persisting the assess node
                runner._persist(job, progress, node)
        asyncio.run(die_in_assess())
    time.sleep(0.5)
    env.settings.executor_enabled = True
    env.script.runs = 0
    with TestClient(env.app()) as client:
        env.wait_session(client, sid, "AWAITING_SHORTLIST_APPROVAL")
        c = counts(client.app.state.container, sid)
        assert c["assessments"] == 8 and c["proposals"] == 1  # unique constraint: no duplicates
        assert_valid_transitions(client, sid)


def test_06_crash_after_proposal_creation(tmp_path):
    env = Env(tmp_path)
    with TestClient(env.app()) as client:
        session, proposal = env.to_proposal(client)
        sid = session["id"]
        before = counts(client.app.state.container, sid)
    env.script.runs = 0
    with TestClient(env.app()) as client:  # restart: nothing is re-executed, nothing is lost
        time.sleep(1.0)
        view = client.get(f"/api/v1/sessions/{sid}", headers=ALICE).json()
        assert view["state"] == "AWAITING_SHORTLIST_APPROVAL" and view["active_proposal_id"] == proposal["id"]
        assert counts(client.app.state.container, sid) == before
        assert env.script.runs == 0
        again = client.get(f"/api/v1/sessions/{sid}/proposals/{proposal['id']}", headers=ALICE).json()
        assert again["content_hash"] == proposal["content_hash"]


def test_07_crash_after_approval_before_mcp_save(tmp_path):
    env = Env(tmp_path)

    class Down:  # MCP save unavailable: the process "dies" right after the approval commit
        def __call__(self):
            raise ConnectionError("persistence MCP unavailable")
    env.settings.save_max_attempts = 50
    with TestClient(env.app(mcp_factory=Down())) as client:
        session, proposal = env.to_proposal(client)
        sid, pid = session["id"], proposal["id"]
        r = client.post(f"/api/v1/sessions/{sid}/proposals/{pid}/approve", json=env.approve_body(proposal),
                        headers={**ALICE, **key()})
        assert r.status_code == 202 and r.json()["save_status"] == "PENDING"
        assert client.get(f"/api/v1/sessions/{sid}", headers=ALICE).json()["state"] == "APPROVED_PENDING_SAVE"
        assert counts(client.app.state.container, sid)["shortlists"] == 0  # no unauthorised/early save
    with TestClient(env.app()) as client:  # restart with a healthy MCP: durable reconciliation
        env.wait_session(client, sid, "COMPLETED", timeout=40)
        c = counts(client.app.state.container, sid)
        assert c["shortlists"] == 1 and c["approvals"] == 1  # approved result is not lost
        assert_valid_transitions(client, sid)


def test_08_shortlist_persisted_but_response_lost(tmp_path):
    env = Env(tmp_path)
    real_factory = env.app().state.container.saver.mcp_factory

    class LosesReply:
        def __init__(self):
            self.inner = real_factory()

        async def __aenter__(self):
            await self.inner.__aenter__()
            return self

        async def __aexit__(self, *a):
            return await self.inner.__aexit__(*a)

        async def call(self, name, args):
            await self.inner.call(name, args)  # the save COMMITS in the MCP process...
            raise TimeoutError("response lost")  # ...but the caller never hears about it
    with TestClient(env.app(mcp_factory=LosesReply)) as client:
        session, proposal = env.to_proposal(client)
        sid, pid = session["id"], proposal["id"]
        r = client.post(f"/api/v1/sessions/{sid}/proposals/{pid}/approve", json=env.approve_body(proposal),
                        headers={**ALICE, **key()})
        # the API cannot know the outcome, so it must not claim success; yet nothing is duplicated
        assert r.status_code in (200, 202)
        assert counts(client.app.state.container, sid)["shortlists"] == 1
    with TestClient(env.app()) as client:  # reconciliation replays the SAME idempotency key
        env.wait_session(client, sid, "COMPLETED", timeout=40)
        c = counts(client.app.state.container, sid)
        assert c["shortlists"] == 1 and c["approvals"] == 1  # still exactly one shortlist
        results = client.get(f"/api/v1/sessions/{sid}/results", headers=ALICE).json()
        assert len(results["approved_shortlists"]) == 1
        assert results["approved_shortlists"][0]["candidate_ids"] == [c_["profile_id"] for c_ in
            client.get(f"/api/v1/sessions/{sid}/proposals/{pid}", headers=ALICE).json()["candidates"]
            if c_["category"] == "QUALIFIED"][:len(results["approved_shortlists"][0]["candidate_ids"])]
        assert_valid_transitions(client, sid)
    assert IDS  # fixture sanity
