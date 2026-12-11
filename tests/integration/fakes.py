"""Scripted agent used for fast state-machine tests (deterministic, no retrieval, no LLM).

It is clearly NOT the real agent: it emits the same node/state shapes the LangGraph agent produces
(real CandidateAssessment/ranking domain objects) so persistence, approval and MCP paths are real.
"""
import asyncio
import json
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from talentscout.assessment.ranking import CandidateOutcome, rank_candidates
from talentscout.domain.models import (
    CandidateAssessment,
    Classification,
    EvidenceReference,
    HiringRequirement,
    RequirementAssessment,
    RequirementStatus,
)

ROOT = Path(__file__).resolve().parents[2]
PROFILES = json.loads((ROOT / "data/profiles.json").read_text())
IDS = [p["id"] for p in PROFILES[:8]]
VERSIONS = {p["id"]: p.get("profile_version", 1) for p in PROFILES}
TITLES = {p["id"]: p.get("title") or "engineer" for p in PROFILES}
# REQ-02 (Kafka, preferred) status per candidate index
KAFKA = [RequirementStatus.MET, RequirementStatus.MET, RequirementStatus.NOT_MET,
         RequirementStatus.NOT_MET, RequirementStatus.UNKNOWN, RequirementStatus.UNKNOWN,
         RequirementStatus.MET, RequirementStatus.NOT_MET]


def base_requirements():
    return [HiringRequirement(id="REQ-01", text="Python", classification=Classification.MANDATORY,
                              kind="skill", required_skill="Python").model_dump(mode="json"),
            HiringRequirement(id="REQ-02", text="Kafka", classification=Classification.PREFERRED,
                              kind="skill", required_skill="Kafka").model_dump(mode="json")]


class Script:
    """Behaviour switches shared with a test."""

    def __init__(self, *, delay: float = 0.0, fail_first: int = 0, block: threading.Event | None = None):
        self.delay = delay
        self.fail_first = fail_first
        self.block = block
        self.runs = 0
        self.lock = threading.Lock()
        self.active = 0
        self.max_active = 0


class ScriptedAgent:
    def __init__(self, script: Script):
        self.script = script

    def close(self):
        pass

    def _trace(self, state, action, rationale, error=None):
        return {"session_id": state["session_id"], "execution_id": state["execution_id"],
                "step": state["steps"], "timestamp": "t", "action": action, "rationale": rationale,
                "observation": {}, "detail": {"scripted": True},
                "candidate_counts": {"retrieved": len(state["retrieved_ids"]),
                                     "assessed": len(state["assessed_ids"]),
                                     "qualified": len(state["qualified"]),
                                     "provisional": len(state["provisional"])},
                "requirement_version": state["requirement_version"], "model_id": None,
                "usage": dict(state["usage"]), "latency_ms": 1.0, "error": error,
                "stop_reason": state.get("stop_reason")}

    async def _pause(self):
        if self.script.block is not None:
            while not self.script.block.is_set():
                await asyncio.sleep(0.05)
        if self.script.delay:
            await asyncio.sleep(self.script.delay)

    def _outcomes(self, state):
        reqs = [HiringRequirement.model_validate(r) for r in state["requirements"]]
        outcomes, assessments = [], {}
        for index, pid in enumerate(IDS):
            rows = []
            for req in reqs:
                status = (RequirementStatus.MET if req.id == "REQ-01" else KAFKA[index])
                evidence = ([EvidenceReference(profile_id=pid, field_path="title", exact_text=TITLES[pid],
                                               profile_version=VERSIONS[pid])]
                            if status == RequirementStatus.MET else [])
                rows.append(RequirementAssessment(requirement_id=req.id,
                                                  classification=req.classification, status=status,
                                                  evidence=evidence, rationale="scripted"))
            assessment = CandidateAssessment(profile_id=pid, assessments=rows)
            scores = {r.id: 0.9 - index * 0.05 for r in reqs}
            outcomes.append(CandidateOutcome(assessment, scores, {}, 0, 0, 0, 0.0, 1.0))
            assessments[pid] = {"assessment": assessment.model_dump(mode="json"), "scores": scores,
                                "flags": {}, "model_calls": 0, "input_tokens": 0,
                                "output_tokens": 0, "estimated_cost_usd": 0.0, "elapsed_ms": 1.0,
                                "failures": []}
        return reqs, outcomes, assessments

    async def stream(self, state):
        script = self.script
        with script.lock:
            script.runs += 1
            script.active += 1
            script.max_active = max(script.max_active, script.active)
            run_number = script.runs
        try:
            if run_number <= script.fail_first:
                raise RuntimeError("scripted transient failure")
            s = dict(state)
            s["usage"] = dict(s["usage"])
            s["traces"] = list(s.get("traces", []))
            if s.get("reassess_pending"):
                pass
            elif not s["requirements"]:
                s["requirements"] = base_requirements()
                s["status"] = "RUNNING"
                if "AMBIGUOUS" in s["brief_text"]:
                    s["clarification_questions"] = ["What is the minimum years of experience?"]
                s["traces"].append(self._trace(s, "interpret_brief", "scripted interpretation"))
                await self._pause()
                yield "interpret", dict(s)
            if s["clarification_questions"] and not s["clarification_responses"]:
                s["status"], s["stop_reason"] = "AWAITING_CLARIFICATION", "RECRUITER_CLARIFICATION_REQUIRED"
                s["traces"].append(self._trace(s, "await_human_input", "needs clarification"))
                yield "clarify", dict(s)
                return
            if not s.get("reassess_pending") and not s["pending_ids"]:  # router: pending -> assess
                s["steps"] += 1
                s["usage"]["search_calls"] += 1
                s["retrieved_ids"], s["pending_ids"] = list(IDS), list(IDS)
                s["strategy_history"] = [{"strategy": "exact", "new": len(IDS)}]
                s["traces"].append(self._trace(s, "search_candidates", "scripted search"))
                await self._pause()
                yield "search", dict(s)
            reqs, outcomes, assessments = self._outcomes(s)
            s["assessments"], s["assessed_ids"] = assessments, list(IDS)
            s["profile_versions"] = {pid: VERSIONS[pid] for pid in IDS}
            s["pending_ids"], s["reassess_pending"] = [], False
            s["usage"]["unique_assessments"] = len(IDS)
            s["traces"].append(self._trace(s, "assess_new_candidates", "scripted assessment"))
            yield "assess", dict(s)
            ranking = rank_candidates(outcomes, reqs)
            s["qualified"] = [r.__dict__ for r in ranking.qualified]
            s["provisional"] = [r.__dict__ for r in ranking.provisional]
            s["excluded_count"] = ranking.excluded_count
            s["traces"].append(self._trace(s, "observe", "scripted observation"))
            await self._pause()
            yield "observe", dict(s)
            s["status"], s["stop_reason"] = "STOPPED", "SUFFICIENT_QUALIFIED"
            s["proposal"] = {"qualified": s["qualified"][:5], "provisional": s["provisional"],
                             "transferable_provisional": [], "excluded_count": s["excluded_count"],
                             "requires_human_approval_to_save": True}
            s["traces"].append(self._trace(s, "produce_shortlist", "scripted shortlist"))
            yield "finish", dict(s)
        finally:
            with script.lock:
                script.active -= 1


def scripted_factory(script: Script):
    @asynccontextmanager
    async def factory(job):
        yield ScriptedAgent(script)
    return factory
