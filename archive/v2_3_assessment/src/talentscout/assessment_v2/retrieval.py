"""Bounded per-requirement evidence retrieval: normalised lexical match + MiniLM similarity + context.

Reuses the shared MiniLM encoder, embedding cache and per-profile segment vectors (computed once per candidate,
never once per requirement). Semantic similarity only ranks and gates escalation; it never proves capability."""
from dataclasses import dataclass

import numpy as np

from talentscout.assessment.evidence import EvidenceSegment
from talentscout.assessment_v2.lang import (
    Term,
    content_stems,
    find_term,
    has_negation,
    stems,
    tokens,
)
from talentscout.assessment_v2.policy import Matcher
from talentscout.domain.models import HiringRequirement
from talentscout.retrieval.semantic import EmbeddingCache

_SEARCHABLE = {"employment", "skill_claim", "summary", "job_title", "title"}


@dataclass(frozen=True)
class Scored:
    segment: EvidenceSegment
    score: float
    semantic: float
    lexical: float
    negative: bool
    context: bool = False


class EvidenceRetriever:
    def __init__(self, cache: EmbeddingCache):
        self.cache = cache
        self._query: dict[str, np.ndarray] = {}

    def query_vector(self, req: HiringRequirement) -> np.ndarray:
        text = " ".join(x for x in [req.text, req.required_skill, req.work_context] if x)
        if text not in self._query:  # keyed by content, never by requirement id
            self._query[text] = self.cache.embed([text])[0]
        return self._query[text]

    def score_one(self, req: HiringRequirement, segment: EvidenceSegment, vector: np.ndarray) -> Scored:
        """Score one segment against one requirement (used to validate a citation that the retrieval ranking did not
        list for this requirement but that is a real passage shown to the model for the same candidate)."""
        matcher = Matcher(req)
        content = matcher.content or matcher.fallback_content
        sts = stems(segment.text)
        if matcher.terms:
            lexical = float(any(find_term(sts, t) is not None for t in matcher.terms))
        else:
            lexical = len([s for s in content if s in sts]) / len(content) if content else 0.0
        if not lexical and content:
            lexical = 0.5 * len([s for s in content if s in sts]) / len(content)
        semantic = max(0.0, float(np.dot(self.query_vector(req), vector)))
        negative = bool(lexical > 0 and has_negation(tokens(segment.text)))
        score = 0.45 * lexical + 0.35 * semantic + 0.15 * segment.reliability + 0.05 * float(negative)
        return Scored(segment, score, semantic, lexical, negative)

    def rank(self, req: HiringRequirement, segments: list[EvidenceSegment], vectors: np.ndarray, *,
             top_k: int = 4, max_negative: int = 2, max_context: int = 3) -> list[Scored]:
        q = self.query_vector(req)
        matcher = Matcher(req)
        terms = matcher.terms
        content = matcher.content or matcher.fallback_content
        scored = []
        for segment, vector in zip(segments, vectors, strict=True):
            if segment.source_type not in _SEARCHABLE:
                continue
            sts = stems(segment.text)
            if terms:
                lexical = float(any(find_term(sts, t) is not None for t in terms))
            else:
                lexical = len([s for s in content if s in sts]) / len(content) if content else 0.0
            if not lexical and content:
                lexical = 0.5 * len([s for s in content if s in sts]) / len(content)
            semantic = max(0.0, float(np.dot(q, vector)))
            negative = bool(lexical > 0 and has_negation(tokens(segment.text)))
            score = 0.45 * lexical + 0.35 * semantic + 0.15 * segment.reliability + 0.05 * float(negative)
            scored.append(Scored(segment, score, semantic, lexical, negative))
        scored.sort(key=lambda s: (-s.score, s.segment.reference.field_path, s.segment.reference.char_start or 0))
        top = scored[:top_k]
        # surrounding employment context: sentences adjacent to the best employment passages (same role)
        by_id = {id(s.segment): s for s in scored}
        position = {id(seg): n for n, seg in enumerate(segments)}
        context = []
        for item in [s for s in top if s.segment.source_type == "employment"][:2]:
            n = position[id(item.segment)]
            for m in (n - 1, n + 1):
                if 0 <= m < len(segments):
                    neighbour = segments[m]
                    scored_n = by_id.get(id(neighbour))
                    if (scored_n and neighbour.source_type == "employment" and neighbour.job_index == item.segment.job_index
                            and scored_n not in top and scored_n not in context):
                        context.append(Scored(scored_n.segment, scored_n.score, scored_n.semantic, scored_n.lexical,
                                              scored_n.negative, True))
        # contradictory / negated evidence must reach the adjudicator even when it ranks lower
        extra = [s for s in scored[top_k:] if s.negative][:max_negative]
        return top + extra + context[:max_context]


__all__ = ["EvidenceRetriever", "Scored", "Term", "content_stems"]
