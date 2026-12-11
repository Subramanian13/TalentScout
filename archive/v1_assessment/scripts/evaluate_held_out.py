"""Slice 7 held-out evaluation, in two isolated phases.

predict  Runs the FROZEN configuration (baseline A, improved B, deterministic-only ablation) on the 50
         held-out candidate-brief pairs. Reads only the public split file (pairs), profiles and briefs.
         NEVER touches labels or the decryption key. Refuses to run unless the configuration manifest
         matches the code on disk.
score    Local evaluator only: decrypts the sealed labels IN MEMORY with the external key, scores the saved
         predictions and writes aggregate metrics. Labels, key and per-row truth are never written out.

Model prompts contain only profile/brief/requirement text (never labels).
"""
import argparse
import asyncio
import io
import json
import subprocess
import sys
from collections import defaultdict
from pathlib import Path
from zipfile import ZipFile

from scripts import evaluate_assessment as ea
from talentscout.assessment.engine import AssessmentEngine
from talentscout.assessment.ranking import CandidateOutcome
from talentscout.assessment.requirements import load_confirmed_requirements
from talentscout.config import Settings
from talentscout.domain.models import CandidateAssessment, CandidateProfile, ExecutionBudget
from talentscout.infrastructure.models.openai_compatible import OpenAICompatibleProvider
from talentscout.retrieval.semantic import MiniLMEncoder

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "outputs/slice7"
PREDICTIONS = OUT / "held_out_predictions.json"
KEY_PATH = Path("/private/tmp/talentscout_ai_heldout.key")
LABEL_MEMBER = "evaluation/labels/ai_adjudicated/held_out.jsonl"


def gate_check() -> None:
    gate = subprocess.run([sys.executable, "-m", "scripts.freeze_final_config", "check"], cwd=ROOT,
                          capture_output=True, text=True, check=False)
    if gate.returncode:
        raise SystemExit("Refusing to run held-out prediction: " + (gate.stderr or gate.stdout)[-300:])


async def predict(cache: Path, approaches: list[str]) -> None:
    pairs = json.loads((ROOT / "evaluation/splits/held_out.json").read_text())
    profiles = {p["id"]: CandidateProfile.model_validate(p) for p in json.loads((ROOT / "data/profiles.json").read_text())}
    by_brief = defaultdict(list)
    for pair in pairs:
        by_brief[pair["brief_id"]].append(pair["profile_id"])
    requirements = {bid: load_confirmed_requirements(bid) for bid in by_brief}
    encoder = MiniLMEncoder()
    provider = OpenAICompatibleProvider(Settings(_env_file=ROOT / ".env"))
    saved = json.loads(PREDICTIONS.read_text()) if PREDICTIONS.exists() else {}
    try:
        for approach in approaches:
            if approach in saved:
                print("already complete (not repeating paid calls):", approach)
                continue
            live = approach != "deterministic_only"
            engine = AssessmentEngine(encoder, cache / "embeddings", cache / approach,
                                      model=provider if live else None)
            budget = ExecutionBudget(max_candidates=100, max_assessments=100,
                                     max_model_calls=1000 if live else 0, max_parallel_assessments=1)
            result = {}
            before = (provider.http_requests, len(provider.request_stats))
            try:
                for bid, pids in by_brief.items():
                    outcomes = await engine.assess_pool([profiles[p] for p in sorted(pids)], requirements[bid],
                                                        budget, baseline=approach == "baseline")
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
                               "provider_latencies_ms": [r.get("latency_ms") for r in stats]}
            PREDICTIONS.write_text(json.dumps(saved) + "\n")  # persist after each approach (resumable)
            print("predicted", approach, flush=True)
    finally:
        await provider.close()


def _outcomes(saved_approach: dict) -> dict:
    out = {}
    for bid, per in saved_approach["outcomes"].items():
        out[bid] = {pid: CandidateOutcome(
            CandidateAssessment.model_validate(row["assessment"]), row["scores"],
            {k: tuple(v) for k, v in row["flags"].items()}, row["model_calls"], row["input_tokens"],
            row["output_tokens"], row["cost"], row["elapsed_ms"], False, tuple(row["failures"]))
            for pid, row in per.items()}
    return out


def score(output: Path) -> None:
    from cryptography.fernet import Fernet

    saved = json.loads(PREDICTIONS.read_text())  # predictions exist on disk BEFORE labels are opened
    bundle = Fernet(KEY_PATH.read_bytes().strip()).decrypt((ROOT / "evaluation/sealed/held_out.fernet").read_bytes())
    with ZipFile(io.BytesIO(bundle)) as archive:
        rows = [json.loads(line) for line in archive.read(LABEL_MEMBER).decode().splitlines()]
    ea.PROFILES = {p["id"]: CandidateProfile.model_validate(p) for p in json.loads((ROOT / "data/profiles.json").read_text())}
    requirements = {bid: load_confirmed_requirements(bid) for bid in sorted({r["brief_id"] for r in rows})}
    report = {"split": "held_out", "label_provenance": "AI_ADJUDICATED", "pairs": len({(r["brief_id"], r["profile_id"]) for r in rows}),
              "requirement_labels": len(rows), "approaches": {}}
    for approach, data in saved.items():
        outcomes = _outcomes(data)
        metrics = ea._metrics(rows, outcomes, requirements)
        metrics["run_stats"] = ea._run_stats(outcomes)
        metrics["provider_http_requests"] = data["provider_http_requests"]
        metrics["provider_non_200"] = data["provider_non_200"]
        report["approaches"][approach] = metrics
    # Undefined metrics stay null (e.g. B001 has no AI-qualified held-out candidate); never coerced to 0.
    output.write_text(json.dumps(report, indent=2) + "\n")
    print("wrote", output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=["predict", "score"])
    parser.add_argument("--cache", type=Path, default=OUT / "held_out_cache")
    parser.add_argument("--approaches", nargs="+", default=["deterministic_only", "improved", "baseline"])
    parser.add_argument("--output", type=Path, default=OUT / "held_out_metrics.json")
    args = parser.parse_args()
    if args.phase == "predict":
        gate_check()
        asyncio.run(predict(args.cache, args.approaches))
    else:
        score(args.output)
