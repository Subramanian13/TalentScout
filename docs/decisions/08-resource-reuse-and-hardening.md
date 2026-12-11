# Decision 08: per-worker long-lived resources and bounded recovery

**Context.** Baseline measurement (Slice 5 architecture, 12 sessions/phase, 2 workers): every job started an MCP process, loaded the index and MiniLM; ~6.4 s active execution, 25 MiniLM inits, 24 MCP processes.

**Decision.** One search MCP + assessment bundle + HTTP client per worker slot; one persistence gateway; process-wide model limiter. Bounded retries (full jitter, deadlines, restart budgets), permanent vs retryable classification, persisted model-call reservations, fenced leases, fair claiming, admission caps with Retry-After, graceful release on shutdown.

**Rejected.** Sharing one MCP client across threads (thread-safety unknown); Redis/Celery/Kubernetes (out of scope); distributed rate limiting (documented only).

**Consequences.** Lower latency and CPU; higher idle memory and slower boot; N MCP processes for N workers. Effects are at-least-once with idempotent writes; no exactly-once claim.
