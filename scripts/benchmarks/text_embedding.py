"""Deterministic text-to-MiniLM benchmark; separate from synthetic-vector index runs."""
import argparse
import json
import platform
import time
from pathlib import Path

import psutil

from talentscout.retrieval.semantic import EmbeddingCache, MiniLMEncoder


def corpus(size):
    domains = ["backend", "data platform", "AI product", "site reliability", "database", "mobile", "frontend"]
    systems = ["Kafka", "Spark", "Airflow", "PostgreSQL", "Kubernetes", "Pulsar", "Java", "Python"]
    contexts = ["payments", "logistics", "retail", "education", "developer tooling", "insurance"]
    for i in range(size):
        yield (f"{domains[i % len(domains)]} engineer operated {systems[(i * 3) % len(systems)]} "
               f"for {contexts[(i * 5) % len(contexts)]} service {i}. "
               f"Led a {['migration', 'greenfield rollout', 'pilot', 'maintenance cycle'][i % 4]} "
               f"and reduced incident recovery by {5 + i % 43}% in quarter {1 + i % 4}.")


def run(size, cache_path, *, batch_size=32):
    encoder = MiniLMEncoder()
    cache = EmbeddingCache(cache_path, encoder)
    process = psutil.Process()
    before = process.memory_info().rss
    started = time.perf_counter()
    # Bound memory and model inference; no corpus-wide encode call.
    buffer = []
    for text in corpus(size):
        buffer.append(text)
        if len(buffer) == batch_size:
            cache.embed(buffer, batch_size=batch_size)
            buffer.clear()
    if buffer:
        cache.embed(buffer, batch_size=batch_size)
    elapsed = time.perf_counter() - started
    return {"profiles": size, "seconds": elapsed, "new_embeddings": cache.generated,
            "cache_hits": cache.hits, "rss_before_bytes": before,
            "rss_after_bytes": process.memory_info().rss,
            "model_version": encoder.model_version, "dimensions": encoder.dimensions,
            "batch_size": batch_size, "measurement_type": "genuine_text_to_embedding_only",
            "hardware": platform.platform()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--size", type=int, default=10000)
    parser.add_argument("--batch-size", type=int, default=32)
    parser.add_argument("--cache", type=Path, default=Path("outputs/text_benchmark_cache"))
    parser.add_argument("--output", type=Path, default=Path("outputs/text_embedding_benchmark.json"))
    args = parser.parse_args()
    result = run(args.size, args.cache, batch_size=args.batch_size)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))
