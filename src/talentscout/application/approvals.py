"""Proposals, deterministic recruiter approval, and durable approved-shortlist saving.

Approval is created ONLY here, from an authenticated recruiter API action. No model output, tool
result or candidate text is ever consulted to decide authorization.
"""
import asyncio
import re
import secrets
from collections.abc import Callable
from datetime import timedelta

from sqlalchemy.orm import Session

from talentscout.application.idempotency import RequestContext, run_idempotent
from talentscout.application.profiles import ProfileVersionProvider
from talentscout.application.settings import AppSettings
from talentscout.application.views import (
    approval_view,
    candidate_view,
    iso,
    proposal_view,
)
from talentscout.domain.errors import StaleApproval, ValidationFailed
from talentscout.domain.hashing import assessment_hash, proposal_content_hash
from talentscout.domain.lifecycle import SessionState, require_session_state
from talentscout.persistence import models as m
from talentscout.persistence.db import Database
from talentscout.persistence.models import new_id, now
from talentscout.persistence.repositories import (
    ApprovalRepository,
    CheckpointRepository,
    ProposalRepository,
    SessionRepository,
    ShortlistRepository,
)

MAX_STORED_PROVISIONAL = 50
_SECRET = re.compile(r"(sk-[A-Za-z0-9_\-]{8,}|Bearer\s+\S+|apr_[A-Za-z0-9_\-]+)")


def redact(text: str) -> str:
    return _SECRET.sub("[REDACTED]", text)[:300]


def create_proposal(s: Session, session: m.RecruitingSession, execution: m.AgentExecution,
                    state: dict) -> m.ShortlistProposal:
    """Persist the agent's proposal as an immutable, hash-bound record (called in finalize txn)."""
    proposal_data = state.get("proposal") or {}
    versions = state.get("profile_versions", {})
    assessments = state.get("assessments", {})
    repo = ProposalRepository(s)
    for old in repo.open_for_session(session.id):
        old.status, old.decision_reason, old.decided_at = "SUPERSEDED", "newer proposal", now()
    proposal_id = new_id("prp")
    rows = []

    def add(category: str, items: list[dict], cap: int) -> None:
        for rank, item in enumerate(items[:cap], start=1):
            pid = item["profile_id"]
            rows.append(m.ProposalCandidate(
                proposal_id=proposal_id, rank=rank, category=category, profile_id=pid,
                profile_version=int(versions.get(pid, 1)),
                assessment_hash=assessment_hash(assessments[pid]), score=float(item["score"]),
                explanation=str(item["explanation"])[:600],
                unresolved=list(item.get("unresolved_requirements") or [])))
    add("QUALIFIED", proposal_data.get("qualified", []), 5)
    add("PROVISIONAL", proposal_data.get("provisional", []), MAX_STORED_PROVISIONAL)
    add("TRANSFERABLE", proposal_data.get("transferable_provisional", []), MAX_STORED_PROVISIONAL)
    content_hash = proposal_content_hash(session.id, proposal_id, session.requirement_version, [
        {"category": r.category, "rank": r.rank, "profile_id": r.profile_id,
         "profile_version": r.profile_version, "assessment_hash": r.assessment_hash} for r in rows])
    proposal = m.ShortlistProposal(
        id=proposal_id, session_id=session.id, execution_id=execution.id,
        version=repo.next_version(session.id), requirement_version=session.requirement_version,
        status="PROPOSED", content_hash=content_hash, stop_reason=state.get("stop_reason"),
        summary={"qualified": sum(r.category == "QUALIFIED" for r in rows),
                 "provisional": sum(r.category == "PROVISIONAL" for r in rows),
                 "transferable_provisional": sum(r.category == "TRANSFERABLE" for r in rows),
                 "excluded_count": int(proposal_data.get("excluded_count", 0)),
                 "requires_human_approval_to_save": True,
                 "preference_version": int(state.get("preference_version", 0)),
                 "preference_fingerprint": state.get("preference_fingerprint"),
                 "preference_weights": state.get("preference_weights") or {},
                 "rerank": state.get("rerank_report"),
                 "usage": state.get("usage", {})})
    s.add(proposal)
    s.flush()
    for row in rows:
        s.add(row)
    s.flush()
    return proposal


class ProposalService:
    def __init__(self, db: Database):
        self.db = db

    def list(self, ctx: RequestContext, session_id: str, cursor: int, limit: int) -> dict:
        with self.db.read() as s:
            SessionRepository(s).get_owned(session_id, ctx.recruiter_id)
            rows = ProposalRepository(s).list(session_id, after_version=cursor, limit=limit + 1)
            page = rows[:limit]
            return {"items": [proposal_view(r) for r in page],
                    "next_cursor": str(page[-1].version) if len(rows) > limit else None}

    def get(self, ctx: RequestContext, session_id: str, proposal_id: str, *, offset: int,
            limit: int, include_evidence: bool = True) -> dict:
        with self.db.read() as s:
            SessionRepository(s).get_owned(session_id, ctx.recruiter_id)
            repo = ProposalRepository(s)
            proposal = repo.get(session_id, proposal_id)
            total = repo.candidate_count(proposal_id)
            checkpoints = CheckpointRepository(s)
            items = []
            for row in repo.candidates(proposal_id, offset=offset, limit=limit):
                result = (checkpoints.assessment_for(session_id, row.profile_id, row.assessment_hash)
                          if include_evidence else None)
                items.append(candidate_view(row, result.data if result else None))
            approval = ApprovalRepository(s).by_proposal(proposal_id)
            return {**proposal_view(proposal), "candidates": items, "total_candidates": total,
                    "next_cursor": str(offset + limit) if offset + limit < total else None,
                    "approval": approval_view(approval) if approval else None}

    def reject(self, ctx: RequestContext, session_id: str, proposal_id: str,
               reason: str | None) -> tuple[int, dict, bool]:
        def handler(s: Session):
            sessions = SessionRepository(s)
            session = sessions.get_owned(session_id, ctx.recruiter_id, for_update=True)
            require_session_state(session.state, {SessionState.AWAITING_SHORTLIST_APPROVAL},
                                  "reject a proposal")
            proposal = ProposalRepository(s).get(session_id, proposal_id, for_update=True)
            if proposal.status != "PROPOSED":
                raise StaleApproval(f"proposal is {proposal.status.lower()} and cannot be rejected")
            proposal.status, proposal.decided_at = "REJECTED", now()
            proposal.decision_reason = (reason or "")[:300] or None
            sessions.transition(session, SessionState.REJECTED.value, actor=ctx.recruiter_id,
                                reason="shortlist proposal rejected by recruiter",
                                correlation_id=ctx.correlation_id)
            sessions.trace.add(session_id=session.id, event_type="APPROVAL_REJECTED",
                               action="reject_proposal", summary="recruiter rejected proposal",
                               payload={"proposal_id": proposal.id, "reason": proposal.decision_reason},
                               actor=ctx.recruiter_id, requirement_version=proposal.requirement_version,
                               correlation_id=ctx.correlation_id)
            return 200, proposal_view(proposal), proposal.id
        return run_idempotent(self.db, ctx, operation="reject_proposal",
                              target=f"{session_id}/{proposal_id}", request={"reason": reason},
                              handler=handler)


class ShortlistSaveService:
    """Backend side of saving: calls the MCP tool, tracks attempts, and reconciles failures."""

    def __init__(self, db: Database, settings: AppSettings, mcp_factory: Callable, gateway=None):
        self.db = db
        self.settings = settings
        self.mcp_factory = mcp_factory  # () -> async context manager exposing .call(name, args)
        self.gateway = gateway  # long-lived persistence MCP (preferred) or None (per-call process)

    def attempt_save(self, approval_id: str, correlation_id: str | None = None) -> dict:
        with self.db.read() as s:
            approval = ApprovalRepository(s).get(approval_id)
            if approval is None:
                raise ValidationFailed("approval not found")
            if approval.save_status == "SAVED":
                return {"save_status": "SAVED"}
            args = {"session_id": approval.session_id, "proposal_id": approval.proposal_id,
                    "requirement_version": approval.requirement_version,
                    "approval_reference": approval.approval_reference,
                    "candidate_ids": list(approval.candidate_ids),
                    "idempotency_key": f"save:{approval.id}",
                    "correlation_id": correlation_id or approval.correlation_id}
        try:
            if self.gateway is not None:
                self.gateway.save(args)
            else:
                asyncio.run(self._call(args))
        except Exception as exc:  # noqa: BLE001 - classify below; never leak internals
            message = str(exc)
            return self._record_failure(approval_id, message, permanent="APPROVAL_REJECTED" in message)
        return {"save_status": "SAVED"}

    async def _call(self, args: dict) -> dict:
        async with self.mcp_factory() as client:
            return await asyncio.wait_for(client.call("save_approved_shortlist", args),
                                          timeout=self.settings.mcp_timeout_seconds + 5)

    def _record_failure(self, approval_id: str, message: str, *, permanent: bool) -> dict:
        with self.db.write() as s:
            approval = ApprovalRepository(s).get(approval_id, for_update=True)
            if approval.save_status == "SAVED":  # saved concurrently; the response was just lost
                return {"save_status": "SAVED"}
            approval.save_attempts += 1
            approval.last_save_error = redact(message)
            sessions = SessionRepository(s)
            session = sessions.get(approval.session_id, for_update=True)
            if permanent:
                # The MCP server proved the approval is no longer valid. Never mark it saved.
                approval.status, approval.revoked_reason = "REVOKED", redact(message)
                approval.save_status = "FAILED"
                proposal = ProposalRepository(s).get(approval.session_id, approval.proposal_id)
                proposal.status, proposal.decision_reason = "INVALIDATED", "approval failed MCP validation"
                if session.state == SessionState.APPROVED_PENDING_SAVE:
                    sessions.transition(session, SessionState.AWAITING_SHORTLIST_APPROVAL.value,
                                        actor="system", reason="approval rejected by MCP validation",
                                        last_error=redact(message), active_proposal_id=None)
            elif approval.save_attempts >= self.settings.save_max_attempts:
                approval.save_status = "FAILED"  # needs explicit recruiter retry (POST .../save)
            else:
                delay = self.settings.save_retry_base_seconds * 2 ** (approval.save_attempts - 1)
                approval.next_save_attempt_at = now() + timedelta(seconds=delay)
            sessions.trace.add(session_id=approval.session_id, event_type="SAVE_ATTEMPT_FAILED",
                               action="save_approved_shortlist", summary=redact(message),
                               payload={"approval_id": approval.id, "attempts": approval.save_attempts,
                                        "permanent": permanent}, actor="system",
                               error=redact(message), correlation_id=approval.correlation_id)
            return {"save_status": approval.save_status, "error": approval.last_save_error}

    def reconcile(self) -> int:
        with self.db.read() as s:
            due = [a.id for a in ApprovalRepository(s).due_for_save()]
        for approval_id in due:
            self.attempt_save(approval_id)
        return len(due)

    def retry(self, ctx: RequestContext, session_id: str, proposal_id: str) -> dict:
        with self.db.write() as s:
            SessionRepository(s).get_owned(session_id, ctx.recruiter_id, for_update=True)
            approval = ApprovalRepository(s).by_proposal(proposal_id, for_update=True)
            if approval is None or approval.session_id != session_id:
                raise ValidationFailed("proposal has no approval", code="not_approved")
            if approval.status == "ACTIVE" and approval.save_status == "FAILED":
                approval.save_status, approval.next_save_attempt_at = "PENDING", None
            approval_id = approval.id
        self.attempt_save(approval_id, ctx.correlation_id)
        with self.db.read() as s:
            return approval_view(ApprovalRepository(s).get(approval_id))


class ApprovalService:
    def __init__(self, db: Database, settings: AppSettings, profiles: ProfileVersionProvider,
                 saver: ShortlistSaveService):
        self.db = db
        self.settings = settings
        self.profiles = profiles
        self.saver = saver

    def approve(self, ctx: RequestContext, session_id: str, proposal_id: str,
                body: dict) -> tuple[int, dict, bool]:
        def handler(s: Session):
            sessions = SessionRepository(s)
            session = sessions.get_owned(session_id, ctx.recruiter_id, for_update=True)
            proposals = ProposalRepository(s)
            proposal = proposals.get(session_id, proposal_id, for_update=True)
            if ApprovalRepository(s).by_proposal(proposal.id) is not None:
                raise StaleApproval("proposal already has an approval record",
                                    code="already_approved")
            require_session_state(session.state, {SessionState.AWAITING_SHORTLIST_APPROVAL},
                                  "approve a proposal")
            if proposal.status != "PROPOSED":
                raise StaleApproval(f"proposal is {proposal.status.lower()}; approval is stale",
                                    details={"proposal_status": proposal.status})
            if body["proposal_version"] != proposal.version:
                raise StaleApproval("proposal version differs from the one approved",
                                    details={"current_version": proposal.version})
            if body["content_hash"] != proposal.content_hash:
                raise StaleApproval("content hash differs from the proposal reviewed")
            if (body["requirement_version"] != proposal.requirement_version
                    or proposal.requirement_version != session.requirement_version):
                raise StaleApproval("requirement version changed; approval is stale",
                                    details={"current_requirement_version": session.requirement_version})
            rows = proposals.all_candidates(proposal.id)
            recomputed = proposal_content_hash(session.id, proposal.id, proposal.requirement_version, [
                {"category": r.category, "rank": r.rank, "profile_id": r.profile_id,
                 "profile_version": r.profile_version, "assessment_hash": r.assessment_hash}
                for r in rows])
            if recomputed != proposal.content_hash:
                raise StaleApproval("stored proposal content failed integrity verification")
            qualified = sorted((r for r in rows if r.category == "QUALIFIED"), key=lambda r: r.rank)
            if not qualified:
                raise ValidationFailed("proposal has no qualified candidates to approve",
                                       code="nothing_to_approve")
            ids = [r.profile_id for r in qualified]
            if body.get("candidate_ids") is not None and list(body["candidate_ids"]) != ids:
                raise StaleApproval("candidate list differs from the proposal (modified list)",
                                    details={"proposal_candidate_ids": ids})
            current = self.profiles.versions(ids)
            changed = [r.profile_id for r in qualified if current.get(r.profile_id) != r.profile_version]
            if changed:
                raise StaleApproval("candidate profile versions changed since assessment",
                                    details={"changed_profiles": changed})
            checkpoints = CheckpointRepository(s)
            for r in qualified:
                result = checkpoints.assessment_for(session.id, r.profile_id, r.assessment_hash)
                if result is None or result.status != "VALID":
                    raise StaleApproval(f"assessment for {r.profile_id} is no longer valid")
            approval = m.ApprovalRecord(
                session_id=session.id, proposal_id=proposal.id, proposal_version=proposal.version,
                requirement_version=proposal.requirement_version, content_hash=proposal.content_hash,
                candidate_ids=ids, profile_versions={r.profile_id: r.profile_version for r in qualified},
                assessment_hashes={r.profile_id: r.assessment_hash for r in qualified},
                approver_id=ctx.recruiter_id,  # from the authenticated principal, never the body
                approval_reference="apr_" + secrets.token_urlsafe(24),
                correlation_id=ctx.correlation_id)
            s.add(approval)
            proposal.status, proposal.decided_at = "APPROVED", now()
            s.flush()
            sessions.transition(session, SessionState.APPROVED_PENDING_SAVE.value,
                                actor=ctx.recruiter_id, correlation_id=ctx.correlation_id,
                                reason="recruiter approved shortlist; save pending",
                                active_proposal_id=proposal.id)
            sessions.trace.add(session_id=session.id, event_type="APPROVAL_CREATED",
                               action="approve_proposal", summary="recruiter approved proposal",
                               payload={"approval_id": approval.id, "proposal_id": proposal.id,
                                        "proposal_version": proposal.version,
                                        "candidate_ids": ids, "content_hash": proposal.content_hash},
                               actor=ctx.recruiter_id, requirement_version=proposal.requirement_version,
                               correlation_id=ctx.correlation_id)
            return 200, {"approval_id": approval.id}, approval.id

        _, stored, replayed = run_idempotent(self.db, ctx, operation="approve_proposal",
                                             target=f"{session_id}/{proposal_id}", request=body,
                                             handler=handler)
        approval_id = stored["approval_id"]
        self.saver.attempt_save(approval_id, ctx.correlation_id)  # outside the approval transaction
        with self.db.read() as s:
            approval = ApprovalRepository(s).get(approval_id)
            shortlist = ShortlistRepository(s).by_approval(approval_id)
            view = approval_view(approval)
            view["approved_shortlist_id"] = shortlist.id if shortlist else None
            view["saved_at"] = iso(shortlist.saved_at) if shortlist else None
        return (200 if view["save_status"] == "SAVED" else 202), view, replayed
