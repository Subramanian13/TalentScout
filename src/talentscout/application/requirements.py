"""Requirement-change planning: map recruiter feedback to a proposed change and explain its effect.

The agent never weakens mandatory requirements. A change is only *proposed* here; it takes effect
when a recruiter approves it (see ChangeService).
"""
import re

from talentscout.agent.policy import apply_feedback
from talentscout.domain.errors import ValidationFailed
from talentscout.domain.models import CandidateAssessment, Classification

OPERATIONS = {"PROMOTE_TO_MANDATORY": ("PREFERRED", "INFERRED_CAPABILITY", "UNKNOWN"),
              "RELAX_TO_PREFERRED": ("MANDATORY",)}


def is_mandatory_change(text: str) -> bool:
    probe = {"status": "RUNNING", "stop_reason": None, "proposal": None, "feedback": [],
             "observation": {}}
    return apply_feedback(probe, text)["status"] == "AWAITING_REQUIREMENT_APPROVAL"


def _mentions(requirement: dict, text: str) -> bool:
    lowered = text.lower()
    names = [requirement.get("required_skill"), requirement.get("work_context"),
             requirement.get("text"), *(requirement.get("accepted_aliases") or [])]
    return any(n and len(n) > 2 and re.search(rf"(?<!\w){re.escape(n.lower())}(?!\w)", lowered)
               for n in names)


def resolve_operation(requirements: list[dict], text: str,
                      structured: dict | None) -> dict:
    if structured:
        op, rid = structured["operation"], structured["requirement_id"]
        target = next((r for r in requirements if r["id"] == rid), None)
        if target is None:
            raise ValidationFailed("requirement_id does not exist in the current requirement version")
    else:
        lowered = text.lower()
        op = ("RELAX_TO_PREFERRED" if re.search(r"\b(remove|relax|drop|weaken)\b", lowered)
              else "PROMOTE_TO_MANDATORY")
        matches = [r for r in requirements if _mentions(r, text)]
        if len(matches) != 1:
            raise ValidationFailed(
                "could not map the feedback to exactly one requirement; supply "
                "requirement_change={operation, requirement_id}", code="requirement_change_unmapped",
                details={"candidates": [r["id"] for r in matches]})
        target = matches[0]
    if target["classification"] not in OPERATIONS[op]:
        raise ValidationFailed(f"{op} is not applicable to a {target['classification']} requirement",
                               code="requirement_change_not_applicable")
    return {"operation": op, "requirement_id": target["id"], "requirement_text": target["text"],
            "from": target["classification"],
            "to": "MANDATORY" if op == "PROMOTE_TO_MANDATORY" else "PREFERRED"}


def apply_operation(requirements: list[dict], operation: dict) -> list[dict]:
    result = []
    for req in requirements:
        if req["id"] == operation["requirement_id"]:
            req = {**req, "classification": operation["to"], "version": int(req.get("version", 1)) + 1}
        result.append(req)
    return result


def eligibility_under(assessment: dict, operation: dict) -> str:
    original = CandidateAssessment.model_validate(assessment)
    rows = [row.model_copy(update={"classification": Classification(operation["to"])})
            if row.requirement_id == operation["requirement_id"] else row
            for row in original.assessments]
    return CandidateAssessment(profile_id=original.profile_id, assessments=rows).eligibility.value


def explain_effect(operation: dict, assessments: dict[str, dict]) -> dict:
    transitions: dict[str, int] = {}
    affected = []
    for pid, data in sorted(assessments.items()):
        old = CandidateAssessment.model_validate(data["assessment"]).eligibility.value
        new = eligibility_under(data["assessment"], operation)
        if old != new:
            transitions[f"{old}->{new}"] = transitions.get(f"{old}->{new}", 0) + 1
            affected.append({"profile_id": pid, "from": old, "to": new})
    weakening = operation["operation"] == "RELAX_TO_PREFERRED"
    return {"weakens_mandatory_requirement": weakening,
            "candidates_assessed": len(assessments), "eligibility_transitions": transitions,
            "affected_candidates": affected[:50],
            "summary": (f"{operation['requirement_text']!r} would change from {operation['from']} to "
                        f"{operation['to']}. {sum(transitions.values())} of {len(assessments)} "
                        "assessed candidates change eligibility under existing assessments; all "
                        "assessments and the current proposal are invalidated on approval and "
                        "candidates are reassessed against the new requirement version."),
            "requires_reassessment": True}



EMPHASIS = re.compile(r"\b(prioriti[sz]e|emphasi[sz]e|prefer|favou?r|more weight|matters? more|"
                      r"especially|value|weigh)\b", re.IGNORECASE)
DEEMPHASIS = re.compile(r"\b(less important|de-?prioriti[sz]e|de-?emphasi[sz]e|care less|"
                        r"lower priority|matters? less|less weight)\b", re.IGNORECASE)
EMPHASIS_WEIGHT, DEEMPHASIS_WEIGHT = 3.0, 0.25


def preference_fingerprint(weights: dict[str, float]) -> str:
    from talentscout.domain.hashing import sha256_hex
    return sha256_hex({k: round(float(v), 4) for k, v in sorted(weights.items())})[:16]


def resolve_preference(requirements: list[dict], text: str, structured: dict | None) -> dict:
    """Map recruiter preference feedback to weights on PREFERRED requirements.

    PREFERRED requirements can be emphasised or de-emphasised. MANDATORY requirements can only be
    *emphasised* (prefer stronger evidence of it when ordering qualified candidates); de-emphasising
    one would weaken it and is refused. Eligibility and classification never change here: that is
    exclusively the approved requirement-change workflow. Returns
    ``{"weights": {...}, "ignored": [...], "applied": bool}``.
    """
    by_id = {r["id"]: r for r in requirements}
    weights: dict[str, float] = {}
    ignored: list[dict] = []

    def assign(requirement: dict, weight: float) -> None:
        kind = requirement["classification"]
        if kind == "PREFERRED" or (kind == "MANDATORY" and weight >= 1.0):
            weights[requirement["id"]] = weight
        elif kind == "MANDATORY":
            ignored.append({"requirement_id": requirement["id"],
                            "reason": "a mandatory requirement can be emphasised but never "
                                      "de-emphasised; use a requirement change to relax it"})
        else:
            ignored.append({"requirement_id": requirement["id"],
                            "reason": f"{kind} requirements are not reweighted"})

    if structured:
        requirement = by_id.get(structured["requirement_id"])
        if requirement is None:
            raise ValidationFailed("requirement_id does not exist in the current requirement version")
        assign(requirement, float(structured["weight"]))
    else:
        lowered = text.lower()
        if " over " in lowered:  # "prioritize A over B": A emphasised, B relatively de-emphasised
            left, right = lowered.split(" over ", 1)
            for requirement in requirements:
                if _mentions(requirement, left):
                    assign(requirement, EMPHASIS_WEIGHT)
                elif _mentions(requirement, right):
                    assign(requirement, 1.0)
        else:
            weight = DEEMPHASIS_WEIGHT if DEEMPHASIS.search(text) else (
                EMPHASIS_WEIGHT if EMPHASIS.search(text) else None)
            if weight is not None:
                for requirement in requirements:
                    if _mentions(requirement, text):
                        assign(requirement, weight)
    return {"weights": weights, "ignored": ignored, "applied": bool(weights)}


def apply_preference(state: dict, resolved: dict) -> dict:
    """Record a new preference version and ask the agent to re-rank existing assessments."""
    merged = {**(state.get("preference_weights") or {}), **resolved["weights"]}
    merged = {k: v for k, v in merged.items() if v != 1.0}
    state["preference_weights"] = merged
    state["preference_version"] = int(state.get("preference_version", 0)) + 1
    state["preference_fingerprint"] = preference_fingerprint(merged)
    state["rerank_pending"] = True
    return state
