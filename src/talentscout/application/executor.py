"""Bounded local executor: N worker threads claiming durable jobs from the database.

There is no in-memory queue: the queue *is* the ``execution_jobs`` table, so it is bounded by
``max_pending_jobs`` (enforced at enqueue) and survives restarts. A distributed deployment replaces
only this module's threads with workers that call the same ``JobQueue`` methods.
"""
from __future__ import annotations

import logging
import os
import threading
import time
import uuid
from datetime import timedelta

from talentscout.application.approvals import ShortlistSaveService
from talentscout.application.runner import ClaimedJob, JobRunner
from talentscout.application.sessions import SessionService
from talentscout.application.settings import AppSettings
from talentscout.domain.lifecycle import ExecutionStatus, JobStatus, SessionState
from talentscout.persistence.db import Database
from talentscout.persistence.models import now
from talentscout.persistence.repositories import (
    ExecutionRepository,
    IdempotencyRepository,
    JobRepository,
    SessionRepository,
)

log = logging.getLogger("talentscout.executor")


class JobQueue:
    """Claim / recover operations. Stateless: every guarantee comes from the database."""

    def __init__(self, db: Database, settings: AppSettings):
        self.db = db
        self.settings = settings

    def claim(self, worker_id: str) -> ClaimedJob | None:
        return self.db.transact(lambda s: self._claim(s, worker_id))

    def _claim(self, s, worker_id: str) -> ClaimedJob | None:
        jobs = JobRepository(s, is_sqlite=self.db.is_sqlite)
        job = jobs.claim_next(worker_id, self.settings.job_lease_seconds,
                              self.settings.max_active_jobs_per_recruiter)
        if job is None:
            return None
        executions, sessions = ExecutionRepository(s), SessionRepository(s)
        execution = executions.by_id(job.execution_id, for_update=True)
        session = sessions.get(job.session_id, for_update=True)
        if execution.cancel_requested or session.state in {
                SessionState.CANCELLED, SessionState.EXPIRED}:
            jobs.finish(job, JobStatus.CANCELLED, "session no longer active")
            if execution.status == ExecutionStatus.QUEUED:
                executions.set_status(execution, ExecutionStatus.CANCELLED, finished_at=now(),
                                      stop_reason="USER_CANCELLED")
            return None
        if execution.status == ExecutionStatus.QUEUED:
            executions.set_status(execution, ExecutionStatus.RUNNING,
                                  started_at=execution.started_at or now())
        if session.state == SessionState.QUEUED:
            sessions.transition(session, SessionState.RUNNING.value, actor="worker",
                                reason=f"job claimed by {worker_id} (attempt {job.attempt})",
                                correlation_id=job.correlation_id)
        return ClaimedJob(id=job.id, execution_id=job.execution_id, session_id=job.session_id,
                          attempt=job.attempt, max_attempts=job.max_attempts,
                          worker_id=worker_id, deadline_seconds=job.deadline_seconds,
                          correlation_id=job.correlation_id, mode=execution.mode)

    def recover_expired(self) -> int:
        """Re-queue (or fail) jobs whose worker stopped heartbeating."""
        recovered = 0
        with self.db.read() as s:
            ids = [j.id for j in JobRepository(s).expired_running()]
        for job_id in ids:
            with self.db.write() as s:
                jobs = JobRepository(s, is_sqlite=self.db.is_sqlite)
                job = jobs.get(job_id)
                if job is None or job.status != "RUNNING" or job.lease_expires_at >= now():
                    continue
                executions, sessions = ExecutionRepository(s), SessionRepository(s)
                execution = executions.by_id(job.execution_id, for_update=True)
                session = sessions.get(job.session_id, for_update=True)
                lost_worker = job.claimed_by
                if job.attempt >= job.max_attempts:
                    jobs.finish(job, JobStatus.FAILED, "WORKER_LOST: attempts exhausted")
                    if execution.status == ExecutionStatus.RUNNING:
                        executions.set_status(execution, ExecutionStatus.FAILED, finished_at=now(),
                                              stop_reason="WORKER_LOST",
                                              error="worker lost; attempts exhausted")
                    if session.state == SessionState.RUNNING:
                        sessions.transition(session, SessionState.FAILED.value, actor="system",
                                            reason="worker lost; attempts exhausted",
                                            last_error="worker lost; attempts exhausted")
                    action = "failed"
                else:
                    job.status, job.claimed_by, job.lease_expires_at = "PENDING", None, None
                    job.available_at, job.updated_at = now(), now()
                    if execution.status == ExecutionStatus.RUNNING:
                        executions.set_status(execution, ExecutionStatus.QUEUED)
                    if session.state == SessionState.RUNNING:
                        sessions.transition(session, SessionState.QUEUED.value, actor="system",
                                            reason="worker lease expired; job re-queued for resume")
                    action = "requeued"
                sessions.trace.add(
                    session_id=session.id, execution_id=execution.id, job_id=job.id,
                    event_type="RECOVERY", action=f"job_{action}",
                    summary=f"lease of worker {lost_worker} expired; job {action}",
                    payload={"lost_worker": lost_worker, "attempt": job.attempt},
                    actor="system", correlation_id=job.correlation_id)
                recovered += 1
        return recovered


class LocalExecutor:
    def __init__(self, db: Database, settings: AppSettings, runner: JobRunner,
                 saver: ShortlistSaveService, sessions: SessionService, resources=None):
        self.db, self.settings, self.runner = db, settings, runner
        self.saver, self.sessions = saver, sessions
        self.resources = resources  # ResourceManager | None (None = per-job lifecycle)
        self.peak_active = 0
        self.jobs_started = 0
        self.jobs_finished = 0
        self.stopping = False
        self.queue = JobQueue(db, settings)
        self.instance_id = f"{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._threads: list[threading.Thread] = []
        self.active = 0
        self._lock = threading.Lock()

    def start(self) -> None:
        self.queue.recover_expired()
        if self.resources is not None:
            self.resources.start_async()  # warm MCP/encoder in the background; workers wait for it
        for index in range(self.settings.worker_count):
            thread = threading.Thread(target=self._worker, args=(index,), daemon=True,
                                      name=f"ts-worker-{index}")
            thread.start()
            self._threads.append(thread)
        sweeper = threading.Thread(target=self._sweeper, daemon=True, name="ts-sweeper")
        sweeper.start()
        self._threads.append(sweeper)

    def stop(self, timeout: float | None = None) -> None:
        """Graceful shutdown: stop claiming, give running jobs ``shutdown_grace_seconds`` to finish,
        then release the remainder to the queue (resumable from their last checkpoint)."""
        grace = self.settings.shutdown_grace_seconds if timeout is None else timeout
        self.stopping = True
        self._stop.set()
        self._wake.set()
        deadline = time.monotonic() + grace
        for thread in self._threads:
            thread.join(timeout=max(0.0, deadline - time.monotonic()))
        if any(t.is_alive() for t in self._threads):
            log.warning("shutdown grace expired; releasing %d running job(s)", self.active)
            self.runner.abort.set()
            for thread in self._threads:
                thread.join(timeout=15)
        self._threads.clear()
        if self.resources is not None:
            self.resources.stop()

    def wake(self) -> None:
        self._wake.set()

    def alive(self) -> bool:
        return any(t.is_alive() for t in self._threads)

    def stats(self) -> dict:
        return {"workers": self.settings.worker_count, "active": self.active,
                "peak_active": self.peak_active, "jobs_started": self.jobs_started,
                "jobs_finished": self.jobs_finished, "stopping": self.stopping}

    def _worker(self, index: int) -> None:
        worker_id = f"{self.instance_id}:{index}"
        slot = self.resources.slot(index) if self.resources is not None else None
        while not self._stop.is_set():
            if slot is not None and not slot.ready():
                # Never claim work this worker cannot run: bring resources up first (bounded backoff).
                if not slot.try_start():
                    self._stop.wait(0.5)
                continue
            try:
                job = self.queue.claim(worker_id)
            except Exception:
                log.exception("claim failed")
                job = None
            if job is None:
                self._wake.wait(self.settings.poll_interval_seconds)
                self._wake.clear()
                continue
            with self._lock:
                self.active += 1
                self.jobs_started += 1
                self.peak_active = max(self.peak_active, self.active)
            try:
                self.runner.run(job, slot)
            except Exception:
                log.exception("runner crashed for job %s", job.id)
            finally:
                with self._lock:
                    self.active -= 1
                    self.jobs_finished += 1

    def _sweeper(self) -> None:
        last_purge = 0.0
        while not self._stop.wait(self.settings.sweep_interval_seconds):
            for name, fn in (("recover", self.queue.recover_expired),
                             ("expire", self.sessions.expire_stale),
                             ("reconcile_saves", self.saver.reconcile)):
                try:
                    fn()
                except Exception:
                    log.exception("sweeper task %s failed", name)
            last_purge += self.settings.sweep_interval_seconds
            if last_purge >= 300:
                last_purge = 0.0
                with self.db.write() as s:
                    IdempotencyRepository(s).purge_older_than(
                        now() - timedelta(hours=self.settings.idempotency_ttl_hours))
