"""Deterministic planner, action validation and budget stop policy."""
import re
from datetime import UTC, datetime

from talentscout.agent.state import ActionType, AgentAction, AgentState, fingerprint

SEARCH_MAP = {
    ActionType.EXACT: "exact", ActionType.ALIAS: "alias", ActionType.SEMANTIC: "semantic",
    ActionType.HYBRID: "hybrid", ActionType.ADJACENT: "adjacent",
    ActionType.WORK_CONTEXT: "work_context",
}


def compact_observation(state: AgentState) -> dict:
    usage = state["usage"]
    last = state.get("observation", {})
    return {"retrieved": len(state["retrieved_ids"]), "new": last.get("new", 0),
            "duplicate_rate": last.get("duplicate_rate", 0),
            "qualified": len(state["qualified"]), "provisional": len(state["provisional"]),
            "failure_distribution": last.get("failure_distribution", {}),
            "unknown_distribution": last.get("unknown_distribution", {}),
            "evidence_coverage": last.get("evidence_coverage"),
            "attempted_strategies": [s["strategy"] for s in state["strategy_history"]],
            "remaining": {"search_calls": state["limits"]["max_search_calls"] - usage["search_calls"],
                          "assessments": state["limits"]["max_assessments"] - usage["unique_assessments"],
                          "model_calls": state["limits"]["max_model_calls"] - usage["model_calls"]}}


def stop_reason(state: AgentState) -> str | None:
    limits, usage = state["limits"], state["usage"]
    if state.get("status") == "CANCELLED":
        return "USER_CANCELLED"
    if state["steps"] >= limits["max_steps"]:
        return "MAX_STEPS"
    started = datetime.fromisoformat(state["started_at"])
    if (datetime.now(UTC) - started).total_seconds() >= limits["max_seconds"]:
        return "DEADLINE"
    if usage["estimated_cost_usd"] >= limits["max_cost_usd"] and usage["model_calls"]:
        return "MODEL_COST_BUDGET"
    if usage["input_tokens"] >= limits["max_input_tokens"] and usage["model_calls"]:
        return "INPUT_TOKEN_BUDGET"
    if usage["output_tokens"] >= limits["max_output_tokens"] and usage["model_calls"]:
        return "OUTPUT_TOKEN_BUDGET"
    if usage["unique_assessments"] >= limits["max_assessments"]:
        return "MAX_ASSESSMENTS"
    if usage["profile_reads"] >= limits["max_profile_reads"]:
        return "MAX_PROFILE_READS"
    if usage["search_calls"] >= limits["max_search_calls"]:
        return "MAX_SEARCH_CALLS"
    return None


def _query(state: AgentState) -> str:
    reqs = [r["text"] for r in state["requirements"] if r["classification"] == "MANDATORY"]
    return (" ".join(reqs) or state["brief_text"])[:500]


def _preference_met(state: AgentState, profile_id: str, requirement_id: str) -> bool:
    data = state["assessments"].get(profile_id)
    if not data:
        return False
    return any(row["requirement_id"] == requirement_id and row["status"] == "MET"
               for row in data["assessment"]["assessments"])


def preference_search_action(state: AgentState) -> AgentAction | None:
    """If recruiter feedback emphasised a preference that the current top candidates mostly lack,
    spend remaining search budget looking for candidates that evidence it (bounded, never repeated)."""
    weights = state.get("preference_weights") or {}
    by_id = {r["id"]: r for r in state["requirements"]}
    top = state["qualified"][:5]
    for requirement_id, weight in sorted(weights.items(), key=lambda kv: -kv[1]):
        requirement = by_id.get(requirement_id)
        if weight <= 1 or not requirement or requirement["classification"] != "PREFERRED":
            continue
        covered = sum(_preference_met(state, item["profile_id"], requirement_id) for item in top)
        if len(top) >= 5 and covered >= len(top):
            continue  # every shortlisted candidate already evidences it: searching cannot help
        query = f"{_query(state)} {requirement['text']}"[:500]
        if fingerprint(query, "semantic", {}) in state["fingerprints"]:
            continue
        return AgentAction(
            type=ActionType.SEMANTIC, query=query,
            rationale=(f"Recruiter emphasised preference {requirement['text'][:80]!r}; only {covered} of "
                       f"{len(top)} top candidates evidence it, so search for candidates that do."))
    return None


def fallback_plan(state: AgentState) -> AgentAction:
    obs = compact_observation(state)
    if state["clarification_questions"] and not state["clarification_responses"] and not state["strategy_history"]:
        return AgentAction(type=ActionType.CLARIFY, rationale="Critical brief ambiguity affects eligibility.")
    reason = stop_reason(state)
    if reason:
        return AgentAction(type=ActionType.SHORTLIST, rationale=f"Stop at execution limit: {reason}.")
    focused = preference_search_action(state)
    if focused is not None:
        return focused
    if len(state["qualified"]) >= 5:
        return AgentAction(type=ActionType.SHORTLIST, rationale="Five qualified candidates have sufficient evidence.")
    if not state["strategy_history"]:
        return AgentAction(type=ActionType.EXACT, query=_query(state),
                           rationale="Start with explicit mandatory wording.")
    if obs["new"] == 0 and len(state["strategy_history"]) >= 2:
        return AgentAction(type=ActionType.SHORTLIST,
                           rationale="Repeated searches produced no new candidates.")
    tried = {s["strategy"] for s in state["strategy_history"]}
    if (any("production" in item.lower() or "depth" in item.lower() for item in state["feedback"])
            and "work_context" not in tried):
        return AgentAction(type=ActionType.WORK_CONTEXT, query=_query(state),
                           rationale="Recruiter feedback prioritizes demonstrated production depth.")
    if obs["new"] < 3 and "semantic" not in tried:
        return AgentAction(type=ActionType.SEMANTIC, query=_query(state),
                           rationale="Too few new exact hits; broaden to semantic capability search.")
    if obs["duplicate_rate"] >= .6 and "adjacent" not in tried:
        return AgentAction(type=ActionType.ADJACENT, query=_query(state),
                           rationale="Duplicate rate is high; explore adjacent terminology without changing eligibility.")
    if obs["unknown_distribution"] and "work_context" not in tried:
        return AgentAction(type=ActionType.WORK_CONTEXT, query=_query(state),
                           rationale="Unresolved depth or ownership requires employment-context evidence.")
    if "hybrid" not in tried:
        return AgentAction(type=ActionType.HYBRID, query=_query(state),
                           rationale="Combine lexical and semantic results after observing initial coverage.")
    return AgentAction(type=ActionType.SHORTLIST, rationale="Search diversity exhausted without useful new evidence.")


def validate_action(state: AgentState, action: AgentAction) -> AgentAction:
    if action.type in SEARCH_MAP:
        if not action.query or len(action.query) > 500:
            raise ValueError("search action requires bounded query")
        if state["usage"]["search_calls"] >= state["limits"]["max_search_calls"]:
            raise ValueError("search budget exhausted")
        signature = fingerprint(action.query, SEARCH_MAP[action.type], {})
        if signature in state["fingerprints"]:
            raise ValueError("repeated identical search")
    elif action.type == ActionType.PROPOSE_CHANGE:
        if not action.proposed_change:
            raise ValueError("requirement change proposal missing")
    elif action.type not in {ActionType.CLARIFY, ActionType.SHORTLIST, ActionType.STOP,
                             ActionType.READ, ActionType.ASSESS, ActionType.REASSESS}:
        raise ValueError("unrecognized action")
    return action


def apply_feedback(state: AgentState, feedback: str) -> AgentState:
    lower = feedback.lower()
    if (any(term in lower for term in ("remove mandatory", "make mandatory", "relax requirement", "accept as mandatory"))
            or re.search(r"\bmake\b.{0,80}\bmandatory\b", lower)):
        state["status"] = "AWAITING_REQUIREMENT_APPROVAL"
        state["stop_reason"] = "MANDATORY_CHANGE_REQUIRES_APPROVAL"
        state["proposal"] = {"proposed_change": feedback, "approved": False}
    else:
        state["feedback"] = [*state["feedback"], feedback[:300]]
        if "production" in lower or "depth" in lower:
            state["observation"] = {**state["observation"], "unknown_distribution": {"depth": 1}}
    return state
