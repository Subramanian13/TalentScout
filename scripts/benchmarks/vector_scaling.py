"""Deterministic synthetic-vector ANN benchmark, not text-to-embedding throughput."""
import argparse
import concurrent.futures
import json
import platform
import resource
import statistics
import tempfile
import time
from pathlib import Path

import numpy as np
import psutil

from talentscout.retrieval.semantic import VectorConfig, VectorIndex


def percentile(values, fraction):
    values = sorted(values)
    index = int((len(values) - 1) * fraction)
    return values[index]


def run(size, *, dimensions, requests, seed):
    process = psutil.Process()
    before = process.memory_info().rss
    rng = np.random.default_rng(seed + size)
    centers = rng.normal(size=(24, dimensions)).astype(np.float32)
    centers /= np.linalg.norm(centers, axis=1, keepdims=True)
    clusters = rng.integers(0, len(centers), size=size)
    vectors = centers[clusters] + rng.normal(scale=.18, size=(size, dimensions)).astype(np.float32)
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    index = VectorIndex(dimensions, VectorConfig(max_elements=max(size + 100, 1000)))
    started = time.perf_counter()
    for i, vector in enumerate(vectors):
        index.upsert(f"S{i:07d}", vector)
    build_seconds = time.perf_counter() - started
    build_peak = process.memory_info().rss
    with tempfile.TemporaryDirectory() as temporary:
        path = Path(temporary)
        index.save(path)
        disk_bytes = sum(p.stat().st_size for p in path.rglob("*") if p.is_file())
        cold_start = time.perf_counter()
        reloaded = VectorIndex.load(path)
        cold_start_seconds = time.perf_counter() - cold_start
        queries = [vectors[int(i)] for i in rng.integers(0, size, size=max(requests, 20))]
        for query in queries[:10]:
            reloaded.search(query, top_k=10)
        ann_recall = []
        for query in queries[:10]:
            ann = {h.profile_id for h in reloaded.search(query, top_k=10)}
            exact = {h.profile_id for h in reloaded.exact(query, top_k=10)}
            ann_recall.append(len(ann & exact) / 10)
        concurrency_results = {}
        for workers in (1, 10, 25, 50):
            times = []
            def task(query):
                start = time.perf_counter()
                hits = reloaded.search(query, top_k=10)
                return (time.perf_counter() - start) * 1000, len(hits)
            wall_start = time.perf_counter()
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                outcomes = list(pool.map(task, queries[:requests]))
            wall = time.perf_counter() - wall_start
            times = [elapsed for elapsed, _ in outcomes]
            concurrency_results[str(workers)] = {"requests": requests, "p50_ms": percentile(times, .5),
                "p95_ms": percentile(times, .95), "p99_ms": percentile(times, .99),
                "throughput_qps": requests / wall, "returned_min": min(n for _, n in outcomes),
                "returned_max": max(n for _, n in outcomes)}
        return {"size": size, "dimensions": dimensions, "index_build_seconds": build_seconds,
                "cold_load_seconds": cold_start_seconds, "disk_bytes": disk_bytes,
                "rss_before_bytes": before, "rss_after_build_bytes": build_peak,
                "rss_peak_observed_bytes": max(build_peak, process.memory_info().rss),
                "rss_peak_high_water_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                "ann_recall_at_10": statistics.mean(ann_recall),
                "warmup_queries": 10, "concurrency": concurrency_results,
                "candidate_limit": 10,
                "vector_generation": "24 seeded clusters plus independent Gaussian noise; normalized float32",
                "embedding_generation_seconds": None,
                "measurement_type": "synthetic_vector_only"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--sizes", nargs="+", type=int, default=[250, 10000, 100000])
    parser.add_argument("--dimensions", type=int, default=384)
    parser.add_argument("--requests", type=int, default=100)
    parser.add_argument("--seed", type=int, default=20261209)
    parser.add_argument("--output", type=Path, default=Path("outputs/vector_scaling.json"))
    args = parser.parse_args()
    results = []
    for size in args.sizes:
        result = run(size, dimensions=args.dimensions, requests=args.requests, seed=args.seed)
        results.append(result)
        print(size, result["index_build_seconds"], result["ann_recall_at_10"], flush=True)
    report = {"hardware": platform.platform(), "processor": platform.processor(),
              "python": platform.python_version(), "numpy": np.__version__,
              "thread_configuration": "hnswlib 1 thread/query; readers serialized by lock; threadpool 1/10/25/50",
              "results": results}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    print(args.output)
