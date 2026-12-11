"""Explicit session and execution state machines. Transitions not listed here are rejected."""
from enum import StrEnum

from talentscout.domain.errors import InvalidTransition


class SessionState(StrEnum):
    CREATED = "CREATED"
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    AWAITING_CLARIFICATION = "AWAITING_CLARIFICATION"
    AWAITING_REQUIREMENT_APPROVAL = "AWAITING_REQUIREMENT_APPROVAL"
    AWAITING_SHORTLIST_APPROVAL = "AWAITING_SHORTLIST_APPROVAL"
    APPROVED_PENDING_SAVE = "APPROVED_PENDING_SAVE"  # approval persisted, MCP save not yet confirmed
    COMPLETED = "COMPLETED"
    REJECTED = "REJECTED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"


class ExecutionStatus(StrEnum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    AWAITING_CLARIFICATION = "AWAITING_CLARIFICATION"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    TIMED_OUT = "TIMED_OUT"


class JobStatus(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


S, E = SessionState, ExecutionStatus
SESSION_TERMINAL = frozenset({S.COMPLETED, S.REJECTED, S.CANCELLED, S.EXPIRED})
SESSION_TRANSITIONS: dict[SessionState, frozenset[SessionState]] = {
    S.CREATED: frozenset({S.QUEUED, S.CANCELLED, S.EXPIRED}),
    S.QUEUED: frozenset({S.RUNNING, S.CANCELLED, S.FAILED, S.EXPIRED}),
    S.RUNNING: frozenset({S.AWAITING_CLARIFICATION, S.AWAITING_SHORTLIST_APPROVAL, S.QUEUED,
                          S.FAILED, S.CANCELLED}),
    S.AWAITING_CLARIFICATION: frozenset({S.QUEUED, S.CANCELLED, S.EXPIRED}),
    S.AWAITING_SHORTLIST_APPROVAL: frozenset({S.APPROVED_PENDING_SAVE, S.REJECTED, S.QUEUED,
                                              S.AWAITING_REQUIREMENT_APPROVAL, S.CANCELLED,
                                              S.EXPIRED}),
    S.AWAITING_REQUIREMENT_APPROVAL: frozenset({S.QUEUED, S.AWAITING_SHORTLIST_APPROVAL,
                                                S.CANCELLED, S.EXPIRED}),
    S.APPROVED_PENDING_SAVE: frozenset({S.COMPLETED, S.AWAITING_SHORTLIST_APPROVAL, S.CANCELLED}),
    S.FAILED: frozenset({S.QUEUED, S.CANCELLED}),  # recruiter may authorise a new execution
    S.COMPLETED: frozenset(), S.REJECTED: frozenset(), S.CANCELLED: frozenset(),
    S.EXPIRED: frozenset(),
}
EXECUTION_TRANSITIONS: dict[ExecutionStatus, frozenset[ExecutionStatus]] = {
    E.QUEUED: frozenset({E.RUNNING, E.CANCELLED, E.FAILED}),
    E.RUNNING: frozenset({E.AWAITING_CLARIFICATION, E.SUCCEEDED, E.FAILED, E.CANCELLED,
                          E.TIMED_OUT, E.QUEUED}),
    E.AWAITING_CLARIFICATION: frozenset({E.QUEUED, E.CANCELLED}),
    E.SUCCEEDED: frozenset(), E.FAILED: frozenset(), E.CANCELLED: frozenset(),
    E.TIMED_OUT: frozenset(),
}


def check_session_transition(current: str, new: str) -> None:
    cur, nxt = SessionState(current), SessionState(new)
    if nxt not in SESSION_TRANSITIONS[cur]:
        allowed = sorted(s.value for s in SESSION_TRANSITIONS[cur])
        raise InvalidTransition(f"session cannot move from {cur} to {nxt}",
                                details={"current": cur.value, "requested": nxt.value,
                                         "allowed": allowed})


def check_execution_transition(current: str, new: str) -> None:
    cur, nxt = ExecutionStatus(current), ExecutionStatus(new)
    if nxt not in EXECUTION_TRANSITIONS[cur]:
        raise InvalidTransition(f"execution cannot move from {cur} to {nxt}",
                                details={"current": cur.value, "requested": nxt.value,
                                         "allowed": sorted(s.value for s in
                                                           EXECUTION_TRANSITIONS[cur])})


def require_session_state(current: str, allowed: set[SessionState], action: str) -> None:
    if SessionState(current) not in allowed:
        raise InvalidTransition(f"cannot {action} while session is {current}",
                                details={"current": current,
                                         "allowed_states": sorted(s.value for s in allowed)})
