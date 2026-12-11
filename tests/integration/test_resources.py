"""Long-lived resource lifecycle: reuse, isolation, MCP process replacement, bounded recovery.

Uses REAL MCP stdio subprocesses (lexical-test encoder: no MiniLM needed) and real threads/loops.
"""
import asyncio
import os
import signal
import threading
import time
from pathlib import Path

import pytest

from talentscout.agent.mcp_client import MCPToolClient, MCPToolError
from talentscout.application.resilience import (
    ResourceFailed,
    ResourceUnavailable,
    RetryPolicy,
    retry_async,
)
from talentscout.application.resources import (
    ManagedMCP,
    ModelLimiter,
    ResourceManager,
    ScopedToolClient,
)
from talentscout.application.settings import AppSettings

ROOT = Path(__file__).resolve().parents[2]
SEARCH = {"query": "Python", "strategy": "exact", "top_k": 3}
pytestmark = pytest.mark.skipif(not (ROOT / "outputs/retrieval_index/CURRENT").exists(),
                                reason="needs the built retrieval index")


def lexical_client():
    return MCPToolClient(ROOT, lexical_test_only=True, timeout_seconds=15,
                         allowed_tools={"search_candidates", "read_candidate_profiles"},
                         drop_env=("TALENTSCOUT_DATABASE_URL",))


def run(coro):
    return asyncio.run(coro)


def test_one_process_serves_many_calls_and_is_reused():
    async def go():
        mcp = ManagedMCP("t", lexical_client)
        await mcp.start()
        try:
            pid = mcp.pid
            results = [await mcp.call("search_candidates", SEARCH) for _ in range(5)]
            assert all(r["hits"] for r in results)
            assert mcp.pid == pid and mcp.starts == 1 and mcp.restarts == 0 and mcp.calls == 5
            return pid
        finally:
            await mcp.stop()
    assert run(go())


def test_killed_mcp_process_is_replaced_without_restarting_the_application():
    async def go():
        mcp = ManagedMCP("t", lexical_client)
        await mcp.start()
        try:
            first = mcp.pid
            assert first
            os.kill(first, signal.SIGKILL)
            await asyncio.sleep(0.5)
            result = await mcp.call("search_candidates", SEARCH)  # transparently recovered
            assert result["hits"]
            assert mcp.restarts >= 1 and mcp.pid not in (None, first)
            with pytest.raises(ProcessLookupError):  # the dead process is really gone
                os.kill(first, 0)
        finally:
            await mcp.stop()
    run(go())


def test_tool_errors_are_permanent_and_never_trigger_replacement():
    async def go():
        mcp = ManagedMCP("t", lexical_client)
        await mcp.start()
        try:
            pid = mcp.pid
            with pytest.raises(MCPToolError):
                await mcp.call("search_candidates", {**SEARCH, "top_k": 10_000})  # excessive top-k
            with pytest.raises(MCPToolError):
                await mcp.call("read_candidate_profiles", {"candidate_ids": [f"C{i}" for i in range(80)]})
            assert mcp.pid == pid and mcp.restarts == 0 and mcp.failures == 0
            assert (await mcp.call("search_candidates", SEARCH))["hits"]  # connection still healthy
        finally:
            await mcp.stop()
    run(go())


def test_scoped_client_enforces_allowlist_and_search_process_cannot_save():
    async def go():
        mcp = ManagedMCP("t", lexical_client)
        await mcp.start()
        try:
            scoped = ScopedToolClient(mcp, {"search_candidates", "read_candidate_profiles"}, None)
            with pytest.raises(ValueError, match="allowlisted"):
                await scoped.call("save_approved_shortlist", {})
            # Even a client with the save tool allow-listed cannot persist anything: the agent-facing
            # MCP process has no database URL and rejects approvals (defence in depth).
            raw = MCPToolClient(ROOT, lexical_test_only=True, timeout_seconds=15,
                                allowed_tools={"save_approved_shortlist"},
                                drop_env=("TALENTSCOUT_DATABASE_URL",))
            async with raw as client:
                with pytest.raises(MCPToolError):
                    await client.call("save_approved_shortlist", {
                        "session_id": "ses_x", "proposal_id": "prp_x", "requirement_version": 1,
                        "approval_reference": "apr_forged", "candidate_ids": ["C1"],
                        "idempotency_key": "k"})
        finally:
            await mcp.stop()
    run(go())


def test_start_failure_is_bounded_and_reported_as_unavailable():
    class Broken:
        async def __aenter__(self):
            raise OSError("spawn failed")

        async def __aexit__(self, *a):
            return False

    async def go():
        mcp = ManagedMCP("t", Broken, start_timeout=5,
                         retry=RetryPolicy(max_attempts=3, base_seconds=0.01, cap_seconds=0.02))
        with pytest.raises(ResourceUnavailable):
            await mcp.call("search_candidates", SEARCH)
        assert mcp.state in {"failed", "stopped", "broken"} and mcp.last_error
    run(go())


def test_restart_budget_stops_infinite_replacement():
    async def go():
        mcp = ManagedMCP("t", lexical_client, max_restarts=1,
                         retry=RetryPolicy(max_attempts=4, base_seconds=0.01, cap_seconds=0.02))
        await mcp.start()
        try:
            os.kill(mcp.pid, signal.SIGKILL)
            await asyncio.sleep(0.4)
            assert (await mcp.call("search_candidates", SEARCH))["hits"]  # restart 1 of 1
            os.kill(mcp.pid, signal.SIGKILL)
            await asyncio.sleep(0.4)
            with pytest.raises((ResourceUnavailable, ResourceFailed)):
                await mcp.call("search_candidates", SEARCH)  # budget exhausted: bounded, no loop
            assert mcp.restarts == 1 and mcp.state == "failed"
        finally:
            await mcp.stop()
    run(go())


def test_retry_respects_deadline_attempts_and_error_class():
    calls = []

    async def retryable(n):
        calls.append(n)
        raise ResourceUnavailable("down")

    async def go():
        sleeps = []

        async def fake_sleep(d):
            sleeps.append(d)
        with pytest.raises(ResourceUnavailable):
            await retry_async(retryable, policy=RetryPolicy(max_attempts=4, base_seconds=1, cap_seconds=2),
                              sleep=fake_sleep)
        assert len(calls) == 4 and len(sleeps) == 3 and all(0 <= d <= 2 for d in sleeps)
        calls.clear()
        with pytest.raises(ResourceUnavailable):  # deadline already too close: no waiting, no retry loop
            await retry_async(retryable, policy=RetryPolicy(max_attempts=10, base_seconds=5, cap_seconds=5),
                              deadline=time.monotonic() + 0.01, sleep=fake_sleep)
        assert len(calls) == 1

        async def permanent(n):
            calls.append(n)
            raise ResourceFailed("bad config")
        calls.clear()
        with pytest.raises(ResourceFailed):
            await retry_async(permanent, policy=RetryPolicy(max_attempts=5), sleep=fake_sleep)
        assert calls == [1]  # permanent errors are never retried
    run(go())


def test_backoff_has_jitter_and_is_capped():
    policy = RetryPolicy(max_attempts=10, base_seconds=0.5, cap_seconds=4)
    samples = {round(policy.delay(8), 4) for _ in range(30)}
    assert len(samples) > 5 and max(samples) <= 4 and min(samples) >= 0


def test_model_limiter_is_a_process_wide_cap_across_threads_and_loops():
    limiter = ModelLimiter(2)

    def worker():
        async def one():
            async with limiter.slot(timeout=10):
                await asyncio.sleep(0.05)
        asyncio.run(one())
    threads = [threading.Thread(target=worker) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    snap = limiter.snapshot()
    assert snap["peak_in_flight"] <= 2 and snap["in_flight"] == 0

    async def saturate():
        async with limiter.slot(timeout=1), limiter.slot(timeout=1):
            with pytest.raises(ResourceUnavailable):
                async with limiter.slot(timeout=0.05):
                    pass
    asyncio.run(saturate())
    assert limiter.snapshot()["rejected"] >= 1


def test_worker_slot_recovers_from_failed_initialisation_with_backoff():
    attempts = {"n": 0}

    def make():
        attempts["n"] += 1
        if attempts["n"] <= 1:
            class Broken:
                async def __aenter__(self):
                    raise OSError("boom")

                async def __aexit__(self, *a):
                    return False
            return Broken()
        return lexical_client()

    settings = AppSettings(worker_count=1, resource_start_timeout_seconds=30,
                           resource_init_backoff_cap_seconds=1)
    manager = ResourceManager(settings, make)
    slot = manager.slot(0)
    try:
        assert slot.try_start() is False and slot.state == "failed" and slot.init_failures == 1
        assert manager.health()["status"] == "degraded"
        slot.next_init_at = 0  # backoff elapsed
        assert slot.try_start() is True and slot.ready()
        assert manager.health()["status"] == "ok"
        assert slot.run(slot.mcp.call("search_candidates", SEARCH))["hits"]
    finally:
        manager.stop()


def test_slots_do_not_share_connections_between_workers():
    settings = AppSettings(worker_count=2, resource_start_timeout_seconds=30)
    manager = ResourceManager(settings, lexical_client)
    try:
        assert all(slot.try_start() for slot in manager.slots)
        pids = {slot.mcp.pid for slot in manager.slots}
        loops = {id(slot.loop) for slot in manager.slots}
        assert len(pids) == 2 and len(loops) == 2
        # a failure in one slot does not disturb the other
        os.kill(manager.slot(0).mcp.pid, signal.SIGKILL)
        time.sleep(0.4)
        assert manager.slot(1).run(manager.slot(1).mcp.call("search_candidates", SEARCH))["hits"]
        assert manager.slot(0).run(manager.slot(0).mcp.call("search_candidates", SEARCH))["hits"]
        assert manager.slot(0).mcp.restarts == 1 and manager.slot(1).mcp.restarts == 0
    finally:
        manager.stop()
