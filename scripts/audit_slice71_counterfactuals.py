"""Slice 7.1 counterfactual audit of the UNCHANGED deterministic assessment pipeline (config C, no model).

For every original candidate-brief pair (development + held-out pair lists; profiles/briefs only, NO labels
opened) the pipeline is run on the original input and on meaning-preserving transformations. We report how often
requirement statuses and candidate eligibility are identical. Differences are brittleness/leakage indicators,
not accuracy: nothing here compares against labels.
"""
import asyncio
import copy
import json
import random
import re
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

from talentscout.assessment.engine import AssessmentEngine
from talentscout.assessment.requirements import load_confirmed_requirements
from talentscout.domain.models import CandidateProfile, ExecutionBudget
from talentscout.retrieval.semantic import MiniLMEncoder

ROOT = Path(__file__).resolve().parents[1]
RNG = random.Random(71)

# near-synonym substitutions, applied by construction (NOT human verified); keyword cue words are replaced
SYNONYMS = [(r"\bOwned\b", "Was fully accountable for"), (r"\bowned\b", "was fully accountable for"),
            (r"\bled\b", "headed up"), (r"\bLed\b", "Headed up"), (r"\bdeployed\b", "rolled out"),
            (r"\bDeployed\b", "Rolled out"), (r"\boperated\b", "ran"), (r"\bproduction\b", "live"),
            (r"\bProduction\b", "Live"), (r"\bon-call\b", "pager-duty")]


def clause_shuffle(text: str) -> str:
    """Reorder sentences within a description without changing any word (keyword-preserving)."""
    parts = [p for p in re.split(r"(?<=[.;])\s+", text) if p]
    parts = parts[::-1] if len(parts) > 1 else parts
    return " ".join(parts)


def transform(profile: dict, kind: str) -> dict:
    p = copy.deepcopy(profile)
    if kind == "random_candidate_id":
        p["id"] = "cx" + "".join(RNG.choice("0123456789abcdef") for _ in range(10))
    elif kind == "name_and_title_metadata_removed":
        p["name"] = "Anon " + "".join(RNG.choice("abcdefgh") for _ in range(5))
        p["title"] = "Professional"
    elif kind == "reorder_skills_and_jobs":
        p["skills"] = list(reversed(p.get("skills") or []))
        p["jobs"] = list(reversed(p.get("jobs") or []))
    elif kind == "sentence_order_shuffle":
        for j in p.get("jobs") or []:
            if j.get("description"):
                j["description"] = clause_shuffle(j["description"])
    elif kind == "synonym_paraphrase":
        for j in p.get("jobs") or []:
            text = j.get("description") or ""
            for pattern, repl in SYNONYMS:
                text = re.sub(pattern, repl, text)
            j["description"] = text
    return p


async def run_variant(pairs, profiles, reqs, kind, encoder):
    with tempfile.TemporaryDirectory() as tmp:
        engine = AssessmentEngine(encoder, Path(tmp) / "e", Path(tmp) / "a")
        budget = ExecutionBudget(max_candidates=100, max_assessments=100, max_model_calls=0, max_parallel_assessments=1)
        result = {}
        try:
            for bid, pids in pairs.items():
                bid_reqs = reqs[bid]
                if kind == "random_brief_id":
                    bid_reqs = [r.model_copy(update={"id": f"ZQ{RNG.randrange(100, 999)}-R{i + 1:02d}"})
                                for i, r in enumerate(bid_reqs)]
                pids = list(pids)
                if kind == "shuffled_candidate_order":
                    RNG.shuffle(pids)
                shaped = []
                for pid in pids:
                    raw = profiles[pid]
                    shaped.append((pid, CandidateProfile.model_validate(
                        transform(raw, kind) if kind not in ("random_brief_id", "shuffled_candidate_order", "original") else raw)))
                outcomes = await engine.assess_pool([p for _, p in shaped], bid_reqs, budget)
                for (pid, _), o in zip(shaped, outcomes, strict=True):
                    result[(bid, pid)] = ([a.status.value for a in o.assessment.assessments], o.assessment.eligibility.value)
        finally:
            engine.close()
        return result


async def main():
    profiles = {p["id"]: p for p in json.loads((ROOT / "data/profiles.json").read_text())}
    pairs = defaultdict(list)
    for split in ("development", "held_out"):
        for item in json.loads((ROOT / f"evaluation/splits/{split}.json").read_text()):
            pairs[item["brief_id"]].append(item["profile_id"])
    reqs = {bid: load_confirmed_requirements(bid) for bid in pairs}
    kinds = ["random_candidate_id", "random_brief_id", "shuffled_candidate_order", "name_and_title_metadata_removed",
             "reorder_skills_and_jobs", "sentence_order_shuffle", "synonym_paraphrase"]
    encoder = MiniLMEncoder()
    base = await run_variant(pairs, profiles, reqs, "original", encoder)
    report = {"pairs": len(base), "requirement_slots": sum(len(v[0]) for v in base.values()),
              "labels_opened": False, "model_calls": 0, "variants": {}}
    kind_of = {}
    for bid, rs in reqs.items():
        for i, r in enumerate(rs):
            kind_of[(bid, i)] = f"{r.kind}:{r.classification.value}"
    for kind in kinds:
        out = await run_variant(pairs, profiles, reqs, kind, encoder)
        slots = changed = elig_changed = 0
        by_req = Counter()
        pairs_changed = set()
        status_shift = Counter()
        for key, (statuses, eligibility) in base.items():
            new_statuses, new_eligibility = out[key]
            for i, (a, b) in enumerate(zip(statuses, new_statuses, strict=True)):
                slots += 1
                if a != b:
                    changed += 1
                    by_req[f"{key[0]}-R{i + 1:02d}"] += 1
                    pairs_changed.add(key)
                    status_shift[f"{a}->{b}"] += 1
            elig_changed += eligibility != new_eligibility
        report["variants"][kind] = {
            "requirement_status_equal": f"{slots - changed}/{slots}", "status_changes": changed,
            "pairs_with_any_status_change": len(pairs_changed),
            "eligibility_equal": f"{len(base) - elig_changed}/{len(base)}", "eligibility_changes": elig_changed,
            "status_shifts": dict(status_shift), "changes_by_requirement": dict(by_req.most_common(8))}
        print(kind, report["variants"][kind]["requirement_status_equal"], report["variants"][kind]["eligibility_equal"],
              dict(status_shift), flush=True)
    (ROOT / "outputs/slice71").mkdir(exist_ok=True)
    (ROOT / "outputs/slice71/counterfactuals.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    asyncio.run(main())
