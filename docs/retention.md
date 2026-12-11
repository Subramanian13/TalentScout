# Maintenance and retention

`python -m talentscout.cli maintenance` is a **dry run** by default; `--apply` deletes. Output is a per-step report (counts only).

Steps: finished jobs, superseded checkpoints, orphan assessment results, transient traces, expired idempotency records, stale files in `outputs/agent_assessment_cache` only. Ages come from `TALENTSCOUT_RETAIN_*_DAYS`.

Never touched: active-session checkpoints, proposals, approvals, approved shortlists, audit traces, traces of approved sessions, the retrieval index, the embedding cache, `evaluation/`, `data/`.

`maintenance_interval_seconds` can schedule periodic runs; the default is manual only.
