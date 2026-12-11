"""Slice 7 failure analysis: did selective LLM adjudication change outcomes, and was the change correct?
Development split only. Compares the live 'improved' run against the deterministic-only pipeline."""
import asyncio
import json
from collections import Counter
from pathlib import Path

from talentscout.assessment.engine import AssessmentEngine
from talentscout.assessment.requirements import load_confirmed_requirements
from talentscout.domain.models import CandidateProfile, ExecutionBudget
from talentscout.retrieval.semantic import MiniLMEncoder

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "outputs/slice7"


async def main():
    rows = {(r["brief_id"], r["profile_id"], r["requirement_id"]): r for r in map(
        json.loads, (ROOT / "evaluation/labels/ai_adjudicated/development.jsonl").read_text().splitlines())}
    profiles = {p["id"]: CandidateProfile.model_validate(p) for p in json.loads((ROOT / "data/profiles.json").read_text())}
    live = json.loads((OUT / "dev_live_outcomes.json").read_text())["improved"]
    engine = AssessmentEngine(MiniLMEncoder(), OUT / "dev_cache/embeddings", OUT / "dev_cache/det_only")
    budget = ExecutionBudget(max_candidates=100, max_assessments=100, max_model_calls=0)
    tally = Counter(); changed_calls = Counter(); examples = []
    try:
        for bid, per in live.items():
            reqs = load_confirmed_requirements(bid)
            det = await engine.assess_pool([profiles[p] for p in per], reqs, budget)
            for o in det:
                pid = o.assessment.profile_id
                row = per[pid]
                d = {a.requirement_id: a.status.value for a in o.assessment.assessments}
                m = {a["requirement_id"]: a["status"] for a in row["assessment"]["assessments"]}
                changed = [rid for rid in d if d[rid] != m[rid]]
                changed_calls["candidates_with_calls"] += row["model_calls"] > 0
                changed_calls["calls_with_any_outcome_change"] += bool(changed and row["model_calls"])
                changed_calls["calls_with_no_outcome_change"] += bool(not changed and row["model_calls"])
                for rid in changed:
                    truth = rows[(bid, pid, rid)]["requirement_status"]
                    kind = ("model_corrected_deterministic_error" if m[rid] == truth else
                            "model_introduced_error" if d[rid] == truth else "both_wrong_differently")
                    tally[kind] += 1
                    examples.append({"brief": bid, "profile": pid, "requirement": rid, "deterministic": d[rid],
                                     "model_final": m[rid], "label": truth, "outcome": kind})
    finally:
        engine.close()
    report = {"split": "development_only", "label_provenance": "AI_ADJUDICATED",
              "requirement_changes_vs_deterministic": dict(tally), "call_value": dict(changed_calls),
              "changes": examples}
    (OUT / "adjudication_value.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({k: report[k] for k in ("requirement_changes_vs_deterministic", "call_value")}, indent=1))
    for e in examples:
        print(e)


if __name__ == "__main__":
    asyncio.run(main())
