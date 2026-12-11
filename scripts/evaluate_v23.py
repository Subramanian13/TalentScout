"""Slice 7.4 diagnostic evaluation of V2.3 on the (now diagnostic, not held-out) 152-pair validation set.

Configurations (identical pairs; the saved frozen V2.2 predictions are reused, never regenerated):
  V22      frozen V2.2 semantic (outputs/slice73/validation_predictions.json, config E) and deterministic (config D)
  V23D_M1  V2.3 deterministic, ORIGINAL requirement mapping       (isolates assessment corrections)
  V23D_M2  V2.3 deterministic, CORRECTED requirement mapping      (adds the mapping correction)
  V23S     V2.3 semantic without verification (live)
  V23SV    V2.3 semantic with bounded qualification verification (live)
Commands:  det | sem [--verify] --spend-cap-usd X | report
Results are diagnostic development data: nothing here is a generalisation claim."""
import argparse
import asyncio
import json
import statistics
import sys
from collections import Counter
from pathlib import Path

from scripts import evaluate_assessment as ea
from scripts import evaluate_validation as ev
from scripts.evaluate_challenge import to_requirement
from scripts.validation_mapping import to_requirement_v2
from talentscout.assessment_v2.engine import AssessmentEngineV2
from talentscout.assessment_v2.verification import VerificationConfig
from talentscout.config import Settings
from talentscout.domain.models import ExecutionBudget
from talentscout.infrastructure.models.openai_compatible import OpenAICompatibleProvider
from talentscout.retrieval.semantic import MiniLMEncoder

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "outputs/slice74" if ev.VALSET == "validation" else ev.OUT
PRED = OUT / "diagnostic_predictions.json"
LEDGER = OUT / "diagnostic_spend.json"
BRIEFS = ev.PKG / "briefs.json"


def inputs(mapping: str):
    profiles = {p["id"]: ev.CandidateProfile.model_validate(p) for p in json.loads((ev.PKG / "profiles.json").read_text())}
    briefs = {b["id"]: b for b in json.loads(BRIEFS.read_text())}
    conv = to_requirement_v2 if mapping == "m2" else to_requirement
    # authors may write `since` as an integer year; the frozen converters expect a string
    reqs = {bid: [conv({**r, "since": None if r["since"] is None else str(r["since"])}) for r in b["requirements"]]
            for bid, b in briefs.items()}
    by_brief: dict[str, list[str]] = {}
    for pair in json.loads((ev.PKG / "pairs.json").read_text()):
        by_brief.setdefault(pair["brief_id"], []).append(pair["profile_id"])
    return profiles, reqs, by_brief


def ledger() -> dict:
    return json.loads(LEDGER.read_text()) if LEDGER.exists() else {"spent_usd": 0.0, "by_config": {}}


async def run(cid: str, mapping: str, live: bool, verify: bool, cap: float, cache: Path) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    profiles, reqs, by_brief = inputs(mapping)
    saved = json.loads(PRED.read_text()) if PRED.exists() else {}
    entry = saved.setdefault(cid, {"complete": False, "briefs": {}, "cost_usd": 0.0, "mapping": mapping, "live": live, "verify": verify})
    if entry["complete"]:
        print("already complete", cid)
        return
    provider = OpenAICompatibleProvider(Settings(_env_file=ROOT / ".env")) if live else None
    book = ledger()
    engine = AssessmentEngineV2(MiniLMEncoder(), cache / "emb", cache / cid, model=provider,
                                verification=VerificationConfig() if verify else None)
    budget = ExecutionBudget(max_candidates=100, max_assessments=100, max_model_calls=1000 if live else 0,
                             max_parallel_assessments=1 if live else 4)
    try:
        for bid, pids in by_brief.items():
            if bid in entry["briefs"]:
                continue
            if live and book["spent_usd"] + 0.03 > cap:
                print(f"SPEND CAP: stopping {cid} before {bid}")
                return
            before = provider.estimated_cost_usd if live else 0.0
            pool = [profiles[p] for p in sorted(pids)]
            outs = await engine.assess_pool(pool, reqs[bid], budget)
            if verify:
                # the pre-verification outcomes are the semantic-without-verification ablation (same calls, one payment)
                pre = saved.setdefault("V23S", {"complete": False, "briefs": {}, "cost_usd": 0.0, "mapping": mapping, "live": live,
                                               "verify": False, "derived_from": cid})
                pre["briefs"][bid] = {o.assessment.profile_id: ev.serialise(o) for o in outs}
                pre["cost_usd"] += provider.estimated_cost_usd - before
                outs, records, vb = await engine.verify_pool(pool, reqs[bid], outs)
                entry.setdefault("verification", {})[bid] = {
                    "records": [r.__dict__ for r in records],
                    "calls": vb.calls if vb else 0, "input_tokens": vb.input_tokens if vb else 0,
                    "output_tokens": vb.output_tokens if vb else 0, "cost_usd": vb.cost_usd if vb else 0.0}
            spent = (provider.estimated_cost_usd - before) if live else 0.0
            entry["briefs"][bid] = {o.assessment.profile_id: ev.serialise(o) for o in outs}
            entry["cost_usd"] += spent
            book["spent_usd"] += spent
            book["by_config"][cid] = entry["cost_usd"]
            LEDGER.write_text(json.dumps(book, indent=1) + "\n")
            PRED.write_text(json.dumps(saved) + "\n")
        entry["complete"] = len(entry["briefs"]) == len(by_brief)
        if verify and "V23S" in saved:
            saved["V23S"]["complete"] = entry["complete"]
        PRED.write_text(json.dumps(saved) + "\n")
        print(cid, "complete", f"cost {entry['cost_usd']:.4f}", f"ledger {book['spent_usd']:.4f}")
    finally:
        engine.close()
        if provider:
            await provider.close()


def v22_entries() -> dict:
    saved = json.loads((ROOT / "outputs/slice73/validation_predictions.json").read_text())
    return {"V22D": saved["D"], "V22S": saved["E"]}


def metrics(entry: dict, rows, reqs, label: str) -> dict:
    outcomes = ev.rebuild(entry)
    m = ea._metrics(rows, outcomes, reqs)
    m["run_stats"] = ea._run_stats(outcomes)
    m.update(ev.extras(rows, outcomes, reqs, entry))
    truth = {(r["brief_id"], r["profile_id"], r["requirement_id"]): r for r in rows}
    q_pred = q_true = q_correct = 0
    by_kind: dict[str, Counter] = {}
    exp = Counter()
    for bid, per in outcomes.items():
        kind = {r.id: r.kind for r in reqs[bid]}
        for pid, o in per.items():
            first = truth[(bid, pid, o.assessment.assessments[0].requirement_id)]["eligibility"]
            pred = o.assessment.eligibility.value
            q_pred += pred == "QUALIFIED"
            q_true += first == "QUALIFIED"
            q_correct += pred == "QUALIFIED" and first == "QUALIFIED"
            for a in o.assessment.assessments:
                t = truth[(bid, pid, a.requirement_id)]["requirement_status"]
                k = kind[a.requirement_id]
                by_kind.setdefault(k, Counter())["rows"] += 1
                by_kind[k]["correct"] += a.status.value == t
                by_kind[k]["met_recovered"] += a.status.value == "MET" and t == "MET"
                by_kind[k]["ref_met"] += t == "MET"
                by_kind[k]["unsupported_met"] += a.status.value == "MET" and t != "MET"
                if k == "experience":
                    exp[(t, a.status.value)] += 1
    m["qualified"] = {"reference_qualified": q_true, "predicted_qualified": q_pred, "correctly_qualified": q_correct,
                      "unsupported_qualified": q_pred - q_correct,
                      "precision": q_correct / q_pred if q_pred else None, "recall": q_correct / q_true if q_true else None}
    m["by_kind"] = {k: {**dict(v), "accuracy": round(v["correct"] / v["rows"], 4)} for k, v in by_kind.items()}
    m["domain_duration_confusion"] = {f"{a}->{b}": n for (a, b), n in sorted(exp.items())}
    lat = [r["elapsed_ms"] for per in entry["briefs"].values() for r in per.values()]
    m["latency_median_ms"], m["latency_p95_ms"] = statistics.median(lat), sorted(lat)[int(0.95 * (len(lat) - 1))]
    m["provider_cost_usd"] = entry.get("cost_usd", 0.0)
    m["verification"] = verification_summary(entry)
    m["label"] = label
    return m


def verification_summary(entry: dict) -> dict | None:
    v = entry.get("verification")
    if not v:
        return None
    recs = [r for b, x in v.items() if b in entry["briefs"] for r in x["records"]]
    return {"candidates_selected": len(recs), "requirements_proposed": sum(len(r["proposed"]) for r in recs),
            "accepted": sum(len(r["accepted"]) for r in recs), "rejected": sum(len(r["rejected"]) for r in recs),
            "rejection_reasons": dict(Counter(x for r in recs for x in r["rejected"].values())),
            "skipped": dict(Counter(r["skipped"] for r in recs if r["skipped"])),
            "calls": sum(x["calls"] for b, x in v.items() if b in entry["briefs"]),
            "input_tokens": sum(x["input_tokens"] for b, x in v.items() if b in entry["briefs"]),
            "output_tokens": sum(x["output_tokens"] for b, x in v.items() if b in entry["briefs"]),
            "cost_usd": round(sum(x["cost_usd"] for b, x in v.items() if b in entry["briefs"]), 5)}


def per_candidate(entries: dict, rows, reqs) -> list[dict]:
    truth = {(r["brief_id"], r["profile_id"], r["requirement_id"]): r for r in rows}
    cls = {(b, r.id): r.classification.value for b, rs in reqs.items() for r in rs}
    qual = sorted({(r["brief_id"], r["profile_id"]) for r in rows if r["eligibility"] == "QUALIFIED"})
    out = []
    for bid, pid in qual:
        rec = {"brief": bid, "profile": pid}
        for cid, entry in entries.items():
            ass = entry["briefs"][bid][pid]["assessment"]["assessments"]
            mand = [a for a in ass if cls[(bid, a["requirement_id"])] == "MANDATORY"]
            rec[cid] = {"mandatory_met": sum(a["status"] == "MET" for a in mand), "mandatory": len(mand),
                        "eligibility": entry["briefs"][bid][pid]["assessment"]["eligibility"],
                        "blocking": [a["requirement_id"] for a in mand if a["status"] != "MET"],
                        "ambiguity_of_blocking": [truth[(bid, pid, a["requirement_id"])]["ambiguity"] for a in mand if a["status"] != "MET"]}
        out.append(rec)
    return out


def posthoc_location() -> None:
    """POST-HOC (not independent evidence): overlay location rows of the corrected geo module (deterministic, free) onto the
    frozen V2.3 live predictions. Only location rows change; every other row and every model call is the frozen run's."""
    saved = json.loads(PRED.read_text())
    frozen, det = saved["V23SV"], saved["V231D"]
    new = json.loads(json.dumps(frozen))
    new.update(derived_from="V23SV", posthoc="location rows replaced by the corrected deterministic geo module", complete=True)
    _, reqs, _ = inputs("m2")
    kinds = {(b, r.id): r.kind for b, rs in reqs.items() for r in rs}
    changed = 0
    for bid, per in new["briefs"].items():
        for pid, out in per.items():
            fresh = {a["requirement_id"]: a for a in det["briefs"][bid][pid]["assessment"]["assessments"]}
            for i, a in enumerate(out["assessment"]["assessments"]):
                if kinds[(bid, a["requirement_id"])] == "location" and a["status"] != fresh[a["requirement_id"]]["status"]:
                    out["assessment"]["assessments"][i] = fresh[a["requirement_id"]]
                    out["flags"][a["requirement_id"]] = det["briefs"][bid][pid]["flags"].get(a["requirement_id"], [])
                    changed += 1
            out["assessment"]["eligibility"] = _eligibility(out["assessment"]["assessments"])
    saved["V231SV_POSTHOC_LOCATION"] = new
    PRED.write_text(json.dumps(saved) + "\n")
    print("location rows changed:", changed)


def _eligibility(assessments: list[dict]) -> str:
    mand = [a["status"] for a in assessments if a["classification"] == "MANDATORY"]
    return "EXCLUDED" if "NOT_MET" in mand else "PROVISIONAL" if "UNKNOWN" in mand else "QUALIFIED"


def report() -> None:
    rows = ev.load_labels()
    saved = json.loads(PRED.read_text()) if PRED.exists() else {}
    entries = {**(v22_entries() if ev.VALSET == "validation" else {}), **{k: v for k, v in saved.items() if v["complete"] or v["briefs"]}}
    # the paid configurations may cover only part of the set (spend cap): compare every configuration on the briefs
    # that ALL of them cover, so no comparison mixes different pairs
    common = set.intersection(*[set(e["briefs"]) for e in entries.values()])
    full = len(next(iter(entries.values()))["briefs"])
    entries = {k: {**e, "briefs": {b: v for b, v in e["briefs"].items() if b in common},
                   **({"cost_note": "cost recorded for the whole configuration, not per brief"} if len(e["briefs"]) != len(common) else {})}
               for k, e in entries.items()}
    rows = [r for r in rows if r["brief_id"] in common]
    profiles, reqs, _ = inputs("m1")
    ea.PROFILES = profiles
    _, reqs_m2, _ = inputs("m2")
    out = {"status": "DIAGNOSTIC development data (not held-out); labels are AI-generated reference annotations",
           "briefs_compared": sorted(common), "briefs_in_full_set": full,
           "pairs": len({(r["brief_id"], r["profile_id"]) for r in rows}), "configurations": {}}
    for cid, entry in entries.items():
        out["configurations"][cid] = metrics(entry, rows, reqs_m2 if entry.get("mapping") == "m2" else reqs, cid)
    out["per_candidate_reference_qualified"] = per_candidate(entries, rows, reqs)
    (OUT / "diagnostic_metrics.json").write_text(json.dumps(out, indent=2) + "\n")
    for cid, m in out["configurations"].items():
        q = m["qualified"]
        print(f"{cid:8s} acc {m['requirement_accuracy']:.3f} f1 {m['macro_f1']:.3f} qual correct {q['correctly_qualified']}/{q['reference_qualified']}"
              f" predicted {q['predicted_qualified']} unsupported {q['unsupported_qualified']} unsupMET {m['unsupported_met']['count']}/{m['unsupported_met']['of_predicted_met']}"
              f" falseUNK {m['false_unknown_reference_met']} exp-acc {m['by_kind']['experience']['accuracy']} calls {m['model_calls']} cost {m['provider_cost_usd']:.4f}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("phase", choices=["det", "sem", "report", "posthoc"])
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--mapping", default="m2")
    ap.add_argument("--spend-cap-usd", type=float, default=0.0)
    ap.add_argument("--cache", type=Path, default=OUT / "cache")
    a = ap.parse_args()
    if a.phase == "det":
        asyncio.run(run("V23D_M1", "m1", False, False, 0.0, a.cache))
        asyncio.run(run("V23D_M2", "m2", False, False, 0.0, a.cache))
    elif a.phase == "sem":
        if a.spend_cap_usd <= 0:
            sys.exit("semantic diagnostics need an explicit --spend-cap-usd")
        asyncio.run(run("V23SV" if a.verify else "V23S", a.mapping, True, a.verify, a.spend_cap_usd, a.cache))
    elif a.phase == "posthoc":
        posthoc_location()
    else:
        report()
