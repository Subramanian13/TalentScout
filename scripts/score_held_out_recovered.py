"""Score the EXISTING frozen held-out predictions with the recovered original labels.

Makes no model calls and regenerates nothing. Labels are read only here, from the encrypted backup
(key outside the repository), after verifying their SHA-256 against the original frozen checksum in
evaluation/ai_freeze.json. Only aggregate metrics are written; labels and keys are never printed or stored.
Scoring code is the unchanged development scorer (`evaluate_assessment._metrics`).
"""
import hashlib
import io
import json
import os
from pathlib import Path

from cryptography.fernet import Fernet

from scripts import evaluate_assessment as ea
from scripts.evaluate_held_out import PREDICTIONS, _outcomes
from talentscout.assessment.requirements import load_confirmed_requirements
from talentscout.domain.models import CandidateProfile

ROOT = Path(__file__).resolve().parents[1]
MEMBER = "evaluation/labels/ai_adjudicated/held_out.jsonl"
BACKUP = Path(os.environ.get("TALENTSCOUT_LABEL_BACKUP", Path.home() / ".talentscout/backup/held_out_labels_v2.fernet"))
KEY = Path(os.environ.get("TALENTSCOUT_LABEL_KEY", Path.home() / ".talentscout/keys/held_out_labels_v2.key"))


def load_labels() -> list[dict]:
    expected = json.loads((ROOT / "evaluation/ai_freeze.json").read_text())["sealed_member_sha256"][MEMBER]
    plain = Fernet(KEY.read_bytes().strip()).decrypt(BACKUP.read_bytes())
    if hashlib.sha256(plain).hexdigest() != expected:
        raise SystemExit("label checksum does not match the original frozen checksum; refusing to score")
    return [json.loads(line) for line in io.StringIO(plain.decode())]


def main():
    saved = json.loads(PREDICTIONS.read_text())  # frozen predictions, read from disk first
    rows = load_labels()
    ea.PROFILES = {p["id"]: CandidateProfile.model_validate(p) for p in json.loads((ROOT / "data/profiles.json").read_text())}
    requirements = {bid: load_confirmed_requirements(bid) for bid in sorted({r["brief_id"] for r in rows})}
    report = {"split": "held_out", "label_provenance": "AI_ADJUDICATED (not human reviewed)",
              "label_source": "original frozen labels recovered by replaying the original adjudication code; "
                              "SHA-256 identical to the original sealed member",
              "pairs": len({(r["brief_id"], r["profile_id"]) for r in rows}), "requirement_labels": len(rows),
              "approaches": {}}
    for approach, data in saved.items():
        outcomes = _outcomes(data)
        metrics = ea._metrics(rows, outcomes, requirements)
        metrics["run_stats"] = ea._run_stats(outcomes)
        metrics["provider_http_requests"] = data["provider_http_requests"]
        metrics["provider_non_200"] = data["provider_non_200"]
        # Ranking metrics are UNDEFINED for a brief with no AI-qualified candidate (e.g. B001): the raw
        # formula emits 0.0 there, which would penalise a correct "return none". Aggregate only defined briefs.
        has_qualified = {b for b in requirements if any(
            r["brief_id"] == b and r["eligibility"] == "QUALIFIED" for r in rows)}
        undefined = sorted(set(requirements) - has_qualified)
        defined = {b: metrics["per_brief"][b]["ndcg_at_5_judged_pool"] for b in sorted(has_qualified)}
        metrics["ranking_defined"] = {
            "briefs_with_ai_qualified": sorted(has_qualified), "briefs_undefined_not_zero": undefined,
            "ndcg_at_5_by_defined_brief": defined,
            "macro_ndcg_at_5_defined_briefs": sum(defined.values()) / len(defined) if defined else None,
            "briefs_where_system_returned_qualified_precision_defined": {
                b: metrics["per_brief"][b]["qualified_precision_at_5"] for b in sorted(has_qualified)}}
        report["approaches"][approach] = metrics
    (ROOT / "outputs/slice7/held_out_metrics.json").write_text(json.dumps(report, indent=2) + "\n")
    print("wrote outputs/slice7/held_out_metrics.json")


if __name__ == "__main__":
    main()
