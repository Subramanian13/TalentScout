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
MANIFEST = ROOT / "outputs/slice74/v2_3_1_runtime_manifest.json"
V23_MANIFEST = ROOT / "outputs/slice74/v2_3_runtime_manifest.json"
V23_ARCHIVE = ROOT / "archive/v2_3_assessment"
V22_MANIFEST = ROOT / "outputs/slice73/v2_2_runtime_manifest.json"
V22_ARCHIVE = ROOT / "archive/v2_2_assessment"
V21_MANIFEST = ROOT / "outputs/slice72/v2_runtime_manifest.json"
V21_ARCHIVE = ROOT / "archive/v2_1_assessment"
V2_SOURCES = sorted(str(p.relative_to(ROOT)) for p in (ROOT / "src/talentscout/assessment_v2").glob("*.py"))
RUNTIME_SOURCES = ["src/talentscout/agent/graph.py", "src/talentscout/application/agent_factory.py",
                   "src/talentscout/application/settings.py", "src/talentscout/domain/models.py",
                   "src/talentscout/retrieval/semantic.py", "src/talentscout/infrastructure/models/openai_compatible.py",
                   "scripts/evaluate_v2.py", "scripts/evaluate_challenge.py", "scripts/evaluate_v23.py",
                   "scripts/validation_mapping.py"]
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
    from talentscout.assessment_v2.verification import VERIFICATION_VERSION, VerificationConfig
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
                       "verification": {"version": VERIFICATION_VERSION, "config": VerificationConfig().__dict__,
                                        "enabled_in_final_configuration": True},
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
    return {"purpose": "V2.3.1 = frozen V2.3 plus the post-validation geo correction and runtime integration; V2.3 itself stays verifiable in archive/v2_3_assessment. Final V2.3 configuration (domain-duration/location/citation corrections + bounded qualification verification), frozen before independent validation predictions",
            "source_sha256": {p: sha(p) for p in [*V2_SOURCES, *RUNTIME_SOURCES]},
            "supersedes_v1_files": {p: "historical copy: archive/v1_assessment/" + p for p in SUPERSEDED_V1},
            "historical_v1_manifest": "outputs/slice7/final_config_manifest.json",
            "python": platform.python_version(), "configuration": snapshot(),
            "annotation_policy": {"path": "evaluation/annotation_policy_v2.md",
                                  "sha256": sha("evaluation/annotation_policy_v2.md")},
            "independent_validation_predictions_generated": False,
            "diagnostic_set_status": "152-pair set is diagnostic development data for V2.3"}


def check_archive(archive: Path, manifest: Path) -> None:
    """Historical measured results stay verifiable: archived sources must match their manifest byte for byte."""
    saved = json.loads(manifest.read_text())
    bad = []
    for k, v in saved["source_sha256"].items():
        a = archive / k
        if k.startswith("src/talentscout/assessment_v2") and (not a.exists() or hashlib.sha256(a.read_bytes()).hexdigest() != v):
            bad.append(k)
    sums = archive / "SHA256SUMS.json"
    if sums.exists():
        bad += [k for k, v in json.loads(sums.read_text()).items() if hashlib.sha256((archive / k).read_bytes()).hexdigest() != v]
    else:
        for line in (archive / "SHA256SUMS.txt").read_text().splitlines():
            digest, name = line.split(maxsplit=1)
            f = archive / name.strip().removeprefix("./")
            if name.strip().endswith("SHA256SUMS.txt"):
                continue
            if hashlib.sha256(f.read_bytes()).hexdigest() != digest:
                bad.append(name)
    if bad:
        sys.exit(f"HISTORICAL ARCHIVE {archive.name} CHANGED: {bad}")
    print(f"historical {archive.name} matches its manifest")


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else "check"
    if command == "write":
        MANIFEST.parent.mkdir(parents=True, exist_ok=True)
        MANIFEST.write_text(json.dumps(build(), indent=2, sort_keys=True) + "\n")
        print("wrote", MANIFEST.relative_to(ROOT))
    elif command == "check-historical":
        for archive, manifest in ((V21_ARCHIVE, V21_MANIFEST), (V22_ARCHIVE, V22_MANIFEST), (V23_ARCHIVE, V23_MANIFEST)):
            check_archive(archive, manifest)
    else:
        saved, current = json.loads(MANIFEST.read_text()), build()
        diffs = [k for k in current["source_sha256"] if saved["source_sha256"].get(k) != current["source_sha256"][k]]
        diffs += [k for k in ("configuration", "annotation_policy") if saved[k] != current[k]]
        if diffs:
            sys.exit(f"CURRENT RUNTIME CONFIGURATION CHANGED: {diffs}")
        print("current runtime configuration matches manifest")
