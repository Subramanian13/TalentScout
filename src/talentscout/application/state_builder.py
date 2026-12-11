"""Build agent graph state for new, carried-over, refined and resumed executions."""
from datetime import UTC, datetime

from talentscout.agent.state import AgentLimits, initial_state

CARRY_KEYS = ("requirements", "requirement_version", "unresolved_requirements",
              "clarification_questions", "clarification_responses", "feedback", "retrieved_ids",
              "assessed_ids", "assessments", "profile_versions", "qualified", "provisional",
              "transferable", "excluded_count", "model_id", "preference_weights",
              "preference_version", "preference_fingerprint")


def fresh_state(brief_text: str, session_id: str, execution_id: str, limits: AgentLimits) -> dict:
    state = dict(initial_state(brief_text, session_id, execution_id, limits))
    state["profile_versions"] = {}
    return state


def carry_over_state(previous: dict, brief_text: str, session_id: str, execution_id: str,
                     limits: AgentLimits) -> dict:
    """A *new authorized execution*: keeps session knowledge, starts with its own fresh budget.

    Strategy history and search fingerprints are reset so authorised searches may re-run; candidates
    already assessed are not assessed again.
    """
    state = fresh_state(brief_text, session_id, execution_id, limits)
    for key in CARRY_KEYS:
        if key in previous:
            state[key] = previous[key]
    state["status"] = "RUNNING"
    return state


def inherit_state(previous: dict, execution_id: str) -> dict:
    """A *refinement*: same budgets and usage (never reset), same strategy history."""
    state = dict(previous)
    state["execution_id"] = execution_id
    state["status"] = "RUNNING"
    state["stop_reason"] = None
    state["current_action"] = {}
    state["pending_ids"] = []
    state["proposal"] = None
    state["traces"] = []
    return state


def resume_started_at(usage: dict) -> str:
    """Active-time budget survives restarts: waiting for a human does not consume the deadline."""
    from datetime import timedelta
    return (datetime.now(UTC) - timedelta(seconds=float(usage.get("active_seconds", 0.0)))).isoformat()
