"""SQLAlchemy schema. Portable types only (JSON, String, Integer, DateTime) so PostgreSQL works.

Retention notes (see docs/persistence.md): checkpoints are prunable except the newest per execution;
trace events and idempotency records are time-bounded; approvals, approved shortlists and
requirement versions are audit records and are never deleted by the application.
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

NAMING = {"ix": "ix_%(column_0_label)s", "uq": "uq_%(table_name)s_%(column_0_name)s",
          "ck": "ck_%(table_name)s_%(constraint_name)s",
          "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
          "pk": "pk_%(table_name)s"}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)


class UTCDateTime(TypeDecorator):
    """Store naive UTC (SQLite has no tz); always return aware UTC datetimes."""
    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetime not allowed")
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value, dialect):
        return None if value is None else value.replace(tzinfo=UTC)


JSONType = JSON().with_variant(JSONB(), "postgresql")


def now() -> datetime:
    return datetime.now(UTC)


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def _id(prefix: str):
    return mapped_column(String(40), primary_key=True, default=lambda: new_id(prefix))


class RecruitingSession(Base):
    __tablename__ = "recruiting_sessions"
    id: Mapped[str] = _id("ses")
    owner_id: Mapped[str] = mapped_column(String(120), index=True)
    title: Mapped[str | None] = mapped_column(String(200))
    brief_text: Mapped[str] = mapped_column(Text)
    state: Mapped[str] = mapped_column(String(40))
    state_version: Mapped[int] = mapped_column(Integer, default=1)  # optimistic concurrency token
    requirement_version: Mapped[int] = mapped_column(Integer, default=0)
    current_execution_id: Mapped[str | None] = mapped_column(String(40))
    active_proposal_id: Mapped[str | None] = mapped_column(String(40))
    pending_change_id: Mapped[str | None] = mapped_column(String(40))
    last_error: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=now)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    __table_args__ = (Index("ix_sessions_owner_created", "owner_id", "created_at"),
                      Index("ix_sessions_state_expiry", "state", "expires_at"))


class RequirementVersion(Base):
    __tablename__ = "requirement_versions"
    id: Mapped[str] = _id("rqv")
    session_id: Mapped[str] = mapped_column(ForeignKey("recruiting_sessions.id"))
    version: Mapped[int] = mapped_column(Integer)
    requirements: Mapped[list] = mapped_column(JSONType)
    mandatory_fingerprint: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(40))  # INTERPRETATION | APPROVED_CHANGE
    change_id: Mapped[str | None] = mapped_column(String(40))
    created_by: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=now)
    __table_args__ = (UniqueConstraint("session_id", "version"),)


class RequirementChange(Base):
    __tablename__ = "requirement_changes"
    id: Mapped[str] = _id("chg")
    session_id: Mapped[str] = mapped_column(ForeignKey("recruiting_sessions.id"), index=True)
    base_version: Mapped[int] = mapped_column(Integer)
    operation: Mapped[dict] = mapped_column(JSONType)
    proposed_requirements: Mapped[list] = mapped_column(JSONType)
    effect: Mapped[dict] = mapped_column(JSONType)
    status: Mapped[str] = mapped_column(String(20))  # PENDING|APPROVED|REJECTED|SUPERSEDED
    requested_by: Mapped[str] = mapped_column(String(120))
    decided_by: Mapped[str | None] = mapped_column(String(120))
    resulting_version: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=now)
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class AgentExecution(Base):
    __tablename__ = "agent_executions"
    id: Mapped[str] = _id("exe")
    session_id: Mapped[str] = mapped_column(ForeignKey("recruiting_sessions.id"))
    parent_execution_id: Mapped[str | None] = mapped_column(String(40))
    kind: Mapped[str] = mapped_column(String(20))  # INITIAL|NEW|REFINEMENT
    mode: Mapped[str] = mapped_column(String(20))  # deterministic|live
    status: Mapped[str] = mapped_column(String(40))
    limits: Mapped[dict] = mapped_column(JSONType)
    usage: Mapped[dict] = mapped_column(JSONType, default=dict)
    steps: Mapped[int] = mapped_column(Integer, default=0)
    stop_reason: Mapped[str | None] = mapped_column(String(80))
    error: Mapped[str | None] = mapped_column(String(500))
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    state_version: Mapped[int] = mapped_column(Integer, default=1)
    correlation_id: Mapped[str | None] = mapped_column(String(64))
    created_by: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=now)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    __table_args__ = (Index("ix_executions_session_created", "session_id", "created_at"),
                      Index("ix_executions_status", "status"))


class ExecutionJob(Base):
    """Durable unit of work. A distributed worker only needs to implement claim/heartbeat/complete."""
    __tablename__ = "execution_jobs"
    id: Mapped[str] = _id("job")
    execution_id: Mapped[str] = mapped_column(ForeignKey("agent_executions.id"))
    session_id: Mapped[str] = mapped_column(ForeignKey("recruiting_sessions.id"))
    status: Mapped[str] = mapped_column(String(20))  # PENDING|RUNNING|SUCCEEDED|FAILED|CANCELLED
    reason: Mapped[str] = mapped_column(String(40))  # START|CLARIFICATION|REFINEMENT|REQUIREMENT_CHANGE
    attempt: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    claimed_by: Mapped[str | None] = mapped_column(String(80))
    lease_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    available_at: Mapped[datetime] = mapped_column(UTCDateTime, default=now)
    deadline_seconds: Mapped[float] = mapped_column(Float, default=300.0)
    error: Mapped[str | None] = mapped_column(String(500))
    correlation_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=now)
    __table_args__ = (
        Index("ix_jobs_pending", "status", "available_at"),
        Index("ix_jobs_execution", "execution_id"),
        # Per-session execution limit enforced by the database, not by process-local locks.
        Index("uq_jobs_one_active_per_session", "session_id", unique=True,
              sqlite_where=text("status IN ('PENDING','RUNNING')"),
              postgresql_where=text("status IN ('PENDING','RUNNING')")),
    )


class AgentCheckpoint(Base):
    __tablename__ = "agent_checkpoints"
    id: Mapped[str] = _id("ckp")
    execution_id: Mapped[str] = mapped_column(ForeignKey("agent_executions.id"))
    session_id: Mapped[str] = mapped_column(ForeignKey("recruiting_sessions.id"))
    sequence: Mapped[int] = mapped_column(Integer)
    requirement_version: Mapped[int] = mapped_column(Integer)
    node: Mapped[str] = mapped_column(String(40))
    job_id: Mapped[str | None] = mapped_column(String(40))
    state: Mapped[dict] = mapped_column(JSONType)  # compact: no profiles, assessments by reference
    state_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=now)
    __table_args__ = (UniqueConstraint("execution_id", "sequence"),
                      Index("ix_checkpoints_session", "session_id", "created_at"))


class AssessmentResult(Base):
    """Bounded assessment per (session, candidate, profile version); checkpoints reference by hash."""
    __tablename__ = "assessment_results"
    id: Mapped[str] = _id("asr")
    session_id: Mapped[str] = mapped_column(ForeignKey("recruiting_sessions.id"))
    profile_id: Mapped[str] = mapped_column(String(80))
    profile_version: Mapped[int] = mapped_column(Integer)
    requirement_version: Mapped[int] = mapped_column(Integer)
    assessment_hash: Mapped[str] = mapped_column(String(64))
    eligibility: Mapped[str] = mapped_column(String(20))
    data: Mapped[dict] = mapped_column(JSONType)
    status: Mapped[str] = mapped_column(String(20), default="VALID")  # VALID|INVALIDATED
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=now)
    __table_args__ = (UniqueConstraint("session_id", "profile_id", "assessment_hash"),
                      Index("ix_assessments_session_req", "session_id", "requirement_version"))


class Clarification(Base):
    __tablename__ = "clarifications"
    id: Mapped[str] = _id("clq")
    session_id: Mapped[str] = mapped_column(ForeignKey("recruiting_sessions.id"), index=True)
    execution_id: Mapped[str] = mapped_column(ForeignKey("agent_executions.id"))
    position: Mapped[int] = mapped_column(Integer)
    question: Mapped[str] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(20), default="OPEN")  # OPEN|ANSWERED
    response: Mapped[str | None] = mapped_column(Text)
    answered_by: Mapped[str | None] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=now)
    answered_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class RecruiterFeedback(Base):
    __tablename__ = "recruiter_feedback"
    id: Mapped[str] = _id("fbk")
    session_id: Mapped[str] = mapped_column(ForeignKey("recruiting_sessions.id"), index=True)
    execution_id: Mapped[str | None] = mapped_column(String(40))
    author_id: Mapped[str] = mapped_column(String(120))
    text: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(30))  # PREFERENCE|MANDATORY_CHANGE
    requirement_change_id: Mapped[str | None] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=now)


class ShortlistProposal(Base):
    __tablename__ = "shortlist_proposals"
    id: Mapped[str] = _id("prp")
    session_id: Mapped[str] = mapped_column(ForeignKey("recruiting_sessions.id"))
    execution_id: Mapped[str] = mapped_column(ForeignKey("agent_executions.id"))
    version: Mapped[int] = mapped_column(Integer)
    requirement_version: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20))  # PROPOSED|APPROVED|REJECTED|SUPERSEDED|INVALIDATED
    content_hash: Mapped[str] = mapped_column(String(64))
    summary: Mapped[dict] = mapped_column(JSONType)
    stop_reason: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=now)
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    decision_reason: Mapped[str | None] = mapped_column(String(300))
    __table_args__ = (UniqueConstraint("session_id", "version"),
                      Index("ix_proposals_session_status", "session_id", "status"))


class ProposalCandidate(Base):
    __tablename__ = "proposal_candidates"
    id: Mapped[str] = _id("pcd")
    proposal_id: Mapped[str] = mapped_column(ForeignKey("shortlist_proposals.id"))
    rank: Mapped[int] = mapped_column(Integer)
    category: Mapped[str] = mapped_column(String(20))  # QUALIFIED|PROVISIONAL|TRANSFERABLE
    profile_id: Mapped[str] = mapped_column(String(80))
    profile_version: Mapped[int] = mapped_column(Integer)
    assessment_hash: Mapped[str] = mapped_column(String(64))
    score: Mapped[float] = mapped_column(Float)
    explanation: Mapped[str] = mapped_column(String(600))
    unresolved: Mapped[list] = mapped_column(JSONType, default=list)
    __table_args__ = (UniqueConstraint("proposal_id", "category", "profile_id"),
                      Index("ix_pcand_proposal_rank", "proposal_id", "category", "rank"))


class ApprovalRecord(Base):
    __tablename__ = "approval_records"
    id: Mapped[str] = _id("apv")
    session_id: Mapped[str] = mapped_column(ForeignKey("recruiting_sessions.id"))
    proposal_id: Mapped[str] = mapped_column(ForeignKey("shortlist_proposals.id"))
    proposal_version: Mapped[int] = mapped_column(Integer)
    requirement_version: Mapped[int] = mapped_column(Integer)
    content_hash: Mapped[str] = mapped_column(String(64))
    candidate_ids: Mapped[list] = mapped_column(JSONType)
    profile_versions: Mapped[dict] = mapped_column(JSONType)
    assessment_hashes: Mapped[dict] = mapped_column(JSONType)
    approver_id: Mapped[str] = mapped_column(String(120))
    approved_at: Mapped[datetime] = mapped_column(UTCDateTime, default=now)
    approval_reference: Mapped[str] = mapped_column(String(80), unique=True)
    status: Mapped[str] = mapped_column(String(20), default="ACTIVE")  # ACTIVE|REVOKED|SUPERSEDED
    revoked_reason: Mapped[str | None] = mapped_column(String(300))
    save_status: Mapped[str] = mapped_column(String(20), default="PENDING")  # PENDING|SAVED|FAILED
    save_attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_save_attempt_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_save_error: Mapped[str | None] = mapped_column(String(300))
    correlation_id: Mapped[str | None] = mapped_column(String(64))
    # One approval per proposal: double approval is impossible at the schema level.
    __table_args__ = (UniqueConstraint("proposal_id"),
                      Index("ix_approvals_session", "session_id"),
                      Index("ix_approvals_pending_save", "save_status", "next_save_attempt_at"))


class ApprovedShortlist(Base):
    __tablename__ = "approved_shortlists"
    id: Mapped[str] = _id("shl")
    session_id: Mapped[str] = mapped_column(ForeignKey("recruiting_sessions.id"))
    proposal_id: Mapped[str] = mapped_column(ForeignKey("shortlist_proposals.id"))
    approval_id: Mapped[str] = mapped_column(ForeignKey("approval_records.id"))
    version: Mapped[int] = mapped_column(Integer, default=1)
    requirement_version: Mapped[int] = mapped_column(Integer)
    content_hash: Mapped[str] = mapped_column(String(64))
    candidate_ids: Mapped[list] = mapped_column(JSONType)
    profile_versions: Mapped[dict] = mapped_column(JSONType)
    idempotency_key: Mapped[str] = mapped_column(String(200))
    saved_via: Mapped[str] = mapped_column(String(20), default="mcp")
    correlation_id: Mapped[str | None] = mapped_column(String(64))
    saved_at: Mapped[datetime] = mapped_column(UTCDateTime, default=now)
    __table_args__ = (UniqueConstraint("approval_id"), UniqueConstraint("proposal_id"),
                      Index("ix_shortlists_session", "session_id"))


class TraceEvent(Base):
    __tablename__ = "trace_events"
    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"),
                                    primary_key=True, autoincrement=True)  # also the page cursor
    session_id: Mapped[str] = mapped_column(String(40))
    execution_id: Mapped[str | None] = mapped_column(String(40))
    job_id: Mapped[str | None] = mapped_column(String(40))
    event_type: Mapped[str] = mapped_column(String(30))
    step: Mapped[int | None] = mapped_column(Integer)
    action: Mapped[str] = mapped_column(String(80))
    summary: Mapped[str] = mapped_column(String(400))
    payload: Mapped[dict] = mapped_column(JSONType, default=dict)
    requirement_version: Mapped[int | None] = mapped_column(Integer)
    candidate_counts: Mapped[dict | None] = mapped_column(JSONType)
    model_id: Mapped[str | None] = mapped_column(String(80))
    usage: Mapped[dict | None] = mapped_column(JSONType)
    latency_ms: Mapped[float | None] = mapped_column(Float)
    error: Mapped[str | None] = mapped_column(String(300))
    stop_reason: Mapped[str | None] = mapped_column(String(80))
    actor: Mapped[str | None] = mapped_column(String(120))
    correlation_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=now)
    __table_args__ = (Index("ix_trace_session_id", "session_id", "id"),
                      Index("ix_trace_execution_id", "execution_id", "id"))


class IdempotencyRecord(Base):
    __tablename__ = "idempotency_records"
    id: Mapped[str] = _id("idm")
    scope: Mapped[str] = mapped_column(String(300))  # actor | operation | target
    key: Mapped[str] = mapped_column(String(200))
    fingerprint: Mapped[str] = mapped_column(String(64))
    response_status: Mapped[int] = mapped_column(Integer)
    response_body: Mapped[dict] = mapped_column(JSONType)
    resource_id: Mapped[str | None] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=now)
    __table_args__ = (UniqueConstraint("scope", "key"), Index("ix_idem_created", "created_at"))
