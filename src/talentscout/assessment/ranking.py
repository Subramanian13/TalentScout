"""Deterministic evidence-backed ranking with provisional separation."""
from dataclasses import dataclass

from talentscout.domain.models import (
    CandidateAssessment,
    Eligibility,
    HiringRequirement,
    RequirementStatus,
)


@dataclass(frozen=True)
class CandidateOutcome:
    assessment: CandidateAssessment
    requirement_scores: dict[str, float]
    flags: dict[str, tuple[str, ...]]
    model_calls: int
    input_tokens: int | None
    output_tokens: int | None
    estimated_cost_usd: float | None
    elapsed_ms: float
    cache_hit: bool = False
    failures: tuple[str, ...] = ()


@dataclass(frozen=True)
class RankedCandidate:
    profile_id: str
    eligibility: Eligibility
    score: float
    explanation: str
    unresolved_requirements: tuple[str, ...]


@dataclass(frozen=True)
class Ranking:
    qualified: tuple[RankedCandidate, ...]
    provisional: tuple[RankedCandidate, ...]
    excluded_count: int


def rank_candidates(outcomes: list[CandidateOutcome], requirements: list[HiringRequirement],
                    *, max_qualified: int = 5,
                    preference_weights: dict[str, float] | None = None) -> Ranking:
    """Rank assessed candidates. ``preference_weights`` (recruiter feedback) reweights the ORDERING only.

    PREFERRED requirements may be emphasised or de-emphasised. MANDATORY requirements may only be
    *emphasised* (weight >= 1: "prefer stronger evidence for this one"); a mandatory weight below 1 is
    clamped to 1, so feedback can never weaken a mandatory requirement. Eligibility is computed
    elsewhere and is never affected: weights cannot add, remove or demote a qualified candidate."""
    if not 1 <= max_qualified <= 5:
        raise ValueError("qualified shortlist cap must be 1..5")
    by_id = {req.id: req for req in requirements}
    weights = {}
    for rid, w in (preference_weights or {}).items():
        if rid in by_id and by_id[rid].classification.value in {"PREFERRED", "MANDATORY"}:
            weights[rid] = max(1.0, float(w)) if by_id[rid].classification.value == "MANDATORY" else float(w)
    preferred_ids = [r.id for r in requirements if r.classification.value == "PREFERRED"]
    # Recruiter emphasis scales the preference share of the score (neutral: 25%, capped at 60%) at the
    # expense of the mandatory-strength share. Eligibility is unaffected: only ordering within the
    # already-qualified set can change.
    emphasis = (sum(weights.get(rid, 1.0) for rid in preferred_ids) / len(preferred_ids)
                if weights and preferred_ids else 1.0)
    mandatory_weight_total = sum(weights.get(r.id, 1.0) for r in requirements
                                 if r.classification.value == "MANDATORY")
    preference_share = min(.60, .25 * emphasis)
    mandatory_share = .90 - preference_share if weights else .65
    qualified = []
    provisional = []
    excluded = 0
    for outcome in outcomes:
        assessment = outcome.assessment
        met = [a for a in assessment.assessments if a.status == RequirementStatus.MET]
        preferred_met = [a for a in met if by_id[a.requirement_id].classification.value == "PREFERRED"]
        mandatory_met = [a for a in met if by_id[a.requirement_id].classification.value == "MANDATORY"]
        mandatory_total = sum(req.classification.value == "MANDATORY" for req in requirements)
        mandatory_strength = (
            sum(weights.get(a.requirement_id, 1.0) * outcome.requirement_scores.get(a.requirement_id, 0)
                for a in mandatory_met) / max(1e-9, mandatory_weight_total)) if mandatory_total else 0.0
        if weights:
            total = sum(weights.get(rid, 1.0) for rid in preferred_ids)
            preference_coverage = (sum(weights.get(a.requirement_id, 1.0) for a in preferred_met)
                                   / total) if total > 0 else 0.0
        else:
            preference_coverage = len(preferred_met) / max(1, len(preferred_ids))
        evidence_completeness = sum(bool(a.evidence) for a in met) / max(1, len(met))
        score = round(mandatory_share * mandatory_strength + preference_share * preference_coverage
                      + .10 * evidence_completeness, 6)
        unresolved = tuple(a.requirement_id for a in assessment.assessments if
                           by_id[a.requirement_id].classification.value == "MANDATORY" and
                           a.status == RequirementStatus.UNKNOWN)
        paths = [a.evidence[0].field_path for a in mandatory_met if a.evidence][:3]
        explanation = (f"{len(mandatory_met)}/{mandatory_total} mandatory requirements evidenced; "
                       f"{len(preferred_met)} preferences evidenced; sources: {', '.join(paths) or 'none'}.")
        if weights:
            hit = ", ".join(f"{a.requirement_id}x{weights.get(a.requirement_id, 1.0):g}"
                            for a in preferred_met) or "none"
            explanation += f" Recruiter preference weights applied; weighted preferences met: {hit}."
        ranked = RankedCandidate(assessment.profile_id, assessment.eligibility, score,
                                 explanation, unresolved)
        if assessment.eligibility == Eligibility.QUALIFIED:
            qualified.append(ranked)
        elif assessment.eligibility == Eligibility.PROVISIONAL:
            provisional.append(ranked)
        else:
            excluded += 1
    qualified.sort(key=lambda item: (-item.score, item.profile_id))
    provisional.sort(key=lambda item: (-item.score, item.profile_id))
    return Ranking(tuple(qualified[:max_qualified]), tuple(provisional), excluded)
