"""Job runner: executes one claimed job, persisting checkpoints, traces and progress as it goes.

Guarantees (see docs/execution.md): at-least-once execution of a job attempt; at-most-one *active*
claimant (lease + fencing on every write); resume from the last consistent checkpoint; budgets and
usage live in the checkpoint and are never reset by resume.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import timedelta

from talentscout.application import state_builder as sb
from talentscout.application.approvals import create_proposal
from talentscout.application.logging_utils import redact_text
from talentscout.application.resilience import RetryPolicy
from talentscout.application.settings import AppSettings
from talentscout.domain.errors import LostLease as LostLeaseError
from talentscout.domain.errors import StaleCheckpoint
from talentscout.domain.lifecycle import ExecutionStatus, JobStatus, SessionState
from talentscout.domain.ports import PermanentPortError, RetryablePortError
from talentscout.persistence import models as m
from talentscout.persistence.db import Database
from talentscout.persistence.models import now
from talentscout.persistence.repositories import (
    CheckpointRepository,
    ExecutionRepository,
    JobRepository,
    RequirementRepository,
    SessionRepository,
)

log = logging.getLogger("talentscout.runner")
# Job-level retry: full-jitter exponential backoff, 2 s base, 30 s cap (bounded by job_max_attempts).
RETRY_POLICY = RetryPolicy(max_attempts=10, base_seconds=2.0, cap_seconds=30.0)


@dataclass
class ClaimedJob:
    id: str
    execution_id: str
    session_id: str
    attempt: int
    max_attempts: int
    worker_id: str
    deadline_seconds: float
    correlation_id: str | None
    mode: str = "deterministic"


@dataclass
class Progress:
    state: dict
    sequence: int
    trace_cursor: int = 0
    prior_active: float = 0.0
    started: float = field(default_factory=time.monotonic)


class JobRunner:
    def __init__(self, db: Database, settings: AppSettings, agent_factory, *,
                 live_gate: threading.BoundedSemaphore | None = None):
        self.db = db
        self.settings = settings
        self.agent_factory = agent_factory
        self.live_gate = live_gate or threading.BoundedSemaphore(settings.max_live_model_executions)
        self.abort = threading.Event()  # set by the executor when the shutdown grace period expires
        self._factory_override = None

    # ------------------------------------------------------------------ entry
    def run(self, job: ClaimedJob, slot=None) -> None:
        """Execute one claimed job. With a ``slot`` the job runs on that worker's long-lived loop and
        reuses its resources; without one (tests, ``reuse_resources=False``) it gets a private loop."""
        gate = self.live_gate if job.mode == "live" else None
        if gate and not gate.acquire(timeout=self.settings.default_deadline_seconds):
            self._retry_or_fail(job, RuntimeError("global model concurrency limit wait timed out"))
            return
        try:
            factory = (self.agent_factory.for_slot(slot)
                       if slot is not None and hasattr(self.agent_factory, "for_slot")
                       else self.agent_factory)
            if slot is not None and slot.loop is not None:
                slot.run(self._run(job, factory))
            else:
                asyncio.run(self._run(job, factory))
        except Exception as exc:  # noqa: BLE001 - every failure is converted to durable state
            self._retry_or_fail(job, exc)
        finally:
            if gate:
                gate.release()

    async def _run(self, job: ClaimedJob, factory=None) -> None:
        factory = factory or self.agent_factory
        progress = self._load(job)
        if progress is None:
            return
        heartbeat = Heartbeat(self, job)
        heartbeat.start()  # a thread: keeps the lease alive even while the event loop is blocked
        try:
            task = asyncio.create_task(self._execute(job, progress, factory))
            outcome = await self._supervise(job, task, heartbeat, progress)
        finally:
            heartbeat.stop()
        if outcome == "lost":
            log.warning("job %s lost its lease; abandoning without writes", job.id)
        elif outcome == "shutdown":
            self._release(job, "released at shutdown; resumes from last checkpoint")
        elif outcome == "cancelled":
            self._finalize_cancelled(job, progress)
        elif outcome == "timeout":
            self._finalize_failed(job, progress, ExecutionStatus.TIMED_OUT, "DEADLINE_EXCEEDED",
                                  "execution deadline exceeded")
        else:
            self._finalize_success(job, progress)

    async def _execute(self, job: ClaimedJob, progress: Progress, factory) -> None:
        async with factory(job) as agent:
            if hasattr(agent, "on_reserve"):
                agent.on_reserve = lambda usage: self._reserve(job, usage)
            await self._consume(agent, job, progress)

    def _reserve(self, job: ClaimedJob, usage: dict) -> None:
        """Durably record a model-call reservation (fenced). Usage only ever grows."""
        with self.db.write() as s:
            self._fence(s, job)
            execution = ExecutionRepository(s).by_id(job.execution_id, for_update=True)
            merged = dict(execution.usage or {})
            for key, value in usage.items():
                if isinstance(value, (int, float)) and value > merged.get(key, 0):
                    merged[key] = value
            execution.usage = merged

    # ------------------------------------------------------------- supervision
    async def _supervise(self, job: ClaimedJob, task: asyncio.Task, heartbeat: Heartbeat,
                         progress: Progress) -> str:
        deadline = progress.started + job.deadline_seconds
        outcome = "completed"
        while not task.done():
            await asyncio.wait({task}, timeout=0.2)
            if task.done():
                break
            if heartbeat.lost.is_set():
                outcome = "lost"
            elif self.abort.is_set():
                outcome = "shutdown"
            elif heartbeat.cancelled.is_set():
                outcome = "cancelled"
            elif time.monotonic() > deadline:
                outcome = "timeout"
            if outcome != "completed":
                task.cancel()
                break
        results = await asyncio.gather(task, return_exceptions=True)
        error = results[0]
        if outcome != "completed":
            return outcome
        if isinstance(error, LostLeaseError):
            return "lost"
        if isinstance(error, BaseException):
            raise error
        return "completed"

    async def _consume(self, agent, job: ClaimedJob, progress: Progress) -> None:
        async for node, new_state in agent.stream(progress.state):
            progress.state = new_state
            self._persist(job, progress, node)
            if self.settings.debug_step_delay_seconds:  # fault-injection hook (demos/tests only)
                await asyncio.sleep(self.settings.debug_step_delay_seconds)

    def _heartbeat(self, job: ClaimedJob) -> bool:
        with self.db.write() as s:
            try:
                JobRepository(s, is_sqlite=self.db.is_sqlite).renew(
                    job.id, job.worker_id, job.attempt, self.settings.job_lease_seconds)
            except Exception as exc:
                raise LostLeaseError() from exc
            return ExecutionRepository(s).by_id(job.execution_id).cancel_requested

    # ----------------------------------------------------------------- loading
    def _load(self, job: ClaimedJob) -> Progress | None:
        with self.db.write() as s:
            execution = ExecutionRepository(s).by_id(job.execution_id)
            job.mode = execution.mode
            if execution.cancel_requested:
                self._cancel_in_txn(s, job, execution, "cancelled before start")
                return None
            loaded = CheckpointRepository(s).load_latest(execution.id)
            if loaded is None:
                raise RuntimeError("execution has no checkpoint")
            sequence, state = loaded
        usage = dict(state.get("usage", {}))
        for key, value in (execution.usage or {}).items():  # reservations made after the checkpoint
            if isinstance(value, (int, float)) and value > usage.get(key, 0):
                usage[key] = value
        state["usage"] = usage
        state["started_at"] = sb.resume_started_at(usage)
        state["execution_id"] = execution.id
        state["traces"] = []
        return Progress(state=state, sequence=sequence, prior_active=float(usage.get("active_seconds", 0)))

    # ------------------------------------------------------------- persistence
    def _fence(self, s, job: ClaimedJob) -> m.ExecutionJob:
        row = JobRepository(s, is_sqlite=self.db.is_sqlite).get(job.id)
        if (row is None or row.status != "RUNNING" or row.claimed_by != job.worker_id
                or row.attempt != job.attempt):
            raise LostLeaseError()
        return row

    def _persist(self, job: ClaimedJob, progress: Progress, node: str) -> None:
        state = progress.state
        usage = {**state.get("usage", {}),
                 "active_seconds": round(progress.prior_active + time.monotonic() - progress.started, 3)}
        state["usage"] = usage
        with self.db.write() as s:
            self._fence(s, job)
            JobRepository(s, is_sqlite=self.db.is_sqlite).renew(
                job.id, job.worker_id, job.attempt, self.settings.job_lease_seconds)
            sessions = SessionRepository(s)
            session = sessions.get(job.session_id, for_update=True)
            for item in state.get("traces", [])[progress.trace_cursor:]:
                sessions.trace.add(
                    session_id=job.session_id, execution_id=job.execution_id, job_id=job.id,
                    event_type="AGENT_STEP", step=item.get("step"), action=item["action"],
                    summary=item.get("rationale", ""),
                    payload={"observation": item.get("observation"), "detail": item.get("detail")},
                    requirement_version=item.get("requirement_version"),
                    candidate_counts=item.get("candidate_counts"), model_id=item.get("model_id"),
                    usage=item.get("usage"), latency_ms=item.get("latency_ms"),
                    error=item.get("error"), stop_reason=item.get("stop_reason"),
                    actor="agent", correlation_id=job.correlation_id)
            progress.trace_cursor = len(state.get("traces", []))
            if state.get("requirements") and session.requirement_version == 0:
                RequirementRepository(s).add_version(
                    session.id, 1, state["requirements"], source="INTERPRETATION", created_by="agent")
                sessions.cas_update(session, requirement_version=1)
                state["requirement_version"] = 1
            execution = ExecutionRepository(s).by_id(job.execution_id, for_update=True)
            execution.usage, execution.steps = usage, int(state.get("steps", 0))
            if node != "assess":
                # After 'assess' the state is mid-pipeline; resume would lose observation. All
                # other nodes leave a state from which the graph's router can continue.
                try:
                    progress.sequence = CheckpointRepository(s).save(
                        execution_id=execution.id, session_id=session.id, state=state,
                        expected_sequence=progress.sequence, node=node, job_id=job.id)
                except StaleCheckpoint as exc:
                    raise LostLeaseError() from exc

    # ------------------------------------------------------------- finalization
    def _finalize_success(self, job: ClaimedJob, progress: Progress) -> None:
        state = progress.state
        with self.db.write() as s:
            self._fence(s, job)
            sessions, executions = SessionRepository(s), ExecutionRepository(s)
            jobs = JobRepository(s, is_sqlite=self.db.is_sqlite)
            session = sessions.get(job.session_id, for_update=True)
            execution = executions.by_id(job.execution_id, for_update=True)
            status = state.get("status")
            if session.state == SessionState.CANCELLED or execution.cancel_requested:
                self._cancel_in_txn(s, job, execution, "cancelled during execution")
                return
            if status == "AWAITING_CLARIFICATION":
                for position, question in enumerate(state.get("clarification_questions", []), 1):
                    s.add(m.Clarification(session_id=session.id, execution_id=execution.id,
                                          position=position, question=question[:500]))
                executions.set_status(execution, ExecutionStatus.AWAITING_CLARIFICATION,
                                      stop_reason=state.get("stop_reason"))
                jobs.finish(jobs.get(job.id), JobStatus.SUCCEEDED)
                sessions.transition(session, SessionState.AWAITING_CLARIFICATION.value,
                                    actor="agent", correlation_id=job.correlation_id,
                                    reason="agent needs recruiter clarification")
            elif status == "STOPPED":
                proposal = create_proposal(s, session, execution, state)
                executions.set_status(execution, ExecutionStatus.SUCCEEDED, finished_at=now(),
                                      stop_reason=state.get("stop_reason"))
                jobs.finish(jobs.get(job.id), JobStatus.SUCCEEDED)
                sessions.transition(session, SessionState.AWAITING_SHORTLIST_APPROVAL.value,
                                    actor="agent", correlation_id=job.correlation_id,
                                    reason=f"proposal v{proposal.version} ready for recruiter review",
                                    active_proposal_id=proposal.id)
                sessions.trace.add(session_id=session.id, execution_id=execution.id, job_id=job.id,
                                   event_type="PROPOSAL_CREATED", action="create_proposal",
                                   summary=f"proposal v{proposal.version} created",
                                   payload={"proposal_id": proposal.id, **proposal.summary},
                                   stop_reason=state.get("stop_reason"), actor="agent",
                                   requirement_version=proposal.requirement_version,
                                   correlation_id=job.correlation_id)
            else:
                raise RuntimeError(f"agent ended in unexpected status {status!r}")

    def _finalize_failed(self, job: ClaimedJob, progress: Progress | None,
                         exec_status: ExecutionStatus, code: str, message: str) -> None:
        with self.db.write() as s:
            self._fail_in_txn(s, job, exec_status, code, message)

    def _fail_in_txn(self, s, job: ClaimedJob, exec_status: ExecutionStatus, code: str,
                     message: str) -> None:
        self._fence(s, job)
        sessions, executions = SessionRepository(s), ExecutionRepository(s)
        jobs = JobRepository(s, is_sqlite=self.db.is_sqlite)
        session = sessions.get(job.session_id, for_update=True)
        execution = executions.by_id(job.execution_id, for_update=True)
        message = redact_text(message)[:300]
        executions.set_status(execution, exec_status, finished_at=now(), stop_reason=code,
                              error=message)
        jobs.finish(jobs.get(job.id), JobStatus.FAILED, message)
        if session.state == SessionState.RUNNING:
            sessions.transition(session, SessionState.FAILED.value, actor="system",
                                reason=f"execution {exec_status.value.lower()}: {code}",
                                correlation_id=job.correlation_id, last_error=message)
        sessions.trace.add(session_id=session.id, execution_id=execution.id, job_id=job.id,
                           event_type="EXECUTION_FAILED", action=code, summary=message,
                           error=message, stop_reason=code, actor="system",
                           correlation_id=job.correlation_id)

    def _cancel_in_txn(self, s, job: ClaimedJob, execution: m.AgentExecution, reason: str) -> None:
        executions = ExecutionRepository(s)
        jobs = JobRepository(s, is_sqlite=self.db.is_sqlite)
        row = jobs.get(job.id)
        if row is not None and row.status in {"RUNNING", "PENDING"}:
            jobs.finish(row, JobStatus.CANCELLED, reason)
        if execution.status in {ExecutionStatus.RUNNING, ExecutionStatus.QUEUED}:
            executions.set_status(execution, ExecutionStatus.CANCELLED, finished_at=now(),
                                  stop_reason="USER_CANCELLED", error=reason)
        sessions = SessionRepository(s)
        session = sessions.get(job.session_id, for_update=True)
        if session.state in {SessionState.RUNNING, SessionState.QUEUED}:
            sessions.transition(session, SessionState.CANCELLED.value, actor="system",
                                reason=reason, correlation_id=job.correlation_id)
        sessions.trace.add(session_id=session.id, execution_id=execution.id, job_id=job.id,
                           event_type="EXECUTION_CANCELLED", action="cancel", summary=reason,
                           stop_reason="USER_CANCELLED", actor="system",
                           correlation_id=job.correlation_id)

    def _finalize_cancelled(self, job: ClaimedJob, progress: Progress) -> None:
        with self.db.write() as s:
            self._fence(s, job)
            execution = ExecutionRepository(s).by_id(job.execution_id, for_update=True)
            self._cancel_in_txn(s, job, execution, "cancelled while running")

    def _release(self, job: ClaimedJob, reason: str) -> None:
        """Hand a running job back to the queue without consuming an attempt (graceful shutdown)."""
        try:
            with self.db.write() as s:
                self._fence(s, job)
                sessions, executions = SessionRepository(s), ExecutionRepository(s)
                row = JobRepository(s, is_sqlite=self.db.is_sqlite).get(job.id)
                row.status, row.claimed_by, row.lease_expires_at = "PENDING", None, None
                row.attempt, row.available_at = max(0, job.attempt - 1), now()
                execution = executions.by_id(job.execution_id, for_update=True)
                if execution.status == ExecutionStatus.RUNNING:
                    executions.set_status(execution, ExecutionStatus.QUEUED)
                session = sessions.get(job.session_id, for_update=True)
                if session.state == SessionState.RUNNING:
                    sessions.transition(session, SessionState.QUEUED.value, actor="system",
                                        reason=reason, correlation_id=job.correlation_id)
                sessions.trace.add(session_id=session.id, execution_id=execution.id, job_id=job.id,
                                   event_type="JOB_RELEASED", action="graceful_shutdown",
                                   summary=reason, actor="system", correlation_id=job.correlation_id)
        except LostLeaseError:
            return

    def _retry_or_fail(self, job: ClaimedJob, exc: BaseException) -> None:
        if isinstance(exc, LostLeaseError):
            return
        message = redact_text(f"{type(exc).__name__}: {exc}")
        log.warning("job %s attempt %d failed: %s", job.id, job.attempt, message)
        permanent = isinstance(exc, PermanentPortError)
        code = getattr(exc, "failure_code", None) or (
            "RESOURCE_UNAVAILABLE" if isinstance(exc, RetryablePortError) else "EXECUTION_ERROR")
        try:
            with self.db.write() as s:
                self._fence(s, job)
                if permanent or job.attempt >= job.max_attempts:
                    # Permanent errors (bad credentials, rejected requests) are not retried; a
                    # retryable error that exhausted its attempts fails with an explicit code.
                    self._fail_in_txn(s, job, ExecutionStatus.FAILED, code, message)
                    return
                sessions, executions = SessionRepository(s), ExecutionRepository(s)
                row = JobRepository(s, is_sqlite=self.db.is_sqlite).get(job.id)
                row.status, row.claimed_by, row.lease_expires_at = "PENDING", None, None
                row.available_at = now() + timedelta(seconds=RETRY_POLICY.delay(job.attempt))
                row.error = message[:500]
                execution = executions.by_id(job.execution_id, for_update=True)
                if execution.status == ExecutionStatus.RUNNING:
                    executions.set_status(execution, ExecutionStatus.QUEUED, error=message[:500])
                session = sessions.get(job.session_id, for_update=True)
                if session.state == SessionState.RUNNING:
                    sessions.transition(session, SessionState.QUEUED.value, actor="system",
                                        reason="recoverable execution error; retry scheduled",
                                        correlation_id=job.correlation_id)
                sessions.trace.add(session_id=session.id, execution_id=execution.id, job_id=job.id,
                                   event_type="EXECUTION_RETRY", action="retry_scheduled",
                                   summary=message[:300], error=message[:300], actor="system",
                                   payload={"attempt": job.attempt, "max_attempts": job.max_attempts},
                                   correlation_id=job.correlation_id)
        except LostLeaseError:
            return



class Heartbeat:
    """Renews the job lease and watches for cancellation from a dedicated thread."""

    def __init__(self, runner: JobRunner, job: ClaimedJob):
        self.runner, self.job = runner, job
        self.lost, self.cancelled = threading.Event(), threading.Event()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True, name=f"hb-{job.id[-6:]}")

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _loop(self) -> None:
        interval = max(0.2, self.runner.settings.job_lease_seconds / 4)
        while not self._stop.wait(interval):
            try:
                if self.runner._heartbeat(self.job):
                    self.cancelled.set()
            except LostLeaseError:
                self.lost.set()
                return
            except Exception:  # noqa: BLE001 - transient DB error: try again next tick
                log.warning("heartbeat for job %s failed transiently", self.job.id)
