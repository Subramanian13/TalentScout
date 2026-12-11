"""Approved-shortlist persistence used by the MCP server.

This validates the approval *independently* against persistent state (it does not trust the HTTP API
or the agent) and writes the shortlist, approval status, session completion and audit trace in ONE
transaction. Denials raise ``PermissionError('APPROVAL_REJECTED: ...')`` and write nothing except a
separate audit trace.
"""
from collections.abc import Callable

from talentscout.domain.errors import IdempotencyConflict
from talentscout.domain.hashing import proposal_content_hash, sha256_hex
from talentscout.persistence import models as m
from talentscout.persistence.db import Database
from talentscout.persistence.repositories import (
    ApprovalRepository,
    CheckpointRepository,
    IdempotencyRepository,
    ProposalRepository,
    SessionRepository,
    ShortlistRepository,
    TraceRepository,
)

DENIED = "APPROVAL_REJECTED"


class SaveDenied(PermissionError):
    def __init__(self, reason: str, session_id: str | None = None):
        super().__init__(f"{DENIED}: {reason}")
        self.reason = reason
        self.session_id = session_id


class PersistentShortlistStore:
    def __init__(self, db: Database, current_profile_versions: Callable[[list[str]], dict]):
        self.db = db
        self.current_profile_versions = current_profile_versions

    def save(self, *, session_id: str, proposal_id: str, requirement_version: int,
             approval_reference: str, candidate_ids: list[str], idempotency_key: str,
             correlation_id: str | None = None) -> dict:
        try:
            return self._save(session_id, proposal_id, requirement_version, approval_reference,
                              candidate_ids, idempotency_key, correlation_id)
        except SaveDenied as denied:
            self._audit_denial(denied, proposal_id, correlation_id)  # separate, committed txn
            raise
        except IdempotencyConflict as exc:
            raise ValueError("IDEMPOTENCY_CONFLICT: key reused with different content") from exc

    def _audit_denial(self, denied: SaveDenied, proposal_id: str, correlation_id: str | None):
        if not denied.session_id:
            return
        with self.db.write() as s:
            if SessionRepository(s).get(denied.session_id) is None:
                return
            TraceRepository(s).add(session_id=denied.session_id, event_type="MCP_SAVE_DENIED",
                                   action="save_approved_shortlist", summary=denied.reason,
                                   payload={"proposal_id": proposal_id}, actor="mcp-server",
                                   correlation_id=correlation_id, error=denied.reason)

    def _save(self, session_id, proposal_id, requirement_version, reference, candidate_ids, key,
              correlation_id) -> dict:
        fingerprint = sha256_hex({"s": session_id, "p": proposal_id, "r": requirement_version,
                                  "a": reference, "c": candidate_ids})
        with self.db.write() as s:
            idem = IdempotencyRepository(s)
            scope = f"mcp_save|{session_id}"
            prior = idem.replay(scope, key, fingerprint)
            if prior is not None:
                return {**prior.response_body, "idempotent_replay": True}
            sessions, approvals = SessionRepository(s), ApprovalRepository(s)
            approval = approvals.by_reference(reference, for_update=True)
            if approval is None:
                raise SaveDenied("unknown approval reference", session_id)
            if approval.session_id != session_id:
                raise SaveDenied("approval belongs to a different session", session_id)
            if approval.proposal_id != proposal_id:
                raise SaveDenied("approval belongs to a different proposal", session_id)
            session = sessions.get(session_id, for_update=True)
            proposal = ProposalRepository(s).get(session_id, proposal_id, for_update=True)
            if approval.status != "ACTIVE":
                raise SaveDenied(f"approval is {approval.status.lower()}", session_id)
            if requirement_version != approval.requirement_version:
                raise SaveDenied("requirement version differs from the approval", session_id)
            if session.requirement_version != approval.requirement_version:
                raise SaveDenied("mandatory requirements changed since approval (stale approval)",
                                 session_id)
            if proposal.status != "APPROVED" or proposal.requirement_version != requirement_version:
                raise SaveDenied(f"proposal is {proposal.status.lower()}, not approved", session_id)
            rows = ProposalRepository(s).all_candidates(proposal.id)
            recomputed = proposal_content_hash(session_id, proposal.id, proposal.requirement_version, [
                {"category": r.category, "rank": r.rank, "profile_id": r.profile_id,
                 "profile_version": r.profile_version, "assessment_hash": r.assessment_hash}
                for r in rows])
            if recomputed != proposal.content_hash or recomputed != approval.content_hash:
                raise SaveDenied("proposal content no longer matches the approval hash", session_id)
            qualified = [r.profile_id for r in sorted(rows, key=lambda r: r.rank)
                         if r.category == "QUALIFIED"]
            if list(candidate_ids) != list(approval.candidate_ids) or qualified != list(candidate_ids):
                raise SaveDenied("candidate list differs from the approved list", session_id)
            current = self.current_profile_versions(list(candidate_ids))
            for pid in candidate_ids:
                if current.get(pid) != approval.profile_versions.get(pid):
                    raise SaveDenied(f"profile {pid} changed version since approval", session_id)
            checkpoints = CheckpointRepository(s)
            for pid in candidate_ids:
                result = checkpoints.assessment_for(session_id, pid, approval.assessment_hashes[pid])
                if result is None or result.status != "VALID":
                    raise SaveDenied(f"assessment for {pid} is no longer valid", session_id)
            shortlists = ShortlistRepository(s)
            existing = shortlists.by_approval(approval.id)
            replay = existing is not None
            if existing is None:
                if session.state != "APPROVED_PENDING_SAVE":
                    raise SaveDenied(f"session is {session.state.lower()}; save not permitted",
                                     session_id)
                existing = m.ApprovedShortlist(
                    session_id=session_id, proposal_id=proposal_id, approval_id=approval.id,
                    requirement_version=requirement_version, content_hash=approval.content_hash,
                    candidate_ids=list(candidate_ids), profile_versions=approval.profile_versions,
                    idempotency_key=key, correlation_id=correlation_id, saved_via="mcp")
                s.add(existing)
                s.flush()
                approval.save_status = "SAVED"
                approval.last_save_error = None
                sessions.transition(session, "COMPLETED", actor="mcp-server",
                                    reason="approved shortlist persisted via MCP",
                                    correlation_id=correlation_id, active_proposal_id=proposal_id)
                TraceRepository(s).add(
                    session_id=session_id, event_type="SHORTLIST_SAVED",
                    action="save_approved_shortlist", summary="approved shortlist persisted",
                    payload={"shortlist_id": existing.id, "proposal_id": proposal_id,
                             "candidate_ids": list(candidate_ids)}, actor="mcp-server",
                    requirement_version=requirement_version, correlation_id=correlation_id)
            body = {"shortlist_id": existing.id, "session_id": session_id,
                    "proposal_id": proposal_id, "approval_id": approval.id,
                    "candidate_ids": existing.candidate_ids, "version": existing.version,
                    "content_hash": existing.content_hash, "saved": True,
                    "idempotent_replay": replay}
            idem.store(scope, key, fingerprint, 200, body, existing.id)
            return body
