"""Slice 7.4 Phase B: bounded qualification verification (no network, scripted model)."""
import asyncio
import json
from types import SimpleNamespace

from talentscout.assessment_v2 import verification as ver
from talentscout.assessment_v2.engine import AssessmentEngineV2
from talentscout.domain.models import ExecutionBudget
from talentscout.infrastructure.models.openai_compatible import ModelUsage
from tests.unit.test_assessment_v2 import HashEncoder, cand, job, req

TEXT = "Looked after the Zephyrdb estate across our production environment, including the nightly failovers."


class Scripted:
    model_id = "scripted-v23"

    def __init__(self, reassess, verdict="ESTABLISHED", checks=()):
        self.reassess, self.verdict, self.checks, self.calls, self.bodies = reassess, verdict, list(checks), 0, []

    async def complete_json(self, messages, *, max_output_tokens, timeout):
        self.calls += 1
        body = json.loads(messages[1]["content"])
        self.bodies.append((messages[0]["content"], body))
        if messages[0]["content"] == ver.REASSESS_PROMPT:
            return {"decisions": self.reassess(body)}, ModelUsage(200, 80, 0.001, 1.0, 1)
        if "claims" in body:
            return {"verdicts": [{"claim_id": c["claim_id"], "verdict": self.verdict, "failed_checks": self.checks}
                                 for c in body["claims"]]}, ModelUsage(150, 40, 0.001, 1.0, 1)
        return {"decisions": []}, ModelUsage(100, 50, 0.001, 1.0, 1)


def met_all(body):
    sentence = next(k for k in _ids(body) if "." in k)
    return [{"requirement_id": r["requirement_id"], "status": "MET", "evidence_ids": [sentence], "role_ids": [],
             "justification": "ran production"} for r in body["requirements"]]


def _ids(body):
    out = []
    for j in body.get("history", []) or body.get("roles", []):
        for s in j.get("sentences", j.get("s", [])):
            out.append(s["id"] if isinstance(s, dict) else s)
    return out


def setup(tmp_path, model, config=None, n=1):
    engine = AssessmentEngineV2(HashEncoder(), tmp_path / "e", tmp_path / "a", model=model,
                                verification=config or ver.VerificationConfig())
    profiles = [cand(f"p{i}", [job(TEXT)]) for i in range(n)]
    return engine, profiles, [req("q1")]


def pipeline(engine, profiles, reqs):
    budget = ExecutionBudget(max_candidates=20, max_assessments=20, max_model_calls=100, max_parallel_assessments=1)

    async def go():
        try:
            outs = await engine.assess_pool(profiles, reqs, budget)
            return outs, await engine.verify_pool(profiles, reqs, outs)
        finally:
            engine.close()
    return asyncio.run(go())


def test_selection_rules_are_label_free_and_bounded():
    def outcome(statuses, score=0.0):
        rows = [SimpleNamespace(requirement_id=f"r{i}", status=SimpleNamespace(value=s), classification=SimpleNamespace(value="MANDATORY"))
                for i, s in enumerate(statuses)]
        from talentscout.domain.models import RequirementStatus
        for r in rows:
            r.status = RequirementStatus(r.status.value)
        return SimpleNamespace(assessment=SimpleNamespace(assessments=rows), requirement_scores={f"r{i}": score for i in range(8)})
    config = ver.VerificationConfig(max_candidates=2, max_unresolved=2)
    outs = [outcome(["MET", "NOT_MET", "UNKNOWN"]), outcome(["UNKNOWN"] * 3), outcome(["MET", "MET"]),
            outcome(["MET", "UNKNOWN"], 0.2), outcome(["UNKNOWN", "UNKNOWN"], 0.9), outcome(["MET", "UNKNOWN"], 0.8)]
    picked = ver.select_candidates(outs, config)
    assert [p for p, _ in picked] == [5, 3]          # fewest unresolved first, then job-relevant evidence
    assert all(p not in (0, 1, 2) for p, _ in picked)  # NOT_MET, too many unresolved and fully resolved are never selected


def test_one_reassess_call_then_one_verifier_call_and_met_is_accepted(tmp_path):
    model = Scripted(met_all)
    engine, profiles, reqs = setup(tmp_path, model)
    outs, (new, records, budget) = pipeline(engine, profiles, reqs)
    assert outs[0].assessment.assessments[0].status.value == "UNKNOWN"
    assert new[0].assessment.assessments[0].status.value == "MET"
    assert records[0].accepted == ["q1"] and budget.calls == 2   # one reassessment + one adversarial verification
    assert "QUALIFICATION_VERIFIED" in new[0].flags["q1"]
    assert new[0].assessment.eligibility.value == "QUALIFIED"
    reassess_body = model.bodies[1][1]
    assert reassess_body["roles"][0]["dated_months"] > 0 and "reference" not in json.dumps(reassess_body).lower()
    assert "justification" not in json.dumps(model.bodies[2][1])  # verifier never sees the first model's reasoning


def test_verifier_rejection_keeps_unknown_and_never_creates_not_met(tmp_path):
    model = Scripted(met_all, verdict="NOT_ESTABLISHED", checks=["adjacent_skill"])
    engine, profiles, reqs = setup(tmp_path, model)
    outs, (new, records, _) = pipeline(engine, profiles, reqs)
    assert outs[0].assessment.assessments[0].status.value == "UNKNOWN"
    assert new[0].assessment.assessments[0].status.value == "UNKNOWN"
    assert not records[0].accepted and records[0].rejected["q1"].startswith("VERIFIER_")
    assert new[0].assessment.eligibility.value == "PROVISIONAL"


def test_fabricated_citation_is_rejected(tmp_path):
    def fabricated(body):
        return [{"requirement_id": r["requirement_id"], "status": "MET", "evidence_ids": ["j99.s9"], "role_ids": [],
                 "justification": "x"} for r in body["requirements"]]
    model = Scripted(fabricated)
    engine, profiles, reqs = setup(tmp_path, model)
    outs, (new, records, _) = pipeline(engine, profiles, reqs)
    assert outs[0].assessment.assessments[0].status.value == "UNKNOWN"
    assert new[0].assessment.assessments[0].status.value == "UNKNOWN"
    assert not records[0].accepted and "q1" in records[0].rejected
    assert model.calls == 2   # fabricated evidence never reaches the verifier (1 first pass + 1 reassessment)


def test_budget_exhaustion_prevents_further_calls(tmp_path):
    model = Scripted(met_all)
    engine, profiles, reqs = setup(tmp_path, model, ver.VerificationConfig(max_model_calls=0), n=3)
    outs, (new, _records, budget) = pipeline(engine, profiles, reqs)
    assert budget.calls == 0
    assert all(a.assessment.assessments[0].status == b.assessment.assessments[0].status for a, b in zip(outs, new, strict=True))


def test_candidate_cap_and_no_verification_without_config(tmp_path):
    model = Scripted(met_all)
    engine, profiles, reqs = setup(tmp_path, model, ver.VerificationConfig(max_candidates=2), n=4)
    outs, (_, records, _) = pipeline(engine, profiles, reqs)
    assert len(records) <= 2
    plain = AssessmentEngineV2(HashEncoder(), tmp_path / "e2", tmp_path / "a2", model=None)
    assert asyncio.run(plain.verify_pool(profiles, reqs, outs))[1] == []
    plain.close()


def test_verification_config_is_part_of_identity(tmp_path):
    a, b = ver.VerificationConfig(), ver.VerificationConfig(max_unresolved=2)
    assert a.identity() != b.identity()


def _agent(tmp_path, model, verification=True):
    from talentscout.agent.graph import RecruitingAgent
    return RecruitingAgent(None, tmp_path, model=model, encoder=HashEncoder(), embedding_cache_dir=tmp_path / "e",
                           assessment_cache_dir=tmp_path / "a", qualification_verification=verification)


def test_agent_verification_step_is_bounded_traced_and_counted(tmp_path):
    from dataclasses import replace

    from talentscout.agent.state import AgentLimits
    model = Scripted(met_all)
    agent = _agent(tmp_path, model)
    agent.assessment.verification = replace(agent.assessment.verification, max_candidates=2)
    profiles, reqs = [cand(f"p{i}", [job(TEXT)]) for i in range(3)], [req("q1")]
    budget = ExecutionBudget(max_candidates=5, max_assessments=5, max_model_calls=50, max_parallel_assessments=1)
    limits = AgentLimits().model_dump()

    async def go():
        try:
            outs = await agent.assessment.assess_pool(profiles, reqs, budget)
            state = {"limits": limits, "usage": {}}
            stats = await agent._verify(state, profiles, reqs, outs, budget)
            return state, stats, outs
        finally:
            agent.close()
    state, stats, _before = asyncio.run(go())
    assert stats["candidates"] == 2 and state["usage"]["verification_candidates"] == 2   # per-execution cap
    assert stats["accepted"] == 2 and len(stats["records"]) == 2
    assert sum(o.assessment.eligibility.value == "QUALIFIED" for o in stats["_outcomes"]) == 2
    assert agent.assessment_config()["qualification_verification"]["enabled"] is True


def test_agent_verification_disabled_or_without_model_makes_no_calls(tmp_path):
    from talentscout.agent.state import AgentLimits
    for model, flag in ((Scripted(met_all), False), (None, True)):
        agent = _agent(tmp_path / str(flag), model, flag)
        budget = ExecutionBudget(max_candidates=5, max_assessments=5, max_model_calls=50, max_parallel_assessments=1)

        async def go(agent=agent, budget=budget):
            try:
                outs = await agent.assessment.assess_pool([cand("p", [job(TEXT)])], [req("q1")], budget)
                return await agent._verify({"limits": AgentLimits().model_dump(), "usage": {}}, [], [], outs, budget)
            finally:
                agent.close()
        assert asyncio.run(go())["enabled"] is False
