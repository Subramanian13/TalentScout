"""Session service: creation, inspection, cancellation and expiry."""
from datetime import timedelta

from sqlalchemy.orm import Session

from talentscout.application.idempotency import RequestContext, run_idempotent
from talentscout.application.settings import AppSettings
from talentscout.application.views import session_view
from talentscout.domain.lifecycle import SESSION_TERMINAL, ExecutionStatus, JobStatus, SessionState
from talentscout.persistence import models as m
from talentscout.persistence.db import Database
from talentscout.persistence.models import now
from talentscout.persistence.repositories import (
    ApprovalRepository,
    ExecutionRepository,
    JobRepository,
    ProposalRepository,
    RequirementRepository,
    SessionRepository,
)


class SessionService:
    def __init__(self, db: Database, settings: AppSettings):
        self.db = db
        self.settings = settings

    def create(self, ctx: RequestContext, body: dict) -> tuple[int, dict, bool]:
        def handler(s: Session):
            repo = SessionRepository(s)
            row = repo.add(m.RecruitingSession(
                owner_id=ctx.recruiter_id, title=body.get("title"), brief_text=body["brief_text"],
                state=SessionState.CREATED.value,
                expires_at=now() + timedelta(hours=self.settings.session_ttl_hours)))
            repo.trace.add(session_id=row.id, event_type="SESSION_CREATED", action="create_session",
                           summary="recruiting session created", actor=ctx.recruiter_id,
                           correlation_id=ctx.correlation_id)
            return 201, session_view(row), row.id
        return run_idempotent(self.db, ctx, operation="create_session", target="-", request=body,
                              handler=handler)

    def get(self, ctx: RequestContext, session_id: str) -> dict:
        with self.db.read() as s:
            row = SessionRepository(s).get_owned(session_id, ctx.recruiter_id)
            expired = (row.expires_at is not None and row.expires_at <= now()
                       and SessionState(row.state) not in SESSION_TERMINAL)
        if expired:
            self.expire_stale()
        with self.db.read() as s:
            return session_view(SessionRepository(s).get_owned(session_id, ctx.recruiter_id))

    def cancel(self, ctx: RequestContext, session_id: str) -> dict:
        with self.db.write() as s:
            repo = SessionRepository(s)
            session = repo.get_owned(session_id, ctx.recruiter_id, for_update=True)
            if session.state == SessionState.CANCELLED:
                return session_view(session)  # naturally idempotent
            repo.transition(session, SessionState.CANCELLED.value, actor=ctx.recruiter_id,
                            reason="cancelled by recruiter", correlation_id=ctx.correlation_id,
                            pending_change_id=None)
            self._cancel_work(s, session, "session cancelled")
            return session_view(session)

    def _cancel_work(self, s: Session, session: m.RecruitingSession, reason: str) -> None:
        executions, jobs = ExecutionRepository(s), JobRepository(s, is_sqlite=self.db.is_sqlite)
        if session.current_execution_id:
            execution = executions.by_id(session.current_execution_id, for_update=True)
            job = jobs.active_for_execution(execution.id)
            if execution.status in {ExecutionStatus.QUEUED, ExecutionStatus.AWAITING_CLARIFICATION}:
                if job is not None:
                    jobs.finish(job, JobStatus.CANCELLED, reason)
                executions.set_status(execution, ExecutionStatus.CANCELLED, finished_at=now(),
                                      cancel_requested=True, error=reason)
            elif execution.status == ExecutionStatus.RUNNING:
                execution.cancel_requested = True  # the owning worker observes this and stops
        for approval in ApprovalRepository(s).for_session(session.id):
            if approval.status == "ACTIVE" and approval.save_status != "SAVED":
                approval.status = "REVOKED"
                approval.revoked_reason = reason
        for proposal in ProposalRepository(s).open_for_session(session.id):
            proposal.status = "SUPERSEDED"
        for change in s.query(m.RequirementChange).filter_by(session_id=session.id,
                                                             status="PENDING"):
            change.status = "SUPERSEDED"

    def expire_stale(self) -> int:
        count = 0
        with self.db.write() as s:
            repo = SessionRepository(s)
            for row in repo.expirable(now()):
                repo.transition(row, SessionState.EXPIRED.value, actor="system",
                                reason="session TTL elapsed", pending_change_id=None)
                self._cancel_work(s, row, "session expired")
                count += 1
        return count

    def requirement_versions(self, ctx: RequestContext, session_id: str) -> list[dict]:
        with self.db.read() as s:
            SessionRepository(s).get_owned(session_id, ctx.recruiter_id)
            return [{"version": r.version, "source": r.source, "requirements": r.requirements,
                     "change_id": r.change_id, "created_by": r.created_by,
                     "created_at": r.created_at.isoformat()}
                    for r in RequirementRepository(s).list_versions(session_id)]
