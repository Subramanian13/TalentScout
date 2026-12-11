"""Long-lived, worker-owned resources: MCP connections, shared encoder/assessment caches, HTTP pool.

Ownership model (documented in docs/resources.md)
-------------------------------------------------
* ``ResourceManager`` is created once per process and owns N ``WorkerSlot`` objects (one per executor
  worker) plus the process-wide ``ModelLimiter``.
* A ``WorkerSlot`` owns exactly one event loop (running on its own thread), one ``ManagedMCP`` search
  connection, one ``SharedAssessment`` bundle and one pooled ``httpx.AsyncClient``. None of these is
  ever touched from another slot, so nothing here relies on thread-safety of MCP clients or models.
* The only process-wide shared object is the MiniLM encoder, whose ``encode`` is serialised by a lock.
* Everything reused between jobs is *content-addressed or stateless* (embeddings, profile vectors, tool
  connections). Session state - requirements, budgets, usage, results, recruiter identity - exists
  only in the per-job agent state/checkpoint and is rebuilt from the database for every job.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from talentscout.application.resilience import (
    ResourceFailed,
    ResourceUnavailable,
    RetryPolicy,
    retry_async,
)
from talentscout.observability import emit

log = logging.getLogger("talentscout.resources")

# Transport-level failures: the MCP process or its pipe is gone. Safe to replace and retry for
# idempotent read-only tools. Tool-level errors (bad arguments) are never in this tuple.
_TRANSPORT_ERRORS: tuple[type[BaseException], ...] = (
    ConnectionError, BrokenPipeError, EOFError, OSError, TimeoutError, asyncio.TimeoutError)


def _transport_error_types() -> tuple[type[BaseException], ...]:
    try:
        import anyio
        from mcp.shared.exceptions import McpError
        return (*_TRANSPORT_ERRORS, anyio.ClosedResourceError, anyio.BrokenResourceError,
                anyio.EndOfStream, McpError)
    except Exception:  # noqa: BLE001
        return _TRANSPORT_ERRORS


class ModelLimiter:
    """Process-wide cap on concurrent model requests, shared by every worker loop and job."""

    def __init__(self, limit: int):
        self.limit = limit
        self._sem = threading.BoundedSemaphore(limit)
        self._lock = threading.Lock()
        self.in_flight = 0
        self.peak_in_flight = 0
        self.waiting = 0
        self.rejected = 0

    @asynccontextmanager
    async def slot(self, timeout: float):
        deadline = time.monotonic() + max(0.0, timeout)
        with self._lock:
            self.waiting += 1
        try:
            while not self._sem.acquire(blocking=False):
                if time.monotonic() >= deadline:
                    with self._lock:
                        self.rejected += 1
                    raise ResourceUnavailable("model concurrency limit reached")
                await asyncio.sleep(0.01)
        finally:
            with self._lock:
                self.waiting -= 1
        with self._lock:
            self.in_flight += 1
            self.peak_in_flight = max(self.peak_in_flight, self.in_flight)
        try:
            yield
        finally:
            with self._lock:
                self.in_flight -= 1
            self._sem.release()

    def snapshot(self) -> dict:
        with self._lock:
            return {"limit": self.limit, "in_flight": self.in_flight,
                    "peak_in_flight": self.peak_in_flight, "waiting": self.waiting,
                    "rejected": self.rejected}


class ManagedMCP:
    """One long-lived MCP stdio client bound to its owner's event loop, replaced on failure.

    The ``MCPToolClient`` context is entered and exited inside a dedicated holder task, because the
    underlying anyio task groups must be entered and exited from the same task.
    """

    def __init__(self, name: str, make_client: Callable[[], object], *,
                 retry: RetryPolicy | None = None, start_timeout: float = 90.0,
                 max_restarts: int = 20):
        self.name = name
        self._make_client = make_client
        self.retry = retry or RetryPolicy(max_attempts=3, base_seconds=0.2, cap_seconds=2.0)
        self.start_timeout = start_timeout
        self.max_restarts = max_restarts
        self._client = None
        self._holder: asyncio.Task | None = None
        self._ready: asyncio.Event | None = None
        self._closing: asyncio.Event | None = None
        self._start_error: BaseException | None = None
        self._lock: asyncio.Lock | None = None
        self.pid: int | None = None
        self.starts = 0
        self.restarts = 0
        self.calls = 0
        self.failures = 0
        self.last_error: str | None = None
        self.state = "stopped"

    # -- lifecycle (all coroutines run on the owning loop)
    async def start(self) -> None:
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            await self._start_locked()

    async def _start_locked(self) -> None:
        if self._client is not None and self.state == "ready":
            return
        await self._teardown()
        self._ready, self._closing, self._start_error = asyncio.Event(), asyncio.Event(), None
        self.state = "starting"
        self._holder = asyncio.create_task(self._hold(), name=f"mcp-holder-{self.name}")
        try:
            await asyncio.wait_for(self._ready.wait(), timeout=self.start_timeout)
        except TimeoutError as exc:
            await self._teardown()
            self.state, self.last_error = "failed", "start timed out"
            raise ResourceUnavailable(f"MCP '{self.name}' did not start in time") from exc
        if self._start_error is not None:
            err = self._start_error
            await self._teardown()
            self.state, self.last_error = "failed", type(err).__name__
            raise ResourceUnavailable(f"MCP '{self.name}' failed to start: {type(err).__name__}") from err
        self.starts += 1
        self.state = "ready"
        self.pid = _find_child_by_tag(getattr(self._client, "tag", None))
        emit("mcp_resource_started", name=self.name, starts=self.starts, child_pid=self.pid)

    async def _hold(self) -> None:
        try:
            async with self._make_client() as client:
                self._client = client
                self._ready.set()
                await self._closing.wait()
        except asyncio.CancelledError:
            raise
        except BaseException as exc:  # noqa: BLE001 - reported through _start_error / state
            self._start_error = exc
        finally:
            self._client = None
            self._ready.set()

    async def _teardown(self) -> None:
        if self._closing is not None:
            self._closing.set()
        holder, self._holder = self._holder, None
        if holder is not None:
            try:
                await asyncio.wait_for(asyncio.shield(holder), timeout=10)
            except (TimeoutError, asyncio.CancelledError, Exception):  # noqa: BLE001
                holder.cancel()
                await asyncio.gather(holder, return_exceptions=True)
        self._client = None
        self.pid = None
        if self.state not in {"failed"}:
            self.state = "stopped"

    async def stop(self) -> None:
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            await self._teardown()
            self.state = "stopped"

    async def _replace(self, reason: str) -> None:
        async with self._lock:
            if self.alive():  # another caller already replaced it
                return
            if self.restarts >= self.max_restarts:
                self.state = "failed"
                raise ResourceFailed(f"MCP '{self.name}' exceeded its restart budget")
            self.restarts += 1
            self.last_error = reason
            self.state = "replacing"
            emit("mcp_resource_replaced", name=self.name, reason=reason, restarts=self.restarts)
            await self._teardown()
            await self._start_locked()

    # -- use
    def alive(self) -> bool:
        if self.state != "ready" or self._client is None:
            return False
        if self.pid is not None:
            import psutil
            try:
                return psutil.Process(self.pid).status() != psutil.STATUS_ZOMBIE
            except psutil.Error:
                return False
        return True

    async def call(self, tool: str, arguments: dict, *, deadline: float | None = None) -> dict:
        """Call a tool, transparently replacing the MCP process after transport failures.

        Tool-level errors (invalid arguments, denials) are permanent and raised unchanged. Only
        idempotent tools may be routed through this method with retries enabled.
        """
        transport = _transport_error_types()
        self.calls += 1

        async def attempt(n: int):
            if not self.alive():
                if self.starts == 0:
                    await self.start()
                else:
                    await self._replace("process or connection not alive")
            try:
                remaining = None if deadline is None else max(0.05, deadline - time.monotonic())
                coro = self._client.call(tool, arguments)
                return await (asyncio.wait_for(coro, remaining) if remaining else coro)
            except transport as exc:
                self.failures += 1
                self.last_error = type(exc).__name__
                # Mark broken so the next attempt replaces the process.
                self.state = "broken"
                raise ResourceUnavailable(f"MCP '{self.name}' transport failure: "
                                          f"{type(exc).__name__}") from exc
            except AttributeError as exc:  # client vanished between alive() and use
                self.state = "broken"
                raise ResourceUnavailable(f"MCP '{self.name}' connection lost") from exc

        return await retry_async(attempt, policy=self.retry, deadline=deadline)

    def status(self) -> dict:
        return {"name": self.name, "state": self.state, "pid": self.pid, "starts": self.starts,
                "restarts": self.restarts, "calls": self.calls, "failures": self.failures,
                "last_error": self.last_error}


def _find_child_by_tag(tag: str | None) -> int | None:
    """PID of the MCP subprocess this client spawned, identified by its unique command-line tag."""
    if not tag:
        return None
    try:
        import os

        import psutil
        for proc in psutil.Process(os.getpid()).children(recursive=True):
            try:
                if tag in proc.cmdline():
                    return proc.pid
            except psutil.Error:
                continue
    except Exception:  # noqa: BLE001, S110 - best-effort pid discovery; callers handle None
        pass
    return None


class ScopedToolClient:
    """The per-job view of a long-lived MCP connection.

    It holds *no* state shared with other jobs: only an allow-list and the job's own deadline. It is
    the object handed to ``RecruitingAgent`` so a reused connection can never expose a tool (for
    example ``save_approved_shortlist``) that the agent role must not call.
    """

    def __init__(self, mcp: ManagedMCP, allowed: set[str], deadline: float | None):
        self._mcp, self.allowed_tools, self._deadline = mcp, set(allowed), deadline

    async def call(self, name: str, arguments: dict) -> dict:
        if name not in self.allowed_tools:
            raise ValueError("tool is not allowlisted")
        return await self._mcp.call(name, arguments, deadline=self._deadline)


@dataclass
class SharedAssessment:
    """Reusable assessment pieces owned by one worker slot (not thread-safe; single-slot use)."""
    embed_cache: object
    scorer: object
    cache: object
    executor: object
    reuse_count: int = 0

    def close(self) -> None:
        self.executor.shutdown(wait=True, cancel_futures=True)


class WorkerSlot:
    """Everything one executor worker reuses between jobs, bound to one private event loop."""

    def __init__(self, index: int, manager: ResourceManager):
        self.index, self.manager = index, manager
        self.name = f"worker-{index}"
        self.loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self.mcp: ManagedMCP | None = None
        self.assessment: SharedAssessment | None = None
        self.http_client = None
        self.state = "stopped"
        self.init_failures = 0
        self.next_init_at = 0.0
        self.last_error: str | None = None
        self.jobs_run = 0
        self._init_lock = threading.Lock()

    # -- thread/loop plumbing
    def _ensure_loop(self) -> None:
        if self.loop is not None and self.loop.is_running():
            return
        self.loop = asyncio.new_event_loop()
        started = threading.Event()

        def run():
            asyncio.set_event_loop(self.loop)
            self.loop.call_soon(started.set)
            self.loop.run_forever()
        self._thread = threading.Thread(target=run, daemon=True, name=f"slot-loop-{self.index}")
        self._thread.start()
        started.wait(5)

    def submit(self, coro) -> Future:
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    def run(self, coro, timeout: float | None = None):
        return self.submit(coro).result(timeout)

    # -- lifecycle
    def try_start(self) -> bool:
        """Bring the slot to ``ready``; bounded retry with backoff across calls. Never raises."""
        if self.state == "ready":
            return True
        if time.monotonic() < self.next_init_at or not self._init_lock.acquire(blocking=False):
            return False
        try:
            return self._try_start_locked()
        finally:
            self._init_lock.release()

    def _try_start_locked(self) -> bool:
        if self.state == "ready":
            return True
        self.state = "starting"
        try:
            self._ensure_loop()
            self.run(self._startup(), timeout=self.manager.settings.resource_start_timeout_seconds + 30)
            self.state, self.last_error, self.init_failures = "ready", None, 0
            return True
        except BaseException as exc:  # noqa: BLE001
            self.init_failures += 1
            self.last_error = type(exc).__name__
            self.state = "failed"
            policy = RetryPolicy(max_attempts=10 ** 6, base_seconds=1.0,
                                 cap_seconds=self.manager.settings.resource_init_backoff_cap_seconds)
            self.next_init_at = time.monotonic() + policy.delay(self.init_failures)
            log.warning("%s initialisation failed (%s); retry scheduled", self.name, self.last_error)
            return False

    async def _startup(self) -> None:
        manager = self.manager
        if self.mcp is None:
            self.mcp = ManagedMCP(self.name, manager.make_search_client,
                                  start_timeout=manager.settings.resource_start_timeout_seconds)
        await self.mcp.start()
        if self.assessment is None and manager.make_assessment is not None:
            self.assessment = manager.make_assessment(self)

    def ready(self) -> bool:
        return self.state == "ready" and self.mcp is not None and self.mcp.state in {"ready", "broken"}

    def cache_stats(self) -> dict | None:
        a = self.assessment
        if a is None:
            return None
        return {"embedding_cache_hits": a.embed_cache.hits, "embedding_cache_generated": a.embed_cache.generated,
                "profile_vector_hits": a.scorer.prepared_hits, "profile_vector_misses": a.scorer.prepared_misses,
                "assessment_cache_hits": a.cache.hits, "assessment_cache_misses": a.cache.misses}

    def health(self) -> dict:
        return {"slot": self.name, "state": self.state, "init_failures": self.init_failures,
                "jobs_run": self.jobs_run, "mcp": self.mcp.status() if self.mcp else None,
                "assessment_reuse_count": self.assessment.reuse_count if self.assessment else 0,
                "caches": self.cache_stats()}

    async def get_http_client(self):
        if self.http_client is None:
            import httpx
            s = self.manager.provider_settings()
            self.http_client = httpx.AsyncClient(
                base_url=s.llm_base_url.rstrip("/") + "/", timeout=s.llm_timeout_seconds,
                limits=httpx.Limits(max_connections=self.manager.settings.http_pool_max_connections,
                                    max_keepalive_connections=self.manager.settings.http_pool_max_connections))
        return self.http_client

    def stop(self) -> None:
        if self.loop is None:
            return
        try:
            if self.loop.is_running():
                async def _stop():
                    if self.mcp:
                        await self.mcp.stop()
                    if self.http_client:
                        await self.http_client.aclose()
                self.run(_stop(), timeout=30)
                self.loop.call_soon_threadsafe(self.loop.stop)
        except Exception:
            log.exception("%s stop failed", self.name)
        if self._thread:
            self._thread.join(timeout=5)
        if self.assessment:
            self.assessment.close()
        self.state = "stopped"
        self.loop = None


@dataclass
class ResourceManager:
    """Process-level owner of worker slots. Constructed with factories so tests can inject fakes."""
    settings: object
    make_search_client: Callable[[], object]
    make_assessment: Callable[[WorkerSlot], SharedAssessment] | None = None
    provider_settings: Callable[[], object] = lambda: None
    limiter: ModelLimiter = field(default=None)  # type: ignore[assignment]
    slots: list[WorkerSlot] = field(default_factory=list)

    def __post_init__(self):
        self.limiter = self.limiter or ModelLimiter(self.settings.max_model_requests)
        self.slots = [WorkerSlot(i, self) for i in range(self.settings.worker_count)]
        self._warm_thread: threading.Thread | None = None

    def start_async(self) -> None:
        """Warm every slot in the background so the API becomes ready as soon as they are."""
        def warm():
            for slot in self.slots:
                slot.try_start()
        self._warm_thread = threading.Thread(target=warm, daemon=True, name="resource-warmup")
        self._warm_thread.start()

    def slot(self, index: int) -> WorkerSlot:
        return self.slots[index]

    def ready(self) -> bool:
        return all(slot.ready() for slot in self.slots)

    def health(self) -> dict:
        states = [s.state for s in self.slots]
        status = ("ok" if all(x == "ready" for x in states) else
                  "starting" if any(x in {"starting", "stopped"} for x in states) else "degraded")
        return {"status": status, "slots": [s.health() for s in self.slots],
                "model_limiter": self.limiter.snapshot()}

    def stop(self) -> None:
        if self._warm_thread:
            self._warm_thread.join(timeout=120)
        for slot in self.slots:
            slot.stop()


__all__ = ["ManagedMCP", "ModelLimiter", "ResourceManager", "ScopedToolClient", "SharedAssessment",
           "WorkerSlot"]
