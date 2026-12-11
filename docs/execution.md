# Slice 5 asynchronous execution

`POST .../executions` validates, writes an execution + initial checkpoint + job row in one transaction and returns **202** with the execution ID; nothing waits for searching or assessment. FastAPI `BackgroundTasks` are not used.

## Local executor (`application/executor.py`, `runner.py`)

* **Queue = the `execution_jobs` table.** There is no in-memory queue. Depth is bounded at enqueue time (`TALENTSCOUT_MAX_PENDING_JOBS`, default 16); beyond it requests get **503 `overloaded`** with `Retry-After` and persist nothing.
* **Workers**: `TALENTSCOUT_WORKER_COUNT` threads (default 2), each running one job at a time on its own event loop. Poll interval 0.5 s, nudged by an in-process event for latency.
* **Claim**: one transaction selects the oldest due `PENDING` job and flips it with `UPDATE ... WHERE id=? AND status='PENDING'` (attempt+1, lease, `claimed_by`). Exactly one worker wins (tested with 8 racing claimants). A partial unique index allows at most one active job per session.
* **Lease + fencing**: a dedicated heartbeat *thread* renews the lease every `lease/4` seconds, even while the event loop is blocked (agent start-up loads MiniLM and an MCP subprocess; a first version heartbeated on the loop and lost its lease, which the real-process demo exposed). Every checkpoint/progress/finalize write re-checks `claimed_by` and `attempt`, so a zombie worker whose lease was reassigned cannot write (tested).
* **Recovery**: the sweeper (every 2 s) and start-up re-queue `RUNNING` jobs whose lease expired, up to `max_attempts` (default 3), then fail execution and session (`WORKER_LOST`). The re-run resumes from the newest checkpoint; `usage`/limits live in the checkpoint, so budgets are **not** reset (demo: 4 searches total across a crash, no repeated query fingerprint). Active time is carried as `usage.active_seconds`, so waiting for a human or a crash does not consume the agent's deadline.
* **Retries**: any exception during a run re-queues with exponential backoff until attempts are exhausted, then `FAILED` with a redacted error. A recruiter can authorise a new execution from `FAILED`.
* **Deadlines**: each job has `deadline_seconds` (default 300, request max 1800) enforced by the supervisor (`TIMED_OUT`); the agent's own `max_seconds` budget still applies inside the graph.
* **Cancellation**: `POST .../cancel` sets the session `CANCELLED` and `cancel_requested`; queued jobs are cancelled in the same transaction; a running job is cancelled by the heartbeat thread observing the flag (the asyncio task is cancelled, checkpoint kept, execution `CANCELLED`).
* **Model concurrency**: live-mode jobs pass a process-wide `BoundedSemaphore` (`TALENTSCOUT_MAX_LIVE_MODEL_EXECUTIONS`, default 2) and each provider keeps the Slice 3 per-provider semaphore (`LLM_MAX_CONCURRENT`). The limit is per process, not global across replicas.
* **MCP**: each job starts its own stdio MCP subprocess (search/read only, no save tool, no database URL in its environment). The saver starts a separate persistence-role subprocess.

## Guarantees and limitations

At-least-once execution of a job attempt, at most one *active* claimant (lease + fencing), idempotent checkpoint writes, no duplicate approvals/shortlists. Limitations: a node that is mid-flight when the process dies is redone (assessment is cached; searches are deterministic reads); a lease must elapse before recovery (`TALENTSCOUT_JOB_LEASE_SECONDS`, 30 s default, 4 s in demos); clock skew between processes affects lease expiry; SQLite serialises all writers; the MiniLM encoder is shared per process behind a lock; worker threads are daemon threads, so a graceful stop waits up to 30 s per thread; there is no priority, fairness across recruiters, or dead-letter queue. Fault injection (`TALENTSCOUT_DEBUG_STEP_DELAY_SECONDS`) exists only for demos/tests.

## Production mapping

| Local | Production |
|---|---|
| `execution_jobs` table + threads | durable queue (SQS/Pub/Sub/RabbitMQ/Postgres `SKIP LOCKED`) + autoscaled worker pods calling the same `JobQueue.claim/renew/finish/recover` contract |
| in-process live-model gate | shared rate limiter (token bucket in Redis or a model gateway) with per-tenant quotas |
| per-job stdio MCP | remote MCP/search service replicas behind a load balancer; independent embedding and assessment workers |
| SQLite | PostgreSQL (primary + replicas), PgBouncer, `FOR UPDATE SKIP LOCKED` claiming |
| sweeper thread | one leader-elected reconciler (or queue-native visibility timeouts and a DLQ) |
| logs/trace table | OpenTelemetry traces/metrics to a central backend; the trace table remains the product audit log |

## Slice 6 hardening
- **Delivery semantics.** Job execution is at-least-once: a crashed or released job is re-run. Effects are made idempotent: shortlist saves use an idempotency key and re-validate the approval in the DB; checkpoints and traces are keyed by job/attempt; model-call reservations are persisted before each call (max-merged on load) so a crash cannot reset budgets. Model calls themselves may repeat after a crash (a billed call can be lost). No exactly-once claim is made.
- **Admission and fairness.** Atomic admission (`lock_admission`), global and per-recruiter pending caps, per-recruiter active cap, owner with fewest running jobs claimed first then FIFO. Overload returns 503 `overloaded` with a Retry-After computed from recent job durations.
- **Leases.** Fenced leases: a stale worker cannot write after losing its lease.
- **Errors.** Permanent errors (auth failure, tool errors) fail immediately; retryable ones use job-level backoff (2 s base, 30 s cap). `failure_code`: PROVIDER_UNAVAILABLE, PROVIDER_AUTH_FAILED, RESOURCE_UNAVAILABLE.
- **Shutdown.** Grace period, then running jobs return to PENDING without consuming an attempt.
- **Crash-consistency tests** (`tests/integration/test_crash_consistency.py`) cover 8 interruption points.
- **Rate limits and budgets across processes.** Only per-process limits are implemented (`ModelLimiter`, per-job budgets). Production would need a shared limiter/budget store (e.g. a token bucket in the database or a gateway service). **Distributed rate limiting is not implemented.**
