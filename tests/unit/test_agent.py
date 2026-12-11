"""Slice 4 adaptation, boundary and MCP integration tests."""
import asyncio
import json
from pathlib import Path

import numpy as np

from talentscout.agent.graph import RecruitingAgent
from talentscout.agent.interpret import (
    Interpretation,
    fallback_interpret,
    normalize_interpretation_payload,
    validate_interpretation,
)
from talentscout.agent.mcp_client import MCPToolClient
from talentscout.agent.policy import apply_feedback, fallback_plan, validate_action
from talentscout.agent.state import ActionType, AgentAction, AgentLimits, initial_state

ROOT = Path(__file__).resolve().parents[2]


class TinyEncoder:
    model_version = "agent-test"
    dimensions = 2

    def encode(self, texts):
        return np.asarray([[1.0, 0.0] for _ in texts], dtype=np.float32)


class EmptyClient:
    def __init__(self):
        self.calls = []

    async def call(self, name, arguments):
        self.calls.append((name, arguments))
        if name == "search_candidates":
            return {"hits": [], "diagnostics": {"returned": 0}, "index_version": "test"}
        return {"profiles": [], "missing": arguments["candidate_ids"]}


def test_interpret_mandatory_preference_and_clarification():
    result = fallback_interpret("Must have production Kafka; Python preferred. Bengaluru, 5–8 years.")
    by_skill = {r.required_skill: r for r in result.requirements if r.required_skill}
    assert by_skill["Kafka"].classification.value == "MANDATORY"
    assert by_skill["Python"].classification.value == "PREFERRED"
    assert any(r.kind == "experience" for r in result.requirements)
    vague = fallback_interpret("Experienced engineer for AI-powered products and customer collaboration")
    assert vague.clarification_questions
    assert not any(r.classification.value == "MANDATORY" for r in vague.requirements)


def test_live_interpretation_downgrades_invented_mandatory_skill():
    raw = {"requirements": [{"id": "REQ-01", "original_wording": "Spring Boot",
            "classification": "mandatory", "kind": "skill",
            "attributes": {"required_skill": "Spring Boot"}}],
           "clarification_questions": [{"question": "Is Spring Boot required?"}]}
    result = validate_interpretation(
        Interpretation.model_validate(normalize_interpretation_payload(raw)),
        "Must have Java experience")
    assert result.requirements[0].classification.value == "INFERRED_CAPABILITY"
    assert result.validation_adjustments


def test_live_interpretation_grounds_alias_and_explicit_preference():
    raw = {"requirements": [
        {"id": "REQ-01", "text": "Kafka", "classification": "MANDATORY", "kind": "skill",
         "required_skill": "Apache Kafka"},
        {"id": "REQ-02", "text": "Product engineering experience preferred",
         "classification": "INFERRED_CAPABILITY", "kind": "experience"}],
        "clarification_questions": []}
    result = validate_interpretation(Interpretation.model_validate(raw),
        "Strong Kafka. Product engineering experience preferred.")
    assert result.requirements[0].classification.value == "MANDATORY"
    assert result.requirements[0].required_skill == "Kafka"
    assert result.requirements[1].classification.value == "PREFERRED"
    assert result.requirements[1].kind == "context"


def test_explicit_experience_does_not_pause_on_generic_seniority():
    raw = {"requirements": [
        {"id": "REQ-01", "text": "Senior backend engineer", "classification": "UNKNOWN",
         "kind": "context"},
        {"id": "REQ-02", "text": "5–8 years", "classification": "MANDATORY",
         "kind": "experience", "min_years": 5, "max_years": 8}],
        "clarification_questions": ["Must this be remote?"]}
    result = validate_interpretation(Interpretation.model_validate(raw),
        "Senior backend engineer with 5–8 years of experience")
    assert result.requirements[0].classification.value == "INFERRED_CAPABILITY"
    assert not result.clarification_questions


def test_unnamed_skill_and_preference_kind_are_grounded():
    raw = {"requirements": [
        {"id": "REQ-01", "text": "demonstrated scalable distributed systems experience",
         "classification": "MANDATORY", "kind": "skill"},
        {"id": "REQ-02", "text": "Product engineering experience preferred",
         "classification": "INFERRED_CAPABILITY", "kind": "preference"}],
        "clarification_questions": []}
    result = validate_interpretation(Interpretation.model_validate(raw),
        "Demonstrated scalable distributed systems experience. Product engineering experience preferred.")
    assert result.requirements[0].kind == "context"
    assert result.requirements[0].work_context == "scalable distributed systems"
    assert result.requirements[1].classification.value == "PREFERRED"
    assert result.requirements[1].work_context == "product engineering"


def test_distributed_systems_is_work_context_even_if_model_names_skill():
    raw = {"requirements": [{"id": "REQ-01", "text": "scalable distributed systems experience",
                            "classification": "MANDATORY", "kind": "skill",
                            "required_skill": "scalable distributed systems"}],
           "clarification_questions": []}
    result = validate_interpretation(Interpretation.model_validate(raw),
                                     "Must have scalable distributed systems experience")
    assert result.requirements[0].kind == "context"
    assert result.requirements[0].required_skill is None


def test_counterfactual_planning_and_repeat_prevention():
    state = initial_state("Production Kafka", "s", "e", AgentLimits(max_search_calls=4))
    state["requirements"] = [r.model_dump(mode="json") for r in fallback_interpret("Must have Kafka").requirements]
    first = fallback_plan(state)
    assert first.type == ActionType.EXACT
    state["strategy_history"] = [{"strategy": "exact"}]
    state["observation"] = {"new": 1, "duplicate_rate": .1}
    assert fallback_plan(state).type == ActionType.SEMANTIC
    state["observation"] = {"new": 12, "duplicate_rate": .9}
    assert fallback_plan(state).type == ActionType.ADJACENT
    from talentscout.agent.state import fingerprint
    repeated = AgentAction(type=ActionType.EXACT, query="Kafka", rationale="repeat")
    state["fingerprints"] = [fingerprint("Kafka", "exact", {})]
    try:
        validate_action(state, repeated)
    except ValueError:
        pass
    else:
        raise AssertionError("identical search was accepted")


def test_graph_clarification_resume_and_feedback(tmp_path):
    client = EmptyClient()
    agent = RecruitingAgent(client, tmp_path, encoder=TinyEncoder())
    state = initial_state("Experienced engineer for AI-powered products", "s", "e")
    try:
        paused = asyncio.run(agent.run(state))
        assert paused["status"] == "AWAITING_CLARIFICATION"
        assert not client.calls
        restored = json.loads(json.dumps(paused))
        restored["clarification_responses"] = {restored["clarification_questions"][0]: "No minimum"}
        resumed = asyncio.run(agent.run(restored))
        assert resumed["status"] == "STOPPED"
        assert [s["strategy"] for s in resumed["strategy_history"]][:2] == ["exact", "semantic"]
        changed = apply_feedback(resumed, "Make Kafka mandatory")
        assert changed["status"] == "AWAITING_REQUIREMENT_APPROVAL"
        assert changed["proposal"]["approved"] is False
    finally:
        agent.close()


def test_actual_stdio_mcp_discovery_search_read_and_reject():
    async def check():
        async with MCPToolClient(ROOT, lexical_test_only=True) as client:
            names = {tool["name"] for tool in await client.discover()}
            assert names == {"search_candidates", "read_candidate_profiles", "save_approved_shortlist"}
            page = await client.call("search_candidates", {"query": "production Kafka",
                                                           "strategy": "exact", "top_k": 2})
            ids = [h["profile_id"] for h in page["hits"]]
            assert ids
            result = await client.call("read_candidate_profiles", {"candidate_ids": ids})
            assert {p["id"] for p in result["profiles"]} == set(ids)
            try:
                await client.call("save_approved_shortlist", {"session_id": "s", "proposal_id": "p",
                    "requirement_version": 1, "approval_reference": "forged", "candidate_ids": ids[:1],
                    "idempotency_key": "i"})
            except RuntimeError as exc:
                assert "approval" in str(exc).lower()
            else:
                raise AssertionError("unauthorized save succeeded")
    asyncio.run(check())


class _NeverCalledModel:
    model_id = "stub"

    async def complete_json(self, *args, **kwargs):  # pragma: no cover - must not be reached
        raise AssertionError("model must not be called once its budget is spent")


def test_strict_live_planner_falls_back_when_model_budget_is_spent(tmp_path):
    """Slice 7 smoke-test defect: assessment adjudication consumed the shared call budget and the
    next live planning call crashed the execution. Budget exhaustion must degrade to the
    deterministic policy (recorded in the trace); real provider failures still raise."""
    agent = RecruitingAgent(EmptyClient(), tmp_path, model=_NeverCalledModel(), encoder=TinyEncoder(),
                            strict_live=True)
    try:
        state = initial_state("Backend engineer with Kafka, 5 years", "s", "e",
                              AgentLimits(max_model_calls=2))
        interpretation = fallback_interpret(state["brief_text"])
        state["requirements"] = [r.model_dump(mode="json") for r in interpretation.requirements]
        state["usage"]["model_calls"] = 2  # spent, e.g. by assessment adjudication
        planned = asyncio.run(agent._plan(state))
        trace = planned["traces"][-1]
        assert trace["detail"]["planner_fallback"] == "model_budget_exhausted"
        assert trace["detail"]["source"] != "live_model"
        assert planned["current_action"]["type"].startswith("search")
    finally:
        agent.close()
