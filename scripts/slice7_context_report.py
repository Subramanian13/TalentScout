"""Slice 7: model-context efficiency from MEASURED provider-reported tokens (dev live outcomes)."""
import json
import statistics
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "outputs/slice7"


def summarise(dump: dict, approach: str) -> dict:
    rows = [(bid, pid, row) for bid, per in dump[approach].items() for pid, row in per.items()]
    calls = sum(r["model_calls"] for _, _, r in rows)
    in_tok = sum(r["input_tokens"] or 0 for _, _, r in rows)
    out_tok = sum(r["output_tokens"] or 0 for _, _, r in rows)
    per_call_in = [r["input_tokens"] / r["model_calls"] for _, _, r in rows if r["model_calls"] and r["input_tokens"]]
    reqs = sum(len(r["assessment"]["assessments"]) for _, _, r in rows)
    per_brief = {}
    for bid, per in dump[approach].items():
        per_brief[bid] = {"candidates": len(per), "model_calls": sum(r["model_calls"] for r in per.values()),
                          "input_tokens": sum(r["input_tokens"] or 0 for r in per.values()),
                          "cost_usd": round(sum(r["cost"] or 0 for r in per.values()), 5)}
    return {"candidates": len(rows), "requirements": reqs, "model_calls": calls,
            "candidates_needing_model": sum(r["model_calls"] > 0 for _, _, r in rows),
            "model_calls_avoided_vs_one_call_per_candidate": len(rows) - sum(r["model_calls"] > 0 for _, _, r in rows),
            "input_tokens": in_tok, "output_tokens": out_tok,
            "avg_input_tokens_per_call": statistics.mean(per_call_in) if per_call_in else None,
            "max_input_tokens_per_call": max(per_call_in) if per_call_in else None,
            "input_tokens_per_requirement": in_tok / reqs, "total_tokens_per_requirement": (in_tok + out_tok) / reqs,
            "total_tokens_per_candidate": (in_tok + out_tok) / len(rows), "per_brief_pool_of_20": per_brief}


def main():
    dump = json.loads((OUT / "dev_live_outcomes.json").read_text())
    report = {"source": "outputs/slice7/dev_live_outcomes.json (provider-reported usage, development split)",
              "baseline_full_profile_context": summarise(dump, "baseline"),
              "improved_evidence_only_context": summarise(dump, "improved"),
              "bounds": {"max_context_chars_per_call": 6000, "max_evidence_segments_per_call": 24,
                         "requirements_per_call": 8, "corpus_ever_sent": False},
              "scaling_note": ("Per-call context is bounded by construction (<=6000 chars; <=24 evidence segments) "
                               "and independent of corpus size. Model calls scale with candidates ASSESSED, which the "
                               "execution budget caps (max_assessments, max_model_calls), not with the database size. "
                               "Retrieval (ANN, sub-linear) selects the pool; deterministic scoring screens it.")}
    base, imp = report["baseline_full_profile_context"], report["improved_evidence_only_context"]
    report["comparison"] = {"input_token_ratio_improved_over_baseline": imp["input_tokens"] / base["input_tokens"],
                            "total_token_ratio": (imp["input_tokens"] + imp["output_tokens"]) /
                                                 (base["input_tokens"] + base["output_tokens"])}
    (OUT / "context_efficiency.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({k: report[k] for k in ("comparison",)}, indent=1))
    for name in ("baseline_full_profile_context", "improved_evidence_only_context"):
        r = report[name]
        print(name, {k: (round(v, 1) if isinstance(v, float) else v) for k, v in r.items() if k != "per_brief_pool_of_20"})


if __name__ == "__main__":
    main()
