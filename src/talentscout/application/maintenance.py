"""Retention and maintenance. Dry-run by default; never deletes audit evidence.

What is eligible (see docs/retention.md):
  * finished execution jobs older than ``retain_finished_jobs_days``
  * superseded checkpoints: for non-current executions (or executions of long-terminal sessions) all but the newest
  * assessment results of long-terminal sessions that no proposal references and that were never approved
  * transient trace events (agent steps, queue/recovery chatter) of long-terminal, never-approved sessions
  * stale runtime cache files in ``outputs/agent_assessment_cache``
  * expired idempotency records

What is never touched: active sessions' checkpoints, proposals, approval records, approved shortlists,
audit-type trace events, any trace of an approved session, the retrieval index, the embedding cache,
the dev/held-out evaluation artifacts and anything under ``evaluation/`` or ``data/``.
"""
from __future__ import annotations

import time
from datetime import timedelta
from pathlib import Path

from sqlalchemy import and_, delete, func, or_, select

from talentscout.application.settings import ROOT, AppSettings
from talentscout.persistence import models as m
from talentscout.persistence.db import Database
from talentscout.persistence.models import now
from talentscout.persistence.repositories import IdempotencyRepository

TERMINAL_SESSION_STATES = ("COMPLETED", "REJECTED", "CANCELLED", "EXPIRED")
FINISHED_JOB_STATES = ("SUCCEEDED", "FAILED", "CANCELLED")
FINISHED_EXECUTION_STATES = ("SUCCEEDED", "FAILED", "CANCELLED", "TIMED_OUT")
TRANSIENT_TRACE_TYPES = ("AGENT_STEP", "JOB_QUEUED", "JOB_RELEASED", "RECOVERY", "EXECUTION_RETRY")
BATCH = 500
CACHE_SUBDIR = "outputs/agent_assessment_cache"


class MaintenanceService:
    def __init__(self, db: Database, settings: AppSettings, root: Path = ROOT):
        self.db, self.settings, self.root = db, settings, root

    # ------------------------------------------------------------------ public
    def run(self, *, apply: bool = False) -> dict:
        report = {"mode": "apply" if apply else "dry-run", "actions": {}}
        steps = (("finished_jobs", self._finished_jobs),
                 ("superseded_checkpoints", self._checkpoints),
                 ("orphan_assessment_results", self._assessment_results),
                 ("transient_traces", self._traces),
                 ("expired_idempotency_records", self._idempotency),
                 ("stale_cache_files", self._cache_files))
        for name, step in steps:
            report["actions"][name] = step(apply)
        report["protected"] = ["active-session checkpoints", "proposals", "approval records",
                               "approved shortlists", "audit trace events", "traces of approved sessions",
                               "retrieval index", "embedding cache", "evaluation/ and data/"]
        return report

    # ----------------------------------------------------------------- helpers
    @staticmethod
    def _cutoff(days: float):
        return now() - timedelta(days=days)

    def _terminal_unapproved_sessions(self, cutoff):
        approved = select(m.ApprovalRecord.session_id)
        return select(m.RecruitingSession.id).where(
            m.RecruitingSession.state.in_(TERMINAL_SESSION_STATES),
            m.RecruitingSession.updated_at < cutoff, m.RecruitingSession.id.not_in(approved))

    def _delete_ids(self, s, model, ids: list, apply: bool) -> int:
        if not apply or not ids:
            return 0
        deleted = 0
        for start in range(0, len(ids), BATCH):
            chunk = ids[start:start + BATCH]
            deleted += s.execute(delete(model).where(model.id.in_(chunk))).rowcount or 0
        return deleted

    # ------------------------------------------------------------------- steps
    def _finished_jobs(self, apply: bool) -> dict:
        cutoff = self._cutoff(self.settings.retain_finished_jobs_days)
        with self.db.write() as s:
            ids = list(s.scalars(select(m.ExecutionJob.id).where(
                m.ExecutionJob.status.in_(FINISHED_JOB_STATES), m.ExecutionJob.updated_at < cutoff)))
            return {"eligible": len(ids), "deleted": self._delete_ids(s, m.ExecutionJob, ids, apply),
                    "older_than_days": self.settings.retain_finished_jobs_days}

    def _checkpoints(self, apply: bool) -> dict:
        cutoff = self._cutoff(self.settings.retain_superseded_checkpoints_days)
        with self.db.write() as s:
            latest = (select(m.AgentCheckpoint.execution_id,
                             func.max(m.AgentCheckpoint.sequence).label("latest"))
                      .group_by(m.AgentCheckpoint.execution_id).subquery())
            candidates = (
                select(m.AgentCheckpoint.id)
                .join(latest, latest.c.execution_id == m.AgentCheckpoint.execution_id)
                .join(m.AgentExecution, m.AgentExecution.id == m.AgentCheckpoint.execution_id)
                .join(m.RecruitingSession, m.RecruitingSession.id == m.AgentCheckpoint.session_id)
                .where(
                    m.AgentCheckpoint.sequence < latest.c.latest,
                    m.AgentExecution.status.in_(FINISHED_EXECUTION_STATES),
                    m.AgentExecution.finished_at < cutoff,
                    or_(m.RecruitingSession.current_execution_id != m.AgentExecution.id,
                        m.RecruitingSession.current_execution_id.is_(None),
                        and_(m.RecruitingSession.state.in_(TERMINAL_SESSION_STATES),
                             m.RecruitingSession.updated_at < cutoff))))
            ids = list(s.scalars(candidates))
            return {"eligible": len(ids), "deleted": self._delete_ids(s, m.AgentCheckpoint, ids, apply),
                    "older_than_days": self.settings.retain_superseded_checkpoints_days,
                    "keeps": "the newest checkpoint of every execution; all checkpoints of active sessions"}

    def _assessment_results(self, apply: bool) -> dict:
        cutoff = self._cutoff(self.settings.retain_superseded_checkpoints_days)
        with self.db.write() as s:
            referenced = select(m.ProposalCandidate.assessment_hash)
            ids = list(s.scalars(select(m.AssessmentResult.id).where(
                m.AssessmentResult.session_id.in_(self._terminal_unapproved_sessions(cutoff)),
                m.AssessmentResult.assessment_hash.not_in(referenced))))
            return {"eligible": len(ids), "deleted": self._delete_ids(s, m.AssessmentResult, ids, apply),
                    "scope": "terminal, never-approved sessions; unreferenced by any proposal"}

    def _traces(self, apply: bool) -> dict:
        cutoff = self._cutoff(self.settings.retain_transient_traces_days)
        with self.db.write() as s:
            ids = list(s.scalars(select(m.TraceEvent.id).where(
                m.TraceEvent.event_type.in_(TRANSIENT_TRACE_TYPES), m.TraceEvent.created_at < cutoff,
                m.TraceEvent.session_id.in_(self._terminal_unapproved_sessions(cutoff)))))
            deleted = 0
            if apply:
                for start in range(0, len(ids), BATCH):
                    deleted += s.execute(delete(m.TraceEvent).where(
                        m.TraceEvent.id.in_(ids[start:start + BATCH]))).rowcount or 0
            return {"eligible": len(ids), "deleted": deleted, "types": list(TRANSIENT_TRACE_TYPES),
                    "older_than_days": self.settings.retain_transient_traces_days}

    def _idempotency(self, apply: bool) -> dict:
        cutoff = now() - timedelta(hours=self.settings.idempotency_ttl_hours)
        with self.db.write() as s:
            eligible = s.scalar(select(func.count()).select_from(m.IdempotencyRecord).where(
                m.IdempotencyRecord.created_at < cutoff)) or 0
            deleted = IdempotencyRepository(s).purge_older_than(cutoff) if apply else 0
            return {"eligible": eligible, "deleted": deleted or 0}

    def _cache_files(self, apply: bool) -> dict:
        directory = (self.root / CACHE_SUBDIR).resolve()
        cutoff = time.time() - self.settings.retain_assessment_cache_days * 86400
        eligible = deleted = freed = 0
        if directory.is_dir():
            for path in directory.iterdir():
                resolved = path.resolve()
                if (path.is_symlink() or not resolved.is_file() or directory not in resolved.parents
                        or path.suffix != ".json" and not path.name.startswith(".")):
                    continue
                if path.stat().st_mtime < cutoff:
                    eligible += 1
                    size = path.stat().st_size
                    if apply:
                        path.unlink(missing_ok=True)
                        deleted += 1
                        freed += size
        return {"eligible": eligible, "deleted": deleted, "bytes_freed": freed,
                "directory": CACHE_SUBDIR, "older_than_days": self.settings.retain_assessment_cache_days}
