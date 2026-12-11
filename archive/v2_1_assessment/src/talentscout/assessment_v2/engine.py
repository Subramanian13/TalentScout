"""V2 assessment engine: same public surface and execution bounds as V1, generic evidence policy inside."""
import asyncio
import hashlib
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from talentscout.assessment.cache import AssessmentCache
from talentscout.assessment.engine import ASSESSMENT_DATE, AssessmentOverloaded, BudgetState
from talentscout.assessment.evidence import extract, validate_segment
from talentscout.assessment.ranking import CandidateOutcome
from talentscout.assessment.requirements import requirement_fingerprint
from talentscout.assessment.scoring import CapabilityScorer
from talentscout.assessment_v2 import (
    ALGORITHM_VERSION,
    ESCALATION_POLICY_VERSION,
    EVIDENCE_POLICY_VERSION,
    PROMPT_VERSION,
    adjudication,
    policy,
)
from talentscout.assessment_v2.retrieval import EvidenceRetriever
from talentscout.domain.models import (
    CandidateAssessment,
    CandidateProfile,
    ExecutionBudget,
    HiringRequirement,
    RequirementStatus,
)
from talentscout.domain.ports import PermanentPortError, RetryablePortError
from talentscout.infrastructure.models.openai_compatible import ModelResponseError
from talentscout.retrieval.semantic import EmbeddingCache, TextEncoder

MAX_REQUIREMENTS_PER_CALL = 8


def _source_digest() -> str:
    """Hash of the decision logic itself, so a code change can never be served from an older cache entry."""
    package = Path(__file__).parent
    return hashlib.sha256(b"".join((package / n).read_bytes() for n in
                                   ("lang.py", "policy.py", "retrieval.py", "adjudication.py"))).hexdigest()


def config_fingerprint() -> str:
    payload = {"source": _source_digest(), "algorithm": ALGORITHM_VERSION, "prompt": PROMPT_VERSION,
               "evidence_policy": EVIDENCE_POLICY_VERSION, "escalation_policy": ESCALATION_POLICY_VERSION,
               "relevance_floor": policy.RELEVANCE_FLOOR, "content_met_coverage": policy.CONTENT_MET_COVERAGE, "semantic_relevant": policy.SEMANTIC_RELEVANT,
               "support_semantic": adjudication.SUPPORT_SEMANTIC, "system": adjudication.SYSTEM_PROMPT}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]


class AssessmentEngineV2:
    def __init__(self, encoder: TextEncoder, embedding_cache_dir: Path, assessment_cache_dir: Path, *,
                 model=None, max_parallel_assessments: int = 4, max_parallel_model_calls: int = 2,
                 max_segments: int = 256, max_context_chars: int = 9000, shared=None):
        self.encoder = encoder
        if shared is not None:
            self.embed_cache, self.scorer = shared.embed_cache, shared.scorer
            self.cache, self.executor = shared.cache, shared.executor
            self._owns_resources = False
            shared.reuse_count += 1
        else:
            self.embed_cache = EmbeddingCache(embedding_cache_dir, encoder)
            self.scorer = CapabilityScorer(encoder, self.embed_cache)  # only .prepare() (per-profile vectors) is used
            self.cache = AssessmentCache(assessment_cache_dir)
            self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="assessment-v2-cpu")
            self._owns_resources = True
        self.retriever = EvidenceRetriever(self.embed_cache)
        self.model = model
        self.assessment_semaphore = asyncio.Semaphore(max_parallel_assessments)
        self.model_semaphore = asyncio.Semaphore(max_parallel_model_calls)
        self.max_segments = max_segments
        self.max_context_chars = max_context_chars
        self.fingerprint = config_fingerprint()

    def close(self) -> None:
        if self._owns_resources:
            self.executor.shutdown(wait=True, cancel_futures=True)

    def cache_key(self, profile: CandidateProfile, requirements: list[HiringRequirement], model_id: str) -> str:
        profile_hash = hashlib.sha256(json.dumps(profile.model_dump(exclude={"name"}, mode="json"),
                                                 sort_keys=True).encode()).hexdigest()
        payload = {"profile_id": profile.id, "profile_version": profile.profile_version, "profile_hash": profile_hash,
                   "requirements": [requirement_fingerprint(r) for r in requirements],
                   "requirement_versions": [r.version for r in requirements], "config": self.fingerprint,
                   "algorithm": ALGORITHM_VERSION, "prompt": PROMPT_VERSION, "model_id": model_id,
                   "assessment_date": ASSESSMENT_DATE.isoformat()}
        return "v2-" + hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()

    def _deterministic(self, profile: CandidateProfile, requirements: list[HiringRequirement]):
        segments, chronology = extract(profile, max_segments=self.max_segments)
        if not all(validate_segment(profile, s) for s in segments):
            raise ValueError("source evidence failed exact validation")
        vectors = self.scorer.prepare(profile, segments)  # one embedding pass per candidate, cached by content
        view = policy.ProfileView.build(profile, segments, chronology)
        decisions, ranked = [], {}
        for requirement in requirements:
            items = self.retriever.rank(requirement, segments, vectors)
            ranked[id(requirement)] = items
            decisions.append(policy.evaluate(requirement, view, items))
        return view, decisions, ranked

    async def _adjudicate(self, view, targets, originals, state: BudgetState, timeout: float):
        """One model call for up to MAX_REQUIREMENTS_PER_CALL unresolved requirements of ONE candidate."""
        prompt = adjudication.build_prompt(view, targets, max_chars=self.max_context_chars)
        messages = prompt.messages
        output_limit = min(3000, max(500, 260 * len(targets)))
        text = json.dumps(messages)
        failures, results = [], {}
        if not state.permits(text, output_limit):
            return results, ["MODEL_BUDGET_EXHAUSTED"]
        try:
            await asyncio.wait_for(self.model_semaphore.acquire(), timeout=min(.1, timeout))
        except TimeoutError:
            return results, ["MODEL_OVERLOADED"]
        try:
            for attempt in range(2):
                if not state.reserve(text, output_limit):
                    failures.append("MODEL_BUDGET_EXHAUSTED")
                    break
                try:
                    payload, usage = await asyncio.wait_for(self.model.complete_json(
                        messages, max_output_tokens=output_limit, timeout=timeout), timeout=timeout)
                    state.add(usage)
                    try:
                        batch = adjudication.ModelDecisionBatch.model_validate(payload)
                    except ValidationError as exc:
                        raise ModelResponseError("malformed adjudication schema") from exc
                    rows = {r.requirement_id: r for r in batch.decisions}
                    for lid, req in prompt.local_ids.items():
                        row = rows.get(lid)
                        if row is None:
                            failures.append("MODEL_MISSING_DECISION")
                            continue
                        accepted, failure = adjudication.validate(view, req, row, prompt.passages[lid],
                                                                  originals[req.id])
                        results[req.id] = (accepted, failure)
                        if failure:
                            failures.append(failure)
                    return results, failures
                except (ModelResponseError, ValueError, TimeoutError, RetryablePortError) as exc:
                    failures.append(type(exc).__name__)
                    if attempt == 0:
                        messages = messages + [{"role": "system", "content": "Previous response invalid. Return only the JSON schema requested."}]
                    else:
                        break
                except PermanentPortError as exc:
                    failures.append(type(exc).__name__)
                    break
            return {}, failures
        finally:
            self.model_semaphore.release()

    async def assess_candidate(self, profile: CandidateProfile, requirements: list[HiringRequirement],
                               budget: ExecutionBudget, *, timeout: float = 30.0,
                               shared_state: BudgetState | None = None, baseline: bool = False) -> CandidateOutcome:
        if baseline:
            raise ValueError("the LLM-only baseline is a V1 configuration; V2 has no baseline mode")
        if not requirements:
            raise ValueError("at least one requirement is required")
        if budget.deadline is not None:
            deadline = budget.deadline.replace(tzinfo=UTC) if budget.deadline.tzinfo is None else budget.deadline
            remaining = (deadline - datetime.now(UTC)).total_seconds()
            if remaining <= 0:
                raise TimeoutError("assessment execution deadline exceeded")
            timeout = min(timeout, remaining)
        model_id = self.model.model_id if self.model else "deterministic-only"
        key = self.cache_key(profile, requirements, model_id)
        cached = self.cache.get(key)
        if cached:
            return CandidateOutcome(CandidateAssessment.model_validate(cached["assessment"]), cached["scores"],
                                    {k: tuple(v) for k, v in cached["flags"].items()}, 0, 0, 0, 0.0, 0.0, True)
        try:
            await asyncio.wait_for(self.assessment_semaphore.acquire(), timeout=.1)
        except TimeoutError as exc:
            raise AssessmentOverloaded("assessment concurrency limit reached") from exc
        started = time.perf_counter()
        failures: list[str] = []
        try:
            loop = asyncio.get_running_loop()
            future = loop.run_in_executor(self.executor, lambda: self._deterministic(profile, requirements))
            try:
                view, decisions, ranked = await asyncio.wait_for(asyncio.shield(future), timeout=timeout)
            except TimeoutError:
                await future  # keep backpressure until the running worker exits
                raise
            final = {d.assessment.requirement_id: d.assessment for d in decisions}
            flags = {d.assessment.requirement_id: set(d.flags) for d in decisions}
            scores = {d.assessment.requirement_id: d.score for d in decisions}
            state = shared_state or BudgetState(budget.max_model_calls, budget.max_input_tokens, budget.max_output_tokens)
            before = (state.calls, state.input_tokens, state.output_tokens, state.cost_usd)
            targets = [(req, ranked[id(req)]) for req, d in zip(requirements, decisions, strict=True)
                       if d.escalate and d.assessment.status == RequirementStatus.UNKNOWN]
            if targets and self.model is not None:
                for d in decisions:
                    if d.escalate:
                        flags[d.assessment.requirement_id].add("ESCALATED_" + d.reason.upper())
                for start in range(0, len(targets), MAX_REQUIREMENTS_PER_CALL):
                    results, errors = await self._adjudicate(view, targets[start:start + MAX_REQUIREMENTS_PER_CALL],
                                                             final, state, timeout)
                    failures.extend(errors)
                    for rid, (assessment, failure) in results.items():
                        final[rid] = assessment
                        if failure:
                            flags[rid].add(failure)
                        elif assessment.status != RequirementStatus.UNKNOWN:
                            flags[rid].add("MODEL_RESOLVED")
            assessment = CandidateAssessment(profile_id=profile.id, assessments=[final[r.id] for r in requirements])
            delta = lambda cur, prev: cur - prev if cur is not None and prev is not None else None
            flag_out = {k: tuple(sorted(v)) for k, v in flags.items()}
            outcome = CandidateOutcome(assessment, scores, flag_out, state.calls - before[0],
                                       delta(state.input_tokens, before[1]), delta(state.output_tokens, before[2]),
                                       delta(state.cost_usd, before[3]), (time.perf_counter() - started) * 1000,
                                       False, tuple(failures))
            # Validation rejections (MODEL_*) are deterministic for this prompt+config and cache safely;
            # transport, budget and overload failures are not cached so a later run can retry.
            retryable = {"MODEL_BUDGET_EXHAUSTED", "MODEL_OVERLOADED", "MODEL_MISSING_DECISION"}
            if not any(f in retryable or not f.startswith("MODEL_") for f in failures):
                self.cache.set(key, {"assessment": assessment.model_dump(mode="json"), "scores": scores,
                                     "flags": flag_out}, complete=True)
            return outcome
        finally:
            self.assessment_semaphore.release()

    async def assess_pool(self, profiles: list[CandidateProfile], requirements: list[HiringRequirement],
                          budget: ExecutionBudget, *, baseline: bool = False) -> list[CandidateOutcome]:
        limit = min(len(profiles), budget.max_candidates, budget.max_assessments)
        results = []
        parallel = 1 if self.model else min(budget.max_parallel_assessments, 8)
        state = BudgetState(budget.max_model_calls, budget.max_input_tokens, budget.max_output_tokens)
        for start in range(0, limit, parallel):
            tasks = [self.assess_candidate(p, requirements, budget, shared_state=state, baseline=baseline)
                     for p in profiles[start:start + parallel]]
            results.extend(await asyncio.gather(*tasks))
        return results
