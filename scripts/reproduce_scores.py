"""Reproduce the reported metrics from SAVED predictions and the PUBLISHED reference labels. No credentials, no keys, no network,
no model calls, no cost.

1. Every published label file in evaluation/public_labels/ is checked against its ORIGINAL frozen checksum (evaluation/ai_freeze.json
   and evaluation/*/FREEZE.json), not against the checksum list that sits next to it.
2. Independent V2.3 evaluation (validation2): re-scores the saved predictions of V2.3 with verification, V2.3 without verification and
   the post-hoc V2.3.1 location overlay.
3. Original V1 held-out split: re-scores the frozen held-out predictions and compares with the recorded metrics.

The reference labels are AI-generated annotations (INDEPENDENT_AI / AI_ADJUDICATED), not human ground truth.
Run: PYTHONPATH=.:src python -m scripts.reproduce_scores"""
import hashlib
import json
import os
import sys
from pathlib import Path

os.environ["TALENTSCOUT_VALSET"] = "validation2"
ROOT = Path(__file__).resolve().parents[1]
LABELS = ROOT / "evaluation/public_labels"
SAVED = ROOT / "submission/outputs/evaluation/v2_3_independent/diagnostic_predictions.json"
HELD_PRED = ROOT / "submission/outputs/historical/original_held_out/slice7/held_out_predictions.json"
HELD_METRICS = ROOT / "submission/outputs/historical/original_held_out/slice7/held_out_metrics.json"
EXPECTED = {  # published in docs/v2_3_qualified_recall_report.md and submission/ENGINEERING_NOTE.md
    "V23SV": {"acc": 0.868, "f1": 0.804, "correct": 37, "predicted": 47, "unsupported": 10, "reference": 63},
    "V23S": {"acc": 0.861, "f1": 0.800, "correct": 28, "predicted": 33, "unsupported": 5, "reference": 63},
    "V231SV_POSTHOC_LOCATION": {"acc": 0.878, "f1": 0.834, "correct": 42, "predicted": 52, "unsupported": 10, "reference": 63},
}
sha = lambda b: hashlib.sha256(b).hexdigest()


def frozen_checksums() -> dict[str, str]:
    ai = json.loads((ROOT / "evaluation/ai_freeze.json").read_text())
    out = {"original_development.jsonl": ai["public_sha256"]["evaluation/labels/ai_adjudicated/development.jsonl"],
           "original_held_out.jsonl": ai["sealed_member_sha256"]["evaluation/labels/ai_adjudicated/held_out.jsonl"]}
    for name in ("challenge", "validation", "validation2"):
        out[f"{name}.jsonl"] = json.loads((ROOT / f"evaluation/{name}/FREEZE.json").read_text())["labels_plaintext_sha256"]
    return out


def load(name: str) -> list[dict]:
    raw = (LABELS / name).read_bytes()
    return [json.loads(line) for line in raw.decode().splitlines()]


def main() -> int:
    failures = 0
    for name, expected in frozen_checksums().items():
        ok = sha((LABELS / name).read_bytes()) == expected
        failures += not ok
        print(f"labels {name:28s} {'MATCHES the original frozen checksum' if ok else 'MISMATCH'}")
    if failures:
        return 1
    from scripts import evaluate_assessment as ea
    from scripts import evaluate_v23 as ev23
    from scripts.evaluate_held_out import _outcomes
    from talentscout.assessment.requirements import load_confirmed_requirements
    from talentscout.domain.models import CandidateProfile

    rows = load("validation2.jsonl")
    profiles, reqs, _ = ev23.inputs("m2")
    ev23.ea.PROFILES = profiles
    saved = json.loads(SAVED.read_text())
    for cid, want in EXPECTED.items():
        m = ev23.metrics(saved[cid], rows, reqs, cid)
        q = m["qualified"]
        got = {"acc": round(m["requirement_accuracy"], 3), "f1": round(m["macro_f1"], 3), "correct": q["correctly_qualified"],
               "predicted": q["predicted_qualified"], "unsupported": q["unsupported_qualified"], "reference": q["reference_qualified"]}
        ok = got == want
        failures += not ok
        print(f"validation2 {cid:26s} {'REPRODUCED' if ok else 'MISMATCH'} {got}" + ("" if ok else f" expected {want}"))

    held_rows = load("original_held_out.jsonl")
    ea.PROFILES = {p["id"]: CandidateProfile.model_validate(p) for p in json.loads((ROOT / "data/profiles.json").read_text())}
    held_reqs = {bid: load_confirmed_requirements(bid) for bid in sorted({r["brief_id"] for r in held_rows})}
    recorded = json.loads(HELD_METRICS.read_text())["approaches"]
    for approach, data in json.loads(HELD_PRED.read_text()).items():
        m = ea._metrics(held_rows, _outcomes(data), held_reqs)
        ok = all(abs(m[k] - recorded[approach][k]) < 1e-9 for k in ("requirement_accuracy", "macro_f1"))
        failures += not ok
        print(f"original held-out {approach:18s} {'REPRODUCED' if ok else 'MISMATCH'} acc={m['requirement_accuracy']:.3f} macro_f1={m['macro_f1']:.3f}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
