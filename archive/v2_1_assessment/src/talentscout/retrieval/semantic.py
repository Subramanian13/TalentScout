"""Offline MiniLM embeddings, content cache, exact cosine reference and HNSW."""
import hashlib
import json
import time
from dataclasses import dataclass
from pathlib import Path
from threading import Event, RLock
from typing import Protocol

import numpy as np

from talentscout.retrieval.lexical import Hit, SearchCancelled, SearchDeadlineExceeded
from talentscout.retrieval.normalize import SearchDocument

MODEL_ID = "sentence-transformers/all-MiniLM-L6-v2"
MODEL_REVISION = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"


class TextEncoder(Protocol):
    model_version: str
    dimensions: int

    def encode(self, texts: list[str]) -> np.ndarray: ...


class MiniLMEncoder:
    def __init__(self, model_id: str = MODEL_ID, revision: str = MODEL_REVISION):
        from sentence_transformers import SentenceTransformer

        from talentscout.observability import timed
        with timed("minilm_init"):
            self.model = SentenceTransformer(model_id, revision=revision)
            self.model_version = f"{model_id}@{revision}"
            self.dimensions = self.model.get_embedding_dimension()
            self.tokenizer = self.model.tokenizer

    def encode(self, texts: list[str]) -> np.ndarray:
        lengths = [len(ids) for ids in self.tokenizer(texts, add_special_tokens=True, truncation=False)["input_ids"]]
        if any(length > self.model.max_seq_length for length in lengths):
            raise ValueError("embedding passage exceeds model context; split before encoding")
        return np.asarray(self.model.encode(texts, batch_size=min(32, len(texts)),
                                            normalize_embeddings=True, show_progress_bar=False),
                          dtype=np.float32)


def split_chunk(text: str, *, max_words: int = 64, overlap: int = 8) -> list[str]:
    """Bound each passage; retain all words with overlap rather than silently dropping history."""
    words = text.split()
    if not words:
        return []
    result = []
    step = max_words - overlap
    for start in range(0, len(words), step):
        result.append(" ".join(words[start:start + max_words]))
        if start + max_words >= len(words):
            break
    return result


class EmbeddingCache:
    def __init__(self, directory: Path, encoder: TextEncoder):
        self.directory = directory
        self.encoder = encoder
        self.directory.mkdir(parents=True, exist_ok=True)
        self.hits = 0
        self.generated = 0

    def key(self, text: str) -> str:
        return hashlib.sha256((self.encoder.model_version + "\0" + text).encode()).hexdigest()

    def embed(self, texts: list[str], *, batch_size: int = 32) -> np.ndarray:
        if not 1 <= batch_size <= 256:
            raise ValueError("batch_size must be 1..256")
        vectors = [None] * len(texts)
        missing = {}
        for i, text in enumerate(texts):
            path = self.directory / f"{self.key(text)}.npy"
            if path.exists():
                vector = np.load(path, allow_pickle=False)
                if vector.shape == (self.encoder.dimensions,):
                    vectors[i] = vector
                    self.hits += 1
                    continue
            missing.setdefault(str(path), (text, []))[1].append(i)
        pending = list(missing.items())
        for start in range(0, len(pending), batch_size):
            batch = pending[start:start + batch_size]
            encoded = self.encoder.encode([item[1][0] for item in batch])
            if encoded.shape != (len(batch), self.encoder.dimensions):
                raise ValueError("encoder dimension mismatch")
            for (path, (_, indexes)), vector in zip(batch, encoded, strict=True):
                vector = np.asarray(vector, dtype=np.float32)
                norm = np.linalg.norm(vector)
                if not np.isfinite(norm) or norm == 0:
                    raise ValueError("invalid embedding")
                vector = vector / norm
                np.save(path, vector)
                self.generated += 1
                for i in indexes:
                    vectors[i] = vector
        return np.asarray(vectors, dtype=np.float32)


@dataclass(frozen=True)
class VectorConfig:
    # Slice 7: selected from the 100k synthetic-vector study (outputs/slice7/ann_tuning.json).
    # M=16/efC=100/ef=64 gave Recall@10 0.77 (in-index) / 0.56 (held-out queries); M=32/efC=200/ef=512
    # gives 0.96 / 0.93 at ~8 ms p50 single-thread. Synthetic-vector recall only.
    m: int = 32
    ef_construction: int = 200
    ef_search: int = 512
    max_elements: int = 1000


class VectorIndex:
    def __init__(self, dimensions: int, config: VectorConfig | None = None, *, initialize: bool = True):
        import hnswlib

        self.dimensions = dimensions
        self.config = config or VectorConfig()
        self.hnsw = hnswlib.Index(space="cosine", dim=dimensions)
        if initialize:
            self.hnsw.init_index(max_elements=self.config.max_elements, ef_construction=self.config.ef_construction,
                                 M=self.config.m, allow_replace_deleted=False)
            self.hnsw.set_ef(self.config.ef_search)
            self.hnsw.set_num_threads(1)
        self.vectors: dict[str, np.ndarray] = {}
        self.labels: dict[str, int] = {}
        self.next_label = 0
        self.deleted = 0
        self.lock = RLock()

    def upsert(self, profile_id: str, vector: np.ndarray) -> None:
        vector = np.asarray(vector, dtype=np.float32)
        if vector.shape != (self.dimensions,):
            raise ValueError("vector dimension mismatch")
        norm = np.linalg.norm(vector)
        if not np.isfinite(norm) or norm == 0:
            raise ValueError("invalid vector")
        vector = vector / norm
        with self.lock:
            self.delete(profile_id)
            if self.next_label >= self.hnsw.get_max_elements():
                self.hnsw.resize_index(max(self.next_label + 1, int(self.hnsw.get_max_elements() * 1.5)))
            label = self.next_label
            self.next_label += 1
            self.hnsw.add_items(vector.reshape(1, -1), np.array([label]))
            self.vectors[profile_id] = vector
            self.labels[profile_id] = label

    def delete(self, profile_id: str) -> None:
        with self.lock:
            label = self.labels.pop(profile_id, None)
            if label is not None:
                self.hnsw.mark_deleted(label)
                self.vectors.pop(profile_id, None)
                self.deleted += 1

    def exact(self, query: np.ndarray, *, top_k: int, allowed: set[str] | None = None) -> list[Hit]:
        with self.lock:
            ids = sorted(self.vectors if allowed is None else self.vectors.keys() & allowed)
            if not ids:
                return []
            matrix = np.stack([self.vectors[profile_id] for profile_id in ids])
            q = np.asarray(query, dtype=np.float32)
            q /= np.linalg.norm(q)
            scores = matrix @ q
            ranked = sorted(zip(ids, scores, strict=True), key=lambda x: (-float(x[1]), x[0]))[:top_k]
            return [Hit(profile_id, float(score), rank) for rank, (profile_id, score) in enumerate(ranked, 1)]

    def search(self, query: np.ndarray, *, top_k: int, allowed: set[str] | None = None,
               deadline: float | None = None, cancel: Event | None = None) -> list[Hit]:
        if not 1 <= top_k <= 1000:
            raise ValueError("top_k must be 1..1000")
        if cancel and cancel.is_set():
            raise SearchCancelled()
        if deadline and time.monotonic() >= deadline:
            raise SearchDeadlineExceeded()
        # Selective filters use exact search on a bounded subset. Broad filters
        # use an in-search HNSW predicate, never global top-k then post-filter.
        if allowed is not None and len(allowed) <= 10000:
            result = self.exact(query, top_k=top_k, allowed=allowed)
            if cancel and cancel.is_set():
                raise SearchCancelled()
            if deadline and time.monotonic() >= deadline:
                raise SearchDeadlineExceeded()
            return result
        with self.lock:
            if not self.labels or (allowed is not None and not allowed):
                return []
            count = min(top_k, len(self.labels) if allowed is None else len(allowed & self.labels.keys()))
            if not count:
                return []
            reverse = {label: profile_id for profile_id, label in self.labels.items()}
            predicate = (lambda label: reverse.get(int(label)) in allowed) if allowed is not None else None
            labels, distances = self.hnsw.knn_query(np.asarray(query, dtype=np.float32), k=count,
                                                      num_threads=1, filter=predicate)
            pairs = [(reverse[int(label)], 1 - float(distance)) for label, distance in
                     zip(labels[0], distances[0], strict=True) if int(label) in reverse]
            pairs.sort(key=lambda x: (-x[1], x[0]))
            return [Hit(profile_id, score, rank) for rank, (profile_id, score) in enumerate(pairs, 1)]

    def compact(self) -> None:
        with self.lock:
            if not self.deleted:
                return
            fresh = VectorIndex(self.dimensions, VectorConfig(self.config.m, self.config.ef_construction,
                                                             self.config.ef_search, max(len(self.vectors) * 2, 100)))
            for profile_id, vector in sorted(self.vectors.items()):
                fresh.upsert(profile_id, vector)
            self.hnsw = fresh.hnsw
            self.vectors = fresh.vectors
            self.labels = fresh.labels
            self.next_label = fresh.next_label
            self.deleted = 0

    def save(self, directory: Path) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        with self.lock:
            self.hnsw.save_index(str(directory / "hnsw.bin"))
            ids = sorted(self.vectors)
            np.save(directory / "vectors.npy", np.stack([self.vectors[i] for i in ids]) if ids else
                    np.empty((0, self.dimensions), dtype=np.float32))
            (directory / "vectors.json").write_text(json.dumps({"ids": ids, "labels": self.labels,
                "next_label": self.next_label, "deleted": self.deleted, "dimensions": self.dimensions,
                "config": self.config.__dict__}, sort_keys=True))

    @classmethod
    def load(cls, directory: Path) -> "VectorIndex":
        meta = json.loads((directory / "vectors.json").read_text())
        config = VectorConfig(**meta["config"])
        obj = cls(meta["dimensions"], config, initialize=False)
        obj.hnsw.load_index(str(directory / "hnsw.bin"), max_elements=max(config.max_elements, meta["next_label"] + 1))
        obj.hnsw.set_ef(config.ef_search)
        obj.hnsw.set_num_threads(1)
        matrix = np.load(directory / "vectors.npy", allow_pickle=False)
        obj.vectors = dict(zip(meta["ids"], matrix, strict=True))
        obj.labels = {key: int(value) for key, value in meta["labels"].items()}
        obj.next_label = meta["next_label"]
        obj.deleted = meta["deleted"]
        return obj


def embed_document(doc: SearchDocument, cache: EmbeddingCache, *, batch_size: int = 32) -> np.ndarray:
    passages = [chunk for _, text in doc.chunks for chunk in split_chunk(text)]
    if not passages:
        passages = ["unknown engineering profile"]
    embeddings = cache.embed(passages, batch_size=batch_size)
    vector = np.mean(embeddings, axis=0)
    return np.asarray(vector / np.linalg.norm(vector), dtype=np.float32)


def embed_documents(docs: list[SearchDocument], cache: EmbeddingCache, *, batch_size: int = 32) -> list[np.ndarray]:
    passages = []
    bounds = []
    for doc in docs:
        start = len(passages)
        passages.extend(chunk for _, text in doc.chunks for chunk in split_chunk(text))
        if len(passages) == start:
            passages.append("unknown engineering profile")
        bounds.append((start, len(passages)))
    encoded = cache.embed(passages, batch_size=batch_size)
    vectors = []
    for start, end in bounds:
        vector = np.mean(encoded[start:end], axis=0)
        vectors.append(np.asarray(vector / np.linalg.norm(vector), dtype=np.float32))
    return vectors
