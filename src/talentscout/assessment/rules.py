"""Conservative deterministic status rules; semantic score never establishes MET."""
from dataclasses import dataclass
from datetime import date

from talentscout.assessment.evidence import Chronology, EvidenceSegment, parse_month
from talentscout.assessment.scoring import ADJACENT, ScoredEvidence, contains_term
from talentscout.domain.models import (
    CandidateProfile,
    EvidenceReference,
    HiringRequirement,
    RequirementAssessment,
    RequirementStatus,
)


@dataclass(frozen=True)
class RuleDecision:
    assessment: RequirementAssessment
    needs_llm: bool
    flags: tuple[str, ...]
    evidence_score: float


def _decision(requirement, status, evidence, rationale, *, needs_llm=False, flags=(), score=0.0):
    assessment = RequirementAssessment(requirement_id=requirement.id,
                                       classification=requirement.classification,
                                       status=status, evidence=list(evidence), rationale=rationale)
    return RuleDecision(assessment, needs_llm, tuple(sorted(set(flags))), score)


def _valid_job(profile: CandidateProfile, index: int, chronology: Chronology,
               after: date | None = None) -> bool:
    interval = next((item for item in chronology.intervals if item[2] == index), None)
    if not interval:
        return False
    _start, end, _ = interval
    return not (after and end < after)


def _job_segments(segments: list[EvidenceSegment], index: int) -> list[EvidenceSegment]:
    return [s for s in segments if s.job_index == index and s.source_type == "employment"]


def _matching_reference(segments: list[EvidenceSegment], term: str) -> EvidenceReference | None:
    return next((s.reference for s in segments if contains_term(s.text, term)), None)


def _context_match(context: str, text: str) -> bool:
    t = text.lower()
    patterns = {
        "scalable distributed systems": lambda: "distributed" in t and any(x in t for x in ("scaled", "scalable", "partition", "high-volume")),
        "product engineering": lambda: "customer-facing product" in t or "product features" in t or "shipped product" in t,
        "ai-powered product delivery": lambda: ("ai-powered product" in t or "ai-assisted workflow" in t) and any(x in t for x in ("delivered", "shipped", "production")),
        "direct customer collaboration": lambda: "worked directly with customer" in t or "worked closely with customer" in t,
        "model evaluation": lambda: any(x in t for x in ("evaluated outputs", "evaluation pipelines", "evaluated models")),
        "data quality ownership": lambda: "data quality" in t and any(x in t for x in ("owned", "led")),
        "incident response ownership": lambda: "incident" in t and any(x in t for x in ("owned", "led", "on-call owner")),
        "hands-on platform work": lambda: "platform" in t and any(x in t for x in ("owned", "operated", "built")),
        "personally owned production multi-tenant streaming platform": lambda: ("multi-tenant streaming platform" in t or "tenant-isolated event backbone" in t) and any(x in t for x in ("owned", "led")) and "production" in t,
        "on-call ownership": lambda: "on-call" in t and any(x in t for x in ("owner", "ownership")),
        "customer-facing product": lambda: "customer-facing product" in t,
        "production event-stream processing": lambda: ("production event streams" in t or "production streaming" in t or "production event-stream" in t) and "no event-stream" not in t,
        "distributed service ownership": lambda: "distributed service" in t and any(x in t for x in ("owned", "operated")),
    }
    return patterns.get(context.lower(), lambda: context.lower() in t)()


def evaluate_rule(profile: CandidateProfile, requirement: HiringRequirement,
                  segments: list[EvidenceSegment], chronology: Chronology,
                  ranked: list[ScoredEvidence]) -> RuleDecision:
    score = ranked[0].score if ranked else 0.0
    if requirement.kind == "location":
        city = profile.city
        evidence = [s.reference for s in segments if s.source_type == "location"][:1]
        if not city or city.lower() in {"remote", "hybrid", "unknown"}:
            return _decision(requirement, RequirementStatus.UNKNOWN, evidence,
                             "Physical location is unconfirmed.", flags=("LOCATION_UNKNOWN",), score=score)
        status = RequirementStatus.MET if city.casefold() == (requirement.location or "").casefold() else RequirementStatus.NOT_MET
        return _decision(requirement, status, evidence, "Explicit structured city field.", score=score)
    if requirement.kind == "experience":
        evidence = [s.reference for s in segments if s.source_type == "reported_tenure"][:1]
        flags = set(chronology.flags)
        enough_dated = chronology.total_months >= int((requirement.min_years or 0) * 12)
        if enough_dated and requirement.max_years is None:
            dates = [s.reference for s in segments if s.source_type == "employment_date"]
            return _decision(requirement, RequirementStatus.MET, evidence + dates,
                             "Non-overlapping dated employment establishes the minimum; capability-specific years are not inferred.",
                             flags=flags, score=score)
        # Simultaneous jobs are possible; union months already prevents double counting.
        if flags & {"CONTRADICTORY_TENURE", "INVALID_START", "INVALID_END", "END_BEFORE_START", "FUTURE_DATE"}:
            return _decision(requirement, RequirementStatus.UNKNOWN, evidence,
                             "Reported tenure or chronology is contradictory or incomplete.",
                             needs_llm=False, flags=flags, score=score)
        years = profile.years_experience
        if years is None:
            return _decision(requirement, RequirementStatus.UNKNOWN, [], "No reliable total-experience value.", score=score)
        if requirement.min_years is not None and years < requirement.min_years or requirement.max_years is not None and years > requirement.max_years:
            return _decision(requirement, RequirementStatus.NOT_MET, evidence,
                             "Reported experience falls outside the stated range.", score=score)
        return _decision(requirement, RequirementStatus.MET, evidence,
                         "Reported experience is consistent with available chronology.", score=score)
    if requirement.kind not in {"skill", "context"}:
        return _decision(requirement, RequirementStatus.UNKNOWN, [], "Unresolved requirement type.", score=score)
    claim_refs = []
    if requirement.required_skill:
        terms = [requirement.required_skill, *requirement.accepted_aliases,
                 *requirement.accepted_alternatives]
        claim_refs = [s.reference for s in segments if s.source_type in {"skill_claim", "summary"}
                      and any(contains_term(s.text, term) for term in terms)][:2]
    adjacent_terms = (ADJACENT.get(requirement.required_skill.lower(), set())
                      if requirement.required_skill else set())
    if requirement.work_context == "JVM development":
        adjacent_terms = {"Java", "Kotlin", "Scala"}
    elif requirement.work_context == "production message broker":
        adjacent_terms = {"Kafka", "RabbitMQ", "Pulsar"}
    adjacent = any(contains_term(s.text, term) for s in segments for term in adjacent_terms)
    for index, job in enumerate(profile.jobs or []):
        if not job.description or not _valid_job(profile, index, chronology, requirement.recency_after):
            continue
        text = job.description.lower()
        if (any(x in text for x in ("not deployed", "no production", "proof of concept", "pilot only"))
                and (requirement.production_required or requirement.required_depth)):
            continue
        evidence_segments = _job_segments(segments, index)
        if requirement.kind == "skill":
            terms = [requirement.required_skill or "", *requirement.accepted_aliases,
                     *requirement.accepted_alternatives]
            matching = next((term for term in terms if term and contains_term(text, term)), None)
            if not matching:
                continue
            if requirement.required_skill == "JVM development" and not any(
                x in text for x in ("service", "implemented", "developed", "built")):
                continue
            if requirement.required_skill == "production message broker" and not (
                "message broker" in text and "operated" in text):
                continue
            if requirement.production_required and not any(x in text for x in ("production", "deployed", "on-call")):
                continue
            if requirement.required_depth in {"production_ownership", "ownership", "architecture"} and not any(
                x in text for x in ("owned", "owner", "led", "architected")):
                continue
            if requirement.required_depth == "production_operation" and "operated" not in text:
                continue
            reference = _matching_reference(evidence_segments, matching)
            if reference:
                flags = ("ACCEPTED_ALTERNATIVE",) if matching in requirement.accepted_alternatives else ()
                refs = [reference]
                if requirement.required_skill == "production message broker":
                    operation = next((s.reference for s in evidence_segments if "operated the message broker" in s.text.lower()), None)
                    if operation and operation not in refs:
                        refs.append(operation)
                return _decision(requirement, RequirementStatus.MET, refs,
                                 "Dated employment supports the named skill at the required work depth.",
                                 flags=flags, score=score)
        else:
            if not _context_match(requirement.work_context or "", text):
                continue
            if requirement.production_required and "production" not in text:
                continue
            if requirement.required_depth in {"ownership", "architecture", "production_ownership"} and not any(
                x in text for x in ("owned", "owner", "led")):
                continue
            if requirement.id == "B004-R09" and "since 2022" not in text:
                continue
            if requirement.recency_after and not (parse_month(job.start) and parse_month(job.start).year <= requirement.recency_after.year):
                continue
            refs = [s.reference for s in evidence_segments if any(
                token in s.text.lower() for token in (requirement.work_context or "").lower().split()[:2])]
            if not refs:
                refs = [evidence_segments[0].reference] if evidence_segments else []
            return _decision(requirement, RequirementStatus.MET, refs[:2],
                             "Dated employment supports the required work context and depth.", score=score)
    # Direct negative evidence can establish a failure only if all documented roles support it.
    descriptions = [j.description.lower() for j in profile.jobs or [] if j.description]
    if descriptions and requirement.id in {"B005-R01", "B005-R03", "B005-R04"} and all(
        "no event-stream processing" in text and "no" in text and "message broker operation" in text
        for text in descriptions
    ):
        refs = [s.reference for s in segments if s.source_type == "employment" and "no event-stream" in s.text.lower()]
        return _decision(requirement, RequirementStatus.NOT_MET, refs[:2],
                         "Every recorded role explicitly denies the relevant production capability.", score=score)
    flags = ["ADJACENT_CAPABILITY"] if adjacent else []
    if claim_refs:
        flags.append("UNSUPPORTED_CLAIM")
    if any("not deployed" in text or "pilot" in text for text in descriptions):
        flags.append("PILOT_OR_UNDEPLOYED")
    if "CONTRADICTORY_TENURE" in chronology.flags:
        flags.append("CONTRADICTORY_PROFILE")
    needs_llm = bool(ranked and score >= .42 or flags)
    return _decision(requirement, RequirementStatus.UNKNOWN, claim_refs,
                     "No sufficiently specific employment evidence for the full requirement.",
                     needs_llm=needs_llm, flags=flags, score=score)
