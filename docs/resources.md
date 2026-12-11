# Long-lived resources (Slice 6)

## Ownership
| Resource | Owner | Sharing |
|---|---|---|
| Search MCP process (index + MiniLM) | `ManagedMCP` in a `WorkerSlot` | one per worker; never shared across workers |
| Assessment bundle (encoder, caches, embedding provider) | `SharedAssessment` in a `WorkerSlot` | one per worker; per-job `AssessmentEngine` borrows it and never closes it |
| Model HTTP client | `WorkerSlot.get_http_client()` (pooled `httpx.AsyncClient`) | one per worker loop |
| Model concurrency | process-wide `ModelLimiter` | global cap `max_model_requests` |
| Persistence MCP process | `PersistenceGateway` | one for the API process; saves only, re-validates approval in DB on every call |
| Database | `Database` (SQLAlchemy engine/pool) | process-wide |

MCP clients and model objects are not assumed thread-safe, hence per-worker instances. Each slot runs a private event loop thread; `ManagedMCP` keeps the MCP context in one holder task (anyio requires same-task enter/exit).

Session isolation is preserved: each job gets a `ScopedToolClient` (search/read tools only, per-job allow-list) and its own agent state; shared parts hold no session data.

## Lifecycle
- Start: `ResourceManager.start_async` warms slots in a background thread. `/health/live` is immediate; `/health/ready` reports `resources` and `draining`; workers wait for slot readiness. Failed init retries with bounded jittered backoff; a slot that cannot start is reported unhealthy, and jobs fail with `RESOURCE_UNAVAILABLE` (retryable at job level).
- Recovery: transport errors (process death, broken pipe) replace the MCP process, with a restart budget. Tool errors (`MCPToolError`) are permanent and never retried. Retries use full-jitter backoff and respect job deadlines.
- Shutdown: grace period (`shutdown_grace_seconds`), then running jobs are released to PENDING without consuming an attempt (`JOB_RELEASED` trace); resources are closed.
- `GET /health/resources` (authenticated) shows per-slot health and cache statistics.
- Setting `TALENTSCOUT_REUSE_RESOURCES=false` restores the Slice 5 per-job lifecycle.

## Trade-off
Persistent resources cut per-job cost sharply but raise idle memory (~1.2 GiB vs ~0.1 GiB measured locally) and move ~10 s of warm-up to startup.
