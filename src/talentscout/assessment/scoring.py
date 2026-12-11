"""Interpretable MiniLM-plus-feature evidence ranking; scores never assign MET."""
import hashlib
import re
from collections import OrderedDict
from dataclasses import dataclass

import numpy as np

from talentscout.assessment.evidence import EvidenceSegment, parse_month
from talentscout.domain.models import CandidateProfile, HiringRequirement
from talentscout.retrieval.semantic import EmbeddingCache, TextEncoder

ALGORITHM_VERSION = "capability-score-v1"
ADJACENT = {
    "kafka": {"pulsar", "rabbitmq"},
    "aws": {"azure", "gcp"},
    "java": {"kotlin", "scala"},
    "elasticsearch": {"opensearch"},
    "airflow": {"dagster", "prefect"},
}
TECH_TERMS = {"kafka", "pulsar", "rabbitmq", "spark", "airflow", "dagster", "java", "kotlin",
              "scala", "python", "kubernetes", "k8s", "iceberg", "aws", "azure", "sql"}


def contains_term(text: str, term: str) -> bool:
    return bool(re.search(r"(?<![\w])" + re.escape(term.lower()) + r"(?![\w])", text.lower()))


@dataclass(frozen=True)
class ScoredEvidence:
    segment: EvidenceSegment
    score: float
    features: dict[str, float]


class CapabilityScorer:
    def __init__(self, encoder: TextEncoder, cache: EmbeddingCache, *, max_profiles: int = 128):
        self.encoder = encoder
        self.cache = cache
        self.max_profiles = max_profiles
        self.profile_vectors: OrderedDict[str, np.ndarray] = OrderedDict()
        self.requirement_vectors: dict[str, np.ndarray] = {}
        self.prepared_hits = 0
        self.prepared_misses = 0

    def prepare(self, profile: CandidateProfile, segments: list[EvidenceSegment]) -> np.ndarray:
        digest = hashlib.sha256((profile.model_dump_json(exclude={"name"}) + self.encoder.model_version).encode()).hexdigest()
        if digest in self.profile_vectors:
            self.prepared_hits += 1
            self.profile_vectors.move_to_end(digest)
            return self.profile_vectors[digest]
        self.prepared_misses += 1
        vectors = self.cache.embed([s.text for s in segments], batch_size=32)
        self.profile_vectors[digest] = vectors
        if len(self.profile_vectors) > self.max_profiles:
            self.profile_vectors.popitem(last=False)
        return vectors

    def rank(self, requirement: HiringRequirement, segments: list[EvidenceSegment],
             vectors: np.ndarray, *, top_k: int = 8) -> list[ScoredEvidence]:
        if not 1 <= top_k <= 32:
            raise ValueError("evidence top_k must be 1..32")
        key = requirement.id + ":" + requirement.model_dump_json() + self.encoder.model_version
        if key not in self.requirement_vectors:
            self.requirement_vectors[key] = self.cache.embed([requirement.text])[0]
        query_vector = self.requirement_vectors[key]
        results = []
        for segment, vector in zip(segments, vectors, strict=True):
            text = segment.text.lower()
            skill = (requirement.required_skill or "").lower()
            exact = float(bool(skill and contains_term(text, skill)))
            alias = float(any(contains_term(text, x) for x in requirement.accepted_aliases))
            alternative = float(any(contains_term(text, x) for x in requirement.accepted_alternatives))
            adjacent = float(any(contains_term(text, x) for x in ADJACENT.get(skill, set())))
            production = float(any(x in text for x in ("production", "deployed", "operated", "on-call")))
            ownership = float(any(x in text for x in ("owned", "owner", "led", "designed", "architected")))
            poc = float(any(x in text for x in ("proof of concept", "pilot", "training", "not deployed")))
            negative = float(bool(re.search(r"\b(no|never|not)\b", text)))
            specificity = min(sum(contains_term(text, term) for term in TECH_TERMS) / 3, 1.0)
            recency = 0.0
            if segment.job_index is not None and segment.reference.end is None:
                recency = .75
            elif segment.reference.end and parse_month(segment.reference.end):
                recency = float(parse_month(segment.reference.end).year >= 2023)
            semantic = max(0.0, float(np.dot(query_vector, vector)))
            features = {"semantic": semantic, "exact_skill": exact, "alias": alias,
                        "accepted_alternative": alternative, "adjacent": adjacent,
                        "specificity": specificity, "production": production,
                        "ownership": ownership, "recency": recency,
                        "source_reliability": segment.reliability,
                        "proof_of_concept": poc, "explicit_negative": negative}
            score = (.24 * semantic + .17 * exact + .12 * alias + .10 * alternative +
                     .06 * adjacent + .08 * specificity + .10 * production + .08 * ownership +
                     .05 * recency + .06 * segment.reliability - .12 * poc - .16 * negative)
            results.append(ScoredEvidence(segment, score, features))
        return sorted(results, key=lambda item: (-item.score, item.segment.reference.field_path,
                                                 item.segment.reference.char_start or 0))[:top_k]
