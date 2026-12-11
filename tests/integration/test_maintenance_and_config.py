"""Retention/maintenance safety, environment validation and cross-project credential isolation."""
import json
import os
import re
import subprocess
import sys
import time
from datetime import timedelta
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from talentscout.application.maintenance import MaintenanceService
from talentscout.persistence import models as m
from talentscout.persistence.models import now
from tests.integration.conftest import ALICE, Env, key

ROOT = Path(__file__).resolve().parents[2]
OLD = timedelta(days=400)


def count(container, model, *where):
    with container.db.read() as s:
        return s.scalar(select(func.count()).select_from(model).where(*where))


def backdate(container, sid):
    with container.db.write() as s:
        past = now() - OLD
        s.execute(update(m.TraceEvent).where(m.TraceEvent.session_id == sid).values(created_at=past))
        s.execute(update(m.ExecutionJob).where(m.ExecutionJob.session_id == sid).values(updated_at=past))
        s.execute(update(m.AgentExecution).where(m.AgentExecution.session_id == sid).values(finished_at=past))
        s.execute(update(m.RecruitingSession).where(m.RecruitingSession.id == sid).values(updated_at=past))


def make_cache(root: Path):
    cache = root / "outputs/agent_assessment_cache"
    cache.mkdir(parents=True)
    old, new = cache / ("a" * 64 + ".json"), cache / ("b" * 64 + ".json")
    old.write_text("{}")
    new.write_text("{}")
    ancient = time.time() - 400 * 86400
    os.utime(old, (ancient, ancient))
    keep = {root / "outputs/embedding_cache/v.npy": "x", root / "outputs/retrieval_index/CURRENT": "x",
            root / "evaluation/frozen.json": "{}", root / "data/profiles.json": "[]"}
    for path, text in keep.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        os.utime(path, (ancient, ancient))
    return old, new, list(keep)


def test_dry_run_changes_nothing_and_apply_never_touches_audit_evidence(tmp_path):
    env = Env(tmp_path, retain_finished_jobs_days=1, retain_superseded_checkpoints_days=1,
              retain_transient_traces_days=1, retain_assessment_cache_days=1)
    with TestClient(env.app()) as client:
        container = client.app.state.container
        approved, proposal = env.to_proposal(client)
        r = client.post(f"/api/v1/sessions/{approved['id']}/proposals/{proposal['id']}/approve",
                        json=env.approve_body(proposal), headers={**ALICE, **key()})
        assert r.json()["save_status"] == "SAVED"
        cancelled = env.create_session(client)["id"]
        env.start(client, cancelled)
        env.wait_session(client, cancelled, "AWAITING_SHORTLIST_APPROVAL")
        client.post(f"/api/v1/sessions/{cancelled}/cancel", json={}, headers={**ALICE, **key()})
        active, _ = env.to_proposal(client)  # still awaiting approval: ACTIVE session
        for sid in (approved["id"], cancelled, active["id"]):
            backdate(container, sid)
        old_cache, new_cache, protected_files = make_cache(tmp_path)
        service = MaintenanceService(container.db, env.settings, root=tmp_path)

        snapshot = {model.__tablename__: count(container, model) for model in
                    (m.TraceEvent, m.AgentCheckpoint, m.ExecutionJob, m.AssessmentResult,
                     m.ShortlistProposal, m.ApprovalRecord, m.ApprovedShortlist)}
        dry = service.run(apply=False)
        assert dry["mode"] == "dry-run"
        assert all(a["deleted"] == 0 for a in dry["actions"].values())
        assert dry["actions"]["finished_jobs"]["eligible"] >= 2
        assert dry["actions"]["transient_traces"]["eligible"] > 0
        assert dry["actions"]["stale_cache_files"]["eligible"] == 1
        assert old_cache.exists()
        assert snapshot == {model.__tablename__: count(container, model) for model in
                            (m.TraceEvent, m.AgentCheckpoint, m.ExecutionJob, m.AssessmentResult,
                             m.ShortlistProposal, m.ApprovalRecord, m.ApprovedShortlist)}

        applied = service.run(apply=True)
        assert applied["mode"] == "apply" and applied["actions"]["finished_jobs"]["deleted"] >= 2
        assert not old_cache.exists() and new_cache.exists()  # only the stale runtime cache file went
        assert all(p.exists() for p in protected_files)        # index, embeddings, evaluation, data untouched
        # audit evidence preserved
        assert count(container, m.ApprovedShortlist) == 1 and count(container, m.ApprovalRecord) == 1
        assert count(container, m.ShortlistProposal) == snapshot["shortlist_proposals"]
        for audit in ("APPROVAL_CREATED", "SHORTLIST_SAVED", "PROPOSAL_CREATED", "SESSION_CREATED"):
            assert count(container, m.TraceEvent, m.TraceEvent.event_type == audit) >= 1, audit
        # the approved session keeps ALL its traces, including transient agent steps
        assert count(container, m.TraceEvent, m.TraceEvent.session_id == approved["id"],
                     m.TraceEvent.event_type == "AGENT_STEP") > 0
        # the active session's checkpoints are intact (needed to resume)
        assert count(container, m.AgentCheckpoint, m.AgentCheckpoint.session_id == active["id"]) >= 3
        # the never-approved cancelled session's transient chatter was pruned
        assert count(container, m.TraceEvent, m.TraceEvent.session_id == cancelled,
                     m.TraceEvent.event_type == "AGENT_STEP") == 0
        # a second run is a no-op (idempotent)
        again = service.run(apply=True)
        assert all(a["deleted"] == 0 for k, a in again["actions"].items() if k != "expired_idempotency_records")
        # results of the approved session are still fully readable through the API
        results = client.get(f"/api/v1/sessions/{approved['id']}/results", headers=ALICE).json()
        assert len(results["approved_shortlists"]) == 1


def test_maintenance_cli_defaults_to_dry_run(tmp_path):
    db = tmp_path / "cli.db"
    envs = {**os.environ, "PYTHONPATH": f"{ROOT}:{ROOT / 'src'}",
            "TALENTSCOUT_DATABASE_URL": f"sqlite:///{db}"}
    out = subprocess.run([sys.executable, "-m", "talentscout.cli", "maintenance"], capture_output=True,
                         text=True, env=envs, cwd=tmp_path, check=False)
    assert out.returncode == 0, out.stderr
    report = json.loads(out.stdout)
    assert report["mode"] == "dry-run" and "protected" in report


def test_check_config_reports_problems_without_printing_secrets(tmp_path):
    secret = "sk-test-VERYSECRETVALUE1234567890abcdef"
    base = {k: v for k, v in os.environ.items() if not k.startswith(("LLM_", "TALENTSCOUT_"))}
    envs = {**base, "PYTHONPATH": f"{ROOT}:{ROOT / 'src'}", "LLM_API_KEY": secret,
            "LLM_BASE_URL": "http://insecure.example.test/v1", "LLM_MODEL": "m",
            "TALENTSCOUT_RECRUITER_TOKENS": json.dumps({"short": "x@example.test"})}
    out = subprocess.run([sys.executable, "-m", "talentscout.cli", "check-config"], capture_output=True,
                         text=True, env=envs, cwd=tmp_path, check=False)
    assert out.returncode == 2
    assert secret not in out.stdout and secret not in out.stderr
    report = json.loads(out.stdout)
    assert report["provider"]["api_key_present"] is True
    assert report["provider"]["api_key_source"].startswith("process-environment")
    assert any("https" in p for p in report["problems"]) and any("shorter than 16" in p for p in report["problems"])


def test_unconfigured_provider_check_fails_clearly_without_any_network_call(tmp_path):
    base = {k: v for k, v in os.environ.items() if not k.startswith(("LLM_", "TALENTSCOUT_"))}
    envs = {**base, "PYTHONPATH": f"{ROOT}:{ROOT / 'src'}", "LLM_API_KEY": "", "LLM_MODEL": "unset"}
    out = subprocess.run([sys.executable, "-m", "talentscout.cli", "check-provider"], capture_output=True,
                         text=True, env=envs, cwd=tmp_path, check=False)
    assert out.returncode == 3
    report = json.loads(out.stdout)
    assert report["connected"] is False and report["error"] == "not_configured"


def test_a_foreign_dotenv_in_the_working_directory_is_never_read(tmp_path):
    decoy = "decoy-key-from-another-project-0123456789"
    (tmp_path / ".env").write_text(f"LLM_API_KEY={decoy}\nLLM_MODEL=decoy\nTALENTSCOUT_WORKER_COUNT=9\n")
    base = {k: v for k, v in os.environ.items() if not k.startswith(("LLM_", "TALENTSCOUT_"))}
    code = ("from talentscout.config import Settings\n"
            "from talentscout.application.settings import AppSettings\n"
            f"s=Settings(); a=AppSettings()\n"
            f"print(s.llm_api_key.get_secret_value()=={decoy!r}, s.llm_model=='decoy', a.worker_count==9)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=tmp_path,
                         env={**base, "PYTHONPATH": f"{ROOT}:{ROOT / 'src'}"}, check=False)
    assert out.stdout.split() == ["False", "False", "False"], out.stderr


def test_no_code_reads_credentials_from_any_other_project():
    forbidden = [re.compile(p, re.IGNORECASE) for p in
                 (r"reo\.?dev", r"dev\s*gtm", r"load_dotenv", r"expanduser\(['\"]~", r"Path\.home\(\)\s*/\s*['\"]\.env",
                  r"\.\./[A-Za-z_\-]+/\.env", r"os\.getenv\(['\"](OPENAI|ANTHROPIC)_API_KEY")]
    scanned = 0
    for base in ("src", "scripts"):
        for file in (ROOT / base).rglob("*.py"):
            text = file.read_text()
            scanned += 1
            for pattern in forbidden:
                assert not pattern.search(text), f"{file}: matches {pattern.pattern}"
    assert scanned > 50
    example = (ROOT / ".env.example").read_text()
    assert "LLM_API_KEY=\n" in example  # the template ships without a key
    assert not re.search(r"(sk-[A-Za-z0-9]{10,})", example)


def test_slice6_code_never_references_the_protected_evaluation_labels():
    words = "|".join(["held" + "_out", "held" + "out", "seal" + "ed", r"\." + "fer" + "net", "Fer" + "net"])
    pattern = re.compile(words, re.IGNORECASE)
    targets = [ROOT / "src/talentscout/cli.py", ROOT / "src/talentscout/observability.py",
               *(ROOT / "scripts/benchmarks").glob("*.py"), ROOT / "scripts/loadtest_http.py",
               ROOT / "scripts/demo_slice6_preferences.py"]
    existing = [t for t in targets if t.exists()]
    assert len(existing) >= 4
    for file in existing:
        assert not pattern.search(file.read_text()), f"{file} references protected evaluation material"
