"""Read-side services: results and trace pagination (ownership enforced on every call)."""
from talentscout.application.idempotency import RequestContext
from talentscout.application.views import approval_view, candidate_view, iso, trace_view
from talentscout.domain.errors import ValidationFailed
from talentscout.persistence.db import Database
from talentscout.persistence.repositories import (
    ApprovalRepository,
    CheckpointRepository,
    ProposalRepository,
    SessionRepository,
    ShortlistRepository,
    TraceRepository,
)


class QueryService:
    def __init__(self, db: Database):
        self.db = db

    def traces(self, ctx: RequestContext, session_id: str, cursor: str | None, limit: int,
               execution_id: str | None, event_type: str | None) -> dict:
        try:
            after = int(cursor) if cursor else 0
        except ValueError as exc:
            raise ValidationFailed("invalid cursor") from exc
        with self.db.read() as s:
            SessionRepository(s).get_owned(session_id, ctx.recruiter_id)
            rows = TraceRepository(s).page(session_id, after_id=after, limit=limit + 1,
                                           execution_id=execution_id, event_type=event_type)
            page = rows[:limit]
            return {"items": [trace_view(r) for r in page],
                    "next_cursor": str(page[-1].id) if len(rows) > limit else None}

    def results(self, ctx: RequestContext, session_id: str, cursor: str | None,
                limit: int) -> dict:
        try:
            after = int(cursor) if cursor else 0
        except ValueError as exc:
            raise ValidationFailed("invalid cursor") from exc
        with self.db.read() as s:
            session = SessionRepository(s).get_owned(session_id, ctx.recruiter_id)
            shortlists = [x for x in ShortlistRepository(s).for_session(session_id)][after:]
            page = shortlists[:limit]
            proposals, checkpoints = ProposalRepository(s), CheckpointRepository(s)
            items = []
            for shortlist in page:
                rows = {r.profile_id: r for r in proposals.all_candidates(shortlist.proposal_id)
                        if r.category == "QUALIFIED"}
                proposal = proposals.get(session_id, shortlist.proposal_id)
                candidates = []
                for pid in shortlist.candidate_ids:
                    row = rows[pid]
                    result = checkpoints.assessment_for(session_id, pid, row.assessment_hash)
                    candidates.append(candidate_view(row, result.data if result else None))
                approval = ApprovalRepository(s).get(shortlist.approval_id)
                items.append({"id": shortlist.id, "proposal_id": shortlist.proposal_id,
                              "proposal_version": proposal.version, "version": shortlist.version,
                              "requirement_version": shortlist.requirement_version,
                              "content_hash": shortlist.content_hash,
                              "candidate_ids": shortlist.candidate_ids,
                              "profile_versions": shortlist.profile_versions,
                              "saved_at": iso(shortlist.saved_at), "saved_via": shortlist.saved_via,
                              "approver_id": approval.approver_id if approval else None,
                              "approval_id": shortlist.approval_id, "candidates": candidates})
            pending = [a for a in ApprovalRepository(s).for_session(session_id)
                       if a.status == "ACTIVE" and a.save_status != "SAVED"]
            return {"session_id": session_id, "session_state": session.state,
                    "approved_shortlists": items,
                    "pending_approval": approval_view(pending[-1]) if pending else None,
                    "next_cursor": str(after + limit) if len(shortlists) > limit else None}
