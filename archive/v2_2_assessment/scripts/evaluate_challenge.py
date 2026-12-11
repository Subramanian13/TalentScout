"""Slice 7.1: evaluate the UNCHANGED frozen configurations A (LLM-only), B (improved, selective LLM) and
C (deterministic) on the independent challenge benchmark.

predict  Runs the three configurations on the 60 pairs. Reads only profiles/briefs/pairs from the annotation
         package. NEVER reads labels or the key. Refuses to run if the Slice 7 frozen manifest no longer matches
         the code, or if the challenge labels have not been frozen first. Resumable; hard spend cap.
score    Decrypts the sealed challenge labels IN MEMORY (key outside the repo), verifies the frozen checksum, and
         writes aggregate metrics plus error breakdowns. No model calls.

Requirement mapping (mechanical, fixed before any prediction): location -> kind location; experience -> kind
experience; skill -> kind skill (required_skill, accepted_equivalents -> accepted_alternatives); work_context ->
kind context (work_context = authored context text). production_required/ownership_required -> required_depth
(production | ownership | production_ownership); since -> recency_after (first day of the given year/month).
"""
import argparse
import asyncio
import hashlib
import json
import statistics
import sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

from cryptography.fernet import Fernet

from scripts import evaluate_assessment as ea
from scripts.evaluate_held_out import _outcomes, gate_check
from talentscout.assessment.engine import AssessmentEngine
from talentscout.config import Settings
from talentscout.domain.models import (
    CandidateProfile,
    Classification,
    ExecutionBudget,
    HiringRequirement,
)
from talentscout.infrastructure.models.openai_compatible import OpenAICompatibleProvider
from talentscout.retrieval.semantic import MiniLMEncoder

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "evaluation/challenge/annotation_package"
OUT = ROOT / "outputs/slice71"
PREDICTIONS = OUT / "challenge_predictions.json"
FREEZE = ROOT / "evaluation/challenge/FREEZE.json"
SEALED = ROOT / "evaluation/challenge/sealed/challenge_labels.fernet"
KEY = Path.home() / ".talentscout/keys/challenge_labels_v1.key"
BACKUP = Path.home() / ".talentscout/backup/challenge_labels_v1.fernet"
SPEND_CAP_USD = 0.90


def parse_since(value: str | None) -> date | None:
    if not value:
        return None
    parts = value.split("-")
    return date(int(parts[0]), int(parts[1]) if len(parts) > 1 else 1, 1)


def to_requirement(r: dict) -> HiringRequirement:
    depth = ("production_ownership" if r["production_required"] and r["ownership_required"] else
             "ownership" if r["ownership_required"] else "production" if r["production_required"] else None)
    base = {"id": r["id"], "text": r["text"], "classification": Classification(r["classification"]),
            "min_years": r["min_years"], "max_years": r["max_years"], "recency_after": parse_since(r["since"]),
            "production_required": bool(r["production_required"])}
    if r["kind"] == "location":
        return HiringRequirement(**base, kind="location", location=r["location"])
    if r["kind"] == "experience":
        return HiringRequirement(**base, kind="experience")
    if r["kind"] == "skill":
        return HiringRequirement(**base, kind="skill", required_skill=r["skill"], required_depth=depth,
                                 accepted_alternatives=list(r["accepted_equivalents"]))
    return HiringRequirement(**base, kind="context", work_context=r["context"] or r["text"], required_depth=depth)


def load_inputs():
    profiles = {p["id"]: CandidateProfile.model_validate(p) for p in json.loads((PKG / "profiles.json").read_text())}
    briefs = {b["id"]: b for b in json.loads((PKG / "briefs.json").read_text())}
    pairs = json.loads((PKG / "pairs.json").read_text())
    reqs = {bid: [to_requirement(r) for r in b["requirements"]] for bid, b in briefs.items()}
    by_brief = defaultdict(list)
    for pair in pairs:
        by_brief[pair["brief_id"]].append(pair["profile_id"])
    return profiles, reqs, by_brief


async def predict(cache: Path, approaches: list[str]) -> None:
    gate_check()
    if not FREEZE.exists() or not SEALED.exists():
        sys.exit("challenge labels are not frozen yet; refusing to generate predictions")
    freeze = json.loads(FREEZE.read_text())
    package = json.loads((PKG / "MANIFEST.json").read_text())
    if freeze["package_dataset_checksum_sha256"] != package["dataset_checksum_sha256"]:
        sys.exit("package changed since the labels were frozen")
    profiles, reqs, by_brief = load_inputs()
    encoder = MiniLMEncoder()
    provider = OpenAICompatibleProvider(Settings(_env_file=ROOT / ".env"))
    saved = json.loads(PREDICTIONS.read_text()) if PREDICTIONS.exists() else {}
    try:
        for approach in approaches:
            if approach in saved:
                print("already complete:", approach)
                continue
            live = approach != "deterministic_only"
            engine = AssessmentEngine(encoder, cache / "embeddings", cache / approach, model=provider if live else None)
            budget = ExecutionBudget(max_candidates=100, max_assessments=100,
                                     max_model_calls=1000 if live else 0, max_parallel_assessments=1)
            result = {}
            before = (provider.http_requests, len(provider.request_stats), provider.estimated_cost_usd)
            try:
                for bid, pids in by_brief.items():
                    if provider.estimated_cost_usd > SPEND_CAP_USD:
                        sys.exit(f"spend cap {SPEND_CAP_USD} reached; stopping safely")
                    outcomes = await engine.assess_pool([profiles[p] for p in sorted(pids)], reqs[bid], budget,
                                                        baseline=approach == "baseline")
                    result[bid] = {o.assessment.profile_id: {
                        "assessment": o.assessment.model_dump(mode="json"), "scores": o.requirement_scores,
                        "flags": {k: list(v) for k, v in o.flags.items()}, "model_calls": o.model_calls,
                        "input_tokens": o.input_tokens, "output_tokens": o.output_tokens,
                        "cost": o.estimated_cost_usd, "elapsed_ms": o.elapsed_ms, "failures": list(o.failures)}
                        for o in outcomes}
            finally:
                engine.close()
            stats = provider.request_stats[before[1]:]
            saved[approach] = {"outcomes": result, "provider_http_requests": provider.http_requests - before[0],
                               "provider_non_200": sum(r.get("http_status") != 200 for r in stats),
                               "provider_cost_usd": provider.estimated_cost_usd - before[2]}
            PREDICTIONS.write_text(json.dumps(saved) + "\n")
            print("predicted", approach, "cost so far", round(provider.estimated_cost_usd, 4), flush=True)
    finally:
        await provider.close()


def load_labels() -> list[dict]:
    freeze = json.loads(FREEZE.read_text())
    plain = Fernet(KEY.read_bytes().strip()).decrypt(SEALED.read_bytes())
    if hashlib.sha256(plain).hexdigest() != freeze["labels_plaintext_sha256"]:
        sys.exit("label checksum differs from the frozen checksum; refusing to score")
    return [json.loads(line) for line in plain.decode().splitlines()]


def breakdowns(rows, outcomes, requirements, notes) -> dict:
    truth = {(r["brief_id"], r["profile_id"], r["requirement_id"]): r for r in rows}
    kinds = {}
    for bid, rs in requirements.items():
        for r in rs:
            kinds[r.id] = (r.kind, r.classification.value)
    cat = defaultdict(lambda: [0, 0])
    tag = defaultdict(lambda: [0, 0])
    brief = defaultdict(lambda: [0, 0])
    errors = []
    shift = Counter()
    for bid, per in outcomes.items():
        for pid, item in per.items():
            features = notes.get(pid, [])
            for a in item.assessment.assessments:
                t = truth[(bid, pid, a.requirement_id)]
                ok = a.status.value == t["requirement_status"]
                key = f"{kinds[a.requirement_id][0]}:{kinds[a.requirement_id][1]}"
                cat[key][0] += ok
                cat[key][1] += 1
                brief[bid][0] += ok
                brief[bid][1] += 1
                for f in features:
                    tag[f][0] += ok
                    tag[f][1] += 1
                if not ok:
                    shift[f"{t['requirement_status']}->{a.status.value}"] += 1
                    errors.append({"brief": bid, "profile": pid, "requirement": a.requirement_id,
                                   "kind": kinds[a.requirement_id][0], "label": t["requirement_status"],
                                   "predicted": a.status.value, "ambiguity": t["ambiguity"], "tags": features,
                                   "flags": list(item.flags.get(a.requirement_id, ()))})
    frac = lambda d: {k: {"correct": v[0], "n": v[1], "accuracy": round(v[0] / v[1], 4)} for k, v in sorted(d.items())}
    ambiguous = [r for r in rows if r["ambiguity"] != "none"]
    return {"by_kind_and_classification": frac(cat), "by_candidate_feature_tag": frac(tag), "by_brief": frac(brief),
            "status_shifts_label_to_predicted": dict(shift), "errors": errors,
            "label_ambiguity": dict(Counter(r["ambiguity"] for r in rows)), "ambiguous_rows": len(ambiguous)}


def score() -> None:
    saved = json.loads(PREDICTIONS.read_text())  # predictions on disk before labels are opened
    rows = load_labels()
    profiles, reqs, _ = load_inputs()
    ea.PROFILES = profiles
    notes = json.loads((ROOT / "evaluation/challenge/authoring/private/design_notes.json").read_text())["profile_features"]
    report = {"benchmark": "independent challenge (50 new profiles, 5 new briefs)", "label_provenance": "INDEPENDENT_AI",
              "pairs": len({(r["brief_id"], r["profile_id"]) for r in rows}), "requirement_labels": len(rows),
              "label_status_counts": dict(Counter(r["requirement_status"] for r in rows)),
              "approaches": {}}
    for approach, data in saved.items():
        outcomes = _outcomes(data)
        metrics = ea._metrics(rows, outcomes, reqs)
        metrics["run_stats"] = ea._run_stats(outcomes)
        metrics["provider_http_requests"] = data["provider_http_requests"]
        metrics["provider_non_200"] = data["provider_non_200"]
        metrics["breakdowns"] = breakdowns(rows, outcomes, reqs, notes)
        latencies = [it["elapsed_ms"] for per in data["outcomes"].values() for it in per.values()]
        metrics["latency_median_ms"] = statistics.median(latencies)
        has_q = {b for b in reqs if any(r["brief_id"] == b and r["eligibility"] == "QUALIFIED" for r in rows)}
        defined = {b: metrics["per_brief"][b]["ndcg_at_5_judged_pool"] for b in sorted(has_q)}
        metrics["ranking_defined"] = {"briefs_with_qualified": sorted(has_q),
                                      "briefs_undefined_not_zero": sorted(set(reqs) - has_q),
                                      "ndcg_at_5_by_defined_brief": defined,
                                      "macro_ndcg_at_5": sum(defined.values()) / len(defined) if defined else None}
        report["approaches"][approach] = metrics
    (OUT / "challenge_metrics.json").write_text(json.dumps(report, indent=2) + "\n")
    print("wrote outputs/slice71/challenge_metrics.json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=["predict", "score"])
    parser.add_argument("--cache", type=Path, default=OUT / "challenge_cache")
    parser.add_argument("--approaches", nargs="+", default=["deterministic_only", "improved", "baseline"])
    args = parser.parse_args()
    if args.phase == "predict":
        asyncio.run(predict(args.cache, args.approaches))
    else:
        score()
