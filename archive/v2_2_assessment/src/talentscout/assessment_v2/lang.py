"""Language utilities: normalisation, light stemming, phrase matching and generic evidence-depth cues.

Nothing here names a technology. Cue lists describe *kinds of statements* (ownership, production, negation,
proof-of-concept), not subject matter, so unseen technologies and capabilities are matched purely from the
requirement's own terms."""
import re
from dataclasses import dataclass

STOP = frozenset(["a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has", "have", "in", "into", "is", "it", "its", "of", "on", "or", "that", "the", "their", "this", "to", "with", "within", "using", "use", "used", "via", "per", "over", "under", "across", "while", "also", "than", "then", "who", "whom", "whose", "will", "would", "can", "could", "should", "may", "might", "such", "other", "any", "all", "each", "both", "either", "more", "most", "less", "least", "very", "well"])
GENERIC = frozenset(["work", "works", "working", "experience", "experienced", "experiences", "skill", "skills", "ability", "abilities", "knowledge", "strong", "solid", "proven", "track", "record", "years", "year", "min", "minimum", "plus", "relevant", "hands", "hand", "direct", "personally", "personal", "including", "include", "includes", "etc", "strongly", "good"])
DEPTH_WORDS = frozenset(["production", "prod", "own", "owner", "owned", "owning", "ownership", "operate", "operated", "operating", "operation", "operational", "lead", "led", "architecture", "architect", "architected", "deployed", "live"])
NOISE = frozenset({"apache"})
_NEGATION = frozenset(["no", "not", "never", "without", "lack", "lacks", "lacked", "none", "neither", "nor", "cannot", "didnt", "hasnt", "havent", "dont", "doesnt", "wasnt", "isnt", "arent", "wont", "zero", "avoid", "avoided", "exclude", "excluding", "excluded", "barely"])

_PRODUCTION = ("production", "deploy", "pager", "uptime", "shipp")
_PRODUCTION_EXACT = frozenset({"prod", "live", "sla", "slas", "slo", "slos", "oncall"})
_OWNERSHIP = ("own", "led", "lead", "architect", "design", "drove", "drive", "responsible", "accountable",
              "spearhead", "founded", "sole", "primary", "personally", "initiated", "championed")
_OPERATION = ("operat", "run", "ran", "maintain", "manag", "administ", "monitor", "oncall", "tun", "sre", "support")
_HANDS_ON = ("built", "build", "develop", "implement", "wrote", "write", "maintain", "operat", "deploy", "design",
             "engineer", "migrat", "configur", "optimi", "creat", "integrat", "ran", "run", "us", "work",
             "author", "ship", "tun", "debug", "refactor", "launch")
_TEAM_ONLY = ("supported the", "assisted", "helped", "contributed to", "under the guidance", "another team",
              "other team", "shadowed", "participated in", "observed", "exposure to", "familiar with")
STRONG_NON_PRODUCTION = ("not deployed", "never deployed", "no production", "never reached production",
                         "not rolled out", "never rolled out", "pilot only", "never shipped", "did not ship",
                         "not in production", "not production", "never went live", "was not promoted")
WEAK_NON_PRODUCTION = ("proof of concept", "proof-of-concept", "poc", "pilot", "prototype", "hackathon",
                       "coursework", "course", "tutorial", "bootcamp", "certification", "self-study",
                       "side project", "weekend project", "experiment", "sandbox", "academic", "thesis")


def tokens(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9+#]+", text.lower().replace("'", "")) if t not in NOISE]


def stem(token: str) -> str:
    if len(token) <= 3 or token.isdigit():
        return token
    for suffix in ("ization", "isation", "ations", "ation", "ments", "ment", "ership", "nesses", "ings",
                   "ing", "ers", "ies", "ied", "able", "ible", "ed", "er", "es", "s", "ly"):
        if token.endswith(suffix) and len(token) - len(suffix) >= 3:
            token = token[: -len(suffix)]
            break
    if token.endswith("e") and len(token) > 3:
        token = token[:-1]
    if len(token) > 3 and token[-1] == token[-2]:
        token = token[:-1]
    return token


def stems(text: str) -> list[str]:
    return [stem(t) for t in tokens(text)]


def content_stems(text: str) -> list[str]:
    """Distinct meaningful stems of a requirement phrase (stop, generic and depth words removed)."""
    out = []
    for token in tokens(text):
        if token in STOP or token in GENERIC or token in DEPTH_WORDS or token.isdigit():
            continue
        s = stem(token)
        if s not in out:
            out.append(s)
    return out


@dataclass(frozen=True)
class Term:
    """A skill/technology phrase: a contiguous stem sequence, optionally with an acronym form."""
    stems: tuple[str, ...]
    acronym: str | None = None

    @staticmethod
    def of(phrase: str) -> "Term | None":
        toks = tokens(phrase)
        if not toks:
            return None
        acronym = "".join(t[0] for t in toks if t not in STOP) if len(toks) > 1 else None
        return Term(tuple(stem(t) for t in toks), acronym if acronym and len(acronym) >= 2 else None)


def find_term(sentence_stems: list[str], term: Term) -> int | None:
    n = len(term.stems)
    for i in range(len(sentence_stems) - n + 1):
        if tuple(sentence_stems[i:i + n]) == term.stems:
            return i
    if term.acronym and term.acronym in sentence_stems:
        return sentence_stems.index(term.acronym)
    return None


_CONTRAST = frozenset(["but", "however", "although", "though", "whereas", "while", "except", "instead", "yet"])


def negated_at(sentence_tokens: list[str], index: int, window: int = 12) -> bool:
    """True when a negation cue precedes ``index`` in the same clause (scan stops at a contrast word)."""
    for token in reversed(sentence_tokens[max(0, index - window):index]):
        if token in _CONTRAST:
            return False
        if token in _NEGATION:
            return True
    return False


def has_negation(sentence_tokens: list[str]) -> bool:
    return any(t in _NEGATION for t in sentence_tokens)


def _has_prefix(toks: list[str], prefixes) -> bool:
    return any(t.startswith(p) for t in toks for p in prefixes)


def _has_phrase(low: str, phrases) -> bool:
    return any(re.search(r"(?<![\w])" + re.escape(p) + r"(?![\w])", low) for p in phrases)


# Environment-aware production evidence (V2.2). Work done in a non-production environment is not production work, but a
# sentence that also states the work reached production is production evidence, and mentioning staging or a
# prototype elsewhere never invalidates a separate production statement.
NON_PRODUCTION_ENVIRONMENT = ("staging", "sandbox", "pre-production", "preproduction", "preprod", "test environment",
                              "testing environment", "dev environment", "development environment", "qa environment",
                              "testbed", "test bed", "demo environment", "local environment", "lab environment",
                              "integration environment", "dev cluster", "test cluster", "simulation")
_PRODUCTION_ENV = re.compile(
    r"\b(?:in|to|into|on|from|for|of|against|within|across)\s+(?:the\s+|our\s+|a\s+)?(?:live\s+)?production\b(?!\s+(?:funding|budget|approval|planning|roadmap))"
    r"|\bproduction[\s-](?:environment|system|service|cluster|traffic|workload|database|deployment|incident|outage|"
    r"pipeline|stack|use|grade|ready|issue|support|load)s?\b"
    r"|\bwent\s+live\b|\bgo[\s-]live\b|\blive\s+(?:traffic|users|customers|system|service)s?\b"
    r"|\bserv(?:ed|es|ing)\s+(?:live|production|customers|users|real)\b|\bon[\s-]*call\b|\bpager\b|\bpaged\b|\bpage\s+duty\b",
    re.IGNORECASE)


def depth_cues(text: str) -> dict[str, bool]:
    low = text.lower()
    toks = tokens(text)
    oncall = bool(re.search(r"on[\s-]*call", low))
    weak = _has_phrase(low, WEAK_NON_PRODUCTION)
    environment = _has_phrase(low, NON_PRODUCTION_ENVIRONMENT)
    production_environment = bool(_PRODUCTION_ENV.search(text))
    generic_production = _has_prefix(toks, _PRODUCTION) or oncall or any(t in _PRODUCTION_EXACT for t in toks)
    non_production = weak or environment
    return {
        # With a prototype / sandbox / staging statement in the same sentence only an explicit production statement counts.
        "production": production_environment if non_production else generic_production,
        "production_environment": production_environment,
        "non_production_environment": non_production and not production_environment,
        "ownership": (_has_prefix(toks, _OWNERSHIP) or "end-to-end" in low or "end to end" in low) and not _has_phrase(low, _TEAM_ONLY),
        "operation": _has_prefix(toks, _OPERATION) or oncall,
        "hands_on": _has_prefix(toks, _HANDS_ON),
        "strong_non_production": _has_phrase(low, STRONG_NON_PRODUCTION),
        "weak_non_production": weak,
        "team_only": _has_phrase(low, _TEAM_ONLY),
    }
