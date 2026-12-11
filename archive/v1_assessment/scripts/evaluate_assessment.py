"""Development-only judged-pair assessment; never reads held-out outcomes."""
import argparse
import asyncio
import hashlib
import json
import math
import statistics
from collections import defaultdict
from pathlib import Path

from talentscout.assessment.engine import AssessmentEngine
from talentscout.assessment.ranking import rank_candidates
from talentscout.assessment.requirements import load_confirmed_requirements
from talentscout.config import Settings
from talentscout.domain.models import CandidateProfile, ExecutionBudget, validate_evidence
from talentscout.infrastructure.models.openai_compatible import OpenAICompatibleProvider
from talentscout.retrieval.engine import Filter, RetrievalEngine
from talentscout.retrieval.semantic import MiniLMEncoder

ROOT = Path(__file__).resolve().parents[1]
STATUSES = ("MET", "NOT_MET", "UNKNOWN")


def ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def percentile(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    at = (len(ordered) - 1) * fraction
    low, high = math.floor(at), math.ceil(at)
    return ordered[low] if low == high else ordered[low] * (high - at) + ordered[high] * (at - low)


def _run_stats(outcomes):
    """Completion/failure accounting for a live run (a candidate 'completes' when no failure flag remains)."""
    items = [item for per_brief in outcomes.values() for item in per_brief.values()]
    failure_counts = defaultdict(int)
    for item in items:
        for flag in item.failures:
            failure_counts[flag] += 1
    return {"candidates": len(items), "candidates_without_failure": sum(not i.failures for i in items),
            "completion_rate": ratio(sum(not i.failures for i in items), len(items)),
            "candidates_with_model_calls": sum(i.model_calls > 0 for i in items),
            "failure_flags": dict(sorted(failure_counts.items()))}


def _metrics(rows, outcomes, requirements):
    truth = {(r["brief_id"], r["profile_id"], r["requirement_id"]): r for r in rows}
    matrix = {actual: {predicted: 0 for predicted in STATUSES} for actual in STATUSES}
    eligibility_matrix = {actual: {predicted: 0 for predicted in ("QUALIFIED", "PROVISIONAL", "EXCLUDED")}
                          for actual in ("QUALIFIED", "PROVISIONAL", "EXCLUDED")}
    evidence_count = valid_count = attributed_count = mandatory_violations = 0
    model_calls = 0
    latencies = []
    input_tokens = output_tokens = 0
    cost = 0.0
    cache_hits = 0
    per_brief = {}
    for bid, brief_outcomes in outcomes.items():
        reqs = requirements[bid]
        ranking = rank_candidates(list(brief_outcomes.values()), reqs)
        graded = {r["profile_id"]: r["graded_relevance"] for r in rows if r["brief_id"] == bid}
        top = [item.profile_id for item in ranking.qualified]
        ideal = sorted(graded.values(), reverse=True)[:5]
        dcg = lambda grades: sum((2 ** grade - 1) / math.log2(i + 2) for i, grade in enumerate(grades))
        per_brief[bid] = {
            "judged_pairs": len(brief_outcomes), "qualified_returned": len(top),
            "qualified_precision_at_5": ratio(sum(graded[pid] >= 2 for pid in top), len(top)),
            "ndcg_at_5_judged_pool": ratio(dcg([graded[pid] for pid in top]), dcg(ideal)),
            "model_calls": sum(item.model_calls for item in brief_outcomes.values()),
            "failures": sorted({flag for item in brief_outcomes.values() for flag in item.failures}),
        }
        for pid, item in brief_outcomes.items():
            profile = PROFILES[pid]
            model_calls += item.model_calls
            input_tokens = input_tokens + item.input_tokens if input_tokens is not None and item.input_tokens is not None else None
            output_tokens = output_tokens + item.output_tokens if output_tokens is not None and item.output_tokens is not None else None
            cost = cost + item.estimated_cost_usd if cost is not None and item.estimated_cost_usd is not None else None
            latencies.append(item.elapsed_ms)
            cache_hits += item.cache_hit
            first_truth = truth[(bid, pid, reqs[0].id)]
            eligibility_matrix[first_truth["eligibility"]][item.assessment.eligibility.value] += 1
            for assessment in item.assessment.assessments:
                row = truth[(bid, pid, assessment.requirement_id)]
                matrix[row["requirement_status"]][assessment.status.value] += 1
                if assessment.classification.value == "MANDATORY" and assessment.status.value == "MET" and not assessment.evidence:
                    mandatory_violations += 1
                for ref in assessment.evidence:
                    evidence_count += 1
                    valid = (ref.exact_text == str(profile.years_experience) and ref.profile_id == pid
                             if ref.field_path == "years_experience" else validate_evidence(profile, ref))
                    valid_count += valid
                    attributed_count += valid and any(
                        cited["field_path"] == ref.field_path and
                        (ref.exact_text in cited["exact_text"] or cited["exact_text"] in ref.exact_text)
                        for cited in row.get("evidence_references", []))
    total = sum(sum(v.values()) for v in matrix.values())
    per_status = {}
    for status in STATUSES:
        tp = matrix[status][status]
        predicted = sum(matrix[actual][status] for actual in STATUSES)
        actual = sum(matrix[status].values())
        precision, recall = ratio(tp, predicted), ratio(tp, actual)
        f1 = ratio(2 * precision * recall, precision + recall) if precision is not None and recall is not None else None
        per_status[status] = {"precision": precision, "recall": recall, "f1": f1}
    eligibility_total = sum(sum(v.values()) for v in eligibility_matrix.values())
    qualified_tp = eligibility_matrix["QUALIFIED"]["QUALIFIED"]
    return {
        "requirement_accuracy": ratio(sum(matrix[s][s] for s in STATUSES), total),
        "macro_f1": statistics.mean(x["f1"] for x in per_status.values() if x["f1"] is not None),
        "per_status": per_status, "requirement_confusion": matrix,
        "eligibility_accuracy": ratio(sum(eligibility_matrix[s][s] for s in eligibility_matrix), eligibility_total),
        "eligibility_confusion": eligibility_matrix,
        "qualified_precision": ratio(qualified_tp, sum(eligibility_matrix[s]["QUALIFIED"] for s in eligibility_matrix)),
        "qualified_recall": ratio(qualified_tp, sum(eligibility_matrix["QUALIFIED"].values())),
        "provisional_accuracy": ratio(eligibility_matrix["PROVISIONAL"]["PROVISIONAL"],
                                      sum(eligibility_matrix["PROVISIONAL"].values())),
        "exact_evidence_validity": ratio(valid_count, evidence_count),
        "evidence_attribution_overlap": ratio(attributed_count, evidence_count),
        "mandatory_met_without_evidence_rate": ratio(mandatory_violations, total),
        "model_calls": model_calls, "input_tokens": input_tokens, "output_tokens": output_tokens,
        "estimated_cost_usd": cost, "cache_hits": cache_hits,
        "latency_median_ms": statistics.median(latencies) if latencies else None,
        "latency_p95_ms": percentile(latencies, .95), "per_brief": per_brief,
    }


PROFILES = {}


async def evaluate(cache_dir: Path, *, live: bool = False, index: Path | None = None,
                   dump_path: Path | None = None):
    freeze = json.loads((ROOT / "evaluation/ai_freeze.json").read_text())
    for relpath, expected in freeze["public_sha256"].items():
        if hashlib.sha256((ROOT / relpath).read_bytes()).hexdigest() != expected:
            raise ValueError(f"frozen input changed: {relpath}")
    rows = [json.loads(line) for line in (ROOT / "evaluation/labels/ai_adjudicated/development.jsonl").read_text().splitlines()]
    global PROFILES
    PROFILES = {p["id"]: CandidateProfile.model_validate(p) for p in json.loads((ROOT / "data/profiles.json").read_text())}
    requirements = {bid: load_confirmed_requirements(bid) for bid in sorted({r["brief_id"] for r in rows})}
    pairs = defaultdict(set)
    for row in rows:
        pairs[row["brief_id"]].add(row["profile_id"])
    encoder = MiniLMEncoder()
    engine = AssessmentEngine(encoder, cache_dir / "embeddings", cache_dir / "assessments")
    outcomes = {}
    budget = ExecutionBudget(max_candidates=100, max_assessments=100, max_model_calls=0)
    try:
        for bid, pids in pairs.items():
            result = await engine.assess_pool([PROFILES[pid] for pid in sorted(pids)], requirements[bid], budget)
            outcomes[bid] = {item.assessment.profile_id: item for item in result}
    finally:
        engine.close()
    result = _metrics(rows, outcomes, requirements)
    result.update({"split": "development_only", "label_provenance": "AI_ADJUDICATED",
                   "approach": "deterministic_improved_no_live_model", "live_baseline": None,
                   "live_comparison_blocker": "LLM_BASE_URL, LLM_MODEL and LLM_API_KEY are not configured",
                   "judged_pair_count": sum(map(len, pairs.values())), "requirement_label_count": len(rows),
                   "cache_misses": engine.cache.misses, "embedding_cache_hits": engine.embed_cache.hits,
                   "embedding_cache_generated": engine.embed_cache.generated})
    if index is not None:
        retrieval = RetrievalEngine.load(index, encoder, cache_dir / "embeddings",
                                         expected_dataset_checksum=freeze["public_sha256"]["data/profiles.json"])
        briefs = {b["id"]: b for b in json.loads((ROOT / "data/briefs.json").read_text())}
        end_to_end = {}
        for bid, judged_pids in pairs.items():
            query = briefs[bid]["text"] + " " + " ".join(r.text for r in requirements[bid]
                                                          if r.classification.value == "MANDATORY")
            filters = Filter(city="Bengaluru", include_unknown=True) if bid in {"B001", "B004"} else Filter()
            page = retrieval.search(query, strategy="hybrid", top_k=50, depth=100, filters=filters)
            retrieved = [hit.profile_id for hit in page.hits]
            judged_retrieved = [pid for pid in retrieved if pid in judged_pids]
            reranked = rank_candidates([outcomes[bid][pid] for pid in judged_retrieved], requirements[bid])
            qualified_true = {r["profile_id"] for r in rows if r["brief_id"] == bid and
                              r["eligibility"] == "QUALIFIED"}
            picked = [item.profile_id for item in reranked.qualified]
            end_to_end[bid] = {
                "retrieved_total": len(retrieved), "retrieved_judged": len(judged_retrieved),
                "unjudged_retrieved": len(retrieved) - len(judged_retrieved),
                "judged_qualified_recall_at_50": ratio(len(qualified_true.intersection(retrieved)),
                                                        len(qualified_true)),
                "qualified_precision_at_5_judged_only": ratio(sum(pid in qualified_true for pid in picked), len(picked)),
                "qualified_recall_at_5_judged_only": ratio(sum(pid in qualified_true for pid in picked),
                                                            len(qualified_true)),
                "qualified_returned": len(picked),
            }
        result["retrieval_plus_assessment"] = {
            "policy": "Only retrieved candidates with development judgments enter assessment metrics; unjudged hits are counted separately.",
            "per_brief": end_to_end,
        }
    if live:
        settings = Settings(_env_file=ROOT / ".env")
        provider = OpenAICompatibleProvider(settings)
        live_results = {}
        live_dump = {}
        try:
            for approach in ("baseline", "improved"):
                live_engine = AssessmentEngine(encoder, cache_dir / "embeddings",
                                               cache_dir / approach, model=provider)
                live_outcomes = {}
                live_budget = ExecutionBudget(max_candidates=100, max_assessments=100,
                                              max_model_calls=1000, max_parallel_assessments=1)
                try:
                    for bid, pids in pairs.items():
                        assessed = await live_engine.assess_pool(
                            [PROFILES[pid] for pid in sorted(pids)], requirements[bid], live_budget,
                            baseline=approach == "baseline")
                        live_outcomes[bid] = {item.assessment.profile_id: item for item in assessed}
                finally:
                    live_engine.close()
                live_results[approach] = _metrics(rows, live_outcomes, requirements)
                live_results[approach]["cache_misses"] = live_engine.cache.misses
                live_results[approach]["run_stats"] = _run_stats(live_outcomes)
                live_results[approach]["requirements_total"] = len(rows)
                live_results[approach]["provider_http_requests_this_process"] = provider.http_requests
                live_results[approach]["provider_reported_tokens_cumulative"] = {
                    "input": provider.reported_input_tokens, "output": provider.reported_output_tokens}
                live_results[approach]["provider_usage_missing_responses"] = provider.usage_missing_responses
                live_results[approach]["provider_request_latencies_ms"] = [
                    r.get("latency_ms") for r in provider.request_stats]
                live_results[approach]["provider_non_200"] = sum(
                    1 for r in provider.request_stats if r.get("http_status") != 200)
                live_dump[approach] = {
                    bid: {pid: {"assessment": item.assessment.model_dump(mode="json"),
                                "failures": list(item.failures), "model_calls": item.model_calls,
                                "input_tokens": item.input_tokens, "output_tokens": item.output_tokens,
                                "cost": item.estimated_cost_usd, "cache_hit": item.cache_hit}
                          for pid, item in per_pid.items()}
                    for bid, per_pid in live_outcomes.items()}
        finally:
            await provider.close()
        if dump_path is not None:
            dump_path.parent.mkdir(parents=True, exist_ok=True)
            dump_path.write_text(json.dumps(live_dump) + "\n")
        result["live_comparison"] = live_results
        result["live_baseline"] = live_results["baseline"]
        result["live_comparison_blocker"] = None
    return result, outcomes, rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache", type=Path, default=Path("outputs/assessment_cache"))
    parser.add_argument("--output", type=Path, default=Path("outputs/development_assessment.json"))
    parser.add_argument("--live", action="store_true", help="Run same configured model for baseline and improved")
    parser.add_argument("--dump", type=Path, help="write per-candidate live outcomes (for failure analysis)")
    parser.add_argument("--index", type=Path, default=Path("outputs/retrieval_index"))
    args = parser.parse_args()
    result, _, _ = asyncio.run(evaluate(args.cache, live=args.live,
                                        index=args.index if args.index.exists() else None,
                                        dump_path=args.dump))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(args.output)
