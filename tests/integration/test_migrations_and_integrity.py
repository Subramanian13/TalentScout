"""Schema/migration tests and frozen-evaluation integrity checks."""
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect

from talentscout.persistence.db import Database, schema_is_current, upgrade_to_head
from talentscout.persistence.models import Base

ROOT = Path(__file__).resolve().parents[2]
EXPECTED_TABLES = {
    "recruiting_sessions", "requirement_versions", "requirement_changes", "agent_executions",
    "execution_jobs", "agent_checkpoints", "assessment_results", "clarifications",
    "recruiter_feedback", "shortlist_proposals", "proposal_candidates", "approval_records",
    "approved_shortlists", "trace_events", "idempotency_records"}


def test_alembic_migration_creates_schema_matching_models(tmp_path):
    url = f"sqlite:///{tmp_path}/m.db"
    upgrade_to_head(url)
    engine = create_engine(url)
    assert EXPECTED_TABLES <= set(inspect(engine).get_table_names())
    with engine.connect() as connection:
        diff = compare_metadata(MigrationContext.configure(connection), Base.metadata)
    assert diff == [], diff  # migrations and ORM models do not drift
    db = Database(url)
    assert schema_is_current(db)
    indexes = {i["name"] for t in ("execution_jobs", "trace_events", "approval_records")
               for i in inspect(engine).get_indexes(t)}
    assert {"ix_jobs_pending", "uq_jobs_one_active_per_session", "ix_trace_session_id",
            "ix_approvals_pending_save"} <= indexes
    db.dispose()


def test_migration_downgrade_and_upgrade_roundtrip(tmp_path):
    from alembic import command

    from talentscout.persistence.db import alembic_config
    url = f"sqlite:///{tmp_path}/r.db"
    upgrade_to_head(url)
    command.downgrade(alembic_config(url), "base")
    assert not (EXPECTED_TABLES & set(inspect(create_engine(url)).get_table_names()))
    upgrade_to_head(url)
    assert EXPECTED_TABLES <= set(inspect(create_engine(url)).get_table_names())


def test_database_constraints_block_duplicates(tmp_path):
    from sqlalchemy.exc import IntegrityError

    from talentscout.persistence import models as m
    url = f"sqlite:///{tmp_path}/c.db"
    upgrade_to_head(url)
    db = Database(url)
    with db.write() as s:
        s.add(m.RecruitingSession(id="ses_a", owner_id="o", brief_text="b" * 20, state="CREATED"))
        s.flush()
        s.add(m.AgentExecution(id="exe_a", session_id="ses_a", kind="INITIAL", mode="deterministic",
                               status="QUEUED", limits={}, created_by="o"))
        s.flush()
        s.add(m.ExecutionJob(id="job_1", execution_id="exe_a", session_id="ses_a", status="PENDING",
                             reason="START"))
    # one active job per session, enforced by the database
    with pytest.raises(IntegrityError), db.write() as s:
        s.add(m.ExecutionJob(id="job_2", execution_id="exe_a", session_id="ses_a",
                             status="PENDING", reason="START"))
    with db.write() as s:  # a finished job does not block a new one
        s.get(m.ExecutionJob, "job_1").status = "SUCCEEDED"
        s.add(m.ExecutionJob(id="job_3", execution_id="exe_a", session_id="ses_a", status="PENDING",
                             reason="START"))
    db.dispose()


def test_frozen_evaluation_integrity_verified():
    out = subprocess.run([sys.executable, "-m", "scripts.freeze_ai_adjudicated", "verify"],
                         check=False, cwd=ROOT, capture_output=True, text=True, env={"PYTHONPATH": f"{ROOT}:{ROOT / 'src'}",
                                                                        "PATH": "/usr/bin:/bin"})
    assert out.returncode == 0, out.stderr
    assert "verified" in out.stdout
    freeze = json.loads((ROOT / "evaluation/ai_freeze.json").read_text())
    sealed = ROOT / "evaluation/sealed/held_out.fernet"
    assert sealed.exists()
    recorded = json.dumps(freeze)
    assert hashlib.sha256(sealed.read_bytes()).hexdigest() in recorded  # sealed file unchanged


def test_slice5_code_never_touches_held_out_labels_or_key():
    """Static check: nothing added for Slice 5 references the sealed held-out labels or key file."""
    pattern = re.compile(r"held_out|heldout|sealed|\.fernet|ai_heldout|Fernet", re.IGNORECASE)
    scanned = []
    for base in ("src/talentscout/api", "src/talentscout/application", "src/talentscout/persistence",
                 "scripts/demo_slice5.py", "scripts/demo_slice5_feedback.py", "scripts/slice5_common.py",
                 "tests/integration"):
        path = ROOT / base
        for file in ([path] if path.is_file() else path.rglob("*.py")):
            if file.name == "test_migrations_and_integrity.py":
                continue
            scanned.append(file)
            assert not pattern.search(file.read_text()), f"{file} references held-out material"
    assert len(scanned) > 20
