"""Typed request/response schemas (OpenAPI source of truth)."""
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

ID_PATTERN = r"^[a-z]{3}_[0-9a-f]{32}$"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class SessionCreate(Strict):
    title: str | None = Field(default=None, max_length=200)
    brief_text: str = Field(min_length=10, max_length=5000,
                            description="Free-text hiring brief (treated as untrusted input).")


class LimitsIn(Strict):
    max_steps: int = Field(default=12, ge=1, le=30)
    max_search_calls: int = Field(default=4, ge=1, le=10)
    max_profile_reads: int = Field(default=4, ge=1, le=10)
    max_assessments: int = Field(default=40, ge=1, le=100)
    max_model_calls: int = Field(default=8, ge=0, le=50)
    max_input_tokens: int = Field(default=20000, ge=0, le=200_000)
    max_output_tokens: int = Field(default=5000, ge=0, le=50_000)
    max_cost_usd: float = Field(default=2.0, ge=0, le=5)
    max_seconds: float = Field(default=120, gt=0, le=600)
    max_retries: int = Field(default=1, ge=0, le=3)


class ExecutionCreate(Strict):
    mode: Literal["deterministic", "live"] = "deterministic"
    limits: LimitsIn | None = None
    deadline_seconds: float | None = Field(default=None, gt=0, le=1800)


class AnswerIn(Strict):
    question_id: str = Field(pattern=ID_PATTERN)
    answer: str = Field(min_length=1, max_length=1000)


class ClarificationSubmit(Strict):
    answers: list[AnswerIn] = Field(min_length=1, max_length=10)


class RequirementChangeIn(Strict):
    operation: Literal["PROMOTE_TO_MANDATORY", "RELAX_TO_PREFERRED"]
    requirement_id: str = Field(pattern=r"^[A-Za-z0-9_\-]{1,40}$")


class PreferenceChangeIn(Strict):
    """Reweight one PREFERRED requirement (1.0 = neutral). Mandatory requirements cannot be reweighted."""
    requirement_id: str = Field(pattern=r"^[A-Za-z0-9_\-]{1,40}$")
    weight: float = Field(ge=0.0, le=5.0)


class FeedbackCreate(Strict):
    text: str = Field(min_length=1, max_length=1000)
    requirement_change: RequirementChangeIn | None = None
    preference_change: PreferenceChangeIn | None = None


class ApproveRequest(Strict):
    """What the recruiter reviewed. The server binds the approval to its own copy and rejects
    any mismatch. The approver identity is taken from the bearer token, never from this body."""
    proposal_version: int = Field(ge=1)
    content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    requirement_version: int = Field(ge=1)
    candidate_ids: list[str] | None = Field(default=None, max_length=5)


class RejectRequest(Strict):
    reason: str | None = Field(default=None, max_length=300)


class Loose(BaseModel):
    model_config = ConfigDict(extra="allow")


class SessionOut(Loose):
    id: str
    title: str | None
    brief_text: str
    state: str
    state_version: int
    requirement_version: int
    current_execution_id: str | None
    active_proposal_id: str | None
    pending_requirement_change_id: str | None
    last_error: str | None
    allowed_actions: list[str]
    created_at: str
    updated_at: str
    expires_at: str | None


class JobOut(Loose):
    id: str
    status: str
    attempt: int
    max_attempts: int
    reason: str


class ExecutionOut(Loose):
    id: str
    session_id: str
    kind: str
    mode: Literal["deterministic", "live"]
    status: str
    limits: dict[str, Any]
    usage: dict[str, Any]
    steps: int
    stop_reason: str | None
    error: str | None
    parent_execution_id: str | None
    cancel_requested: bool
    correlation_id: str | None
    created_at: str
    started_at: str | None
    finished_at: str | None
    job: JobOut | None
    clarification_questions: list[dict[str, Any]] | None = None


class ChangeOut(Loose):
    id: str
    session_id: str
    base_version: int
    status: str
    operation: dict[str, Any]
    effect: dict[str, Any]
    requested_by: str
    decided_by: str | None
    resulting_version: int | None


class FeedbackOut(Loose):
    kind: Literal["PREFERENCE", "MANDATORY_CHANGE"]
    change: ChangeOut | None
    execution: ExecutionOut | None
    preference_effect: dict[str, Any] | None = None


class ChangeDecisionOut(Loose):
    change: ChangeOut
    execution: ExecutionOut | None


class ApprovalOut(Loose):
    id: str
    session_id: str
    proposal_id: str
    proposal_version: int
    requirement_version: int
    content_hash: str
    candidate_ids: list[str]
    profile_versions: dict[str, int]
    assessment_hashes: dict[str, str]
    approver_id: str
    approved_at: str
    status: str
    revoked_reason: str | None
    save_status: str
    save_attempts: int
    last_save_error: str | None
    approved_shortlist_id: str | None = None
    saved_at: str | None = None


class ProposalOut(Loose):
    id: str
    session_id: str
    execution_id: str
    version: int
    requirement_version: int
    status: str
    content_hash: str
    summary: dict[str, Any]
    stop_reason: str | None
    created_at: str
    decided_at: str | None
    decision_reason: str | None


class ProposalDetail(ProposalOut):
    candidates: list[dict[str, Any]]
    total_candidates: int
    next_cursor: str | None
    approval: ApprovalOut | None


class Page(Loose):
    items: list[dict[str, Any]]
    next_cursor: str | None


class ProposalPage(Loose):
    items: list[ProposalOut]
    next_cursor: str | None


class TracePage(Loose):
    items: list[dict[str, Any]]
    next_cursor: str | None


class ResultsOut(Loose):
    session_id: str
    session_state: str
    approved_shortlists: list[dict[str, Any]]
    pending_approval: ApprovalOut | None
    next_cursor: str | None


class ErrorBody(BaseModel):
    code: str
    message: str
    correlation_id: str | None = None
    details: dict[str, Any] = {}


class ErrorResponse(BaseModel):
    error: ErrorBody
