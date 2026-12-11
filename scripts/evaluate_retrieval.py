"""Development-only retrieval evaluation. Never opens held-out labels or key."""
import argparse
import json
import math
import statistics
import time
from collections import defaultdict
from pathlib import Path

from scripts.draft_annotations import REQUIREMENTS
from talentscout.retrieval.engine import Filter, RetrievalEngine
from talentscout.retrieval.semantic import MiniLMEncoder

ROOT = Path(__file__).resolve().parents[1]


def percentile(values, fraction):
    values = sorted(values)
    if not values:
        return None
    position = (len(values) - 1) * fraction
    lower = math.floor(position)
    upper = math.ceil(position)
    return values[lower] * (upper - position) + values[upper] * (position - lower) if lower != upper else values[lower]


def ndcg_condensed(hits, labels, k=10):
    # Remove unjudged hits rather than assigning them zero relevance.
    judged = [labels[hit.profile_id] for hit in hits if hit.profile_id in labels][:k]
    ideal = sorted(labels.values(), reverse=True)[:k]
    def dcg(grades):
        return sum((2**grade - 1) / math.log2(rank + 1) for rank, grade in enumerate(grades, 1))
    normalizer = dcg(ideal)
    return dcg(judged) / normalizer if normalizer else None


def evaluate(index: Path, cache: Path, repeats: int):
    if repeats < 1:
        raise ValueError("repeats must be positive")
    freeze = json.loads((ROOT / "evaluation/ai_freeze.json").read_text())
    for path in ("data/profiles.json", "data/briefs.json", "evaluation/rubric.md",
                 "evaluation/splits/development.json", "evaluation/splits/held_out.json",
                 "evaluation/labels/ai_adjudicated/development.jsonl"):
        import hashlib
        if hashlib.sha256((ROOT / path).read_bytes()).hexdigest() != freeze["public_sha256"][path]:
            raise ValueError(f"frozen input changed: {path}")
    encoder = MiniLMEncoder()
    engine = RetrievalEngine.load(index, encoder, cache,
                                  expected_dataset_checksum=freeze["public_sha256"]["data/profiles.json"])
    briefs = {brief["id"]: brief for brief in json.loads((ROOT / "data/briefs.json").read_text())}
    rows = [json.loads(line) for line in (ROOT / "evaluation/labels/ai_adjudicated/development.jsonl").read_text().splitlines()]
    labels = defaultdict(dict)
    for row in rows:
        labels[row["brief_id"]][row["profile_id"]] = row["graded_relevance"]
    results = {}
    for strategy in ("exact", "semantic", "hybrid"):
        results[strategy] = {}
        for bid, brief in briefs.items():
            query = brief["text"] + " " + " ".join(req[1] for req in REQUIREMENTS[bid] if req[2] == "MANDATORY")
            filters = Filter(city="Bengaluru", include_unknown=True) if bid in {"B001", "B004"} else Filter()
            latencies = []
            page = None
            for _ in range(repeats):
                started = time.perf_counter()
                page = engine.search(query, strategy=strategy, top_k=50, depth=100, filters=filters)
                latencies.append((time.perf_counter() - started) * 1000)
            assert page is not None
            judged = labels[bid]
            positives = {pid for pid, grade in judged.items() if grade >= 2}
            provisional = {pid for pid, grade in judged.items() if grade == 1}
            metrics = {"judged_positives": len(positives), "judged_provisional": len(provisional),
                       "returned": len(page.hits), "latency_median_ms": statistics.median(latencies),
                       "latency_p95_ms": percentile(latencies, .95),
                       "unjudged_rate_at_50": sum(h.profile_id not in judged for h in page.hits) / len(page.hits) if page.hits else None,
                       "ndcg_at_10_condensed_judged": ndcg_condensed(page.hits, judged)}
            for k in (10, 20, 50):
                top = page.hits[:k]
                judged_top = [h for h in top if h.profile_id in judged]
                relevant = sum(h.profile_id in positives for h in judged_top)
                metrics[f"judged_recall_at_{k}"] = relevant / len(positives) if positives else None
                metrics[f"judged_precision_at_{k}"] = relevant / len(judged_top) if judged_top else None
                metrics[f"qualified_coverage_at_{k}"] = relevant / len(positives) if positives else None
                metrics[f"provisional_coverage_at_{k}"] = sum(h.profile_id in provisional for h in top) / len(provisional) if provisional else None
                metrics[f"unjudged_rate_at_{k}"] = sum(h.profile_id not in judged for h in top) / len(top) if top else None
            results[strategy][bid] = metrics
    # Macro means only over defined brief metrics; zero-positive briefs have undefined recall/NDCG.
    aggregate = {}
    for strategy, by_brief in results.items():
        aggregate[strategy] = {}
        for key in next(iter(by_brief.values())):
            values = [value[key] for value in by_brief.values() if isinstance(value[key], (int, float))]
            aggregate[strategy][key] = statistics.mean(values) if values else None
    output = {"label_provenance": "AI_ADJUDICATED", "split": "development_only",
              "unjudged_policy": "unjudged removed from condensed NDCG/precision denominator; reported separately",
              "zero_positive_policy": "recall and qualified coverage undefined (null)",
              "repeats_per_brief_strategy": repeats, "per_brief": results,
              "aggregate_macro": aggregate, "index_version": engine.index_version,
              "model_version": encoder.model_version}
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--index", type=Path, default=Path("outputs/retrieval_index"))
    parser.add_argument("--cache", type=Path, default=Path("outputs/embedding_cache"))
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--output", type=Path, default=Path("outputs/development_retrieval.json"))
    args = parser.parse_args()
    result = evaluate(args.index, args.cache, args.repeats)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(args.output)
