"""Inverted-index BM25; scoring visits query postings rather than every profile."""
import math
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from threading import Event

from talentscout.retrieval.normalize import SearchDocument, tokens


class SearchCancelled(Exception):
    pass


class SearchDeadlineExceeded(Exception):
    pass


@dataclass(frozen=True)
class Hit:
    profile_id: str
    score: float
    rank: int


class BM25Index:
    def __init__(self, *, k1: float = 1.2, b: float = 0.75):
        self.k1, self.b = k1, b
        self.postings: dict[str, dict[str, int]] = defaultdict(dict)
        self.lengths: dict[str, int] = {}
        self.doc_terms: dict[str, Counter[str]] = {}
        self.total_length = 0

    def upsert(self, doc: SearchDocument) -> None:
        self.delete(doc.profile_id)
        counts = Counter(tokens(doc.lexical_text))
        self.doc_terms[doc.profile_id] = counts
        length = sum(counts.values())
        self.lengths[doc.profile_id] = length
        self.total_length += length
        for term, frequency in counts.items():
            self.postings[term][doc.profile_id] = frequency

    def delete(self, profile_id: str) -> None:
        counts = self.doc_terms.pop(profile_id, None)
        if counts is None:
            return
        self.total_length -= self.lengths.pop(profile_id)
        for term in counts:
            posting = self.postings[term]
            posting.pop(profile_id, None)
            if not posting:
                del self.postings[term]

    def search(self, query: str, *, top_k: int, allowed: set[str] | None = None,
               deadline: float | None = None, cancel: Event | None = None,
               expand_aliases: bool = True) -> list[Hit]:
        if not query.strip() or len(query) > 4096 or not 1 <= top_k <= 1000:
            raise ValueError("query must be nonempty, <=4096 chars; top_k must be 1..1000")
        terms = list(dict.fromkeys(tokens(query, expand_aliases=expand_aliases)))
        if not terms:
            raise ValueError("query contains no searchable tokens")
        n = len(self.lengths)
        avg = self.total_length / n if n else 1.0
        scores: dict[str, float] = defaultdict(float)
        for term in terms:
            if cancel and cancel.is_set():
                raise SearchCancelled()
            if deadline and time.monotonic() >= deadline:
                raise SearchDeadlineExceeded()
            posting = self.postings.get(term, {})
            if not posting:
                continue
            idf = math.log1p((n - len(posting) + 0.5) / (len(posting) + 0.5))
            for i, (profile_id, frequency) in enumerate(posting.items()):
                if i % 256 == 0:
                    if cancel and cancel.is_set():
                        raise SearchCancelled()
                    if deadline and time.monotonic() >= deadline:
                        raise SearchDeadlineExceeded()
                if allowed is not None and profile_id not in allowed:
                    continue
                length = self.lengths[profile_id]
                scores[profile_id] += idf * frequency * (self.k1 + 1) / (
                    frequency + self.k1 * (1 - self.b + self.b * length / avg))
        ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))[:top_k]
        return [Hit(profile_id, score, rank) for rank, (profile_id, score) in enumerate(ranked, 1)]
