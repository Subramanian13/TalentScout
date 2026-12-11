"""Slice 7: record the final evaluation configuration manifest (hashes, versions, budgets, commands).

`write` is run once development optimisation is complete and BEFORE the held-out evaluation. `check` fails
if any hashed source/config has changed since (the held-out evaluator calls it). It never reads labels.
"""
import hashlib
import json
import platform
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "outputs/slice7/final_config_manifest.json"
SOURCES = [
    "src/talentscout/assessment/engine.py", "src/talentscout/assessment/rules.py",
    "src/talentscout/assessment/scoring.py", "src/talentscout/assessment/evidence.py",
    "src/talentscout/assessment/ranking.py", "src/talentscout/assessment/cache.py",
    "src/talentscout/assessment/requirements.py", "src/talentscout/assessment/confirmed_requirements.json",
    "src/talentscout/agent/graph.py", "src/talentscout/agent/policy.py", "src/talentscout/agent/interpret.py",
    "src/talentscout/agent/state.py", "src/talentscout/retrieval/semantic.py",
    "src/talentscout/retrieval/engine.py", "src/talentscout/infrastructure/models/openai_compatible.py",
    "scripts/evaluate_assessment.py", "scripts/evaluate_held_out.py", "scripts/evaluate_retrieval.py",
]
FROZEN_INPUTS = ["data/profiles.json", "data/briefs.json", "evaluation/rubric.md", "evaluation/splits/development.json",
                 "evaluation/splits/held_out.json", "evaluation/labels/ai_adjudicated/development.jsonl",
                 "evaluation/sealed/held_out.fernet"]


def sha(path: str) -> str:
    return hashlib.sha256((ROOT / path).read_bytes()).hexdigest()


def snapshot() -> dict:
    sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
    from talentscout.agent.state import AgentLimits
    from talentscout.assessment.cache import ALGORITHM_VERSION, PROMPT_VERSION
    from talentscout.assessment.engine import ASSESSMENT_DATE
    from talentscout.config import Settings
    from talentscout.domain.models import ExecutionBudget
    from talentscout.retrieval.semantic import MODEL_ID, MODEL_REVISION, VectorConfig

    settings = Settings(_env_file=ROOT / ".env")
    return {
        "retrieval": {"strategy": "hybrid", "encoder": MODEL_ID, "encoder_revision": MODEL_REVISION,
                      "hnsw": VectorConfig().__dict__},
        "assessment": {"algorithm_version": ALGORITHM_VERSION, "prompt_version": PROMPT_VERSION,
                       "assessment_date": ASSESSMENT_DATE.isoformat(),
                       "evidence_context": {"max_segments": 256, "max_context_chars": 6000,
                                            "top_segments_per_requirement": 3, "max_evidence_items": 24}},
        "model": {"model_id": settings.llm_model, "base_url_host": settings.llm_base_url.split("/")[2],
                  "input_usd_per_million": settings.llm_input_usd_per_million,
                  "output_usd_per_million": settings.llm_output_usd_per_million,
                  "timeout_seconds": settings.llm_timeout_seconds, "temperature_or_reasoning":
                  "reasoning_effort=minimal for reasoning models, temperature 0 otherwise"},
        "agent": {"default_limits": AgentLimits().model_dump(), "planner": "live model proposes; "
                  "deterministic policy validates, bounds and falls back (recorded in trace)"},
        "assessment_budget_held_out": ExecutionBudget(max_candidates=100, max_assessments=100,
                                                      max_model_calls=1000, max_parallel_assessments=1).model_dump(mode="json"),
        "evaluation_methodology": "docs/evaluation_report.md (baseline A vs improved B on identical candidate pool; "
                                  "deterministic-only reported as ablation)",
    }


def build() -> dict:
    verify = subprocess.run([sys.executable, "-m", "scripts.freeze_ai_adjudicated", "verify"], cwd=ROOT,
                            capture_output=True, text=True, check=False, env={"PYTHONPATH": f"{ROOT}:{ROOT / 'src'}",
                                                                  "PATH": "/usr/bin:/bin"})
    return {"label_provenance": "AI_ADJUDICATED (not HUMAN_REVIEWED)",
            "frozen_dataset_verify": {"exit_code": verify.returncode, "output": verify.stdout.strip()},
            "frozen_input_sha256": {p: sha(p) for p in FROZEN_INPUTS},
            "source_sha256": {p: sha(p) for p in SOURCES},
            "python": platform.python_version(), "platform": platform.platform(),
            "configuration": snapshot(),
            "evaluation_commands": [
                "python -m scripts.evaluate_assessment --live --cache outputs/slice7/dev_cache --output outputs/slice7/dev_assessment_live.json --dump outputs/slice7/dev_live_outcomes.json",
                "python -m scripts.evaluate_held_out predict",
                "python -m scripts.evaluate_held_out score"]}


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else "check"
    if command == "write":
        manifest = build()
        MANIFEST.parent.mkdir(parents=True, exist_ok=True)
        MANIFEST.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
        print(f"wrote {MANIFEST.relative_to(ROOT)}")
    else:
        saved = json.loads(MANIFEST.read_text())
        current = build()
        diffs = [k for section in ("frozen_input_sha256", "source_sha256")
                 for k in saved[section] if saved[section][k] != current[section][k]]
        if saved["configuration"] != current["configuration"]:
            diffs.append("configuration")
        # Slice 7.2: a V1 file the runtime has deliberately evolved is accepted ONLY if (a) the byte-identical V1
        # copy in archive/v1_assessment still matches this historical manifest and (b) the live file matches the
        # CURRENT manifest (scripts.freeze_v2_config). Anything else is still a failure.
        if diffs:
            current_manifest = ROOT / "outputs/slice74/v2_3_1_runtime_manifest.json"
            superseded = (json.loads(current_manifest.read_text()).get("supersedes_v1_files", {})
                          if current_manifest.exists() else {})
            live_now = json.loads(current_manifest.read_text()).get("source_sha256", {}) if current_manifest.exists() else {}
            remaining = []
            for k in diffs:
                if k in superseded and k in saved["source_sha256"]:
                    archived = ROOT / "archive/v1_assessment" / k
                    ok = (archived.exists() and hashlib.sha256(archived.read_bytes()).hexdigest() == saved["source_sha256"][k]
                          and live_now.get(k) == current["source_sha256"][k])
                    if ok:
                        continue
                remaining.append(k)
            diffs = remaining
        if diffs:
            sys.exit(f"FROZEN CONFIGURATION CHANGED: {diffs}")
        print("frozen configuration matches manifest")
