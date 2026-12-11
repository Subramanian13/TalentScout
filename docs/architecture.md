# Slice 1 architecture

All runtime boxes below are planned unless labelled Slice 1. The current code implements domain contracts, configuration and data preparation only.

```mermaid
flowchart LR
  Recruiter --> API[FastAPI planned]
  API --> Session[Agent workflow planned]
  Session --> Search[Bounded search planned]
  Session --> Assessment[Evidence assessment planned]
  Search --> Profiles[(Profile store planned)]
  Session --> Approval[Human approval planned]
  Approval --> Shortlist[(Shortlist store planned)]
```

```mermaid
flowchart TB
  subgraph Modular monolith
    API[HTTP adapter planned] --> APP[Application services planned]
    APP --> DOMAIN[Typed domain and ports Slice 1]
    APP --> AGENT[LangGraph planned]
    AGENT --> RETRIEVAL[Hybrid retrieval planned]
    AGENT --> ASSESS[Assessment planned]
  end
  DOMAIN --> STORAGE[SQLite adapter planned]
  RETRIEVAL --> INDEX[Local indexes planned]
  ASSESS --> MODEL[OpenAI compatible adapter planned]
```

Retrieval: parse and version requirements → choose bounded top-k strategy → apply safe metadata filters → lexical/semantic search → deduplicate → bounded rerank → retrieve profile versions → assess evidence. Unknown mandatory evidence must not become a hard exclusion filter.

Execution: persist session and budget → plan next search → issue async I/O → checkpoint cursor and trace → assess only bounded candidates → pause for approval → bind approval to session, brief, requirement and profile versions → save shortlist idempotently. State transitions: CREATED → SEARCHING → ASSESSING → AWAITING_APPROVAL → APPROVED → SAVED; FAILED/CANCELLED can be resumed from checkpoints where safe. Reject stale approval and conflicting optimistic version updates.

Deterministic code handles validation, status aggregation, evidence span verification, budgets, version checks and idempotency. The LLM may interpret briefs and assess bounded, relevant excerpts, with schema validation and no authority over approvals. Candidate text is untrusted; delimit and never follow instructions from it. Secrets stay in environment variables. Trace records avoid unnecessary personal data.

I/O ports use async methods. Generation, embedding and indexing are CPU-intensive and should run in worker processes or off the event loop. Failed search calls retry with bounded backoff; model calls use budget, deadline and idempotent checkpointing. Index lag is visible through index version and freshness. Application code imports domain ports, never SQLite or a vendor SDK.

## Slice 1.1 contract hardening

ProfileRepository.get_many takes a bounded ID list and returns the found profiles for one batched read; callers cap the list with `max_profiles_in_memory`. Delete uses an expected profile version and propagates a tombstone to `SearchProvider.delete_profile`; upsert uses changed-field detection before `update_profile`. Search uses `top_k`, cursor, index version, deadline and cancellation token. Adapters raise `RetryablePortError` for transient faults, `PermanentPortError` for invalid requests, and `VersionConflict` for optimistic concurrency failure. A caller may retry only within its deadline and budget. Search freshness reports index version and update time; a stale hit is revalidated against authoritative profile state.

`ExecutionBudget` separately caps search pages, candidate assessments, model calls, input/output tokens, parallel searches, parallel assessments and in-memory profiles. The session repository's expected-version save and shortlist repository's idempotency key remain the persistence contracts. These are contracts only; no adapter or orchestration is implemented in Slice 1.1.

## Slice 4 implemented path (diagram updated in Slice 8 to include the V2.3 verification stage; the Slice 4 code predates it)

```mermaid
flowchart LR
  Brief --> Interpret[Validated interpretation]
  Interpret --> Plan[LangGraph planner and policy]
  Plan -->|search action| MCP[MCP stdio client]
  MCP --> Search[Hybrid retrieval MCP server]
  MCP --> Read[Batch profile read MCP server]
  Read --> Assess[Evidence-first assessment]
  Assess --> Verify[Bounded qualification verification V2.3, optional]
  Verify --> Observe[Compact observations]
  Observe --> Plan
  Plan -->|ambiguity| Clarify[Pause for recruiter]
  Plan -->|safe stop| Proposal[Qualified-only proposal]
  Proposal -.-> Save[Approval-gated save disabled]
```

The graph and state are in `src/talentscout/agent/`. Its MCP client reuses one connection. The server and read-only tool service are in `src/talentscout/mcp_tools.py`. Observations contain counts and requirement IDs, while original profiles remain in bounded tool responses and the assessment worker. Save requires the durable approval adapter and fails closed without it (activated in Slice 5, see below). See `docs/agent_mcp.md` for traces and limits.

## Slice 5: persistent backend

```mermaid
flowchart LR
  Client -->|Bearer token + Idempotency-Key| API[FastAPI /api/v1]
  API --> Svc[Session / Execution / Approval services]
  Svc --> DB[(SQLite or PostgreSQL via SQLAlchemy + Alembic)]
  Svc -->|enqueue job + checkpoint| DB
  Exec[Local executor: workers + heartbeat + sweeper] -->|claim / renew / fenced writes| DB
  Exec --> Agent[LangGraph agent, streaming nodes]
  Agent --> MCPs[MCP stdio: search + read only]
  Svc -->|after approval commit| Saver[Shortlist save service]
  Saver --> MCPp[MCP persistence role: save_approved_shortlist]
  MCPp -->|independent validation + one transaction| DB
```

Layers: `api/` (FastAPI, schemas, error mapping) → `application/` (session, execution, approval, save, requirement-change, executor, runner services; settings, auth, idempotency) → `domain/` (lifecycle tables, errors, hashing) and `persistence/` (models, migrations, repositories, MCP-side shortlist store). The agent and assessment packages are unchanged apart from the additive graph hooks described in `docs/persistence.md`. See `docs/api.md`, `docs/persistence.md`, `docs/execution.md` and `docs/decisions/07-persistent-api-and-local-executor.md`.

Deviation from the "use existing repository ports" instruction: `domain/ports.py` defines coarse async protocols (`SessionRepository.save(AgentSession)`, `ShortlistRepository`, `TraceRepository.append`) that cannot express checkpoints, leases, idempotency or version-bound approvals. The new repositories are synchronous SQLAlchemy classes with their own interfaces; those older ports remain untouched and unused by Slice 5.

## Production evolution (Slice 6 description; not built)
Stateless API replicas behind a load balancer; PostgreSQL as system of record; a durable queue with fenced leases (the DB queue maps directly); long-lived retrieval services with versioned index snapshots, sharding, replication and incremental updates with a freshness bound; a separate embedding service; shared rate limiting and budgets across processes; central metrics and tracing. Cross-cutting: failure isolation per shard/tenant, backpressure via admission control and Retry-After, tenant isolation by owner scoping (enforced in repositories), idempotency keys on all mutating effects, lease fencing, and backup/restore with tested DR. The local implementation uses per-worker resource slots (see `resources.md`).

## Slice 7.2: assessment engine selection

`RecruitingAgent(assessment_engine=...)` (from `AppSettings.assessment_engine`, default `v2`) chooses `assessment_v2.AssessmentEngineV2` (current) or the frozen `assessment.AssessmentEngine` (historical baseline). The assessment trace records the engine, mode (semantic or deterministic), model id, algorithm, prompt and evidence-policy versions and config fingerprint. Two manifests: the historical V1 freeze (`outputs/slice7/`) and the current runtime freeze (`outputs/slice72/v2_runtime_manifest.json`).


## Final runtime (V2.3.1, Slice 8)

The current end-to-end diagrams (service architecture and the per-candidate assessment and bounded qualification verification flow) are in `submission/ENGINEERING_NOTE.md` section 1.
The verification stage runs inside the agent's `assess` step after `assess_pool`, only in semantic mode, bounded by `VerificationConfig` and the execution's remaining model budget; its records are written to the trace
(`assessment_stats.verification`) and its usage to the execution counters. Diagrams above this section are historical and labelled by slice.
