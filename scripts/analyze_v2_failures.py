"""Slice 7.2 failure analysis on the diagnostic challenge set: the 111 V1-B false UNKNOWN rows and V2 residuals.
Uses labels (diagnostic development data now). Reports categories; changes no label and tunes nothing."""
import json
from collections import Counter
from pathlib import Path

from scripts import evaluate_challenge as ec
from talentscout.assessment_v2.lang import depth_cues

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "outputs/slice72"
TAGS = (("unfamiliar_terminology", "unfamiliar_technology_or_terminology"), ("indirect_evidence", "indirect_evidence"),
        ("adjacent_technology", "transferability"), ("synonym_equivalent", "synonym_or_paraphrase"),
        ("negation", "negation"), ("conflicting_dates", "chronology"), ("overlapping_jobs", "chronology"),
        ("years_inconsistent", "chronology"), ("prompt_injection", "prompt_injection"),
        ("poc_vs_production", "poc_vs_production"))


def evidence_of(row):
    ev = row["evidence_references"] or []
    texts = " ".join((e.get("exact_text", "") if isinstance(e, dict) else "") for e in ev)
    fields = [(e.get("field_path", "") if isinstance(e, dict) else "") for e in ev]
    return texts, fields


def categories(row, req, tags):
    texts, fields = evidence_of(row)
    cats = []
    if req.kind == "skill" and not (req.required_depth or req.production_required):
        cats.append("basic_skill_claim")
    if req.production_required or (req.required_depth or "").startswith("production"):
        cats.append("production_experience")
    if req.required_depth in {"ownership", "production_ownership", "architecture"}:
        cats.append("ownership")
    if req.kind == "experience":
        cats.append("duration_or_experience_interpretation")
    if req.recency_after:
        cats.append("recency")
    cats += [name for tag, name in TAGS if tag in tags]
    if row["ambiguity"] != "none":
        cats.append("annotation_ambiguity_" + row["ambiguity"])
    questionable = []
    if fields and all(f.startswith("skills") or f in {"summary", "years_experience", "title"} for f in fields) \
            and (req.production_required or req.required_depth):
        questionable.append("label_evidence_is_claim_only_for_depth_requirement")
    if req.kind == "experience" and "years_experience" in fields:
        questionable.append("domain_years_credited_from_total_years")
    if texts and not any(depth_cues(texts)[k] for k in ("hands_on", "ownership", "operation", "production")):
        questionable.append("label_evidence_has_no_action_statement")
    return cats or ["other"], questionable


def main():
    rows = {(r["brief_id"], r["profile_id"], r["requirement_id"]): r for r in ec.load_labels()}
    _profiles, reqs, _ = ec.load_inputs()
    rq = {r.id: r for rs in reqs.values() for r in rs}
    notes = json.loads((ROOT / "evaluation/challenge/authoring/private/design_notes.json").read_text())["profile_features"]
    v1 = json.loads((ROOT / "outputs/slice71/challenge_metrics.json").read_text())["approaches"]["improved"]["breakdowns"]["errors"]
    false_unknown = {(e["brief"], e["profile"], e["requirement"]) for e in v1 if e["label"] == "MET" and e["predicted"] == "UNKNOWN"}
    result = {"v1_improved_false_unknown_rows": len(false_unknown), "variants": {}}
    for variant in ("strict", "claim_mapped"):
        preds = json.loads((OUT / f"v2_challenge_deterministic_{variant}_predictions.json").read_text())
        now, cat_counts, cat_now_met, quest = Counter(), Counter(), Counter(), Counter()
        questionable_rows = 0
        for key in false_unknown:
            bid, pid, rid = key
            status = next(a for a in preds[bid][pid]["assessment"]["assessments"] if a["requirement_id"] == rid)["status"]
            now[status] += 1
            cats, q = categories(rows[key], rq[rid], notes.get(pid, []))
            for c in cats:
                cat_counts[c] += 1
                cat_now_met[c] += status == "MET"
            quest.update(q)
            questionable_rows += bool(q)
        errs = json.loads((OUT / f"v2_challenge_deterministic_{variant}.json").read_text())["error_rows"]
        residual = Counter()
        for e in errs:
            cats, _ = categories(rows[(e["brief"], e["profile"], e["requirement"])], rq[e["requirement"]], notes.get(e["profile"], []))
            residual.update(e["label"] + ">" + e["predicted"] + ":" + c for c in cats)
        result["variants"][variant] = {
            "v2_deterministic_status_on_those_rows": dict(now),
            "by_category": {c: {"rows": n, "now_met": cat_now_met[c]} for c, n in cat_counts.most_common()},
            "rows_with_questionable_label_evidence": questionable_rows, "questionable_reasons": dict(quest),
            "residual_error_categories_top": dict(residual.most_common(20))}
    (OUT / "v2_failure_analysis.json").write_text(json.dumps(result, indent=2) + "\n")
    for variant, data in result["variants"].items():
        print(variant, data["v2_deterministic_status_on_those_rows"], "questionable:", data["rows_with_questionable_label_evidence"], data["questionable_reasons"])
        print("  ", {c: (v["rows"], v["now_met"]) for c, v in list(data["by_category"].items())[:14]})


if __name__ == "__main__":
    main()
