"""Slice 7.3: freeze the CURRENT runtime configuration (V2.2; V2.1 manifest kept as historical, see check-historical) separately from the historical V1 freeze.

`write` records source hashes, model id, prompt/evidence/escalation versions, retrieval configuration and execution
budgets BEFORE any fresh-validation prediction. `check` fails if any of it changed. The V1 manifest
(outputs/slice7/final_config_manifest.json) is never rewritten; V1 files that the runtime evolved (agent/graph.py) are
verified through the byte-identical archive copy plus this manifest (see scripts/freeze_final_config.py)."""
import hashlib
import json
import platform
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "outputs/slice73/v2_2_runtime_manifest.json"
V21_MANIFEST = ROOT / "outputs/slice72/v2_runtime_manifest.json"
V21_ARCHIVE = ROOT / "archive/v2_1_assessment"
V2_SOURCES = sorted(str(p.relative_to(ROOT)) for p in (ROOT / "src/talentscout/assessment_v2").glob("*.py"))
RUNTIME_SOURCES = ["src/talentscout/agent/graph.py", "src/talentscout/application/agent_factory.py",
                   "src/talentscout/application/settings.py", "src/talentscout/domain/models.py",
                   "src/talentscout/retrieval/semantic.py", "src/talentscout/infrastructure/models/openai_compatible.py",
                   "scripts/evaluate_v2.py", "scripts/evaluate_challenge.py"]
SUPERSEDED_V1 = ["src/talentscout/agent/graph.py"]


def sha(path: str) -> str:
    return hashlib.sha256((ROOT / path).read_bytes()).hexdigest()


def snapshot() -> dict:
    sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
    from talentscout.agent.state import AgentLimits
    from talentscout.application.settings import AppSettings
    from talentscout.assessment_v2 import (
        ALGORITHM_VERSION,
        ESCALATION_POLICY_VERSION,
        EVIDENCE_POLICY_VERSION,
        PROMPT_VERSION,
        adjudication,
        policy,
    )
    from talentscout.assessment_v2.engine import MAX_REQUIREMENTS_PER_CALL, config_fingerprint
    from talentscout.config import Settings
    from talentscout.domain.models import ExecutionBudget
    from talentscout.retrieval.semantic import MODEL_ID, MODEL_REVISION, VectorConfig

    settings = Settings(_env_file=ROOT / ".env")
    return {
        "runtime_default_assessment_engine": AppSettings.model_fields["assessment_engine"].default,
        "assessment": {"algorithm_version": ALGORITHM_VERSION, "prompt_version": PROMPT_VERSION,
                       "evidence_policy": EVIDENCE_POLICY_VERSION, "escalation_policy": ESCALATION_POLICY_VERSION,
                       "config_fingerprint": config_fingerprint(),
                       "thresholds": {"content_met_coverage": policy.CONTENT_MET_COVERAGE,
                                      "semantic_relevant": policy.SEMANTIC_RELEVANT,
                                      "relevance_floor_mandatory": policy.RELEVANCE_FLOOR,
                                      "adjudication_support_semantic": adjudication.SUPPORT_SEMANTIC},
                       "requirements_per_model_call": MAX_REQUIREMENTS_PER_CALL,
                       "retrieval_per_requirement": {"top_k": 4, "max_negative": 2, "max_context": 3},
                       "modes": {"semantic": "live model configured", "deterministic": "no model; explicitly identified in traces"}},
        "retrieval": {"strategy": "hybrid", "encoder": MODEL_ID, "encoder_revision": MODEL_REVISION,
                      "hnsw": VectorConfig().__dict__},
        "model": {"model_id": settings.llm_model, "base_url_host": settings.llm_base_url.split("/")[2],
                  "input_usd_per_million": settings.llm_input_usd_per_million,
                  "output_usd_per_million": settings.llm_output_usd_per_million,
                  "timeout_seconds": settings.llm_timeout_seconds},
        "agent": {"default_limits": AgentLimits().model_dump()},
        "assessment_budget": ExecutionBudget(max_candidates=100, max_assessments=100, max_model_calls=1000,
                                             max_parallel_assessments=1).model_dump(mode="json"),
    }


def build() -> dict:
    return {"purpose": "final V2.2 runtime configuration, frozen before fresh validation predictions",
            "source_sha256": {p: sha(p) for p in [*V2_SOURCES, *RUNTIME_SOURCES]},
            "supersedes_v1_files": {p: "historical copy: archive/v1_assessment/" + p for p in SUPERSEDED_V1},
            "historical_v1_manifest": "outputs/slice7/final_config_manifest.json",
            "python": platform.python_version(), "configuration": snapshot(),
            "annotation_policy": {"path": "evaluation/annotation_policy_v2.md",
                                  "sha256": sha("evaluation/annotation_policy_v2.md")},
            "fresh_validation_predictions_generated": False}


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else "check"
    if command == "write":
        MANIFEST.parent.mkdir(parents=True, exist_ok=True)
        MANIFEST.write_text(json.dumps(build(), indent=2, sort_keys=True) + "\n")
        print("wrote", MANIFEST.relative_to(ROOT))
    elif command == "check-historical":
        # V2.1 measured results stay verifiable: the archived sources must match the V2.1 manifest, byte for byte.
        saved = json.loads(V21_MANIFEST.read_text())
        sums = json.loads((V21_ARCHIVE / "SHA256SUMS.json").read_text())
        bad = [k for k, v in sums.items() if hashlib.sha256((V21_ARCHIVE / k).read_bytes()).hexdigest() != v]
        for k, v in saved["source_sha256"].items():
            a = V21_ARCHIVE / k
            if k.startswith("src/talentscout/assessment_v2") and a.exists() and hashlib.sha256(a.read_bytes()).hexdigest() != v:
                bad.append(k)
        if bad:
            sys.exit(f"HISTORICAL V2.1 ARCHIVE CHANGED: {bad}")
        print("historical V2.1 archive matches its manifest")
    else:
        saved, current = json.loads(MANIFEST.read_text()), build()
        diffs = [k for k in current["source_sha256"] if saved["source_sha256"].get(k) != current["source_sha256"][k]]
        diffs += [k for k in ("configuration", "annotation_policy") if saved[k] != current[k]]
        if diffs:
            sys.exit(f"CURRENT RUNTIME CONFIGURATION CHANGED: {diffs}")
        print("current runtime configuration matches manifest")
