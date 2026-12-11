"""Bounded local search adapter with atomic snapshots and version checks."""
import asyncio
import base64
import bisect
import hashlib
import json
import os
import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from threading import Event, RLock

from talentscout.domain.models import CandidateProfile
from talentscout.retrieval.lexical import BM25Index, Hit, SearchCancelled, SearchDeadlineExceeded
from talentscout.retrieval.normalize import NORMALIZER_VERSION, SearchDocument, normalize, tokens
from talentscout.retrieval.semantic import (
    EmbeddingCache,
    TextEncoder,
    VectorConfig,
    VectorIndex,
    embed_document,
    embed_documents,
)


class StaleIndexError(Exception):
    pass


class OverloadedError(Exception):
    pass


@dataclass(frozen=True)
class Filter:
    city: str | None = None
    min_years: float | None = None
    max_years: float | None = None
    include_unknown: bool = True


@dataclass(frozen=True)
class RetrievalHit:
    profile_id: str
    rank: int
    score: float
    strategy: str
    index_version: str
    profile_version: int
    lexical_score: float | None = None
    lexical_rank: int | None = None
    semantic_score: float | None = None
    semantic_rank: int | None = None


@dataclass(frozen=True)
class SearchPage:
    hits: tuple[RetrievalHit, ...]
    next_cursor: str | None
    diagnostics: dict


def rrf(lexical: list[Hit], semantic: list[Hit], *, k: int = 60,
        lexical_weight: float = 1.0, semantic_weight: float = 1.0,
        top_k: int = 20) -> list[tuple[str, float, Hit | None, Hit | None]]:
    if k < 1 or lexical_weight < 0 or semantic_weight < 0 or not 1 <= top_k <= 1000:
        raise ValueError("invalid RRF parameters")
    merged: dict[str, list] = {}
    for hit in lexical:
        merged[hit.profile_id] = [lexical_weight / (k + hit.rank), hit, None]
    for hit in semantic:
        item = merged.setdefault(hit.profile_id, [0.0, None, None])
        item[0] += semantic_weight / (k + hit.rank)
        item[2] = hit
    ranked = sorted(merged.items(), key=lambda item: (-item[1][0], item[0]))[:top_k]
    return [(profile_id, score, lexical_hit, semantic_hit)
            for profile_id, (score, lexical_hit, semantic_hit) in ranked]


ADJACENT = {
    "kafka": ("pulsar", "event streaming"),
    "java": ("scala", "kotlin", "jvm"),
    "spark": ("flink", "distributed compute"),
    "airflow": ("dagster", "workflow orchestration"),
    "postgresql": ("mysql", "relational database"),
}


def adjacent_query(query: str) -> str:
    additions = [term for token in tokens(query) for term in ADJACENT.get(token, ())]
    return query + (" " + " ".join(dict.fromkeys(additions)) if additions else "")


class MetadataIndex:
    def __init__(self, docs: dict[str, SearchDocument]):
        self.all_ids = set(docs)
        self.city = {}
        self.unknown_city = set()
        self.unknown_years = set()
        self.years = []
        for profile_id, doc in docs.items():
            if doc.city and doc.city.lower() not in {"remote", "unknown"}:
                self.city.setdefault(doc.city.lower(), set()).add(profile_id)
            else:
                self.unknown_city.add(profile_id)
            if doc.years_experience is None or any(flag in doc.date_flags for flag in
                                                    ("invalid_start", "invalid_end", "end_before_start", "tenure_conflict")):
                self.unknown_years.add(profile_id)
            else:
                self.years.append((doc.years_experience, profile_id))
        self.years.sort()

    def allowed(self, filters: Filter) -> set[str] | None:
        if filters == Filter():
            return None
        allowed = None
        if filters.city:
            matches = self.city.get(filters.city.lower(), set()).copy()
            if filters.include_unknown:
                matches |= self.unknown_city
            allowed = matches
        if filters.min_years is not None or filters.max_years is not None:
            low = bisect.bisect_left(self.years, (filters.min_years if filters.min_years is not None else float("-inf"), ""))
            high = bisect.bisect_right(self.years, (filters.max_years if filters.max_years is not None else float("inf"), "\uffff"))
            matches = {profile_id for _, profile_id in self.years[low:high]}
            if filters.include_unknown:
                matches |= self.unknown_years
            allowed = matches if allowed is None else allowed & matches
        return allowed


class RetrievalEngine:
    def __init__(self, encoder: TextEncoder, cache_dir: Path, *, config: VectorConfig | None = None,
                 max_concurrent: int = 8):
        self.encoder = encoder
        self.cache = EmbeddingCache(cache_dir, encoder)
        self.config = config or VectorConfig()
        self.docs: dict[str, SearchDocument] = {}
        self.lexical = BM25Index()
        self.work_lexical = BM25Index()
        self.vector = VectorIndex(encoder.dimensions, self.config)
        self.metadata = MetadataIndex({})
        self.index_version = "unbuilt"
        self.dataset_checksum = ""
        self.created_at = ""
        self.lock = RLock()
        self.semaphore = asyncio.Semaphore(max_concurrent)
        self.executor = ThreadPoolExecutor(max_workers=max_concurrent, thread_name_prefix="retrieval")
        self.embedding_seconds = 0.0

    def upsert(self, profile: CandidateProfile, *, batch_size: int = 32) -> bool:
        doc = normalize(profile)
        with self.lock:
            previous = self.docs.get(profile.id)
            if previous and previous.content_hash == doc.content_hash:
                return False
            started = time.perf_counter()
            vector = embed_document(doc, self.cache, batch_size=batch_size)
            self.embedding_seconds += time.perf_counter() - started
            self.docs[profile.id] = doc
            self.lexical.upsert(doc)
            work_text = " ".join(text for path, text in doc.chunks if path.startswith("jobs.") and path.endswith("description"))
            self.work_lexical.upsert(replace(doc, lexical_text=work_text))
            self.vector.upsert(profile.id, vector)
            self.metadata = MetadataIndex(self.docs)
            self.index_version = uuid.uuid4().hex
            return True

    def delete(self, profile_id: str) -> bool:
        with self.lock:
            if profile_id not in self.docs:
                return False
            del self.docs[profile_id]
            self.lexical.delete(profile_id)
            self.work_lexical.delete(profile_id)
            self.vector.delete(profile_id)
            self.metadata = MetadataIndex(self.docs)
            self.index_version = uuid.uuid4().hex
            return True

    def build(self, profiles: list[CandidateProfile], *, dataset_checksum: str,
              batch_size: int = 32) -> dict:
        if not 1 <= batch_size <= 256:
            raise ValueError("batch_size must be 1..256")
        started = time.perf_counter()
        for start in range(0, len(profiles), batch_size):
            docs = [normalize(profile) for profile in profiles[start:start + batch_size]]
            embedding_start = time.perf_counter()
            vectors = embed_documents(docs, self.cache, batch_size=batch_size)
            self.embedding_seconds += time.perf_counter() - embedding_start
            with self.lock:
                for doc, vector in zip(docs, vectors, strict=True):
                    self.docs[doc.profile_id] = doc
                    self.lexical.upsert(doc)
                    work_text = " ".join(text for path, text in doc.chunks if path.startswith("jobs.") and path.endswith("description"))
                    self.work_lexical.upsert(replace(doc, lexical_text=work_text))
                    self.vector.upsert(doc.profile_id, vector)
        self.metadata = MetadataIndex(self.docs)
        self.index_version = uuid.uuid4().hex
        self.dataset_checksum = dataset_checksum
        self.created_at = datetime.now(UTC).isoformat()
        return {"profiles": len(self.docs), "seconds": time.perf_counter() - started,
                "embedding_seconds": self.embedding_seconds, "cache_hits": self.cache.hits,
                "embedded_chunks": self.cache.generated, "index_version": self.index_version}

    def validate(self, *, expected_dataset_checksum: str | None = None) -> None:
        with self.lock:
            if expected_dataset_checksum and expected_dataset_checksum != self.dataset_checksum:
                raise StaleIndexError("dataset checksum differs from index snapshot")
            ids = set(self.docs)
            if ids != set(self.lexical.lengths) or ids != set(self.vector.vectors):
                raise ValueError("index component ID mismatch")
            if any(doc.content_hash != self.docs[key].content_hash for key, doc in self.docs.items()):
                raise ValueError("content hash mismatch")

    def _cursor(self, offset: int, query: str, strategy: str) -> str:
        payload = {"o": offset, "v": self.index_version,
                   "q": hashlib.sha256((strategy + "\0" + query).encode()).hexdigest()[:16]}
        return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()

    def _offset(self, cursor: str | None, query: str, strategy: str) -> int:
        if not cursor:
            return 0
        try:
            payload = json.loads(base64.urlsafe_b64decode(cursor))
            if payload["v"] != self.index_version:
                raise StaleIndexError("cursor index version changed")
            if payload["q"] != hashlib.sha256((strategy + "\0" + query).encode()).hexdigest()[:16]:
                raise ValueError("cursor query mismatch")
            offset = int(payload["o"])
            if not 0 <= offset <= 1000:
                raise ValueError("cursor offset out of range")
            return offset
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError("invalid cursor") from exc

    def search(self, query: str, *, strategy: str = "hybrid", top_k: int = 20,
               depth: int = 100, filters: Filter | None = None, cursor: str | None = None,
               rrf_k: int = 60, lexical_weight: float = 1.0, semantic_weight: float = 1.0,
               deadline: float | None = None, cancel: Event | None = None) -> SearchPage:
        allowed_strategies = {"exact", "alias", "semantic", "hybrid", "adjacent", "work_context"}
        if strategy not in allowed_strategies or not query.strip() or len(query) > 4096 or not tokens(query):
            raise ValueError("invalid strategy or query")
        if not 1 <= top_k <= 100 or not top_k <= depth <= 1000:
            raise ValueError("top_k must be 1..100 and depth must be top_k..1000")
        if cancel and cancel.is_set():
            raise SearchCancelled()
        if deadline and time.monotonic() >= deadline:
            raise SearchDeadlineExceeded()
        filters = filters or Filter()
        if (filters.min_years is not None and filters.min_years < 0 or
                filters.max_years is not None and filters.max_years < 0 or
                filters.min_years is not None and filters.max_years is not None and
                filters.min_years > filters.max_years):
            raise ValueError("invalid experience filter")
        cursor_scope = json.dumps({"query": query, "filters": asdict(filters), "depth": depth,
                                   "rrf_k": rrf_k, "lexical_weight": lexical_weight,
                                   "semantic_weight": semantic_weight}, sort_keys=True)
        with self.lock:
            offset = self._offset(cursor, cursor_scope, strategy)
            allowed = self.metadata.allowed(filters)
            pool = min(1000, max(depth, offset + top_k))
            lexical = []
            semantic = []
            retrieval_query = adjacent_query(query) if strategy == "adjacent" else query
            if strategy != "semantic":
                index = self.work_lexical if strategy == "work_context" else self.lexical
                lexical = index.search(retrieval_query, top_k=pool, allowed=allowed, deadline=deadline,
                                       cancel=cancel, expand_aliases=strategy != "exact")
            if strategy in {"semantic", "hybrid", "adjacent"}:
                vector = self.encoder.encode([retrieval_query])[0]
                semantic = self.vector.search(vector, top_k=pool, allowed=allowed,
                                              deadline=deadline, cancel=cancel)
            if strategy == "semantic":
                ranked = [(h.profile_id, h.score, None, h) for h in semantic]
            elif strategy in {"exact", "alias", "work_context"}:
                ranked = [(h.profile_id, h.score, h, None) for h in lexical]
            else:
                ranked = rrf(lexical, semantic, k=rrf_k, lexical_weight=lexical_weight,
                             semantic_weight=semantic_weight, top_k=pool)
            page = ranked[offset:offset + top_k]
            hits = tuple(RetrievalHit(profile_id, offset + rank, score, strategy, self.index_version,
                                      self.docs[profile_id].profile_version,
                                      lex.score if lex else None, lex.rank if lex else None,
                                      sem.score if sem else None, sem.rank if sem else None)
                         for rank, (profile_id, score, lex, sem) in enumerate(page, 1))
            next_cursor = self._cursor(offset + len(hits), cursor_scope, strategy) if len(ranked) > offset + len(hits) else None
            return SearchPage(hits, next_cursor, {"strategy": strategy, "index_version": self.index_version,
                            "filtered_pool": len(allowed) if allowed is not None else len(self.docs),
                            "lexical_candidates": len(lexical), "semantic_candidates": len(semantic),
                            "returned": len(hits), "expanded_query": retrieval_query if strategy == "adjacent" else None,
                            "filter_mode": ("exact_prefilter_vector" if len(allowed) <= 10000 else "hnsw_filtered")
                            if allowed is not None else "hnsw"})

    async def search_async(self, query: str, *, queue_timeout: float = 0.1,
                           timeout: float = 5.0, **kwargs) -> SearchPage:
        try:
            await asyncio.wait_for(self.semaphore.acquire(), timeout=queue_timeout)
        except TimeoutError as exc:
            raise OverloadedError("search concurrency limit reached") from exc
        cancel = Event()
        loop = asyncio.get_running_loop()
        future = loop.run_in_executor(
            self.executor,
            lambda: self.search(query, deadline=time.monotonic() + timeout, cancel=cancel, **kwargs),
        )
        try:
            return await asyncio.wait_for(asyncio.shield(future), timeout=timeout)
        except (TimeoutError, asyncio.CancelledError):
            cancel.set()
            raise
        finally:
            if future.done():
                self.semaphore.release()
            else:
                future.add_done_callback(lambda _: self.semaphore.release())

    def close(self) -> None:
        self.executor.shutdown(wait=True, cancel_futures=True)

    def compact(self) -> None:
        with self.lock:
            self.vector.compact()
            self.index_version = uuid.uuid4().hex

    def save(self, root: Path) -> Path:
        root.mkdir(parents=True, exist_ok=True)
        with self.lock:
            version = self.index_version
            if not re.fullmatch(r"[0-9a-f]{32}", version):
                raise ValueError("index has not been built")
            snapshot = root / version
            if snapshot.exists():
                return snapshot
            temporary = root / f".building-{version}"
            temporary.mkdir()
            self.vector.save(temporary)
            (temporary / "documents.json").write_text(json.dumps({key: asdict(doc) for key, doc in self.docs.items()},
                                                               ensure_ascii=False, sort_keys=True))
            metadata = {"dataset_checksum": self.dataset_checksum,
                        "profile_hashes": {key: doc.content_hash for key, doc in self.docs.items()},
                        "profile_versions": {key: doc.profile_version for key, doc in self.docs.items()},
                        "model_version": self.encoder.model_version, "normalizer_version": NORMALIZER_VERSION,
                        "dimensions": self.encoder.dimensions, "index_version": version,
                        "created_at": self.created_at, "config": asdict(self.config)}
            metadata["files_sha256"] = {
                name: hashlib.sha256((temporary / name).read_bytes()).hexdigest()
                for name in ("hnsw.bin", "vectors.npy", "vectors.json", "documents.json")
            }
            (temporary / "metadata.json").write_text(json.dumps(metadata, sort_keys=True, indent=2))
            os.replace(temporary, snapshot)
            pointer = root / ".current.tmp"
            pointer.write_text(version)
            os.replace(pointer, root / "CURRENT")
            return snapshot

    @classmethod
    def load(cls, root: Path, encoder: TextEncoder, cache_dir: Path,
             *, expected_dataset_checksum: str | None = None) -> "RetrievalEngine":
        from talentscout.observability import timed
        with timed("index_load"):
            return cls._load_impl(root, encoder, cache_dir, expected_dataset_checksum)

    @classmethod
    def _load_impl(cls, root: Path, encoder: TextEncoder, cache_dir: Path,
                   expected_dataset_checksum: str | None) -> "RetrievalEngine":
        version = (root / "CURRENT").read_text().strip()
        if not re.fullmatch(r"[0-9a-f]{32}", version):
            raise ValueError("invalid index pointer")
        snapshot = root / version
        meta = json.loads((snapshot / "metadata.json").read_text())
        if (meta["index_version"] != version or meta["model_version"] != encoder.model_version or
                meta.get("normalizer_version") != NORMALIZER_VERSION or meta["dimensions"] != encoder.dimensions):
            raise StaleIndexError("index/model version mismatch")
        if expected_dataset_checksum and meta["dataset_checksum"] != expected_dataset_checksum:
            raise StaleIndexError("dataset checksum changed")
        if not meta.get("files_sha256"):
            raise StaleIndexError("snapshot lacks file checksums; rebuild required")
        for name, expected in meta["files_sha256"].items():
            if hashlib.sha256((snapshot / name).read_bytes()).hexdigest() != expected:
                raise ValueError(f"corrupted index component: {name}")
        obj = cls(encoder, cache_dir, config=VectorConfig(**meta["config"]))
        raw = json.loads((snapshot / "documents.json").read_text())
        obj.docs = {key: SearchDocument(**{**value, "chunks": tuple(tuple(x) for x in value["chunks"]),
                                        "date_flags": tuple(value["date_flags"])}) for key, value in raw.items()}
        if {key: doc.content_hash for key, doc in obj.docs.items()} != meta["profile_hashes"]:
            raise ValueError("profile content hash mismatch")
        for doc in obj.docs.values():
            obj.lexical.upsert(doc)
            work_text = " ".join(text for path, text in doc.chunks if path.startswith("jobs.") and path.endswith("description"))
            obj.work_lexical.upsert(replace(doc, lexical_text=work_text))
        obj.vector = VectorIndex.load(snapshot)
        obj.metadata = MetadataIndex(obj.docs)
        obj.index_version = version
        obj.dataset_checksum = meta["dataset_checksum"]
        obj.created_at = meta["created_at"]
        obj.validate(expected_dataset_checksum=expected_dataset_checksum)
        return obj

    def hydrate(self, profile_ids: list[str], profiles: dict[str, CandidateProfile],
                *, expected_versions: dict[str, int] | None = None) -> list[CandidateProfile]:
        if len(profile_ids) > 1000:
            raise ValueError("hydration batch exceeds 1000")
        hydrated = [profiles[profile_id] for profile_id in profile_ids if profile_id in profiles]
        if expected_versions and any(profile.profile_version != expected_versions.get(profile.id)
                                     for profile in hydrated):
            raise StaleIndexError("hydrated profile version differs from search hit")
        return hydrated
