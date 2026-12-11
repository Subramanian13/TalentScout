"""Slice 7: hard-to-fill brief (B004) - compare two search approaches over the same index and the SAME
assessment pipeline (improved B, live selective adjudication). Mandatory requirements are never relaxed.

 A1 single hybrid search, top 20            (1 search)
 A2 single hybrid search, top 60            (1 deeper search; same candidate slots as B)
 B  multi-strategy adaptive path, top 20 each: exact, work_context, semantic, hybrid (the strategies the
    deterministic agent used on this brief); 4 searches

Development split only: judged-candidate labels are used for scoring coverage, never for retrieval/assessment.
"""
import asyncio
import json
import time
from collections import Counter
from pathlib import Path

from talentscout.assessment.engine import AssessmentEngine
from talentscout.assessment.requirements import load_confirmed_requirements
from talentscout.config import Settings
from talentscout.domain.models import CandidateProfile, ExecutionBudget
from talentscout.infrastructure.models.openai_compatible import OpenAICompatibleProvider
from talentscout.retrieval.engine import Filter, RetrievalEngine
from talentscout.retrieval.semantic import MiniLMEncoder

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "outputs/slice7"
BRIEF = "B004"


async def main():
    freeze = json.loads((ROOT / "evaluation/ai_freeze.json").read_text())
    reqs = load_confirmed_requirements(BRIEF)
    mandatory = [r for r in reqs if r.classification.value == "MANDATORY"]
    query = " ".join(r.text for r in mandatory)[:500]
    profiles = {p["id"]: CandidateProfile.model_validate(p) for p in json.loads((ROOT / "data/profiles.json").read_text())}
    labels = {}
    for line in (ROOT / "evaluation/labels/ai_adjudicated/development.jsonl").read_text().splitlines():
        row = json.loads(line)
        if row["brief_id"] == BRIEF:
            labels[row["profile_id"]] = row["eligibility"]
    encoder = MiniLMEncoder()
    retrieval = RetrievalEngine.load(ROOT / "outputs/retrieval_index", encoder, ROOT / "outputs/embedding_cache",
                                     expected_dataset_checksum=freeze["public_sha256"]["data/profiles.json"])
    flt = Filter(city="Bengaluru", include_unknown=True)

    def search(strategy, k):
        started = time.perf_counter()
        page = retrieval.search(query, strategy=strategy, top_k=k, depth=100, filters=flt)
        return [h.profile_id for h in page.hits], (time.perf_counter() - started) * 1000

    a1_ids, a1_ms = search("hybrid", 20)
    a2_ids, a2_ms = search("hybrid", 60)
    parts = {st: search(st, 20) for st in ("exact", "work_context", "semantic", "hybrid")}
    b_ids = list(dict.fromkeys(i for ids, _ in parts.values() for i in ids))
    b_ms = sum(ms for _, ms in parts.values())
    pool = list(dict.fromkeys([*a1_ids, *a2_ids, *b_ids]))
    provider = OpenAICompatibleProvider(Settings(_env_file=ROOT / ".env"))
    engine = AssessmentEngine(encoder, OUT / "dev_cache/embeddings", OUT / "dev_cache/hard_to_fill_fresh", model=provider)
    budget = ExecutionBudget(max_candidates=100, max_assessments=100, max_model_calls=500, max_parallel_assessments=1)
    try:
        outcomes = {o.assessment.profile_id: o for o in await engine.assess_pool(
            [profiles[p] for p in pool], reqs, budget)}
    finally:
        engine.close()
        await provider.close()

    def summarise(ids, search_ms):
        ids = list(dict.fromkeys(ids))
        elig = Counter(); unresolved = Counter(); met = met_ev = 0
        calls = tokens = 0; cost = 0.0
        for pid in ids:
            o = outcomes[pid]
            statuses = {a.requirement_id: a for a in o.assessment.assessments}
            mand = [statuses[r.id] for r in mandatory]
            e = ("EXCLUDED" if any(s.status.value == "NOT_MET" for s in mand) else
                 "QUALIFIED" if all(s.status.value == "MET" for s in mand) else "PROVISIONAL")
            elig[e] += 1
            if e == "PROVISIONAL":
                for r in mandatory:
                    if statuses[r.id].status.value == "UNKNOWN":
                        unresolved[r.id] += 1
            for a in o.assessment.assessments:
                if a.status.value == "MET":
                    met += 1; met_ev += bool(a.evidence)
            calls += o.model_calls; tokens += (o.input_tokens or 0) + (o.output_tokens or 0); cost += o.estimated_cost_usd or 0
        judged = [p for p in ids if p in labels]
        qualified_true = {p for p, e in labels.items() if e == "QUALIFIED"}
        return {"candidates_retrieved": len(ids), "judged_among_retrieved": len(judged),
                "unjudged_among_retrieved": len(ids) - len(judged),
                "ai_qualified_judged_found": len(qualified_true & set(ids)), "ai_qualified_judged_total": len(qualified_true),
                "system_eligibility": dict(elig), "most_common_unresolved_mandatory": unresolved.most_common(4),
                "evidence_coverage_of_MET": met_ev / met if met else None,
                "search_latency_ms": round(search_ms, 2), "assessment_model_calls": calls,
                "assessment_tokens": tokens,
                "assessment_cache_hits": sum(outcomes[p].cache_hit for p in ids), "assessment_cost_usd": round(cost, 5)}

    first_new = {}
    seen = set()
    for st, (ids, _) in parts.items():
        first_new[st] = len([i for i in ids if i not in seen]); seen.update(ids)
    result = {"brief": BRIEF, "query_chars": len(query),
              "mandatory_requirements_preserved": [r.text for r in mandatory],
              "A1_hybrid_top20": summarise(a1_ids, a1_ms), "A2_hybrid_top60": summarise(a2_ids, a2_ms),
              "B_four_strategy_path": summarise(b_ids, b_ms),
              "B_new_candidates_per_search_in_order": first_new,
              "B_not_in_A1": len(set(b_ids) - set(a1_ids)), "B_not_in_A2": len(set(b_ids) - set(a2_ids)),
              "A2_not_in_B": len(set(a2_ids) - set(b_ids)),
              "split": "development_only", "label_provenance": "AI_ADJUDICATED"}
    (OUT / "hard_to_fill_comparison.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=1))


if __name__ == "__main__":
    asyncio.run(main())
