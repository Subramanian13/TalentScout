"""Label-free summary of the saved held-out predictions (usage, latency, evidence validity, status mix).
Reads NO labels and NO key: safe to run while the sealed labels remain unavailable."""
import json
import statistics
from collections import Counter
from pathlib import Path

from scripts.evaluate_assessment import percentile
from talentscout.domain.models import CandidateProfile, EvidenceReference, validate_evidence

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "outputs/slice7"


def main():
    saved = json.loads((OUT / "held_out_predictions.json").read_text())
    profiles = {p["id"]: CandidateProfile.model_validate(p) for p in json.loads((ROOT / "data/profiles.json").read_text())}
    report = {"note": "label-free; sealed held-out labels were NOT opened for this summary", "approaches": {}}
    for approach, data in saved.items():
        rows = [(bid, pid, r) for bid, per in data["outcomes"].items() for pid, r in per.items()]
        evidence = valid = mandatory_met_no_evidence = 0
        status = Counter()
        for _, pid, r in rows:
            for a in r["assessment"]["assessments"]:
                status[a["status"]] += 1
                if a["classification"] == "MANDATORY" and a["status"] == "MET" and not a["evidence"]:
                    mandatory_met_no_evidence += 1
                for e in a["evidence"]:
                    evidence += 1
                    ref = EvidenceReference.model_validate(e)
                    valid += ((ref.exact_text == str(profiles[pid].years_experience))
                              if ref.field_path == "years_experience" else validate_evidence(profiles[pid], ref))
        latencies = [r["elapsed_ms"] for _, _, r in rows]
        fails = Counter(f for _, _, r in rows for f in r["failures"])
        cost = sum(r["cost"] or 0 for _, _, r in rows)
        report["approaches"][approach] = {
            "candidates": len(rows), "model_calls": sum(r["model_calls"] for _, _, r in rows),
            "input_tokens": sum(r["input_tokens"] or 0 for _, _, r in rows),
            "output_tokens": sum(r["output_tokens"] or 0 for _, _, r in rows), "estimated_cost_usd": round(cost, 5),
            "cost_per_candidate_usd": round(cost / len(rows), 6),
            "latency_median_ms": statistics.median(latencies), "latency_p95_ms": percentile(latencies, .95),
            "provider_http_requests": data["provider_http_requests"], "provider_non_200": data["provider_non_200"],
            "exact_evidence_validity": valid / evidence if evidence else None, "evidence_items": evidence,
            "mandatory_met_without_evidence": mandatory_met_no_evidence,
            "predicted_status_mix": dict(status), "candidates_with_no_failure_flag": sum(not r["failures"] for _, _, r in rows),
            "failure_flags": dict(fails)}
    (OUT / "held_out_usage_summary.json").write_text(json.dumps(report, indent=2) + "\n")
    for a, r in report["approaches"].items():
        print(a, {k: v for k, v in r.items() if k not in ("failure_flags",)})
        print("   flags", r["failure_flags"])


if __name__ == "__main__":
    main()
