"""Requirement decomposition for duration-style (experience) requirements.

A duration requirement carries several independent parts that must not be mixed: the required capability or domain,
the minimum duration, accepted alternatives, the professional context, explicit exclusions and recency. The structured
fields of the requirement are used when present (``required_skill``, ``accepted_*``, ``exclusions``, ``min_years``,
``recency_after``); only when the capability is not structured is it extracted from the text, without the duration
phrase, generic filler, the professional-context phrase or exclusion clauses. Nothing here names a technology."""
import re
from dataclasses import dataclass, field

from talentscout.assessment_v2.lang import STOP, Term, stem, tokens
from talentscout.domain.models import HiringRequirement

_NUMBER_WORDS = {"one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
                 "fifteen", "twenty", "half", "several", "few", "couple"}
# generic role, activity and qualifier words that describe the *kind of statement*, not the capability
_FILLER = frozenset({"professional", "professionally", "hands", "hand", "hands-on", "on", "work", "working", "worked", "experience",
                     "experienced", "specifically", "specific", "direct", "relevant", "commercial", "practical",
                     "demonstrated", "proven", "solid", "strong", "candidate", "has", "have", "had", "at", "least",
                     "minimum", "of", "in", "with", "as", "using", "role", "roles", "years", "year", "yrs", "yr",
                     "over", "more", "than", "plus", "a", "an", "the", "career", "background", "within", "for", "total",
                     "full", "time", "paid", "actual", "real", "genuine"})
_ROLE_NOUNS = frozenset({"development", "developer", "developers", "engineering", "engineer", "engineers", "programming",
                         "practice", "practitioner", "delivery", "operations", "management", "implementation"})
_CONTEXT_PHRASE = re.compile(r"\b(?:in|within|on)\s+(?:a\s+|an\s+|the\s+)?(?:live\s+)?(?:production|commercial|professional)\b.*$", re.IGNORECASE)
_EXCLUSION_MARK = re.compile(
    r"\b(?:do(?:es)?\s+not\s+count|not\s+counted|do(?:es)?\s+not\s+qualify|are\s+not\s+(?:enough|sufficient|accepted)|"
    r"is\s+not\s+(?:enough|sufficient|accepted)|excluded|don'?t\s+count|doesn'?t\s+count)\b", re.IGNORECASE)
_LEADING_EXCLUSION = re.compile(r"^\s*(?:excluding|not|other\s+than|without|but\s+not)\b", re.IGNORECASE)


@dataclass(frozen=True)
class DomainGroup:
    """One acceptable way to name the capability: all stems of one phrase; the last stem is its head."""
    stems: tuple[str, ...]

    @property
    def head(self) -> str:
        return self.stems[-1]

    def covers(self, sentence_stems: list[str]) -> bool:
        """Every stem of a short phrase must be present (a modifier such as "application" in "application security" is not
        optional: "security engineer" does not satisfy it); longer phrases need at least three quarters of their stems."""
        present = [s for s in self.stems if s in sentence_stems]
        if len(self.stems) <= 3:
            return len(present) == len(self.stems)
        return self.head in present and len(present) / len(self.stems) >= 0.75


@dataclass(frozen=True)
class RequirementParts:
    capability: tuple[str, ...]                     # surface phrases (structured or extracted)
    groups: tuple[DomainGroup, ...]
    min_years: float | None
    max_years: float | None
    alternatives: tuple[str, ...]
    professional_context: str | None
    exclusions: tuple[str, ...]
    exclusion_terms: tuple[Term, ...] = field(default=(), compare=False)
    exclusion_title_groups: tuple[tuple[str, ...], ...] = ()
    structured: bool = False

    @property
    def is_domain_specific(self) -> bool:
        return bool(self.groups)

    def hit(self, sentence_stems: list[str]) -> bool:
        return any(g.covers(sentence_stems) for g in self.groups)

    def all_stems(self) -> list[str]:
        out: list[str] = []
        for g in self.groups:
            out.extend(s for s in g.stems if s not in out)
        return out

    def excluded_role(self, title_stems: list[str]) -> bool:
        """A role whose title names an excluded kind of work (every content stem of an exclusion phrase), unless the
        title also names the required domain."""
        if self.hit(title_stems):
            return False
        return any(all(s in title_stems for s in g) for g in self.exclusion_title_groups)


def _group(phrase: str) -> DomainGroup | None:
    toks = [t for t in tokens(phrase) if t not in STOP and t not in _FILLER and not t.isdigit() and t not in _NUMBER_WORDS]
    core = [t for t in toks if t not in _ROLE_NOUNS]
    chosen = core if core else toks
    sts: list[str] = []
    for t in chosen:
        s = stem(t)
        if s not in sts:
            sts.append(s)
    return DomainGroup(tuple(sts)) if sts else None


def _split_alternatives(phrase: str) -> list[str]:
    return [p.strip() for p in re.split(r"\s+or\s+|,|/", phrase) if p.strip()]


def _strip_duration(text: str) -> str:
    """Remove the duration phrase ("at least five years of ...", "3+ years") and leading filler."""
    low = text.strip().rstrip(".")
    m = re.search(r"\b(?:\d+(?:\.\d+)?\+?|" + "|".join(sorted(_NUMBER_WORDS, key=len, reverse=True)) + r")\s*\+?\s*(?:years?|yrs?)\b", low, re.IGNORECASE)
    if m:
        low = low[m.end():]
    else:
        low = re.sub(r"^(?:the\s+candidate\s+)?(?:has|have|with)\s+", "", low, flags=re.IGNORECASE)
    return low


def _words(text: str) -> list[str]:
    return re.findall(r"[\w+#.-]+|,|/", text.lower())


def _lead_clean(words: list[str]) -> list[str]:
    """Drop leading filler, then leading activity verbs ("building or maintaining ...") when a real phrase follows."""
    i = 0
    while i < len(words) and (words[i] in _FILLER or words[i] in STOP or words[i] in {",", "-"}):
        i += 1
    j = i
    while j < len(words) and (words[j].endswith("ing") or words[j] in {"or", "and", ","}) and j - i < 5:
        j += 1
    rest = words[j:]
    if len([w for w in rest if w not in _FILLER and w not in STOP and w not in {",", "/", "or", "and"}]) >= 2:
        return rest
    return words[i:]


def _split_exclusions(text: str) -> tuple[str, list[str], str | None]:
    """Return (primary clause, exclusion phrases, professional context phrase)."""
    clauses = [c.strip() for c in re.split(r";|(?<=[a-z0-9])\.\s+", text.strip()) if c.strip()]
    primary, exclusions = clauses[0] if clauses else text, []
    for clause in clauses[1:]:
        m = _EXCLUSION_MARK.search(clause)
        exclusions.extend(_split_alternatives(re.sub(r"\band\b", ",", clause[: m.start()] if m else clause)))
    m = _EXCLUSION_MARK.search(primary)
    if m:
        exclusions.extend(_split_alternatives(re.sub(r"\band\b", ",", primary[: m.start()])))
        primary = ""
    leading = _LEADING_EXCLUSION.match(primary)
    if leading:
        exclusions.extend(_split_alternatives(primary[leading.end():]))
        primary = ""
    context = None
    cm = _CONTEXT_PHRASE.search(primary)
    if cm:
        context = cm.group(0).strip()
        primary = primary[: cm.start()]
    return primary, [e for e in (x.strip(" .") for x in exclusions) if e], context


_EXAMPLE = re.compile(r"\b(?:such\s+as|for\s+example|e\.g\.|including|like)\b", re.IGNORECASE)


def parse_requirement(req: HiringRequirement) -> RequirementParts:
    structured = bool(req.required_skill)
    primary, text_exclusions, context = _split_exclusions(req.text)
    phrases: list[str] = []
    if structured:
        for p in [req.required_skill, *req.accepted_aliases, *req.accepted_alternatives]:
            if p:
                phrases.append(p)
    else:
        body = _strip_duration(primary)
        main, _, examples = _EXAMPLE.split(body, maxsplit=1)[0], None, (_EXAMPLE.split(body, maxsplit=1)[1:] or [""])[0]
        words = _lead_clean(_words(main))
        words = [w for w in words if w not in {"specifically", "professionally"}]
        while words and words[-1] in _FILLER | {",", "or", "and"}:
            words.pop()
        phrases.extend(_split_alternatives(" ".join(words).replace(" ,", ",")))
        phrases.extend(_split_alternatives(examples))
        phrases.extend(a for a in [*req.accepted_aliases, *req.accepted_alternatives] if a)
    groups, seen = [], set()
    for phrase in phrases:
        g = _group(phrase)
        if g and g.stems not in seen:
            seen.add(g.stems)
            groups.append(g)
    exclusions = [*(req.exclusions or []), *text_exclusions]
    ex_terms = tuple(t for t in (Term.of(e) for e in exclusions) if t)
    ex_groups = []
    for e in exclusions:
        g = _group(e)
        if g:
            ex_groups.append(g.stems)
    return RequirementParts(tuple(phrases), tuple(groups), req.min_years, req.max_years,
                            tuple(a for a in [*req.accepted_aliases, *req.accepted_alternatives] if a), context,
                            tuple(exclusions), ex_terms, tuple(ex_groups), structured)
