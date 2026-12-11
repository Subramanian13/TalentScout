"""Slice 7.2 diagnostic evaluation of the V2 generic assessment engine.

Datasets are DIAGNOSTIC DEVELOPMENT data only: the original development split and the Slice 7.1 challenge set
(whose results were inspected). The original held-out labels are never read here. Output is not held-out performance.

  --mode deterministic   no model calls, free.
  --mode semantic        live selective adjudication; REFUSES to run unless --approved-spend-usd is given
                         (the cap the user approved for this run); aborts when the provider cost passes the cap.
"""
import argparse
import asyncio
import hashlib
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

from scripts import evaluate_assessment as ea
from scripts import evaluate_challenge as ec
from talentscout.assessment.requirements import load_confirmed_requirements
from talentscout.assessment_v2.engine import AssessmentEngineV2, config_fingerprint
from talentscout.config import Settings
from talentscout.domain.models import CandidateProfile, ExecutionBudget
from talentscout.infrastructure.models.openai_compatible import OpenAICompatibleProvider
from talentscout.retrieval.semantic import MiniLMEncoder

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "outputs/slice72"


def load_dev():
    rows = [json.loads(line) for line in (ROOT / "evaluation/labels/ai_adjudicated/development.jsonl").read_text().splitlines()]
    profiles = {p["id"]: CandidateProfile.model_validate(p) for p in json.loads((ROOT / "data/profiles.json").read_text())}
    reqs = {b: load_confirmed_requirements(b) for b in sorted({r["brief_id"] for r in rows})}
    by_brief = defaultdict(list)
    for pair in {(r["brief_id"], r["profile_id"]) for r in rows}:
        by_brief[pair[0]].append(pair[1])
    return rows, profiles, reqs, by_brief


def load_challenge():
    rows = ec.load_labels()  # diagnostic development data from Slice 7.2 onward
    profiles, reqs, by_brief = ec.load_inputs()
    return rows, profiles, reqs, by_brief


def claim_mapped(reqs):
    """Diagnostic variant: a plain skill requirement (no depth, production, ownership, duration or recency) is
    declared to ask only for familiarity, so an explicit skill listing may satisfy it (requirement attribute
    ``evidence_expectation='claim'``, normally set by requirement interpretation or recruiter confirmation)."""
    def plain(r):
        return (r.kind == "skill" and not r.required_depth and not r.production_required and not r.min_years
                and not r.recency_after and not r.ownership_required)
    return {b: [r.model_copy(update={"evidence_expectation": "claim"}) if plain(r) else r for r in rs]
            for b, rs in reqs.items()}


class DryRunModel:
    """Counts what a semantic run WOULD send; returns UNKNOWN for everything and spends nothing."""
    model_id = "gpt-5-mini"
    def __init__(self):
        self.calls, self.chars, self.reqs = 0, 0, 0
    async def complete_json(self, messages, *, max_output_tokens, timeout):
        from talentscout.infrastructure.models.openai_compatible import ModelUsage
        body = json.loads(messages[1]["content"])
        self.calls += 1
        self.chars += sum(len(m["content"]) for m in messages)
        self.reqs += len(body["requirements"])
        decisions = [{"requirement_id": r["requirement_id"], "status": "UNKNOWN"} for r in body["requirements"]]
        return {"decisions": decisions}, ModelUsage(None, None, None, 0.0, 1)


async def run(dataset: str, mode: str, cap: float | None, cache: Path, variant: str = "default"):
    rows, profiles, reqs, by_brief = load_dev() if dataset == "dev" else load_challenge()
    if variant == "claim_mapped":  # Slice 7.2 diagnostic variant; from assessment-v2.1 the default behaves the same way
        reqs = claim_mapped(reqs)
    ea.PROFILES = profiles
    encoder = MiniLMEncoder()
    live = mode in {"semantic", "dryrun"}
    provider = OpenAICompatibleProvider(Settings(_env_file=ROOT / ".env")) if mode == "semantic" else None
    model = provider or (DryRunModel() if mode == "dryrun" else None)
    engine = AssessmentEngineV2(encoder, cache / "embeddings", cache / f"{dataset}-{mode}-{variant}", model=model)
    budget = ExecutionBudget(max_candidates=100, max_assessments=100, max_model_calls=1000 if live else 0,
                             max_parallel_assessments=1 if live else 4)
    outcomes = {}
    try:
        for bid, pids in by_brief.items():
            if provider and provider.estimated_cost_usd > cap:
                sys.exit("approved spend cap reached; stopping")
            result = await engine.assess_pool([profiles[p] for p in sorted(pids)], reqs[bid], budget)
            outcomes[bid] = {o.assessment.profile_id: o for o in result}
    finally:
        engine.close()
        if provider:
            await provider.close()
    metrics = ea._metrics(rows, outcomes, reqs)
    metrics["run_stats"] = ea._run_stats(outcomes)
    conf = metrics["requirement_confusion"]
    metrics["unsupported_met"] = {"false_met": sum(conf[s]["MET"] for s in conf if s != "MET"),
                                  "predicted_met": sum(conf[s]["MET"] for s in conf)}
    elig = metrics["eligibility_confusion"]
    metrics["unsupported_qualified"] = {"predicted_qualified_not_qualified": sum(elig[s]["QUALIFIED"] for s in elig if s != "QUALIFIED"),
                                        "predicted_qualified": sum(elig[s]["QUALIFIED"] for s in elig)}
    truth = {(r["brief_id"], r["profile_id"], r["requirement_id"]): r for r in rows}
    esc = {"escalated_requirements": 0, "model_resolved": 0, "model_rejected": 0, "reference_met_not_met_by_system": 0,
           "reference_met_never_escalated": 0, "reference_met_escalated_but_unresolved": 0}
    for bid, per in outcomes.items():
        for pid, o in per.items():
            for a in o.assessment.assessments:
                fl = o.flags.get(a.requirement_id, ())
                escalated = any(f.startswith("ESCALATED_") for f in fl)
                esc["escalated_requirements"] += escalated
                esc["model_resolved"] += "MODEL_RESOLVED" in fl
                esc["model_rejected"] += any(f.startswith("MODEL_") and f != "MODEL_RESOLVED" for f in fl)
                if truth[(bid, pid, a.requirement_id)]["requirement_status"] == "MET" and a.status.value != "MET":
                    esc["reference_met_not_met_by_system"] += 1
                    esc["reference_met_never_escalated" if not escalated else "reference_met_escalated_but_unresolved"] += 1
    proposals = esc["model_resolved"] + esc["model_rejected"]
    esc["model_decision_acceptance_rate"] = round(esc["model_resolved"] / proposals, 4) if proposals else None
    metrics["escalation"] = esc
    metrics["config"] = {"fingerprint": config_fingerprint(), "dataset": dataset, "mode": mode, "claim_variant": variant,
                         "role": "diagnostic development data, not held-out"}
    if mode == "dryrun":
        in_tok = model.chars / 3.2            # conservative chars/token for JSON text
        out_tok = model.reqs * 110 + model.calls * 40
        metrics["dry_run_estimate"] = {"model_calls": model.calls, "unresolved_requirements_escalated": model.reqs,
                                       "estimated_input_tokens": int(in_tok), "estimated_output_tokens": int(out_tok),
                                       "estimated_cost_usd_gpt5mini": round(in_tok * 0.25e-6 + out_tok * 2.0e-6, 4)}
        print("DRYRUN", dataset, variant, metrics["dry_run_estimate"])
        return
    if provider:
        metrics["provider_cost_usd"] = provider.estimated_cost_usd
        metrics["provider_http_requests"] = provider.http_requests
    if dataset == "challenge":
        notes = json.loads((ROOT / "evaluation/challenge/authoring/private/design_notes.json").read_text())["profile_features"]
        metrics["breakdowns"] = ec.breakdowns(rows, outcomes, reqs, notes)
    errors = []
    truth = {(r["brief_id"], r["profile_id"], r["requirement_id"]): r for r in rows}
    for bid, per in outcomes.items():
        for pid, o in per.items():
            for a in o.assessment.assessments:
                t = truth[(bid, pid, a.requirement_id)]
                if a.status.value != t["requirement_status"]:
                    errors.append({"brief": bid, "profile": pid, "requirement": a.requirement_id,
                                   "label": t["requirement_status"], "predicted": a.status.value,
                                   "ambiguity": t.get("ambiguity", "n/a"), "flags": list(o.flags.get(a.requirement_id, ())),
                                   "evidence": [e.exact_text[:160] for e in a.evidence]})
    metrics["error_rows"] = errors
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"v2_{dataset}_{mode}_{variant}.json"
    path.write_text(json.dumps(metrics, indent=2) + "\n")
    saved = {bid: {pid: {"assessment": o.assessment.model_dump(mode="json"), "scores": o.requirement_scores,
                         "flags": {k: list(v) for k, v in o.flags.items()}, "model_calls": o.model_calls,
                         "input_tokens": o.input_tokens, "output_tokens": o.output_tokens, "cost": o.estimated_cost_usd,
                         "elapsed_ms": o.elapsed_ms, "failures": list(o.failures)} for pid, o in per.items()}
             for bid, per in outcomes.items()}
    (OUT / f"v2_{dataset}_{mode}_{variant}_predictions.json").write_text(json.dumps(saved) + "\n")
    print(dataset, mode, variant, {k: (round(v, 4) if isinstance(v, float) else v) for k, v in metrics.items()
                          if k in ("requirement_accuracy", "macro_f1", "eligibility_accuracy", "qualified_precision",
                                   "qualified_recall", "model_calls", "estimated_cost_usd", "latency_median_ms",
                                   "unsupported_met", "unsupported_qualified")})
    print("checksum", hashlib.sha256(path.read_bytes()).hexdigest()[:12], Counter(e["label"] + ">" + e["predicted"] for e in errors))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", choices=["dev", "challenge"], required=True)
    parser.add_argument("--mode", choices=["deterministic", "semantic", "dryrun"], default="deterministic")
    parser.add_argument("--variant", choices=["default", "strict", "claim_mapped"], default="default")
    parser.add_argument("--approved-spend-usd", type=float, default=None)
    parser.add_argument("--cache", type=Path, default=OUT / "cache")
    args = parser.parse_args()
    if args.mode == "semantic" and not args.approved_spend_usd:
        sys.exit("semantic mode makes paid model calls; pass --approved-spend-usd only after explicit user approval")
    asyncio.run(run(args.dataset, args.mode, args.approved_spend_usd, args.cache, args.variant))
