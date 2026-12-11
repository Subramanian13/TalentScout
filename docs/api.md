# Slice 5 HTTP API

OpenAPI: `GET /docs` (Swagger UI), `GET /openapi.json`, and a committed copy at `docs/openapi.json` (`python -m scripts.export_openapi`). All paths below are under `/api/v1/sessions` and need `Authorization: Bearer <token>`. Every mutating POST requires `Idempotency-Key` (8–200 printable characters).

| Method and path | Success | Notes |
|---|---|---|
| `POST /` | 201 `SessionOut` | `{brief_text (10–5000), title?}` |
| `GET /{sid}` | 200 | includes `state`, `state_version`, `allowed_actions` |
| `POST /{sid}/executions` | **202** `ExecutionOut` | `{mode: deterministic|live, limits?, deadline_seconds?}` |
| `GET /{sid}/executions/{eid}` | 200 | status, usage, job, clarification questions |
| `POST /{sid}/clarifications` | 202 | answers to **all** open questions; resumes the same execution |
| `POST /{sid}/feedback` | 202 preference / 201 mandatory change | `{text, requirement_change?}` |
| `GET /{sid}/proposals`, `/{pid}` | 200 | paginated (`cursor`, `limit`); detail includes candidate evidence |
| `POST /{sid}/proposals/{pid}/approve` | 200 saved / 202 save pending | body binds `proposal_version`, `content_hash`, `requirement_version`, optional `candidate_ids` |
| `POST /{sid}/proposals/{pid}/reject` | 200 | session becomes terminal `REJECTED` |
| `POST /{sid}/proposals/{pid}/save` | 200 | retry MCP persistence for an approved proposal |
| `POST /{sid}/requirement-changes/{cid}/approve` / `reject` | 202 / 200 | approve creates a new requirement version and queues reassessment |
| `GET /{sid}/requirements` | 200 | requirement-version history |
| `GET /{sid}/results` | 200 | approved shortlists (paginated), pending approval |
| `GET /{sid}/traces` | 200 | cursor pagination (`cursor`, `limit<=200`, `execution_id`, `event_type`) |
| `POST /{sid}/cancel` | 200 | naturally idempotent |
| `GET /health/live`, `/health/ready` | 200/503 | ready checks database, schema at Alembic head, executor |

Errors are `{"error": {"code", "message", "details", "correlation_id"}}`: 401 `unauthenticated`, 404 `not_found` (also for another recruiter's session), 409 `invalid_state_transition` / `version_conflict` / `idempotency_key_reuse` / `stale_approval` / `already_approved`, 413, 422 `validation_error` (values are never echoed), 503 `overloaded` / `database_busy`, 500 `internal_error` (no internals). `X-Correlation-ID` is accepted/generated, returned, stored on executions, jobs, trace events, approvals and shortlists, and passed to the MCP save call.

## State machines

Session: `CREATED → QUEUED → RUNNING → {AWAITING_CLARIFICATION → QUEUED | AWAITING_SHORTLIST_APPROVAL | FAILED | CANCELLED}`; `AWAITING_SHORTLIST_APPROVAL → {APPROVED_PENDING_SAVE → COMPLETED | REJECTED | QUEUED (feedback/new execution) | AWAITING_REQUIREMENT_APPROVAL → {QUEUED | AWAITING_SHORTLIST_APPROVAL}}`; `FAILED → QUEUED`; any non-terminal → `CANCELLED`/`EXPIRED` where listed in `domain/lifecycle.py`. `APPROVED_PENDING_SAVE` is an addition to the prompt's list so an approved-but-unsaved shortlist is never reported as completed. Terminal: COMPLETED, REJECTED, CANCELLED, EXPIRED. Execution: `QUEUED → RUNNING → {AWAITING_CLARIFICATION, SUCCEEDED, FAILED, CANCELLED, TIMED_OUT, QUEUED(recovery)}`. Both tables are enforced in code; invalid moves return 409 with `current`, `requested` and `allowed`.

## Approval, idempotency, concurrency

* **Approval** is created only by `ApprovalService.approve`, from the authenticated principal. It checks session state, proposal `PROPOSED`, version, content hash, requirement version, candidate list, current profile versions, assessment validity and an independent hash recomputation, then writes an `ApprovalRecord` (session, proposal, versions, candidate IDs, profile versions, assessment hashes, content hash, approver, timestamp, random reference). The request body cannot carry an approver (extra fields are rejected).
* **Idempotency**: scope = recruiter + operation + target; fingerprint = SHA-256 of the canonical request. Same key + same fingerprint replays the stored outcome (`Idempotent-Replay: true`; approvals return the *current* approval state); different fingerprint → 409. Records commit with the operation. Only successful outcomes are recorded. Tests: sessions, executions, approvals, change decisions, MCP save.
* **Concurrency**: state-changing methods read under `BEGIN IMMEDIATE`/`FOR UPDATE`, then compare-and-swap on `state_version`. Tests: 6 concurrent approvals → exactly one approval row and one shortlist row; 4 concurrent starts → one 202, three 409; two writers on one version → one `ConcurrencyConflict`.
* **Requirement changes**: feedback that the existing Slice 4 policy classifies as a mandatory change (or an explicit `requirement_change`) creates a PENDING change with a computed eligibility effect; nothing changes until a recruiter approves; approval creates version N+1, invalidates assessments, proposals (and unsaved approvals), and queues a reassessment execution (`reassess_pending`). The agent cannot weaken mandatory requirements; a RELAX change is only ever created from recruiter feedback.

## Authentication (prototype only)

Bearer tokens come from `TALENTSCOUT_RECRUITER_TOKENS` (JSON `{token: recruiter_id}`) and map to a trusted identity (constant-time comparison). Ownership is enforced on every route; foreign sessions return 404. **This is not production authentication**: static shared secrets, no expiry/rotation/revocation, no TLS termination, no roles (reviewer/admin/auditor), no rate limiting per user, no CSRF/CORS design. Production needs an OIDC/SAML identity provider, short-lived signed JWTs validated by the gateway, per-tenant authorization policy, an admin/audit role split, key rotation, mutual TLS or signed requests between API and MCP, and per-identity rate limits.

The MCP server is trusted by process boundary (the API spawns it over stdio with the database URL in its environment); it does not authenticate its caller beyond the approval reference. A remote MCP deployment would need mutual authentication.

## Slice 6 additions
- `POST /feedback` accepts `preference_change {requirement_id, weight 0..5}`; the response has `preference_effect`. Weights only reorder; MANDATORY requirements can be emphasised, never de-emphasised, and eligibility never changes (only the approved requirement-change workflow does that).
- Candidate view gains `requirement_scores` (additive).
- `GET /health/ready` adds `resources` and `draining`; `GET /health/resources` (authenticated, prototype auth) reports slot health and cache stats.
- Overload: 503 `overloaded` with `Retry-After`.
