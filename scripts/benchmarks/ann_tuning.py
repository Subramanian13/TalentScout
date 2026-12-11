"""Slice 7 ANN recall/latency study on the Slice 2 synthetic-vector workload (NOT end-to-end retrieval).

Same vector generator and seed convention as ``vector_scaling.py`` (24 seeded clusters, 384-dim,
normalised float32, 100,000 vectors). Exact cosine top-k is computed by brute-force matrix product.
Construction parameters stay fixed first (M=16, efConstruction=100, as in Slice 2); a limited alternative
(one higher-M/efConstruction build) is only evaluated if efSearch alone cannot reach the target.
Two query sets are used and reported separately:
  in_index  - queries are existing vectors (the Slice 2 method; the query itself is a trivial top-1 hit)
  unseen  - fresh vectors from the same generator that are NOT in the index (the harder, more honest case)
"""
import argparse
import json
import platform
import resource
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import hnswlib
import numpy as np
import psutil

K = 20


def generate(size, dimensions, seed, extra):
    rng = np.random.default_rng(seed + size)  # identical to scripts/benchmarks/vector_scaling.py
    centers = rng.normal(size=(24, dimensions)).astype(np.float32)
    centers /= np.linalg.norm(centers, axis=1, keepdims=True)
    clusters = rng.integers(0, len(centers), size=size)
    vectors = centers[clusters] + rng.normal(scale=.18, size=(size, dimensions)).astype(np.float32)
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    in_index = vectors[rng.integers(0, size, size=extra)]
    # unseen queries: same generative process, independent draws, never inserted
    qrng = np.random.default_rng(seed + size + 7919)
    q_clusters = qrng.integers(0, len(centers), size=extra)
    held = centers[q_clusters] + qrng.normal(scale=.18, size=(extra, dimensions)).astype(np.float32)
    held /= np.linalg.norm(held, axis=1, keepdims=True)
    return vectors, in_index.astype(np.float32), held.astype(np.float32)


def exact_topk(vectors, queries, k):
    scores = queries @ vectors.T
    part = np.argpartition(-scores, k, axis=1)[:, :k]
    order = np.take_along_axis(scores, part, axis=1).argsort(axis=1)[:, ::-1]
    return np.take_along_axis(part, order, axis=1)


def pct(values, q):
    return float(np.percentile(values, q * 100))


def measure(index, queries, truth, ef, threads):
    index.set_ef(ef)
    index.set_num_threads(1)
    for q in queries[:20]:  # warm-up
        index.knn_query(q[None, :], k=K)
    process = psutil.Process()
    cpu0 = process.cpu_times()
    latencies, found10, found20 = [], 0, 0
    wall0 = time.perf_counter()
    for i, q in enumerate(queries):
        t = time.perf_counter()
        labels, _ = index.knn_query(q[None, :], k=K)
        latencies.append((time.perf_counter() - t) * 1000)
        got = labels[0]
        found10 += len(set(got[:10]) & set(truth[i][:10]))
        found20 += len(set(got[:20]) & set(truth[i][:20]))
    wall = time.perf_counter() - wall0
    cpu1 = process.cpu_times()
    # throughput with concurrent callers (hnswlib releases the GIL during knn_query)
    def one(q):
        index.knn_query(q[None, :], k=K)
    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=threads) as pool:
        list(pool.map(one, queries))
    qps_threads = len(queries) / (time.perf_counter() - t0)
    n = len(queries)
    return {"ef_search": ef, "queries": n,
            "recall_at_10": found10 / (10 * n), "recall_at_20": found20 / (20 * n),
            "p50_ms": pct(latencies, .5), "p95_ms": pct(latencies, .95),
            "p99_ms": pct(latencies, .99) if n >= 100 else None,
            "qps_1_thread": n / wall, f"qps_{threads}_threads": qps_threads,
            "cpu_seconds_per_query_1_thread": ((cpu1.user + cpu1.system) - (cpu0.user + cpu0.system)) / n,
            "rss_mib": process.memory_info().rss / 2**20}


def build(vectors, m, efc):
    index = hnswlib.Index(space="cosine", dim=vectors.shape[1])
    index.init_index(max_elements=len(vectors) + 100, ef_construction=efc, M=m)
    index.set_num_threads(1)  # single-thread insert order => reproducible graph
    t = time.perf_counter()
    for i in range(len(vectors)):
        index.add_items(vectors[i][None, :], np.array([i]))
    return index, time.perf_counter() - t


def study(index, queries, truth, efs, threads):
    return [measure(index, queries, truth, ef, threads) for ef in efs]


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--size", type=int, default=100_000)
    ap.add_argument("--dimensions", type=int, default=384)
    ap.add_argument("--queries", type=int, default=300)
    ap.add_argument("--seed", type=int, default=20261209)
    ap.add_argument("--efs", type=int, nargs="+", default=[32, 64, 128, 256, 512])
    ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--alt", nargs=2, type=int, metavar=("M", "EFC"), default=None,
                    help="also evaluate one alternative construction (always run if given)")
    ap.add_argument("--output", type=Path, default=Path("outputs/slice7/ann_tuning.json"))
    args = ap.parse_args()
    vectors, q_in, q_held = generate(args.size, args.dimensions, args.seed, args.queries)
    truth = {"in_index": exact_topk(vectors, q_in, K), "unseen": exact_topk(vectors, q_held, K)}
    queries = {"in_index": q_in, "unseen": q_held}
    process = psutil.Process()
    report = {"hardware": platform.platform(), "processor": platform.processor(),
              "cpu_count": psutil.cpu_count(), "size": args.size, "dimensions": args.dimensions,
              "seed": args.seed, "queries_per_set": args.queries, "k_evaluated": [10, 20],
              "measurement_type": "synthetic_vector_only (not end-to-end candidate retrieval recall)",
              "exact_reference": "brute-force cosine matrix product, float32", "configs": []}
    for m, efc in [(16, 100)] + ([tuple(args.alt)] if args.alt else []):
        rss_before = process.memory_info().rss
        index, build_s = build(vectors, m, efc)
        entry = {"M": m, "ef_construction": efc, "build_seconds_single_thread": build_s,
                 "rss_increase_mib_after_build": (process.memory_info().rss - rss_before) / 2**20,
                 "high_water_rss_mib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 2**20,
                 "sets": {}}
        for name in ("in_index", "unseen"):
            entry["sets"][name] = study(index, queries[name], truth[name], args.efs, args.threads)
            for row in entry["sets"][name]:
                print(m, efc, name, row["ef_search"], round(row["recall_at_10"], 3),
                      round(row["recall_at_20"], 3), round(row["p50_ms"], 2), flush=True)
        report["configs"].append(entry)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n")
        del index
    print(args.output)
