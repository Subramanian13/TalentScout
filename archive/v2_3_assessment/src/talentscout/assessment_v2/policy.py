"""Generic, evidence-driven requirement policy. Decisions depend only on the requirement's own typed attributes
and on the candidate's text; never on brief, requirement or candidate identifiers.

Statuses: MET needs evidence that is sufficient *for this requirement* (a skill listing is enough for basic
familiarity, never for production ownership); NOT_MET needs explicit contrary evidence; everything else is UNKNOWN.
A semantic score never creates MET."""
import re
from dataclasses import dataclass, field
from datetime import date

from talentscout.assessment.evidence import AS_OF, Chronology, EvidenceSegment
from talentscout.assessment_v2 import geo
from talentscout.assessment_v2.domain import RequirementParts, parse_requirement
from talentscout.assessment_v2.lang import (
    Term,
    content_stems,
    depth_cues,
    find_term,
    has_negation,
    negated_at,
    stems,
    tokens,
)
from talentscout.domain.models import (
    CandidateProfile,
    EvidenceReference,
    HiringRequirement,
    RequirementAssessment,
    RequirementStatus,
)

CONTENT_MET_COVERAGE = 0.67   # fraction of a requirement's content stems that must co-occur in one passage window
SEMANTIC_RELEVANT = 0.40      # cosine at which a job passage is treated as plausibly relevant (escalation only)
RELEVANCE_FLOOR = 0.30        # lower floor for UNRESOLVED MANDATORY requirements: any plausible employment context escalates
OWNERSHIP_TITLE_STEMS = {"lead", "principal", "staff", "architect", "owner", "head", "founder", "founding"}


@dataclass(frozen=True)
class Need:
    production: bool
    ownership: bool
    operation: bool
    hands_on: bool
    min_years: float | None
    recency_after: date | None
    claim_ok: bool


def need_of(req: HiringRequirement) -> Need:
    depth = req.required_depth or ""
    production = bool(req.production_required) or depth in {"production", "production_ownership", "production_operation"}
    ownership = bool(req.ownership_required) or depth in {"ownership", "production_ownership", "architecture"}
    operation = depth == "production_operation"
    hands_on = depth in {"implementation", "hands_on"}
    kind_min = req.min_years if req.kind not in {"experience", "location"} else None
    # Evidence expectation is requirement dependent: an explicit skill listing satisfies a basic skill
    # requirement (no stronger evidence requested) or anything declared familiarity-only, and never
    # production, ownership, operation, hands-on implementation, capability-specific duration or recency.
    stronger = production or ownership or operation or hands_on or bool(kind_min) or bool(req.recency_after)
    claim_ok = (not stronger and req.evidence_expectation != "demonstrated"
                and (req.evidence_expectation == "claim" or req.kind == "skill"))
    return Need(production, ownership, operation, hands_on, kind_min, req.recency_after, claim_ok)


@dataclass(frozen=True)
class Sentence:
    segment: EvidenceSegment
    toks: tuple[str, ...]
    sts: tuple[str, ...]


@dataclass
class Decision:
    assessment: RequirementAssessment
    escalate: bool
    flags: tuple[str, ...]
    score: float
    reason: str = ""


@dataclass
class ProfileView:
    """Per-candidate structures reused by every requirement (computed once, not per requirement)."""
    profile: CandidateProfile
    segments: list[EvidenceSegment]
    chronology: Chronology
    job_sentences: dict[int, list[Sentence]]
    job_titles: dict[int, str]
    claims: list[Sentence]
    months_by_job: dict[int, tuple[date, date]] = field(default_factory=dict)
    title_segments: dict[int, EvidenceSegment] = field(default_factory=dict)
    vectors: object = None  # per-segment embedding matrix aligned with ``segments`` (set by the engine)

    @staticmethod
    def build(profile, segments, chronology) -> "ProfileView":
        def sent(seg):
            t = tokens(seg.text)
            return Sentence(seg, tuple(t), tuple(stems(seg.text)))
        jobs: dict[int, list[Sentence]] = {}
        titles: dict[int, str] = {}
        title_segments: dict[int, EvidenceSegment] = {}
        claims = []
        for seg in segments:
            if seg.source_type == "employment" and seg.job_index is not None:
                jobs.setdefault(seg.job_index, []).append(sent(seg))
            elif seg.source_type == "job_title" and seg.job_index is not None:
                titles[seg.job_index] = seg.text
                title_segments[seg.job_index] = seg
            elif seg.source_type in {"skill_claim", "summary"}:
                claims.append(sent(seg))
        for items in jobs.values():
            items.sort(key=lambda s: s.segment.reference.char_start or 0)
        return ProfileView(profile, segments, chronology, jobs, titles, claims,
                           {i: (s, e) for s, e, i in chronology.intervals}, title_segments)


class Matcher:
    """Turns a requirement into match terms without any technology vocabulary."""
    def __init__(self, req: HiringRequirement):
        phrases = [p for p in [req.required_skill, *req.accepted_aliases, *req.accepted_alternatives] if p]
        self.terms = [t for t in (Term.of(p) for p in phrases) if t]
        source = req.work_context or req.text
        self.content = content_stems(source) if not self.terms else []
        self.fallback_content = content_stems(req.text)
        self.exclusions = [t for t in (Term.of(p) for p in (req.exclusions or [])) if t]
        self.spec: RequirementParts | None = None
        if req.kind == "experience":
            # Duration requirements are decomposed (capability, exclusions, context); the capability never includes the
            # duration phrase, generic filler or exclusion clauses, and structured fields win over text extraction.
            self.spec = parse_requirement(req)
            self.terms = []
            self.content = self.spec.all_stems()
            self.exclusions = [*self.exclusions, *[t for t in self.spec.exclusion_terms if t not in self.exclusions]]

    def _positions(self, sentence: Sentence) -> tuple[list[int], float]:
        sts = list(sentence.sts)
        if self.terms:
            found = [find_term(sts, t) for t in self.terms]
            return [p for p in found if p is not None], 1.0
        if not self.content:
            return [], 0.0
        present = [s for s in self.content if s in sts]
        cov = len(present) / len(self.content)
        if cov < CONTENT_MET_COVERAGE:
            return [], cov
        return [sts.index(s) for s in present], cov

    def match(self, sentence: Sentence, *, window: int = 12) -> tuple[bool, float, bool]:
        """(hit, coverage, negated). ``negated`` = every matched position sits in a negated clause."""
        positions, cov = self._positions(sentence)
        if not positions:
            return False, cov, False
        toks = list(sentence.toks)
        return True, cov, all(negated_at(toks, p, window) for p in positions)

    def negated_tight(self, sentence: Sentence) -> bool:
        """Negation right next to the matched capability: the only form that may establish NOT_MET."""
        return self.match(sentence, window=4)[2]

    def partial(self, sentence: Sentence) -> float:
        basis = self.content or self.fallback_content
        if not basis:
            return 0.0
        return len([s for s in basis if s in sentence.sts]) / len(basis)

    def excluded(self, sentence: Sentence) -> bool:
        return any(find_term(list(sentence.sts), t) is not None for t in self.exclusions)


def _decision(req, status, refs, rationale, *, escalate=False, flags=(), score=0.0, reason=""):
    seen, unique = set(), []
    for ref in refs:
        key = (ref.field_path, ref.char_start, ref.exact_text)
        if key not in seen:
            seen.add(key)
            unique.append(ref)
    return Decision(RequirementAssessment(requirement_id=req.id, classification=req.classification,
                                          status=status, evidence=unique[:3], rationale=rationale),
                    escalate, tuple(sorted(set(flags))), score, reason)


def job_valid(view: ProfileView, index: int, after: date | None) -> bool:
    interval = view.months_by_job.get(index)
    if not interval:
        return False
    return not (after and interval[1] < after)


def union_months(intervals: list[tuple[date, date]]) -> int:
    months = set()
    for start, end in intervals:
        y, m = start.year, start.month
        last = (end.year, end.month)
        if end == AS_OF:  # an open-ended role: the current (partial) month is not credited
            last = (end.year, end.month - 1) if end.month > 1 else (end.year - 1, 12)
        while (y, m) <= last:
            months.add((y, m))
            m += 1
            if m == 13:
                y, m = y + 1, 1
    return len(months)


_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
_SINCE = re.compile(r"\bsince\s+(?:early\s+|late\s+|mid[- ]?)?(?:(?P<mon>[A-Za-z]{3})[a-z]*\.?,?\s+)?(?P<year>(?:19|20)\d{2})(?:-(?P<num>0[1-9]|1[0-2]))?", re.IGNORECASE)


def _since_date(text: str) -> date | None:
    m = _SINCE.search(text)
    if not m:
        return None
    month = int(m.group("num")) if m.group("num") else _MONTHS.get((m.group("mon") or "jan")[:3].lower(), 1)
    return date(int(m.group("year")), month, 1)


def role_relevance(view: "ProfileView", index: int, spec: RequirementParts) -> tuple[bool, list[Sentence], bool]:
    """(title names the domain, sentences stating the domain, role excluded). Negated and excluded statements do not count;
    a role whose title names an excluded kind of work is excluded unless the title also names the domain."""
    title = view.job_titles.get(index, "")
    tst = stems(title)
    if spec.excluded_role(tst):
        return False, [], True
    hits = []
    for sent in view.job_sentences.get(index, []):
        sts = list(sent.sts)
        if not spec.hit(sts):
            continue
        if any(find_term(sts, t) is not None for t in spec.exclusion_terms):
            continue
        heads = [i for i, st in enumerate(sts) if st in spec.all_stems()]
        toks = list(sent.toks)
        if heads and all(negated_at(toks, h, 4) for h in heads if h < len(toks)):
            continue
        hits.append(sent)
    return bool(title) and spec.hit(tst), hits, False


def core_start(view: "ProfileView", index: int, matcher: "Matcher") -> date | None:
    """Start of the interval during which the capability is credibly used in this dated role, else None.

    A role's whole dated interval is credited only when the capability is central to it: named in the role title (a title
    that identifies the required domain establishes relevant experience) or stated in at least two of its sentences. A
    stated "since <date>" inside the role narrows the start. Otherwise use is not assumed to span the whole employment
    (a technology mentioned once in a job description is not credited for the whole role)."""
    interval = view.months_by_job.get(index)
    if not interval:
        return None
    if matcher.spec is not None:
        title_hit, hit_sents, excluded = role_relevance(view, index, matcher.spec)
        if excluded or not (title_hit or len(hit_sents) >= 2):
            return None
        start = interval[0]
        for sent in hit_sents:
            since = _since_date(sent.segment.text)
            if since and interval[0] <= since <= interval[1]:
                start = max(start, since)
        return start
    sents = view.job_sentences.get(index, [])
    hits = [s for s in sents if (matcher.match(s)[0] and not matcher.match(s)[2]) or matcher.partial(s) >= 0.5]
    title = view.job_titles.get(index, "")
    title_hit = bool(title) and matcher.partial(Sentence(None, tuple(tokens(title)), tuple(stems(title)))) >= 0.5  # type: ignore[arg-type]
    if not (title_hit or len(hits) >= 2):
        return None
    start = interval[0]
    for s in hits:
        since = _since_date(s.segment.text)
        if since and interval[0] <= since <= interval[1]:
            start = max(start, since)
    return start


def capability_months(view: "ProfileView", indexes, matcher: "Matcher", after: date | None = None) -> int:
    spans = []
    for index in sorted(set(indexes)):
        start = core_start(view, index, matcher)
        if start is not None and job_valid(view, index, after):
            spans.append((start, view.months_by_job[index][1]))
    return union_months(spans)


def _title_owner(view: ProfileView, job_index: int) -> bool:
    return any(s in OWNERSHIP_TITLE_STEMS for s in stems(view.job_titles.get(job_index, "")))


def _location(req, view: ProfileView, score) -> Decision:
    refs = [s.reference for s in view.segments if s.source_type == "location"][:1]
    context = [c.segment.text for c in view.claims if c.segment.source_type == "summary"]
    context += [s.segment.text for sents in view.job_sentences.values() for s in sents]
    context += [t for t in view.job_titles.values()]
    status, flag = geo.compare(req.location, view.profile.city, context)
    flags = (flag,) if flag else ()
    if status == "UNKNOWN":
        why = ("The city name is ambiguous and nothing else in the profile resolves the required country or region."
               if flag == "LOCATION_AMBIGUOUS_CITY" else "Physical location is unconfirmed.")
        return _decision(req, RequirementStatus.UNKNOWN, refs, why, flags=flags or ("LOCATION_UNKNOWN",), score=score)
    return _decision(req, RequirementStatus(status), refs,
                     "Structured location compared by city, region and country components.", flags=flags, score=score)


def _experience(req, view: ProfileView, score, ranked_jobs) -> Decision:
    matcher = Matcher(req)
    spec = matcher.spec
    total_months = view.chronology.total_months
    bad = set(view.chronology.flags) & {"CONTRADICTORY_TENURE", "INVALID_START", "INVALID_END", "END_BEFORE_START", "FUTURE_DATE"}
    need_months = int((req.min_years or 0) * 12)
    if spec is None or not spec.is_domain_specific:
        # total experience requirement
        dates = [s.reference for s in view.segments if s.source_type == "employment_date"][:2]
        tenure = [s.reference for s in view.segments if s.source_type == "reported_tenure"][:1]
        if total_months >= need_months and req.max_years is None:
            return _decision(req, RequirementStatus.MET, tenure + dates,
                             "Dated, de-duplicated employment establishes the minimum total experience.",
                             flags=view.chronology.flags, score=score)
        if bad:
            return _decision(req, RequirementStatus.UNKNOWN, tenure, "Reported tenure or chronology is contradictory or incomplete.",
                             flags=bad, score=score)
        years = view.profile.years_experience
        if years is None:
            return _decision(req, RequirementStatus.UNKNOWN, [], "No reliable total-experience value.", score=score)
        if (req.min_years is not None and years < req.min_years) or (req.max_years is not None and years > req.max_years):
            return _decision(req, RequirementStatus.NOT_MET, tenure, "Reported experience falls outside the stated range.", score=score)
        return _decision(req, RequirementStatus.MET, tenure, "Reported experience is consistent with the dated chronology.", score=score)
    # capability-specific duration: only dated roles in which the capability is central count (named in the title or stated
    # in at least two sentences); total tenure is never substituted; duration arithmetic is deterministic and merges overlaps.
    central, refs, uncertain = [], [], False
    for index in sorted(set(view.job_sentences) | set(view.job_titles) | set(view.months_by_job)):
        title_hit, hit_sents, excluded = role_relevance(view, index, spec)
        if excluded or not (title_hit or hit_sents):
            continue
        if not job_valid(view, index, req.recency_after):
            uncertain = uncertain or index not in view.months_by_job
            continue
        if core_start(view, index, matcher) is None:
            uncertain = True
            continue
        central.append(index)
        title_seg = view.title_segments.get(index)
        if title_hit and title_seg is not None:
            refs.append(title_seg.reference)
        elif hit_sents:
            refs.append(max(hit_sents, key=lambda x: len(x.sts)).segment.reference)
    months = capability_months(view, central, matcher, req.recency_after)
    if months >= need_months and central and (req.max_years is None or months <= req.max_years * 12):
        return _decision(req, RequirementStatus.MET, refs, "Dated roles centred on the capability cover the minimum duration.",
                         flags=("DURATION_FROM_DATED_ROLES",) + tuple(bad), score=score)
    if req.max_years is not None and months > req.max_years * 12:
        return _decision(req, RequirementStatus.NOT_MET, refs, "Dated capability-specific experience exceeds the stated range.", score=score)
    dated_roles = len(view.months_by_job)
    all_roles = len(view.profile.jobs or [])
    reported = view.profile.years_experience
    shorter_than_reported = reported is not None and reported * 12 >= need_months
    if (dated_roles and dated_roles == all_roles and total_months < need_months and not bad
            and not shorter_than_reported):
        # every role is dated, nothing contradicts the dates and even all of it is shorter than the minimum
        return _decision(req, RequirementStatus.NOT_MET, [s.reference for s in view.segments if s.source_type == "employment_date"][:2],
                         "Even all dated employment is shorter than the minimum duration.", score=score)
    escalate = bool(central or uncertain or ranked_jobs)
    flags = set(bad) | ({"PARTIAL_DURATION"} if central else set()) | ({"CAPABILITY_USE_PERIOD_UNCERTAIN"} if uncertain else set())
    return _decision(req, RequirementStatus.UNKNOWN, refs, "Capability-specific duration is not established by dated roles.",
                     escalate=escalate, flags=flags, score=score, reason="duration" if escalate else "")


def evaluate(req: HiringRequirement, view: ProfileView, ranked: list) -> Decision:
    """``ranked``: ScoredEvidence-like items with .segment, .semantic, .lexical, ordered by relevance."""
    score = ranked[0].score if ranked else 0.0
    job_semantic = max((r.semantic for r in ranked if r.segment.source_type == "employment"), default=0.0)
    if req.kind == "location":
        return _location(req, view, score)
    if req.kind == "experience":
        return _experience(req, view, score, job_semantic >= (RELEVANCE_FLOOR if req.classification.value == "MANDATORY" else SEMANTIC_RELEVANT))
    need = need_of(req)
    matcher = Matcher(req)
    demos, hits, negs, loose_negs, insufficient, strong_np, flags = [], [], [], [], [], [], set()
    for index, sents in view.job_sentences.items():
        job_ok = job_valid(view, index, need.recency_after)
        for i, s in enumerate(sents):
            hit, _cov, negated = matcher.match(s)
            if not hit:
                continue
            if matcher.excluded(s):
                flags.add("EXCLUDED_TERM")
                continue
            if negated:
                (negs if matcher.negated_tight(s) else loose_negs).append(s.segment.reference)
                continue
            if not job_ok:
                flags.add("INVALID_OR_STALE_JOB")
                continue
            hits.append(s)
            # Depth must be stated in the sentence that names the capability; adjacent sentences are not
            # attributable to it (the semantic adjudicator may resolve cross-sentence evidence).
            cues = depth_cues(s.segment.text)
            job_cues = depth_cues(" ".join(w.segment.text for w in sents))
            if (need.production or need.operation) and (cues["strong_non_production"] or job_cues["strong_non_production"]):
                strong_np.append(s.segment.reference)
                continue
            own_cues = depth_cues(s.segment.text)
            ok = True
            # A bare list of tool names or a third-party report is a claim, not a demonstration of the candidate's work.
            if not (own_cues["hands_on"] or own_cues["ownership"] or own_cues["operation"] or own_cues["production"]):
                ok = False
            if need.production and not cues["production"]:
                ok = False
            if need.ownership and not (cues["ownership"] or (_title_owner(view, index) and not cues["team_only"])):
                ok = False
            if need.operation and not cues["operation"]:
                ok = False
            if need.hands_on and not cues["hands_on"]:
                ok = False
            if not ok:
                insufficient.append(s)
                continue
            support = [s.segment.reference]
            demos.append((index, support))
    if need.min_years and demos:
        months = capability_months(view, [i for i, _ in demos], matcher, need.recency_after)
        if months < need.min_years * 12:
            flags.add("INSUFFICIENT_CAPABILITY_DURATION")
            refs = [r for _, rs in demos for r in rs]
            return _decision(req, RequirementStatus.UNKNOWN, refs,
                             "Dated roles evidencing the capability do not establish the required duration; total tenure is not substituted and use is not assumed to span a whole role.",
                             escalate=True, flags=flags, score=score, reason="duration")
    if demos:
        return _decision(req, RequirementStatus.MET, [r for _, rs in demos[:1] for r in rs],
                         "Dated employment text supports the capability at the depth this requirement asks for.",
                         flags=flags, score=score)
    claims = []
    for c in view.claims:
        hit, _cov, negated = matcher.match(c)
        if hit and not negated and not matcher.excluded(c):
            claims.append(c.segment.reference)
    if claims and need.claim_ok and not negs and not loose_negs and not strong_np:
        return _decision(req, RequirementStatus.MET, claims[:1],
                         "An explicit skill claim is sufficient for a requirement that asks only for familiarity.",
                         flags={"CLAIM_ONLY"} | flags, score=score)
    if strong_np and not claims:
        return _decision(req, RequirementStatus.NOT_MET, strong_np[:1],
                         "The only matching work is explicitly described as not in production.", flags=flags, score=score)
    if negs and not claims and not insufficient:
        return _decision(req, RequirementStatus.NOT_MET, negs[:1],
                         "The profile explicitly states the capability was not part of the candidate's work.",
                         flags=flags, score=score)
    # UNKNOWN: decide whether a model could plausibly resolve it
    reason = ""
    if insufficient:
        reason = "depth_uncertain"
    elif claims:
        reason = "claim_needs_demonstration"
    elif strong_np or negs or loose_negs:
        reason = "contradictory"
    else:
        partial = max((matcher.partial(s) for ss in view.job_sentences.values() for s in ss), default=0.0)
        floor = RELEVANCE_FLOOR if req.classification.value == "MANDATORY" else SEMANTIC_RELEVANT
        lexical = any(r.lexical > 0 and r.segment.source_type in {"employment", "skill_claim", "summary", "job_title"} for r in ranked)
        if partial >= 0.34:
            reason = "partial_terminology"
        elif job_semantic >= SEMANTIC_RELEVANT:
            reason = "semantic_relevance"
        elif lexical or job_semantic >= floor:
            reason = "plausible_context"
    if "INVALID_OR_STALE_JOB" in flags and not reason:
        reason = "chronology_conflict"
    if claims:
        flags.add("UNSUPPORTED_CLAIM")
    refs = ([s.segment.reference for s in insufficient[:1]] or claims[:1] or negs[:1] or loose_negs[:1] or
            [r.segment.reference for r in ranked[:1] if r.semantic >= SEMANTIC_RELEVANT])
    return _decision(req, RequirementStatus.UNKNOWN, refs,
                     "Available evidence is insufficient or ambiguous for this requirement.",
                     escalate=bool(reason) and reason != "chronology_conflict", flags=flags, score=score, reason=reason)


def has_contrary_signal(text: str) -> bool:
    d = depth_cues(text)
    return d["strong_non_production"] or has_negation(tokens(text))


__all__ = [
    "AS_OF",
    "Decision",
    "EvidenceReference",
    "Matcher",
    "Need",
    "ProfileView",
    "evaluate",
    "has_contrary_signal",
    "job_valid",
    "need_of",
    "union_months",
]
