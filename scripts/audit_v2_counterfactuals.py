"""Slice 7.2 counterfactual robustness of the V2 deterministic policy (no labels, no model calls).

Invariance variants must NOT change any status (ids, ordering, metadata, sentence order). Paraphrase uses the
Slice 7.1 substitution table (author-constructed, not independently authored: a stated limitation). Sensitivity
variants change the evidence meaning and SHOULD change statuses: report how often a MET collapses."""
import asyncio
import copy
import json
import random
import re
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

from scripts import evaluate_challenge as ec
from scripts.audit_slice71_counterfactuals import SYNONYMS, clause_shuffle
from talentscout.assessment.requirements import load_confirmed_requirements
from talentscout.assessment_v2.engine import AssessmentEngineV2
from talentscout.domain.models import CandidateProfile, ExecutionBudget
from talentscout.retrieval.semantic import MiniLMEncoder

ROOT = Path(__file__).resolve().parents[1]
RNG = random.Random(72)
INVARIANT = ["random_candidate_id", "random_brief_id", "shuffled_candidate_order", "name_and_title_metadata_removed",
             "reorder_skills_and_jobs", "sentence_order_shuffle"]
PARAPHRASE = ["synonym_paraphrase"]
SENSITIVE = ["evidence_negated", "evidence_removed_to_skill_list_only"]


def transform(profile: dict, kind: str) -> dict:
    p = copy.deepcopy(profile)
    if kind == "random_candidate_id":
        p["id"] = "cx" + "".join(RNG.choice("0123456789abcdef") for _ in range(10))
    elif kind == "name_and_title_metadata_removed":
        p["name"], p["title"] = "Anon", "Professional"
    elif kind == "reorder_skills_and_jobs":
        p["skills"], p["jobs"] = list(reversed(p.get("skills") or [])), list(reversed(p.get("jobs") or []))
    elif kind == "sentence_order_shuffle":
        for j in p.get("jobs") or []:
            j["description"] = clause_shuffle(j.get("description") or "")
    elif kind == "synonym_paraphrase":
        for j in p.get("jobs") or []:
            text = j.get("description") or ""
            for pattern, repl in SYNONYMS:
                text = re.sub(pattern, repl, text)
            j["description"] = text
    elif kind == "evidence_negated":
        for j in p.get("jobs") or []:
            j["description"] = "No hands-on exposure. " + " ".join("Never " + s[0].lower() + s[1:] for s in re.split(r"(?<=[.;])\s+", j.get("description") or "") if s)
    elif kind == "evidence_removed_to_skill_list_only":
        for j in p.get("jobs") or []:
            j["description"] = "Attended team meetings."
    return p


async def run_variant(pairs, profiles, reqs, kind, encoder):
    with tempfile.TemporaryDirectory() as tmp:
        engine = AssessmentEngineV2(encoder, Path(tmp) / "e", Path(tmp) / "a")
        budget = ExecutionBudget(max_candidates=100, max_assessments=100, max_model_calls=0, max_parallel_assessments=1)
        out = {}
        try:
            for bid, pids in pairs.items():
                rs = reqs[bid]
                if kind == "random_brief_id":
                    rs = [r.model_copy(update={"id": f"ZQ{RNG.randrange(100, 999)}-{i}"}) for i, r in enumerate(rs)]
                pids = list(pids)
                if kind == "shuffled_candidate_order":
                    RNG.shuffle(pids)
                shaped = [(pid, CandidateProfile.model_validate(
                    transform(profiles[pid], kind) if kind not in ("random_brief_id", "shuffled_candidate_order", "original")
                    else profiles[pid])) for pid in pids]
                for (pid, _), o in zip(shaped, await engine.assess_pool([p for _, p in shaped], rs, budget), strict=True):
                    out[(bid, pid)] = [(a.status.value, r.kind) for a, r in zip(o.assessment.assessments, rs, strict=True)] + [o.assessment.eligibility.value]
        finally:
            engine.close()
        return out


async def audit(name, profiles, reqs, pairs, encoder):
    base = await run_variant(pairs, profiles, reqs, "original", encoder)
    result = {"pairs": len(base), "variants": {}}
    for kind in INVARIANT + PARAPHRASE + SENSITIVE:
        new = await run_variant(pairs, profiles, reqs, kind, encoder)
        slots = changed = elig = met_slots = met_lost = 0
        shifts = Counter()
        for key, row in base.items():
            for a, b in zip(row[:-1], new[key][:-1], strict=True):
                slots += 1
                changed += a[0] != b[0]
                if a[0] != b[0]:
                    shifts[f"{a[0]}->{b[0]}"] += 1
                if a[0] == "MET" and a[1] in {"skill", "context", "capability"}:
                    met_slots += 1
                    met_lost += b[0] != "MET"
            elig += row[-1] != new[key][-1]
        result["variants"][kind] = {"status_unchanged": f"{slots - changed}/{slots}", "eligibility_unchanged": f"{len(base) - elig}/{len(base)}",
                                    "shifts": dict(shifts), "capability_MET_lost": f"{met_lost}/{met_slots}"}
        print(name, kind, result["variants"][kind]["status_unchanged"], result["variants"][kind]["eligibility_unchanged"],
              result["variants"][kind]["capability_MET_lost"], flush=True)
    return result


async def main():
    encoder = MiniLMEncoder()
    report = {"labels_opened": False, "model_calls": 0, "note": "paraphrase table is author-constructed (not independent)"}
    dev_profiles = {p["id"]: p for p in json.loads((ROOT / "data/profiles.json").read_text())}
    dev_pairs = defaultdict(list)
    for item in json.loads((ROOT / "evaluation/splits/development.json").read_text()):
        dev_pairs[item["brief_id"]].append(item["profile_id"])
    reqs = {b: load_confirmed_requirements(b) for b in dev_pairs}
    report["development"] = await audit("dev", dev_profiles, reqs, dev_pairs, encoder)
    _profiles, creqs, by_brief = ec.load_inputs()
    raw = {p["id"]: p for p in json.loads((ec.PKG / "profiles.json").read_text())}
    report["challenge"] = await audit("challenge", raw, creqs, by_brief, encoder)
    out = ROOT / "outputs/slice72"
    out.mkdir(exist_ok=True)
    (out / "v2_counterfactuals.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    asyncio.run(main())
