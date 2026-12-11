"""Persistent repositories. Each takes the SQLAlchemy ``Session`` of the caller's unit of work, so a
service decides the transaction boundary and every repository call inside it commits or rolls back
together. All SQL is portable between SQLite and PostgreSQL.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.orm import Session, aliased

from talentscout.domain.errors import (
    ConcurrencyConflict,
    IdempotencyConflict,
    LostLease,
    NotFound,
    StaleCheckpoint,
)
from talentscout.domain.hashing import assessment_hash, canonical_json, sha256_hex
from talentscout.domain.lifecycle import (
    SESSION_TERMINAL,
    ExecutionStatus,
    JobStatus,
    check_execution_transition,
    check_session_transition,
)
from talentscout.persistence import models as m
from talentscout.persistence.models import now

MAX_PAYLOAD_CHARS = 4000


def bounded(payload: dict | None) -> dict:
    """Trace payloads are bounded; oversize values are replaced by a short preview."""
    payload = payload or {}
    text = canonical_json(payload)
    if len(text) <= MAX_PAYLOAD_CHARS:
        return json.loads(text)
    return {"truncated": True, "original_chars": len(text), "preview": text[:1000]}


class TraceRepository:
    def __init__(self, s: Session):
        self.s = s

    def add(self, *, session_id: str, event_type: str, action: str, summary: str,
            execution_id: str | None = None, job_id: str | None = None, step: int | None = None,
            payload: dict | None = None, requirement_version: int | None = None,
            candidate_counts: dict | None = None, model_id: str | None = None,
            usage: dict | None = None, latency_ms: float | None = None, error: str | None = None,
            stop_reason: str | None = None, actor: str | None = None,
            correlation_id: str | None = None) -> m.TraceEvent:
        event = m.TraceEvent(session_id=session_id, execution_id=execution_id, job_id=job_id,
                             event_type=event_type, step=step, action=action[:80],
                             summary=summary[:400], payload=bounded(payload),
                             requirement_version=requirement_version,
                             candidate_counts=candidate_counts, model_id=model_id, usage=usage,
                             latency_ms=latency_ms, error=(error or None) and error[:300],
                             stop_reason=stop_reason, actor=actor, correlation_id=correlation_id)
        self.s.add(event)
        return event

    def page(self, session_id: str, *, after_id: int = 0, limit: int = 50,
             execution_id: str | None = None, event_type: str | None = None) -> list[m.TraceEvent]:
        query = select(m.TraceEvent).where(m.TraceEvent.session_id == session_id,
                                           m.TraceEvent.id > after_id)
        if execution_id:
            query = query.where(m.TraceEvent.execution_id == execution_id)
        if event_type:
            query = query.where(m.TraceEvent.event_type == event_type)
        return list(self.s.scalars(query.order_by(m.TraceEvent.id).limit(limit)))


class SessionRepository:
    def __init__(self, s: Session):
        self.s = s
        self.trace = TraceRepository(s)

    def add(self, row: m.RecruitingSession) -> m.RecruitingSession:
        self.s.add(row)
        self.s.flush()
        return row

    def get(self, session_id: str, *, for_update: bool = False) -> m.RecruitingSession | None:
        query = select(m.RecruitingSession).where(m.RecruitingSession.id == session_id)
        if for_update:
            query = query.with_for_update()
        return self.s.scalars(query).first()

    def get_owned(self, session_id: str, owner_id: str, *,
                  for_update: bool = False) -> m.RecruitingSession:
        """Foreign sessions are indistinguishable from missing ones (no existence leak)."""
        row = self.get(session_id, for_update=for_update) if len(session_id) <= 40 else None
        if row is None or row.owner_id != owner_id:
            raise NotFound("session not found")
        return row

    def cas_update(self, row: m.RecruitingSession, expected_version: int | None = None,
                   **fields) -> m.RecruitingSession:
        """Optimistic concurrency: the UPDATE only matches the version this caller read."""
        version = row.state_version if expected_version is None else expected_version
        values = {**fields, "state_version": m.RecruitingSession.state_version + 1,
                  "updated_at": now()}
        result = self.s.execute(update(m.RecruitingSession).where(
            m.RecruitingSession.id == row.id,
            m.RecruitingSession.state_version == version).values(**values))
        if result.rowcount != 1:
            raise ConcurrencyConflict("session was modified concurrently; reload and retry",
                                      details={"expected_state_version": version})
        self.s.refresh(row)
        return row

    def transition(self, row: m.RecruitingSession, new_state: str, *, actor: str,
                   reason: str, correlation_id: str | None = None,
                   expected_version: int | None = None, **fields) -> m.RecruitingSession:
        check_session_transition(row.state, new_state)
        previous = row.state
        self.cas_update(row, expected_version, state=new_state, **fields)
        self.trace.add(session_id=row.id, event_type="STATE_TRANSITION",
                       action=f"{previous}->{new_state}", summary=reason, actor=actor,
                       execution_id=row.current_execution_id, correlation_id=correlation_id,
                       payload={"from": previous, "to": new_state,
                                "state_version": row.state_version})
        return row

    def expirable(self, cutoff: datetime, limit: int = 100) -> list[m.RecruitingSession]:
        skip = [s.value for s in SESSION_TERMINAL] + ["APPROVED_PENDING_SAVE", "RUNNING",
                                                      "QUEUED", "FAILED"]
        return list(self.s.scalars(select(m.RecruitingSession).where(
            m.RecruitingSession.expires_at <= cutoff,
            m.RecruitingSession.state.notin_(skip)).limit(limit)))


class RequirementRepository:
    def __init__(self, s: Session):
        self.s = s

    def add_version(self, session_id: str, version: int, requirements: list[dict], *, source: str,
                    created_by: str, change_id: str | None = None) -> m.RequirementVersion:
        mandatory = sorted(canonical_json(r) for r in requirements
                           if r.get("classification") == "MANDATORY")
        row = m.RequirementVersion(session_id=session_id, version=version,
                                   requirements=requirements, source=source, change_id=change_id,
                                   mandatory_fingerprint=sha256_hex(mandatory),
                                   created_by=created_by)
        self.s.add(row)
        self.s.flush()
        return row

    def get_version(self, session_id: str, version: int) -> m.RequirementVersion | None:
        return self.s.scalars(select(m.RequirementVersion).where(
            m.RequirementVersion.session_id == session_id,
            m.RequirementVersion.version == version)).first()

    def list_versions(self, session_id: str) -> list[m.RequirementVersion]:
        return list(self.s.scalars(select(m.RequirementVersion).where(
            m.RequirementVersion.session_id == session_id).order_by(m.RequirementVersion.version)))

    def add_change(self, row: m.RequirementChange) -> m.RequirementChange:
        self.s.add(row)
        self.s.flush()
        return row

    def get_change(self, session_id: str, change_id: str, *,
                   for_update: bool = False) -> m.RequirementChange:
        query = select(m.RequirementChange).where(m.RequirementChange.id == change_id,
                                                  m.RequirementChange.session_id == session_id)
        if for_update:
            query = query.with_for_update()
        row = self.s.scalars(query).first()
        if row is None:
            raise NotFound("requirement change not found")
        return row


class ExecutionRepository:
    def __init__(self, s: Session):
        self.s = s

    def add(self, row: m.AgentExecution) -> m.AgentExecution:
        self.s.add(row)
        self.s.flush()
        return row

    def get(self, session_id: str, execution_id: str, *,
            for_update: bool = False) -> m.AgentExecution:
        query = select(m.AgentExecution).where(m.AgentExecution.id == execution_id,
                                               m.AgentExecution.session_id == session_id)
        if for_update:
            query = query.with_for_update()
        row = self.s.scalars(query).first()
        if row is None:
            raise NotFound("execution not found")
        return row

    def by_id(self, execution_id: str, *, for_update: bool = False) -> m.AgentExecution:
        query = select(m.AgentExecution).where(m.AgentExecution.id == execution_id)
        if for_update:
            query = query.with_for_update()
        row = self.s.scalars(query).first()
        if row is None:
            raise NotFound("execution not found")
        return row

    def set_status(self, row: m.AgentExecution, status: ExecutionStatus | str,
                   **fields) -> m.AgentExecution:
        check_execution_transition(row.status, status)
        row.status = ExecutionStatus(status).value
        row.state_version += 1
        for key, value in fields.items():
            setattr(row, key, value)
        self.s.flush()
        return row


class JobRepository:
    def __init__(self, s: Session, *, is_sqlite: bool = True):
        self.s = s
        self.is_sqlite = is_sqlite

    def add(self, row: m.ExecutionJob) -> m.ExecutionJob:
        self.s.add(row)
        self.s.flush()
        return row

    def get(self, job_id: str) -> m.ExecutionJob | None:
        return self.s.get(m.ExecutionJob, job_id)

    def active_for_execution(self, execution_id: str) -> m.ExecutionJob | None:
        return self.s.scalars(select(m.ExecutionJob).where(
            m.ExecutionJob.execution_id == execution_id,
            m.ExecutionJob.status.in_(["PENDING", "RUNNING"]))).first()

    def latest_for_execution(self, execution_id: str) -> m.ExecutionJob | None:
        return self.s.scalars(select(m.ExecutionJob).where(
            m.ExecutionJob.execution_id == execution_id)
            .order_by(m.ExecutionJob.created_at.desc(), m.ExecutionJob.id.desc())).first()

    def pending_count(self) -> int:
        return self.s.scalar(select(func.count()).select_from(m.ExecutionJob).where(
            m.ExecutionJob.status == "PENDING")) or 0

    def lock_admission(self) -> None:
        """Serialise queue admission so the capacity check and the insert are one atomic step.

        SQLite: the write transaction already holds the database-wide write lock (BEGIN IMMEDIATE).
        PostgreSQL: a transaction-scoped advisory lock, released automatically at commit/rollback.
        """
        if not self.is_sqlite:
            self.s.execute(text("SELECT pg_advisory_xact_lock(hashtext('talentscout.queue.admission'))"))

    def pending_count_for_owner(self, owner_id: str) -> int:
        return self.s.scalar(
            select(func.count()).select_from(m.ExecutionJob)
            .join(m.RecruitingSession, m.RecruitingSession.id == m.ExecutionJob.session_id)
            .where(m.ExecutionJob.status == "PENDING", m.RecruitingSession.owner_id == owner_id)) or 0

    def recent_active_seconds(self, limit: int = 20) -> list[float]:
        rows = self.s.execute(
            select(m.AgentExecution.started_at, m.AgentExecution.finished_at)
            .where(m.AgentExecution.status == "SUCCEEDED", m.AgentExecution.started_at.is_not(None),
                   m.AgentExecution.finished_at.is_not(None))
            .order_by(m.AgentExecution.finished_at.desc()).limit(limit)).all()
        return [(b - a).total_seconds() for a, b in rows if b >= a]

    def claim_next(self, worker_id: str, lease_seconds: float,
                   max_active_per_owner: int = 0) -> m.ExecutionJob | None:
        """Atomic, fair claim. Among eligible jobs the owner with the fewest RUNNING jobs goes first
        (then FIFO), so one recruiter flooding the queue cannot starve others. The conditional UPDATE
        succeeds for exactly one worker per job."""
        running, owner = aliased(m.ExecutionJob), aliased(m.RecruitingSession)
        running_for_owner = (
            select(func.count(running.id)).select_from(running)
            .join(owner, owner.id == running.session_id)
            .where(running.status == "RUNNING", owner.owner_id == m.RecruitingSession.owner_id)
            .correlate(m.RecruitingSession).scalar_subquery())
        query = (select(m.ExecutionJob)
                 .join(m.RecruitingSession, m.RecruitingSession.id == m.ExecutionJob.session_id)
                 .where(m.ExecutionJob.status == "PENDING", m.ExecutionJob.available_at <= now()))
        if max_active_per_owner:
            query = query.where(running_for_owner < max_active_per_owner)
        query = query.order_by(running_for_owner, m.ExecutionJob.available_at,
                               m.ExecutionJob.created_at).limit(1)
        if not self.is_sqlite:
            query = query.with_for_update(skip_locked=True)
        job = self.s.scalars(query).first()
        if job is None:
            return None
        result = self.s.execute(update(m.ExecutionJob).where(
            m.ExecutionJob.id == job.id, m.ExecutionJob.status == "PENDING").values(
            status="RUNNING", claimed_by=worker_id, attempt=m.ExecutionJob.attempt + 1,
            lease_expires_at=now() + timedelta(seconds=lease_seconds), updated_at=now()))
        if result.rowcount != 1:
            return None
        self.s.refresh(job)
        return job

    def renew(self, job_id: str, worker_id: str, attempt: int, lease_seconds: float) -> None:
        """Fencing: only the current claimant of the current attempt may heartbeat or write."""
        result = self.s.execute(update(m.ExecutionJob).where(
            m.ExecutionJob.id == job_id, m.ExecutionJob.status == "RUNNING",
            m.ExecutionJob.claimed_by == worker_id, m.ExecutionJob.attempt == attempt).values(
            lease_expires_at=now() + timedelta(seconds=lease_seconds), updated_at=now()))
        if result.rowcount != 1:
            raise LostLease(job_id)

    def finish(self, job: m.ExecutionJob, status: JobStatus, error: str | None = None) -> None:
        job.status = status.value
        job.error = error[:500] if error else None
        job.lease_expires_at = None
        job.updated_at = now()
        self.s.flush()

    def expired_running(self, limit: int = 50) -> list[m.ExecutionJob]:
        return list(self.s.scalars(select(m.ExecutionJob).where(
            m.ExecutionJob.status == "RUNNING", m.ExecutionJob.lease_expires_at < now())
            .limit(limit)))


class CheckpointRepository:
    """Compact checkpoints: no profiles; assessments are stored once and referenced by hash."""

    def __init__(self, s: Session):
        self.s = s

    def _latest_row(self, execution_id: str) -> m.AgentCheckpoint | None:
        return self.s.scalars(select(m.AgentCheckpoint).where(
            m.AgentCheckpoint.execution_id == execution_id)
            .order_by(m.AgentCheckpoint.sequence.desc())).first()

    def latest_sequence(self, execution_id: str) -> int:
        row = self._latest_row(execution_id)
        return row.sequence if row else 0

    def latest_for_session(self, session_id: str) -> tuple[m.AgentCheckpoint | None, dict | None]:
        row = self.s.scalars(select(m.AgentCheckpoint).where(
            m.AgentCheckpoint.session_id == session_id)
            .order_by(m.AgentCheckpoint.created_at.desc(), m.AgentCheckpoint.id.desc())).first()
        return (row, self._hydrate(row)) if row else (None, None)

    def load_latest(self, execution_id: str) -> tuple[int, dict] | None:
        row = self._latest_row(execution_id)
        return (row.sequence, self._hydrate(row)) if row else None

    def save(self, *, execution_id: str, session_id: str, state: dict, expected_sequence: int,
             node: str, job_id: str | None = None) -> int:
        latest = self.latest_sequence(execution_id)
        if latest != expected_sequence:
            raise StaleCheckpoint("stale checkpoint write rejected",
                                  details={"expected_sequence": expected_sequence,
                                           "latest_sequence": latest})
        compact = self._compact(session_id, state)
        row = m.AgentCheckpoint(execution_id=execution_id, session_id=session_id,
                                sequence=latest + 1, node=node, job_id=job_id,
                                requirement_version=int(state.get("requirement_version", 1)),
                                state=compact, state_hash=sha256_hex(compact))
        self.s.add(row)
        self.s.flush()
        return row.sequence

    def prune(self, execution_id: str, keep_last: int = 5) -> int:
        """Retention: drop all but the newest ``keep_last`` checkpoints of an execution."""
        latest = self.latest_sequence(execution_id)
        rows = self.s.scalars(select(m.AgentCheckpoint).where(
            m.AgentCheckpoint.execution_id == execution_id,
            m.AgentCheckpoint.sequence <= latest - keep_last)).all()
        for row in rows:
            self.s.delete(row)
        return len(rows)

    def _compact(self, session_id: str, state: dict) -> dict:
        safe = json.loads(json.dumps(state, default=str))
        refs = {}
        versions = safe.get("profile_versions") or {}
        req_version = int(safe.get("requirement_version", 1))
        for pid, data in (safe.pop("assessments", None) or {}).items():
            digest = assessment_hash(data)
            refs[pid] = {"hash": digest, "profile_version": int(versions.get(pid, 1))}
            exists = self.s.scalars(select(m.AssessmentResult.id).where(
                m.AssessmentResult.session_id == session_id,
                m.AssessmentResult.profile_id == pid,
                m.AssessmentResult.assessment_hash == digest)).first()
            if not exists:
                self.s.add(m.AssessmentResult(
                    session_id=session_id, profile_id=pid,
                    profile_version=refs[pid]["profile_version"], requirement_version=req_version,
                    assessment_hash=digest, data=data,
                    eligibility=str(data["assessment"].get("eligibility"))))
        safe.pop("traces", None)
        safe["assessment_refs"] = refs
        self.s.flush()
        return safe

    def _hydrate(self, row: m.AgentCheckpoint) -> dict:
        state = json.loads(json.dumps(row.state))
        assessments = {}
        for pid, ref in state.pop("assessment_refs", {}).items():
            result = self.s.scalars(select(m.AssessmentResult).where(
                m.AssessmentResult.session_id == row.session_id,
                m.AssessmentResult.profile_id == pid,
                m.AssessmentResult.assessment_hash == ref["hash"])).first()
            if result is None:
                raise RuntimeError(f"checkpoint references missing assessment for {pid}")
            assessments[pid] = result.data
        state["assessments"] = assessments
        state["traces"] = []
        return state

    def assessment_for(self, session_id: str, profile_id: str,
                       digest: str) -> m.AssessmentResult | None:
        return self.s.scalars(select(m.AssessmentResult).where(
            m.AssessmentResult.session_id == session_id,
            m.AssessmentResult.profile_id == profile_id,
            m.AssessmentResult.assessment_hash == digest)).first()

    def invalidate_assessments(self, session_id: str, below_version: int) -> int:
        result = self.s.execute(update(m.AssessmentResult).where(
            m.AssessmentResult.session_id == session_id,
            m.AssessmentResult.requirement_version < below_version,
            m.AssessmentResult.status == "VALID").values(status="INVALIDATED"))
        return result.rowcount


class ClarificationRepository:
    def __init__(self, s: Session):
        self.s = s

    def open_for_session(self, session_id: str) -> list[m.Clarification]:
        return list(self.s.scalars(select(m.Clarification).where(
            m.Clarification.session_id == session_id, m.Clarification.status == "OPEN")
            .order_by(m.Clarification.position)))

    def all_for_session(self, session_id: str) -> list[m.Clarification]:
        return list(self.s.scalars(select(m.Clarification).where(
            m.Clarification.session_id == session_id)
            .order_by(m.Clarification.created_at, m.Clarification.position)))


class ProposalRepository:
    def __init__(self, s: Session):
        self.s = s

    def next_version(self, session_id: str) -> int:
        return (self.s.scalar(select(func.max(m.ShortlistProposal.version)).where(
            m.ShortlistProposal.session_id == session_id)) or 0) + 1

    def get(self, session_id: str, proposal_id: str, *,
            for_update: bool = False) -> m.ShortlistProposal:
        query = select(m.ShortlistProposal).where(m.ShortlistProposal.id == proposal_id,
                                                  m.ShortlistProposal.session_id == session_id)
        if for_update:
            query = query.with_for_update()
        row = self.s.scalars(query).first()
        if row is None:
            raise NotFound("proposal not found")
        return row

    def list(self, session_id: str, *, after_version: int = 0,
             limit: int = 20) -> list[m.ShortlistProposal]:
        return list(self.s.scalars(select(m.ShortlistProposal).where(
            m.ShortlistProposal.session_id == session_id,
            m.ShortlistProposal.version > after_version)
            .order_by(m.ShortlistProposal.version).limit(limit)))

    def candidates(self, proposal_id: str, *, offset: int = 0,
                   limit: int = 50) -> list[m.ProposalCandidate]:
        return list(self.s.scalars(select(m.ProposalCandidate).where(
            m.ProposalCandidate.proposal_id == proposal_id)
            .order_by(m.ProposalCandidate.category, m.ProposalCandidate.rank)
            .offset(offset).limit(limit)))

    def candidate_count(self, proposal_id: str) -> int:
        return self.s.scalar(select(func.count()).select_from(m.ProposalCandidate).where(
            m.ProposalCandidate.proposal_id == proposal_id)) or 0

    def all_candidates(self, proposal_id: str) -> list[m.ProposalCandidate]:
        return list(self.s.scalars(select(m.ProposalCandidate).where(
            m.ProposalCandidate.proposal_id == proposal_id)
            .order_by(m.ProposalCandidate.category, m.ProposalCandidate.rank)))

    def open_for_session(self, session_id: str) -> list[m.ShortlistProposal]:
        return list(self.s.scalars(select(m.ShortlistProposal).where(
            m.ShortlistProposal.session_id == session_id,
            m.ShortlistProposal.status == "PROPOSED")))


class ApprovalRepository:
    def __init__(self, s: Session):
        self.s = s

    def _one(self, column, value, for_update):
        query = select(m.ApprovalRecord).where(column == value)
        if for_update:
            query = query.with_for_update()
        return self.s.scalars(query).first()

    def by_proposal(self, proposal_id: str, *, for_update: bool = False):
        return self._one(m.ApprovalRecord.proposal_id, proposal_id, for_update)

    def by_reference(self, reference: str, *, for_update: bool = False):
        return self._one(m.ApprovalRecord.approval_reference, reference, for_update)

    def get(self, approval_id: str, *, for_update: bool = False):
        return self._one(m.ApprovalRecord.id, approval_id, for_update)

    def for_session(self, session_id: str) -> list[m.ApprovalRecord]:
        return list(self.s.scalars(select(m.ApprovalRecord).where(
            m.ApprovalRecord.session_id == session_id).order_by(m.ApprovalRecord.approved_at)))

    def due_for_save(self, limit: int = 20) -> list[m.ApprovalRecord]:
        return list(self.s.scalars(select(m.ApprovalRecord).where(
            m.ApprovalRecord.save_status == "PENDING", m.ApprovalRecord.status == "ACTIVE",
            (m.ApprovalRecord.next_save_attempt_at.is_(None))
            | (m.ApprovalRecord.next_save_attempt_at <= now())).limit(limit)))


class ShortlistRepository:
    def __init__(self, s: Session):
        self.s = s

    def by_approval(self, approval_id: str):
        return self.s.scalars(select(m.ApprovedShortlist).where(
            m.ApprovedShortlist.approval_id == approval_id)).first()

    def for_session(self, session_id: str) -> list[m.ApprovedShortlist]:
        return list(self.s.scalars(select(m.ApprovedShortlist).where(
            m.ApprovedShortlist.session_id == session_id).order_by(m.ApprovedShortlist.saved_at)))


class IdempotencyRepository:
    """Scoped keys + request fingerprints. Written in the SAME transaction as the operation, so a
    record exists if and only if the operation committed."""

    def __init__(self, s: Session):
        self.s = s

    def replay(self, scope: str, key: str, fingerprint: str) -> m.IdempotencyRecord | None:
        row = self.s.scalars(select(m.IdempotencyRecord).where(
            m.IdempotencyRecord.scope == scope, m.IdempotencyRecord.key == key)).first()
        if row is None:
            return None
        if row.fingerprint != fingerprint:
            raise IdempotencyConflict("idempotency key was already used with a different request",
                                      details={"key": key})
        return row

    def store(self, scope: str, key: str, fingerprint: str, status: int, body: dict,
              resource_id: str | None = None) -> None:
        self.s.add(m.IdempotencyRecord(scope=scope, key=key, fingerprint=fingerprint,
                                       response_status=status, response_body=body,
                                       resource_id=resource_id))
        self.s.flush()

    def purge_older_than(self, cutoff: datetime) -> int:
        return self.s.execute(delete(m.IdempotencyRecord).where(
            m.IdempotencyRecord.created_at < cutoff)).rowcount
