"""Slice 7.3: final independent validation of five configurations on IDENTICAL candidate-brief pairs.

  A  LLM-only baseline (V1 engine, baseline=True)            B  historical V1 improved (selective LLM)
  C  historical V1 deterministic                              D  final V2.2 deterministic
  E  final V2.2 semantic (selective LLM adjudication)

predict  label-free: refuses unless (1) both runtime freezes verify, (2) the validation labels are frozen, (3) the package is
         the frozen one. Enforces a cumulative spend cap across configurations through a ledger file; free configurations run
         first, then E, B, A (priority order from the approval). A configuration that cannot complete inside the cap is reported
         as omitted/partial, never silently dropped. Resumable per brief.
score    decrypts the sealed labels in memory (key outside the repository), verifies the frozen checksum, writes aggregates.
No tuning follows the results of this script.
"""
import argparse
import asyncio
import hashlib
import json
import os
import statistics
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

from cryptography.fernet import Fernet

from scripts import evaluate_assessment as ea
from scripts.evaluate_challenge import to_requirement
from talentscout.assessment.engine import AssessmentEngine
from talentscout.assessment_v2.engine import AssessmentEngineV2
from talentscout.config import Settings
from talentscout.domain.models import CandidateProfile, ExecutionBudget
from talentscout.infrastructure.models.openai_compatible import OpenAICompatibleProvider
from talentscout.retrieval.semantic import MiniLMEncoder

ROOT = Path(__file__).resolve().parents[1]
VALSET = os.environ.get("TALENTSCOUT_VALSET", "validation")
PKG = ROOT / f"evaluation/{VALSET}/annotation_package"
FREEZE = ROOT / f"evaluation/{VALSET}/FREEZE.json"
SEALED = ROOT / f"evaluation/{VALSET}/sealed/{VALSET}_labels.fernet"
KEY = Path.home() / f".talentscout/keys/{VALSET}_labels_v1.key"
OUT = ROOT / ("outputs/slice73" if VALSET == "validation" else f"outputs/slice74/{VALSET}")
PREDICTIONS = OUT / "validation_predictions.json"
LEDGER = OUT / "spend_ledger.json"
NOTES = ROOT / f"evaluation/{VALSET}/authoring/private/design_notes.json"
CONFIGS = {"A": ("v1", True), "B": ("v1", False), "C": ("v1", False), "D": ("v2", False), "E": ("v2", False)}
LIVE = {"A", "B", "E"}
PRIORITY = ["C", "D", "E", "B", "A"]
NAMES = {"A": "LLM-only baseline", "B": "V1 improved", "C": "V1 deterministic", "D": "V2.2 deterministic", "E": "V2.2 semantic"}


def gate() -> None:
    for module in ("scripts.freeze_final_config", "scripts.freeze_v2_config"):
        done = subprocess.run([sys.executable, "-m", module, "check"], cwd=ROOT, capture_output=True, text=True, check=False)
        if done.returncode:
            sys.exit(f"Refusing to predict: {module} check failed: {(done.stderr or done.stdout)[-300:]}")
    if not (FREEZE.exists() and SEALED.exists()):
        sys.exit("validation labels are not frozen; refusing to generate predictions")
    freeze = json.loads(FREEZE.read_text())
    if freeze["package_dataset_checksum_sha256"] != json.loads((PKG / "MANIFEST.json").read_text())["dataset_checksum_sha256"]:
        sys.exit("package changed since the labels were frozen")


def load_inputs():
    profiles = {p["id"]: CandidateProfile.model_validate(p) for p in json.loads((PKG / "profiles.json").read_text())}
    briefs = {b["id"]: b for b in json.loads((PKG / "briefs.json").read_text())}
    reqs = {bid: [to_requirement(r) for r in b["requirements"]] for bid, b in briefs.items()}
    by_brief = defaultdict(list)
    for pair in json.loads((PKG / "pairs.json").read_text()):
        by_brief[pair["brief_id"]].append(pair["profile_id"])
    return profiles, reqs, dict(sorted(by_brief.items()))


def ledger() -> dict:
    return json.loads(LEDGER.read_text()) if LEDGER.exists() else {"spent_usd": 0.0, "by_config": {}}


def serialise(o) -> dict:
    return {"assessment": o.assessment.model_dump(mode="json"), "scores": o.requirement_scores,
            "flags": {k: list(v) for k, v in o.flags.items()}, "model_calls": o.model_calls,
            "input_tokens": o.input_tokens, "output_tokens": o.output_tokens, "cost": o.estimated_cost_usd,
            "elapsed_ms": o.elapsed_ms, "failures": list(o.failures)}


async def predict(cache: Path, configs: list[str], cap: float) -> None:
    gate()
    OUT.mkdir(parents=True, exist_ok=True)
    profiles, reqs, by_brief = load_inputs()
    encoder = MiniLMEncoder()
    provider = OpenAICompatibleProvider(Settings(_env_file=ROOT / ".env"))
    saved = json.loads(PREDICTIONS.read_text()) if PREDICTIONS.exists() else {}
    book = ledger()
    try:
        for cid in [c for c in PRIORITY if c in configs]:
            entry = saved.setdefault(cid, {"name": NAMES[cid], "complete": False, "briefs": {}, "cost_usd": 0.0, "http_requests": 0})
            if entry["complete"]:
                print("already complete:", cid)
                continue
            engine_kind, baseline = CONFIGS[cid]
            live = cid in LIVE
            model = provider if live else None
            klass = AssessmentEngineV2 if engine_kind == "v2" else AssessmentEngine
            engine = klass(encoder, cache / "embeddings", cache / cid, model=model)
            budget = ExecutionBudget(max_candidates=100, max_assessments=100, max_model_calls=1000 if live else 0,
                                     max_parallel_assessments=1 if live else 4)
            stopped = False
            try:
                for bid, pids in by_brief.items():
                    if bid in entry["briefs"]:
                        continue
                    if live:
                        done = list(entry["briefs"].values())
                        avg = (entry["cost_usd"] / len(done)) if done else 0.02
                        if book["spent_usd"] + avg * 1.4 > cap:
                            print(f"SPEND CAP: stopping {cid} before {bid} (spent {book['spent_usd']:.4f}, cap {cap})")
                            stopped = True
                            break
                    before = (provider.estimated_cost_usd, provider.http_requests)
                    kwargs = {"baseline": True} if baseline else {}
                    outs = await engine.assess_pool([profiles[p] for p in sorted(pids)], reqs[bid], budget, **kwargs)
                    spent = provider.estimated_cost_usd - before[0] if live else 0.0
                    entry["briefs"][bid] = {o.assessment.profile_id: serialise(o) for o in outs}
                    entry["cost_usd"] += spent
                    entry["http_requests"] += provider.http_requests - before[1] if live else 0
                    book["spent_usd"] += spent
                    book["by_config"][cid] = entry["cost_usd"]
                    LEDGER.write_text(json.dumps(book, indent=1) + "\n")
                    PREDICTIONS.write_text(json.dumps(saved) + "\n")
            finally:
                engine.close()
            entry["complete"] = not stopped and len(entry["briefs"]) == len(by_brief)
            PREDICTIONS.write_text(json.dumps(saved) + "\n")
            print(cid, NAMES[cid], "complete" if entry["complete"] else "INCOMPLETE", f"cost {entry['cost_usd']:.4f}",
                  f"ledger {book['spent_usd']:.4f}", flush=True)
    finally:
        await provider.close()


def load_labels() -> list[dict]:
    freeze = json.loads(FREEZE.read_text())
    plain = Fernet(KEY.read_bytes().strip()).decrypt(SEALED.read_bytes())
    if hashlib.sha256(plain).hexdigest() != freeze["labels_plaintext_sha256"]:
        sys.exit("label checksum differs from the frozen checksum; refusing to score")
    return [json.loads(line) for line in plain.decode().splitlines()]


def rebuild(entry: dict):
    from talentscout.assessment.ranking import CandidateOutcome
    from talentscout.domain.models import CandidateAssessment
    out = {}
    for bid, per in entry["briefs"].items():
        out[bid] = {pid: CandidateOutcome(CandidateAssessment.model_validate(r["assessment"]), r["scores"],
                                          {k: tuple(v) for k, v in r["flags"].items()}, r["model_calls"], r["input_tokens"],
                                          r["output_tokens"], r["cost"], r["elapsed_ms"], False, tuple(r["failures"]))
                    for pid, r in per.items()}
    return out


def extras(rows, outcomes, reqs_by_brief, entry) -> dict:
    truth = {(r["brief_id"], r["profile_id"], r["requirement_id"]): r for r in rows}
    classification = {(b, r.id): r.classification.value for b, rs in reqs_by_brief.items() for r in rs}
    false_unknown = false_unknown_not_met = unsupported_met = predicted_met = mandatory_hard = 0
    escalated = resolved = rejected = ref_met_missed = ref_met_never_escalated = 0
    per_brief = defaultdict(lambda: Counter())
    for bid, per in outcomes.items():
        for pid, o in per.items():
            for a in o.assessment.assessments:
                t = truth[(bid, pid, a.requirement_id)]["requirement_status"]
                fl = o.flags.get(a.requirement_id, ())
                esc = any(f.startswith("ESCALATED_") for f in fl)
                escalated += esc
                resolved += "MODEL_RESOLVED" in fl
                rejected += any(f.startswith("MODEL_") and f != "MODEL_RESOLVED" for f in fl)
                if a.status.value == "MET":
                    predicted_met += 1
                    per_brief[bid]["predicted_met"] += 1
                    if t != "MET":
                        unsupported_met += 1
                        per_brief[bid]["unsupported_met"] += 1
                        if classification[(bid, a.requirement_id)] == "MANDATORY" and t == "NOT_MET":
                            mandatory_hard += 1
                if t == "MET" and a.status.value == "UNKNOWN":
                    false_unknown += 1
                    per_brief[bid]["false_unknown"] += 1
                if t == "NOT_MET" and a.status.value == "UNKNOWN":
                    false_unknown_not_met += 1
                if t == "MET" and a.status.value != "MET":
                    ref_met_missed += 1
                    ref_met_never_escalated += not esc
    return {"false_unknown_reference_met": false_unknown, "false_unknown_reference_not_met": false_unknown_not_met,
            "unsupported_met": {"count": unsupported_met, "of_predicted_met": predicted_met},
            "mandatory_hard_violations_met_where_reference_not_met": mandatory_hard,
            "escalation": {"escalated_requirements": escalated, "model_resolved": resolved, "model_rejected": rejected,
                           "model_acceptance_rate": round(resolved / (resolved + rejected), 4) if resolved + rejected else None,
                           "reference_met_not_met_by_system": ref_met_missed, "of_which_never_escalated": ref_met_never_escalated},
            "per_brief_counts": {b: dict(c) for b, c in sorted(per_brief.items())}}


def score() -> None:
    saved = json.loads(PREDICTIONS.read_text())
    rows = load_labels()
    profiles, reqs, by_brief = load_inputs()
    ea.PROFILES = profiles
    notes = json.loads(NOTES.read_text())["profile_features"] if NOTES.exists() else {}
    from scripts.evaluate_challenge import breakdowns
    pairs = len({(r["brief_id"], r["profile_id"]) for r in rows})
    report = {"benchmark": "independent fresh validation (Slice 7.3)", "label_provenance": "AI-generated reference annotations (not human ground truth)",
              "pairs": pairs, "requirement_labels": len(rows), "briefs": len(by_brief),
              "reference_qualified": sum(1 for p in {(r["brief_id"], r["profile_id"]): r["eligibility"] for r in rows}.values() if p == "QUALIFIED"),
              "label_status_counts": dict(Counter(r["requirement_status"] for r in rows)),
              "configurations": {}, "omitted_or_partial": {}}
    for cid in PRIORITY:
        entry = saved.get(cid)
        if not entry or not entry["complete"]:
            report["omitted_or_partial"][cid] = {"name": NAMES[cid], "briefs_completed": list((entry or {}).get("briefs", {})),
                                                 "reason": "not run" if not entry else "spend cap reached before completion"}
            continue
        outcomes = rebuild(entry)
        metrics = ea._metrics(rows, outcomes, reqs)
        metrics["run_stats"] = ea._run_stats(outcomes)
        metrics["provider_cost_usd"] = entry["cost_usd"]
        metrics["provider_http_requests"] = entry["http_requests"]
        metrics.update(extras(rows, outcomes, reqs, entry))
        metrics["breakdowns"] = breakdowns(rows, outcomes, reqs, notes)
        truth = {(r["brief_id"], r["profile_id"], r["requirement_id"]): r for r in rows}
        pb = {}
        for bid, per in outcomes.items():
            hit = tot = eh = en = 0
            for pid, o in per.items():
                tot += len(o.assessment.assessments)
                hit += sum(a.status.value == truth[(bid, pid, a.requirement_id)]["requirement_status"] for a in o.assessment.assessments)
                en += 1
                eh += o.assessment.eligibility.value == truth[(bid, pid, o.assessment.assessments[0].requirement_id)]["eligibility"]
            pb[bid] = {"requirement_accuracy": round(hit / tot, 4), "eligibility_accuracy": round(eh / en, 4),
                       "reference_qualified": sum(1 for (b, _p), e in {(r["brief_id"], r["profile_id"]): r["eligibility"] for r in rows}.items()
                                                  if b == bid and e == "QUALIFIED")}
        metrics["per_brief_accuracy"] = pb
        lat = [r["elapsed_ms"] for per in entry["briefs"].values() for r in per.values()]
        metrics["latency_median_ms"], metrics["latency_p95_ms"] = statistics.median(lat), sorted(lat)[int(0.95 * (len(lat) - 1))]
        has_q = sorted({r["brief_id"] for r in rows if r["eligibility"] == "QUALIFIED"})
        metrics["ranking_defined_for_briefs"] = has_q
        metrics["ranking_undefined_for_briefs"] = sorted(set(by_brief) - set(has_q))
        report["configurations"][cid] = {"name": NAMES[cid], **metrics}
    (OUT / "validation_metrics.json").write_text(json.dumps(report, indent=2) + "\n")
    print("wrote", (OUT / "validation_metrics.json").relative_to(ROOT))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=["predict", "score"])
    parser.add_argument("--cache", type=Path, default=OUT / "cache")
    parser.add_argument("--configs", nargs="+", default=PRIORITY)
    parser.add_argument("--spend-cap-usd", type=float, default=0.70)
    args = parser.parse_args()
    asyncio.run(predict(args.cache, args.configs, args.spend_cap_usd)) if args.phase == "predict" else score()
