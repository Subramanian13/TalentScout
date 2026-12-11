# Slice 5 persistence

SQLAlchemy 2 models (`src/talentscout/persistence/models.py`) and one Alembic migration (`0001`, hand-cleaned so it never imports application code) create 15 tables. SQLite is the local default; only portable types (`String`, `Integer`, `Float`, `Boolean`, `JSON` with a JSONB variant on PostgreSQL, naive-UTC `DateTime`) and partial indexes with both `sqlite_where` and `postgresql_where` are used. A test compares the migrated schema with the ORM metadata, so they cannot drift.

| Table | Purpose and key constraints |
|---|---|
| `recruiting_sessions` | owner, brief, `state`, `state_version` (optimistic-concurrency token), `requirement_version`, current execution/proposal/pending change, `expires_at`. Indexes: owner+created, state+expiry |
| `requirement_versions` | immutable requirement sets; `UNIQUE(session_id, version)`; mandatory-fingerprint |
| `requirement_changes` | proposed change, operation, effect explanation, PENDING/APPROVED/REJECTED/SUPERSEDED |
| `agent_executions` | one logical run: kind (INITIAL/NEW/REFINEMENT), mode, status, limits, usage (budget consumption), steps, `cancel_requested` |
| `execution_jobs` | durable queue row: status, attempt, `claimed_by`, `lease_expires_at`, `available_at`, deadline. Index (status, available_at) for claiming; **partial unique index: one PENDING/RUNNING job per session** |
| `agent_checkpoints` | `UNIQUE(execution_id, sequence)`; compact JSON state |
| `assessment_results` | bounded assessment per (session, candidate, content hash) with profile version and requirement version; `status` VALID/INVALIDATED |
| `clarifications` | questions and responses (one row each, OPEN/ANSWERED) |
| `recruiter_feedback` | feedback text and kind, optional change id |
| `shortlist_proposals` / `proposal_candidates` | immutable proposal, `content_hash`, per-candidate profile version and assessment hash; `UNIQUE(session_id, version)` |
| `approval_records` | one per proposal (`UNIQUE(proposal_id)`), unique approval reference, version bindings, `save_status`, retry bookkeeping |
| `approved_shortlists` | `UNIQUE(approval_id)`, `UNIQUE(proposal_id)` |
| `trace_events` | bigint autoincrement id = pagination cursor; indexes (session_id, id), (execution_id, id) |
| `idempotency_records` | `UNIQUE(scope, key)`, request fingerprint, stored outcome |

## Checkpoints store references, not profiles

The graph state never holds profile text (only IDs, counts and assessment results). `CheckpointRepository` additionally moves each candidate's assessment out of the checkpoint into `assessment_results` and keeps `{hash, profile_version}` references, drops traces (they live in `trace_events`) and hydrates both on load. Evidence references inside assessments are exact-text spans bounded by the Slice 3 engine. A test asserts that checkpoint JSON contains no `summary`/`jobs` profile content.

Checkpoints are written after every graph node except `assess`: after `assess` the state is mid-pipeline (observation not yet computed). A crash there resumes from the post-`search` checkpoint, whose `pending_ids` make the graph's start router re-run `assess` (assessments are cached, so this is cheap) instead of repeating the search. The Slice 4 graph gained only a conditional START edge, a `stream()` method, `profile_versions` capture and reassessment accounting; `run()` and all 62 earlier tests are unchanged.

## Transaction boundaries

Every service call is one unit of work (`Database.write()`): begin → read with `FOR UPDATE` (ignored by SQLite, which takes the whole-database write lock at `BEGIN IMMEDIATE`) → validate → compare-and-swap `UPDATE ... WHERE state_version = :seen` → append trace rows → store the idempotency record → commit. Responses are built only after commit.

| Operation | Atomic unit |
|---|---|
| create session / start execution | session + execution + initial checkpoint + job + state transition + trace + idempotency record |
| clarification, feedback, requirement-change decision | updated rows + new checkpoint + (new execution) + job + transition + trace + idempotency record |
| job progress | lease renewal (fenced) + trace rows + requirement-version row + checkpoint + execution usage |
| job completion | proposal + candidates + execution/job/session transitions |
| approval | approval record + proposal status + session transition + trace + idempotency record |
| **MCP save** | shortlist row + approval `save_status=SAVED` + session `COMPLETED` + trace + idempotency record |
| claim / recover | conditional job UPDATE + execution/session transitions |

The approval transaction and the MCP save are deliberately **separate** transactions (the save crosses a process boundary). Between them the session is `APPROVED_PENDING_SAVE`, never `COMPLETED`. A durable reconciler retries (see `docs/execution.md`).

## Retention

* Checkpoints: only the newest per execution is needed to resume; `CheckpointRepository.prune()` implements "keep last N" but nothing calls it automatically yet.
* Trace events and `assessment_results` grow with usage; a production policy would archive to cold storage after a retention window (e.g. 90 days) and keep approval-related events indefinitely.
* `idempotency_records`: purged after `TALENTSCOUT_IDEMPOTENCY_TTL_HOURS` (default 48 h) by the sweeper; replays after that window are treated as new requests.
* Audit records (`approval_records`, `approved_shortlists`, `requirement_versions`, `requirement_changes`, STATE_TRANSITION traces) are never deleted by application code. Candidate personal data minimisation/erasure policy is not implemented (synthetic data only).

## SQLite versus PostgreSQL

SQLite (WAL, `busy_timeout=10s`, `BEGIN IMMEDIATE`) gives one writer at a time across *all* processes (API, workers, MCP subprocess); readers do not block. That is enough for local use and for the tests, which exercise real concurrent threads and processes, but write throughput is single-writer and `SELECT ... FOR UPDATE` is a no-op. On PostgreSQL the same code relies on: row locks via `with_for_update()` (and `skip_locked=True` for job claiming), the version-column compare-and-swap, the unique and partial unique indexes, and an `IntegrityError` retry in the idempotency helper for the READ COMMITTED first-use race. **The PostgreSQL path is not exercised by any test in this slice** (no PostgreSQL service was available); it is design-compatible, not verified.
