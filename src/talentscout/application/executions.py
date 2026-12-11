"""Execution service: asynchronous execution creation, resume jobs, clarification and feedback."""
import math

from sqlalchemy.orm import Session

from talentscout.agent.policy import apply_feedback
from talentscout.agent.state import AgentLimits
from talentscout.application import requirements as req
from talentscout.application import state_builder as sb
from talentscout.application.idempotency import RequestContext, run_idempotent
from talentscout.application.settings import AppSettings
from talentscout.application.views import change_view, execution_view
from talentscout.domain.errors import NotFound, Overloaded, ValidationFailed
from talentscout.domain.lifecycle import (
    ExecutionStatus,
    SessionState,
    require_session_state,
)
from talentscout.persistence import models as m
from talentscout.persistence.db import Database
from talentscout.persistence.models import now
from talentscout.persistence.repositories import (
    CheckpointRepository,
    ClarificationRepository,
    ExecutionRepository,
    JobRepository,
    ProposalRepository,
    RequirementRepository,
    SessionRepository,
)


class ExecutionService:
    def __init__(self, db: Database, settings: AppSettings, *, live_available=lambda: False,
                 wake=lambda: None):
        self.db = db
        self.settings = settings
        self.live_available = live_available
        self.wake = wake  # nudges local workers; irrelevant to correctness (they also poll)

    # ---- helpers shared by every path that creates a job ----
    def _enqueue(self, s: Session, ctx: RequestContext, session: m.RecruitingSession,
                 execution: m.AgentExecution, reason: str,
                 deadline_seconds: float | None = None) -> m.ExecutionJob:
        jobs = JobRepository(s, is_sqlite=self.db.is_sqlite)
        jobs.lock_admission()  # capacity check + insert are one serialised step (no TOCTOU race)
        pending = jobs.pending_count()
        if pending >= self.settings.max_pending_jobs:  # explicit backpressure, not silent queueing
            raise Overloaded("execution queue is full; retry later",
                             details={"pending_jobs": pending,
                                      "max_pending_jobs": self.settings.max_pending_jobs,
                                      "scope": "global"},
                             headers={"Retry-After": str(self._retry_after(jobs, pending))})
        per_owner = self.settings.max_pending_jobs_per_recruiter
        if per_owner and jobs.pending_count_for_owner(session.owner_id) >= per_owner:
            raise Overloaded("this recruiter already has the maximum number of queued executions",
                             details={"max_pending_jobs_per_recruiter": per_owner,
                                      "scope": "recruiter"},
                             headers={"Retry-After": str(self._retry_after(jobs, per_owner))})
        job = jobs.add(m.ExecutionJob(
            execution_id=execution.id, session_id=session.id, status="PENDING", reason=reason,
            max_attempts=self.settings.job_max_attempts, correlation_id=ctx.correlation_id,
            deadline_seconds=deadline_seconds or self.settings.default_deadline_seconds))
        SessionRepository(s).trace.add(
            session_id=session.id, execution_id=execution.id, job_id=job.id,
            event_type="JOB_QUEUED", action="enqueue_job", summary=f"execution job queued ({reason})",
            actor=ctx.recruiter_id, correlation_id=ctx.correlation_id,
            payload={"reason": reason, "pending_jobs": pending + 1})
        return job

    def _retry_after(self, jobs: JobRepository, backlog: int) -> int:
        """Retry guidance: time for the current backlog to drain at the recently observed rate."""
        samples = jobs.recent_active_seconds()
        average = (sum(samples) / len(samples)) if samples else 5.0
        seconds = math.ceil(average * (backlog / max(1, self.settings.worker_count) + 1) / 2)
        return max(1, min(60, seconds))

    def _checkpoint(self, s: Session, execution: m.AgentExecution, state: dict, node: str,
                    job_id: str | None = None) -> None:
        checkpoints = CheckpointRepository(s)
        checkpoints.save(execution_id=execution.id, session_id=execution.session_id, state=state,
                         expected_sequence=checkpoints.latest_sequence(execution.id), node=node,
                         job_id=job_id)

    def _new_execution(self, s: Session, ctx: RequestContext, session: m.RecruitingSession, *,
                       kind: str, mode: str, limits: dict, parent: str | None = None,
                       usage: dict | None = None) -> m.AgentExecution:
        return ExecutionRepository(s).add(m.AgentExecution(
            session_id=session.id, kind=kind, mode=mode, status=ExecutionStatus.QUEUED.value,
            limits=limits, usage=usage or {}, parent_execution_id=parent,
            correlation_id=ctx.correlation_id, created_by=ctx.recruiter_id))

    # ---- POST /executions ----
    def start(self, ctx: RequestContext, session_id: str, body: dict) -> tuple[int, dict, bool]:
        def handler(s: Session):
            sessions = SessionRepository(s)
            session = sessions.get_owned(session_id, ctx.recruiter_id, for_update=True)
            require_session_state(session.state, {SessionState.CREATED,
                                                  SessionState.AWAITING_SHORTLIST_APPROVAL,
                                                  SessionState.FAILED}, "start an execution")
            mode = body.get("mode", "deterministic")
            if mode == "live" and not self.live_available():
                raise ValidationFailed("live model is not configured on this server",
                                       code="live_model_unavailable")
            limits = AgentLimits(**(body.get("limits") or {}))
            _, previous = CheckpointRepository(s).latest_for_session(session.id)
            execution = self._new_execution(s, ctx, session, kind="NEW" if previous else "INITIAL",
                                            mode=mode, limits=limits.model_dump())
            state = (sb.carry_over_state(previous, session.brief_text, session.id, execution.id,
                                         limits) if previous else
                     sb.fresh_state(session.brief_text, session.id, execution.id, limits))
            self._checkpoint(s, execution, state, "created")
            job = self._enqueue(s, ctx, session, execution, "START", body.get("deadline_seconds"))
            sessions.transition(session, SessionState.QUEUED.value, actor=ctx.recruiter_id,
                                reason=f"{execution.kind.lower()} execution queued",
                                correlation_id=ctx.correlation_id,
                                current_execution_id=execution.id, last_error=None)
            return 202, execution_view(execution, job), execution.id
        status, payload, replayed = run_idempotent(self.db, ctx, operation="start_execution",
                                                   target=session_id, request=body, handler=handler)
        self.wake()
        return status, payload, replayed

    # ---- GET /executions/{id} ----
    def get(self, ctx: RequestContext, session_id: str, execution_id: str) -> dict:
        with self.db.read() as s:
            SessionRepository(s).get_owned(session_id, ctx.recruiter_id)
            execution = ExecutionRepository(s).get(session_id, execution_id)
            job = JobRepository(s).latest_for_execution(execution.id)
            questions = ClarificationRepository(s).all_for_session(session_id)
            return execution_view(execution, job,
                                  [q for q in questions if q.execution_id == execution.id])

    # ---- POST /clarifications ----
    def submit_clarifications(self, ctx: RequestContext, session_id: str,
                              body: dict) -> tuple[int, dict, bool]:
        def handler(s: Session):
            sessions = SessionRepository(s)
            session = sessions.get_owned(session_id, ctx.recruiter_id, for_update=True)
            require_session_state(session.state, {SessionState.AWAITING_CLARIFICATION},
                                  "submit clarifications")
            open_rows = {q.id: q for q in ClarificationRepository(s).open_for_session(session.id)}
            answers = {a["question_id"]: a["answer"] for a in body["answers"]}
            if len(answers) != len(body["answers"]):
                raise ValidationFailed("duplicate question_id in answers")
            unknown = set(answers) - set(open_rows)
            if unknown:
                raise ValidationFailed("answers reference unknown or already answered questions",
                                       details={"question_ids": sorted(unknown)})
            missing = set(open_rows) - set(answers)
            if missing:
                raise ValidationFailed("every open question must be answered",
                                       details={"unanswered": sorted(missing)})
            for qid, text in answers.items():
                row = open_rows[qid]
                row.status, row.response = "ANSWERED", text
                row.answered_by, row.answered_at = ctx.recruiter_id, now()
            executions = ExecutionRepository(s)
            execution = executions.by_id(session.current_execution_id, for_update=True)
            checkpoints = CheckpointRepository(s)
            loaded = checkpoints.load_latest(execution.id)
            if loaded is None:
                raise NotFound("no checkpoint to resume from")
            _, state = loaded
            # Answers are untrusted text: they feed planning only; they cannot alter requirements
            # classification, authorization or approvals.
            state["clarification_responses"] = {open_rows[q].question: a for q, a in answers.items()}
            state["status"], state["stop_reason"] = "RUNNING", None
            self._checkpoint(s, execution, state, "clarification_response")
            executions.set_status(execution, ExecutionStatus.QUEUED, error=None)
            job = self._enqueue(s, ctx, session, execution, "CLARIFICATION")
            sessions.transition(session, SessionState.QUEUED.value, actor=ctx.recruiter_id,
                                reason="clarification answered; execution resumed",
                                correlation_id=ctx.correlation_id)
            return 202, execution_view(execution, job, list(open_rows.values())), execution.id
        status, payload, replayed = run_idempotent(self.db, ctx, operation="submit_clarifications",
                                                   target=session_id, request=body, handler=handler)
        self.wake()
        return status, payload, replayed

    # ---- POST /feedback ----
    def submit_feedback(self, ctx: RequestContext, session_id: str,
                        body: dict) -> tuple[int, dict, bool]:
        def handler(s: Session):
            sessions = SessionRepository(s)
            session = sessions.get_owned(session_id, ctx.recruiter_id, for_update=True)
            require_session_state(session.state, {SessionState.AWAITING_SHORTLIST_APPROVAL},
                                  "submit feedback")
            checkpoints = CheckpointRepository(s)
            previous_exec = ExecutionRepository(s).by_id(session.current_execution_id)
            loaded = checkpoints.load_latest(previous_exec.id)
            if loaded is None:
                raise NotFound("no checkpoint available for this session")
            _, state = loaded
            text, structured = body["text"], body.get("requirement_change")
            if structured or req.is_mandatory_change(text):
                operation = req.resolve_operation(state["requirements"], text, structured)
                proposed = req.apply_operation(state["requirements"], operation)
                effect = req.explain_effect(operation, state["assessments"])
                change = RequirementRepository(s).add_change(m.RequirementChange(
                    session_id=session.id, base_version=session.requirement_version,
                    operation=operation, proposed_requirements=proposed, effect=effect,
                    status="PENDING", requested_by=ctx.recruiter_id))
                s.add(m.RecruiterFeedback(session_id=session.id, execution_id=previous_exec.id,
                                          author_id=ctx.recruiter_id, text=text,
                                          kind="MANDATORY_CHANGE", requirement_change_id=change.id))
                sessions.transition(session, SessionState.AWAITING_REQUIREMENT_APPROVAL.value,
                                    actor=ctx.recruiter_id, correlation_id=ctx.correlation_id,
                                    reason="mandatory requirement change proposed; approval required",
                                    pending_change_id=change.id)
                sessions.trace.add(session_id=session.id, event_type="REQUIREMENT_CHANGE_PROPOSED",
                                   action="propose_requirement_change", summary=effect["summary"],
                                   payload={"change_id": change.id, "operation": operation},
                                   actor=ctx.recruiter_id, requirement_version=session.requirement_version,
                                   correlation_id=ctx.correlation_id)
                return 201, {"kind": "MANDATORY_CHANGE", "change": change_view(change),
                             "execution": None}, change.id
            # Preference feedback: applied under the existing agent policy; never touches mandatory.
            state = sb.inherit_state(state, "pending")
            execution = self._new_execution(
                s, ctx, session, kind="REFINEMENT", mode=previous_exec.mode,
                limits=previous_exec.limits, parent=previous_exec.id, usage=state["usage"])
            state["execution_id"] = execution.id
            state = apply_feedback(state, text)
            resolved = req.resolve_preference(state["requirements"], text,
                                              body.get("preference_change"))
            if resolved["applied"]:
                state = req.apply_preference(state, resolved)
            effect = {"preference_applied": resolved["applied"],
                      "weights": state.get("preference_weights", {}),
                      "preference_version": state.get("preference_version", 0),
                      "preference_fingerprint": state.get("preference_fingerprint"),
                      "ignored": resolved["ignored"],
                      "note": ("existing assessments will be re-ranked under the new weights; "
                               "mandatory requirements are unchanged" if resolved["applied"] else
                               "feedback recorded but matched no PREFERRED requirement, so ranking "
                               "weights are unchanged")}
            s.add(m.RecruiterFeedback(session_id=session.id, execution_id=execution.id,
                                      author_id=ctx.recruiter_id, text=text, kind="PREFERENCE"))
            self._checkpoint(s, execution, state, "feedback")
            job = self._enqueue(s, ctx, session, execution, "REFINEMENT")
            sessions.transition(session, SessionState.QUEUED.value, actor=ctx.recruiter_id,
                                reason="preference feedback applied; refinement queued",
                                correlation_id=ctx.correlation_id,
                                current_execution_id=execution.id)
            return 202, {"kind": "PREFERENCE", "change": None, "preference_effect": effect,
                         "execution": execution_view(execution, job)}, execution.id
        status, payload, replayed = run_idempotent(self.db, ctx, operation="submit_feedback",
                                                   target=session_id, request=body, handler=handler)
        self.wake()
        return status, payload, replayed

    # ---- requirement changes ----
    def decide_change(self, ctx: RequestContext, session_id: str, change_id: str,
                      approve: bool) -> tuple[int, dict, bool]:
        def handler(s: Session):
            sessions = SessionRepository(s)
            session = sessions.get_owned(session_id, ctx.recruiter_id, for_update=True)
            require_session_state(session.state, {SessionState.AWAITING_REQUIREMENT_APPROVAL},
                                  "decide a requirement change")
            changes = RequirementRepository(s)
            change = changes.get_change(session.id, change_id, for_update=True)
            if change.status != "PENDING" or session.pending_change_id != change.id:
                raise ValidationFailed(f"requirement change is {change.status.lower()}",
                                       code="requirement_change_not_pending")
            if change.base_version != session.requirement_version:
                change.status = "SUPERSEDED"
                raise ValidationFailed("change was based on a superseded requirement version",
                                       code="requirement_change_stale")
            change.decided_by, change.decided_at = ctx.recruiter_id, now()
            if not approve:
                change.status = "REJECTED"
                sessions.transition(session, SessionState.AWAITING_SHORTLIST_APPROVAL.value,
                                    actor=ctx.recruiter_id, correlation_id=ctx.correlation_id,
                                    reason="requirement change rejected; proposal remains current",
                                    pending_change_id=None)
                sessions.trace.add(session_id=session.id, event_type="REQUIREMENT_CHANGE_REJECTED",
                                   action="reject_requirement_change", summary="change rejected",
                                   payload={"change_id": change.id}, actor=ctx.recruiter_id,
                                   requirement_version=session.requirement_version,
                                   correlation_id=ctx.correlation_id)
                return 200, {"change": change_view(change), "execution": None}, change.id
            return self._apply_change(s, ctx, sessions, session, change)
        status, payload, replayed = run_idempotent(
            self.db, ctx, operation="approve_change" if approve else "reject_change",
            target=f"{session_id}/{change_id}", request={}, handler=handler)
        self.wake()
        return status, payload, replayed

    def _apply_change(self, s: Session, ctx: RequestContext, sessions: SessionRepository,
                      session: m.RecruitingSession, change: m.RequirementChange):
        new_version = session.requirement_version + 1
        RequirementRepository(s).add_version(session.id, new_version, change.proposed_requirements,
                                             source="APPROVED_CHANGE", created_by=ctx.recruiter_id,
                                             change_id=change.id)
        change.status, change.resulting_version = "APPROVED", new_version
        CheckpointRepository(s).invalidate_assessments(session.id, new_version)
        invalidated = 0
        for proposal in ProposalRepository(s).open_for_session(session.id):
            proposal.status, proposal.decision_reason = "INVALIDATED", "requirement change approved"
            proposal.decided_at = now()
            invalidated += 1
        from talentscout.persistence.repositories import ApprovalRepository
        for approval in ApprovalRepository(s).for_session(session.id):
            if approval.status == "ACTIVE" and approval.save_status != "SAVED":
                approval.status, approval.revoked_reason = "REVOKED", "requirement change approved"
        previous = ExecutionRepository(s).by_id(session.current_execution_id)
        loaded = CheckpointRepository(s).load_latest(previous.id)
        _, state = loaded
        state = sb.inherit_state(state, "pending")
        reassess = list(state["assessed_ids"])[:50]
        state.update(requirements=change.proposed_requirements, requirement_version=new_version,
                     assessments={}, assessed_ids=[], pending_ids=reassess, qualified=[],
                     provisional=[], transferable=[], excluded_count=0, reassess_pending=True)
        state["usage"] = {**state["usage"], "unique_assessments": 0}  # unique candidates, re-counted
        execution = self._new_execution(s, ctx, session, kind="REFINEMENT", mode=previous.mode,
                                        limits=previous.limits, parent=previous.id,
                                        usage=state["usage"])
        state["execution_id"] = execution.id
        self._checkpoint(s, execution, state, "requirement_change_approved")
        job = self._enqueue(s, ctx, session, execution, "REQUIREMENT_CHANGE")
        sessions.transition(session, SessionState.QUEUED.value, actor=ctx.recruiter_id,
                            correlation_id=ctx.correlation_id,
                            reason=f"requirement version {new_version} approved; reassessment queued",
                            requirement_version=new_version, pending_change_id=None,
                            current_execution_id=execution.id, active_proposal_id=None)
        sessions.trace.add(session_id=session.id, event_type="REQUIREMENT_CHANGE_APPROVED",
                           action="approve_requirement_change",
                           summary=f"requirement version {new_version} created",
                           payload={"change_id": change.id, "invalidated_proposals": invalidated,
                                    "reassess_candidates": len(reassess)},
                           actor=ctx.recruiter_id, requirement_version=new_version,
                           correlation_id=ctx.correlation_id)
        return 202, {"change": change_view(change), "execution": execution_view(execution, job)}, \
            change.id
