"""Row -> JSON-safe dict projections. Dates are ISO strings so results can be stored for replay."""
from talentscout.domain.lifecycle import SessionState
from talentscout.persistence import models as m


def iso(value) -> str | None:
    return value.isoformat() if value is not None else None


_ACTIONS = {
    SessionState.CREATED: ["start_execution", "cancel"],
    SessionState.QUEUED: ["cancel"],
    SessionState.RUNNING: ["cancel"],
    SessionState.AWAITING_CLARIFICATION: ["submit_clarifications", "cancel"],
    SessionState.AWAITING_REQUIREMENT_APPROVAL: ["approve_requirement_change",
                                                 "reject_requirement_change", "cancel"],
    SessionState.AWAITING_SHORTLIST_APPROVAL: ["approve_proposal", "reject_proposal",
                                               "submit_feedback", "start_execution", "cancel"],
    SessionState.APPROVED_PENDING_SAVE: ["retry_save", "cancel"],
    SessionState.FAILED: ["start_execution", "cancel"],
}


def session_view(row: m.RecruitingSession) -> dict:
    return {"id": row.id, "title": row.title, "brief_text": row.brief_text, "state": row.state,
            "state_version": row.state_version, "requirement_version": row.requirement_version,
            "current_execution_id": row.current_execution_id,
            "active_proposal_id": row.active_proposal_id,
            "pending_requirement_change_id": row.pending_change_id, "last_error": row.last_error,
            "allowed_actions": _ACTIONS.get(SessionState(row.state), []),
            "created_at": iso(row.created_at), "updated_at": iso(row.updated_at),
            "expires_at": iso(row.expires_at)}


def execution_view(row: m.AgentExecution, job: m.ExecutionJob | None = None,
                   questions: list[m.Clarification] | None = None) -> dict:
    view = {"id": row.id, "session_id": row.session_id, "kind": row.kind, "mode": row.mode,
            "status": row.status, "limits": row.limits, "usage": row.usage, "steps": row.steps,
            "stop_reason": row.stop_reason, "error": row.error,
            "parent_execution_id": row.parent_execution_id,
            "cancel_requested": row.cancel_requested, "correlation_id": row.correlation_id,
            "created_at": iso(row.created_at), "started_at": iso(row.started_at),
            "finished_at": iso(row.finished_at),
            "job": ({"id": job.id, "status": job.status, "attempt": job.attempt,
                     "max_attempts": job.max_attempts, "reason": job.reason} if job else None)}
    if questions is not None:
        view["clarification_questions"] = [clarification_view(q) for q in questions]
    return view


def clarification_view(row: m.Clarification) -> dict:
    return {"id": row.id, "position": row.position, "question": row.question,
            "status": row.status, "response": row.response, "answered_at": iso(row.answered_at)}


def change_view(row: m.RequirementChange) -> dict:
    return {"id": row.id, "session_id": row.session_id, "base_version": row.base_version,
            "status": row.status, "operation": row.operation, "effect": row.effect,
            "requested_by": row.requested_by, "decided_by": row.decided_by,
            "resulting_version": row.resulting_version, "created_at": iso(row.created_at),
            "decided_at": iso(row.decided_at)}


def approval_view(row: m.ApprovalRecord) -> dict:
    return {"id": row.id, "session_id": row.session_id, "proposal_id": row.proposal_id,
            "proposal_version": row.proposal_version, "requirement_version": row.requirement_version,
            "content_hash": row.content_hash, "candidate_ids": row.candidate_ids,
            "profile_versions": row.profile_versions, "assessment_hashes": row.assessment_hashes,
            "approver_id": row.approver_id, "approved_at": iso(row.approved_at),
            "status": row.status, "revoked_reason": row.revoked_reason,
            "save_status": row.save_status, "save_attempts": row.save_attempts,
            "last_save_error": row.last_save_error}


def candidate_view(row: m.ProposalCandidate, assessment: dict | None = None) -> dict:
    view = {"profile_id": row.profile_id, "profile_version": row.profile_version,
            "category": row.category, "rank": row.rank, "score": row.score,
            "explanation": row.explanation, "unresolved_requirements": row.unresolved,
            "assessment_hash": row.assessment_hash}
    if assessment is not None:
        view["requirement_scores"] = {k: round(float(v), 4) for k, v in (assessment.get("scores") or {}).items()}
        view["requirement_assessments"] = [
            {"requirement_id": a["requirement_id"], "classification": a["classification"],
             "status": a["status"], "rationale": (a.get("rationale") or "")[:300],
             "evidence": [{"field_path": e["field_path"], "exact_text": e["exact_text"][:300],
                           "profile_version": e.get("profile_version")}
                          for e in (a.get("evidence") or [])[:5]]}
            for a in assessment["assessment"]["assessments"]]
    return view


def proposal_view(row: m.ShortlistProposal) -> dict:
    return {"id": row.id, "session_id": row.session_id, "execution_id": row.execution_id,
            "version": row.version, "requirement_version": row.requirement_version,
            "status": row.status, "content_hash": row.content_hash, "summary": row.summary,
            "stop_reason": row.stop_reason, "created_at": iso(row.created_at),
            "decided_at": iso(row.decided_at), "decision_reason": row.decision_reason}


def trace_view(row: m.TraceEvent) -> dict:
    return {"id": row.id, "session_id": row.session_id, "execution_id": row.execution_id,
            "job_id": row.job_id, "event_type": row.event_type, "step": row.step,
            "action": row.action, "summary": row.summary, "payload": row.payload,
            "requirement_version": row.requirement_version,
            "candidate_counts": row.candidate_counts, "model_id": row.model_id,
            "usage": row.usage, "latency_ms": row.latency_ms, "error": row.error,
            "stop_reason": row.stop_reason, "actor": row.actor,
            "correlation_id": row.correlation_id, "created_at": iso(row.created_at)}
