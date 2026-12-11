"""Recruiter preference weights: mapping, re-ranking, explanations and the mandatory-requirement guard."""
import asyncio
import json
from pathlib import Path

from talentscout.agent.graph import RecruitingAgent
from talentscout.agent.interpret import fallback_interpret
from talentscout.agent.policy import fallback_plan, preference_search_action
from talentscout.agent.state import ActionType, AgentLimits, initial_state, rerank_report
from talentscout.application import requirements as req
from talentscout.assessment.ranking import CandidateOutcome, rank_candidates
from talentscout.domain.models import (
    CandidateAssessment,
    EvidenceReference,
    RequirementAssessment,
    RequirementStatus,
)

ROOT = Path(__file__).resolve().parents[2]
BRIEFS = {b["id"]: b["text"] for b in json.loads((ROOT / "data/briefs.json").read_text())}
REQS = [r.model_dump(mode="json") for r in fallback_interpret(BRIEFS["B005"]).requirements]
# B005: REQ-01 Kafka (PREFERRED), REQ-02 Java (PREFERRED), REQ-03..06 MANDATORY


def outcome(pid, *, kafka=False, java=False, strength=0.8):
    from talentscout.domain.models import HiringRequirement
    rows, scores = [], {}
    for raw in REQS:
        r = HiringRequirement.model_validate(raw)
        met = (r.classification.value == "MANDATORY" or (r.id == "REQ-01" and kafka)
               or (r.id == "REQ-02" and java))
        rows.append(RequirementAssessment(
            requirement_id=r.id, classification=r.classification,
            status=RequirementStatus.MET if met else RequirementStatus.NOT_MET,
            evidence=[EvidenceReference(profile_id=pid, field_path="summary", exact_text="x",
                                        profile_version=1)] if met else [], rationale="t"))
        scores[r.id] = strength
    return CandidateOutcome(CandidateAssessment(profile_id=pid, assessments=rows), scores, {}, 0, 0, 0, 0.0, 1.0)


def objs():
    from talentscout.domain.models import HiringRequirement
    return [HiringRequirement.model_validate(r) for r in REQS]


def test_default_ranking_is_unchanged_without_weights():
    outcomes = [outcome("A", kafka=True, strength=0.7), outcome("B", java=True, strength=0.9)]
    plain = rank_candidates(outcomes, objs())
    neutral = rank_candidates(outcomes, objs(), preference_weights={"REQ-01": 1.0, "REQ-02": 1.0})
    assert [(c.profile_id, c.score) for c in plain.qualified] == [(c.profile_id, c.score) for c in neutral.qualified]


def test_emphasis_changes_ordering_and_scores_but_never_eligibility():
    # B has stronger mandatory evidence; A alone evidences the preference the recruiter now cares about.
    outcomes = [outcome("A", kafka=True, strength=0.70), outcome("B", java=True, strength=0.80)]
    before = rank_candidates(outcomes, objs())
    after = rank_candidates(outcomes, objs(), preference_weights={"REQ-01": 5.0, "REQ-02": 0.25})
    assert [c.profile_id for c in before.qualified] == ["B", "A"]
    assert [c.profile_id for c in after.qualified] == ["A", "B"]  # genuine reordering
    assert {c.profile_id for c in before.qualified} == {c.profile_id for c in after.qualified}
    assert all(c.eligibility.value == "QUALIFIED" for c in after.qualified)
    assert after.qualified[0].score != before.qualified[1].score
    assert "weights applied" in after.qualified[0].explanation


def test_mandatory_weights_can_only_emphasise_evidence_never_weaken_or_change_eligibility():
    outcomes = [outcome("A", kafka=True, strength=0.7), outcome("B", java=True, strength=0.9)]
    base = rank_candidates(outcomes, objs())
    weakened = rank_candidates(outcomes, objs(), preference_weights={"REQ-03": 0.0, "REQ-05": 0.1})
    assert [(c.profile_id, c.score) for c in base.qualified] == [(c.profile_id, c.score) for c in weakened.qualified]
    # emphasising mandatory evidence strength reorders by that evidence; eligibility is untouched
    skewed = [outcome("A", kafka=True, strength=0.5), outcome("B", kafka=True, strength=0.5)]
    for o, strengths in zip(skewed, ({"REQ-03": 0.95, "REQ-04": 0.30}, {"REQ-03": 0.30, "REQ-04": 0.95}), strict=True):
        o.requirement_scores.update(strengths)
    plain = rank_candidates(skewed, objs())
    emphasised = rank_candidates(skewed, objs(), preference_weights={"REQ-04": 4.0})
    assert [c.profile_id for c in plain.qualified] == ["A", "B"]
    assert [c.profile_id for c in emphasised.qualified] == ["B", "A"]
    assert {c.eligibility.value for c in emphasised.qualified} == {"QUALIFIED"}


def test_text_feedback_maps_to_preferred_requirements_only():
    a = req.resolve_preference(REQS, "Prioritize Kafka over Java", None)
    assert a["applied"] and a["weights"] == {"REQ-01": 3.0, "REQ-02": 1.0}
    b = req.resolve_preference(REQS, "Java matters less", None)
    assert b["weights"] == {"REQ-02": 0.25}
    c = req.resolve_preference(REQS, "prefer candidates with strong event-stream processing", None)
    assert c["applied"] and c["weights"] == {"REQ-03": 3.0}  # emphasising mandatory evidence is allowed
    c2 = req.resolve_preference(REQS, "event-stream processing matters less", None)
    assert not c2["applied"] and c2["ignored"][0]["requirement_id"] == "REQ-03"  # weakening is refused
    d = req.resolve_preference(REQS, "thanks, looks good", None)
    assert not d["applied"] and d["ignored"] == []
    e = req.resolve_preference(REQS, "x", {"requirement_id": "REQ-04", "weight": 0.5})
    assert not e["applied"] and e["ignored"]


def test_fingerprint_is_stable_and_sensitive():
    f1 = req.preference_fingerprint({"REQ-01": 3.0})
    assert f1 == req.preference_fingerprint({"REQ-01": 3.0}) != req.preference_fingerprint({"REQ-01": 2.0})
    state = req.apply_preference(initial_state("b", "s", "e"), {"weights": {"REQ-01": 3.0}})
    assert state["preference_version"] == 1 and state["rerank_pending"] and state["preference_fingerprint"] == f1
    state = req.apply_preference(state, {"weights": {"REQ-01": 1.0}})  # back to neutral: weight removed
    assert state["preference_weights"] == {} and state["preference_version"] == 2


def _state(outcomes, weights=None, version=0):
    state = initial_state(BRIEFS["B005"], "ses_x", "exe_x", AgentLimits(max_search_calls=4))
    state["requirements"] = REQS
    state["status"] = "RUNNING"
    state["assessments"] = {o.assessment.profile_id: {
        "assessment": o.assessment.model_dump(mode="json"), "scores": o.requirement_scores, "flags": {},
        "model_calls": 0, "input_tokens": 0, "output_tokens": 0, "estimated_cost_usd": 0.0,
        "elapsed_ms": 1.0, "failures": []} for o in outcomes}
    state["assessed_ids"] = list(state["assessments"])
    if weights:
        state["preference_weights"], state["preference_version"], state["rerank_pending"] = weights, version, True
    return state


def _agent(tmp_path):
    enc = type("E", (), {"model_version": "v", "dimensions": 4, "encode": lambda s, t: None})()
    return RecruitingAgent(None, tmp_path, encoder=enc)


def test_observe_reranks_existing_assessments_and_explains_the_change(tmp_path):
    outcomes = [outcome("A", kafka=True, strength=0.70), outcome("B", java=True, strength=0.80)]
    agent = _agent(tmp_path)
    state = _state(outcomes)
    state = asyncio.run(agent._observe(state))
    assert [q["profile_id"] for q in state["qualified"]] == ["B", "A"]
    state.update(preference_weights={"REQ-01": 5.0, "REQ-02": 0.25}, preference_version=1,
                 preference_fingerprint=req.preference_fingerprint({"REQ-01": 5.0, "REQ-02": 0.25}),
                 rerank_pending=True)
    state = asyncio.run(agent._observe(state))  # no search, no new reads: only re-ranking
    agent.close()
    assert [q["profile_id"] for q in state["qualified"]] == ["A", "B"]
    report = state["rerank_report"]
    assert report["order_changed"] and report["scores_changed"] and report["preference_version"] == 1
    assert report["order_before"] == ["B", "A"] and report["order_after"] == ["A", "B"]
    assert not state["rerank_pending"]
    assert {m["profile_id"] for m in report["moved"]} == {"A", "B"}


def test_emphasised_preference_that_top_candidates_lack_triggers_a_new_search_once(tmp_path):
    outcomes = [outcome(f"P{i}", java=True, strength=0.9 - i * 0.01) for i in range(5)]  # nobody has Kafka
    agent = _agent(tmp_path)
    state = _state(outcomes, {"REQ-01": 3.0}, 1)
    state["clarification_questions"] = []
    state = asyncio.run(agent._observe(state))
    assert len(state["qualified"]) == 5
    action = fallback_plan(state)  # five qualified would normally mean "stop"
    assert action.type == ActionType.SEMANTIC and "Kafka" in action.query
    assert "emphasised" in action.rationale
    state["fingerprints"] = [*state["fingerprints"],
                             __import__("talentscout.agent.state", fromlist=["fingerprint"]).fingerprint(
                                 action.query, "semantic", {})]
    assert fallback_plan(state).type == ActionType.SHORTLIST  # not repeated: bounded
    agent.close()


def test_no_search_when_every_top_candidate_already_evidences_the_emphasised_preference(tmp_path):
    outcomes = [outcome(f"P{i}", kafka=True) for i in range(5)]
    agent = _agent(tmp_path)
    state = _state(outcomes, {"REQ-01": 3.0}, 1)
    state = asyncio.run(agent._observe(state))
    assert preference_search_action(state) is None  # searching cannot improve the shortlist
    assert fallback_plan(state).type == ActionType.SHORTLIST
    agent.close()
    assert rerank_report(state)["preference_version"] == 1
