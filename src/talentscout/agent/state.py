"""Serializable graph state and validated actions."""
import hashlib
import json
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal, TypedDict

from pydantic import BaseModel, Field

from talentscout.domain.models import HiringRequirement


class ActionType(StrEnum):
    CLARIFY = "ask_clarification"
    EXACT = "search_exact"
    ALIAS = "search_alias"
    SEMANTIC = "search_semantic"
    HYBRID = "search_hybrid"
    ADJACENT = "search_adjacent"
    WORK_CONTEXT = "search_work_context"
    READ = "read_candidate_profiles"
    ASSESS = "assess_new_candidates"
    REASSESS = "reassess_affected_requirements"
    PROPOSE_CHANGE = "propose_requirement_change"
    SHORTLIST = "produce_shortlist"
    STOP = "stop"


class AgentAction(BaseModel):
    type: ActionType
    rationale: str = Field(max_length=300)
    query: str | None = Field(default=None, max_length=500)
    candidate_ids: list[str] = Field(default_factory=list, max_length=50)
    proposed_change: str | None = Field(default=None, max_length=300)
    source: Literal["live_model", "deterministic_fallback"] = "deterministic_fallback"


class AgentLimits(BaseModel):
    max_steps: int = Field(default=12, ge=1, le=50)
    max_search_calls: int = Field(default=4, ge=1, le=20)
    max_profile_reads: int = Field(default=4, ge=1, le=20)
    max_assessments: int = Field(default=40, ge=1, le=200)
    max_model_calls: int = Field(default=8, ge=0, le=100)
    max_input_tokens: int = Field(default=20000, ge=0)
    max_output_tokens: int = Field(default=5000, ge=0)
    max_cost_usd: float = Field(default=2.0, ge=0)
    max_seconds: float = Field(default=120, gt=0)
    max_retries: int = Field(default=1, ge=0, le=3)


class AgentState(TypedDict, total=False):
    session_id: str
    execution_id: str
    brief_text: str
    requirements: list[dict]
    requirement_version: int
    unresolved_requirements: list[str]
    clarification_questions: list[str]
    clarification_responses: dict[str, str]
    feedback: list[str]
    current_action: dict
    strategy_history: list[dict]
    fingerprints: list[str]
    retrieved_ids: list[str]
    pending_ids: list[str]
    assessed_ids: list[str]
    assessments: dict[str, dict]
    observation: dict
    qualified: list[dict]
    provisional: list[dict]
    transferable: list[dict]
    excluded_count: int
    limits: dict
    usage: dict
    steps: int
    status: str
    stop_reason: str | None
    traces: list[dict]
    proposal: dict | None
    model_id: str | None
    started_at: str
    profile_versions: dict[str, int]
    reassess_pending: bool
    # Recruiter preference weights (PREFERRED requirements only; mandatory is never reweighted).
    preference_weights: dict[str, float]
    preference_version: int
    preference_fingerprint: str | None
    rerank_pending: bool
    rerank_baseline: list[dict]
    rerank_report: dict | None
    rerank_report_version: int


def initial_state(brief_text: str, session_id: str, execution_id: str,
                  limits: AgentLimits | None = None) -> AgentState:
    return AgentState(session_id=session_id, execution_id=execution_id, brief_text=brief_text,
                      requirements=[], requirement_version=1, unresolved_requirements=[],
                      clarification_questions=[], clarification_responses={}, feedback=[],
                      current_action={}, strategy_history=[], fingerprints=[], retrieved_ids=[],
                      pending_ids=[], assessed_ids=[], assessments={}, observation={},
                      qualified=[], provisional=[], transferable=[], excluded_count=0,
                      limits=(limits or AgentLimits()).model_dump(),
                      usage={"search_calls": 0, "profile_reads": 0, "unique_assessments": 0,
                             "model_calls": 0, "input_tokens": 0, "output_tokens": 0,
                             "estimated_input_tokens": 0, "estimated_output_tokens": 0,
                             "estimated_cost_usd": 0.0}, steps=0, status="NEW", stop_reason=None,
                      traces=[], proposal=None, model_id=None,
                      started_at=datetime.now(UTC).isoformat())


def requirement_objects(state: AgentState) -> list[HiringRequirement]:
    return [HiringRequirement.model_validate(row) for row in state["requirements"]]


def fingerprint(query: str, strategy: str, filters: dict) -> str:
    normalized = " ".join(query.casefold().split())
    payload = json.dumps([strategy, normalized, filters], sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def trace(state: AgentState, action: str, rationale: str, *, detail: dict[str, Any] | None = None,
          latency_ms: float | None = None, error: str | None = None) -> dict:
    safe_detail = detail or {}
    return {"session_id": state["session_id"], "execution_id": state["execution_id"],
            "step": state["steps"], "timestamp": datetime.now(UTC).isoformat(),
            "action": action, "rationale": rationale[:300], "observation": state.get("observation", {}),
            "detail": safe_detail, "candidate_counts": {
                "retrieved": len(state.get("retrieved_ids", [])),
                "assessed": len(state.get("assessed_ids", [])),
                "qualified": len(state.get("qualified", [])),
                "provisional": len(state.get("provisional", []))},
            "requirement_version": state["requirement_version"],
            "model_id": state.get("model_id"), "usage": state.get("usage", {}).copy(),
            "latency_ms": latency_ms, "error": error, "stop_reason": state.get("stop_reason")}


def rerank_report(state: AgentState) -> dict:
    """Explain how recruiter preference weights changed the qualified ranking (deterministic)."""
    before = {row["profile_id"]: (rank, row["score"])
              for rank, row in enumerate(state.get("rerank_baseline", []), 1)}
    after = {row["profile_id"]: (rank, row["score"])
             for rank, row in enumerate(state.get("qualified", []), 1)}
    moved = [{"profile_id": pid, "rank_before": before.get(pid, (None, None))[0],
              "rank_after": after[pid][0], "score_before": before.get(pid, (None, None))[1],
              "score_after": after[pid][1]} for pid in after
             if before.get(pid) != after[pid]]
    return {"preference_version": state.get("preference_version", 0),
            "preference_fingerprint": state.get("preference_fingerprint"),
            "weights": dict(state.get("preference_weights") or {}),
            "order_before": list(before), "order_after": list(after),
            "order_changed": list(before) != list(after),
            "scores_changed": any(before.get(p, (None, None))[1] != after[p][1] for p in after),
            "entered": [p for p in after if p not in before],
            "left": [p for p in before if p not in after], "moved": moved}
