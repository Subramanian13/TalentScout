# Assignment traceability

Status `foundation` means only the Slice 1 design or contract exists. Future work is not complete. The eight categories below group the assignment's capabilities; individual acceptance evidence is listed.

| ID | Category and requirement | Slice | Acceptance criteria | Status | Evidence |
|---|---|---:|---|---|---|
| A1 | Brief understanding and requirement classification | 2 | Mandatory/preferred/unknown parsed and versioned | foundation | domain models; future parser tests |
| A2 | Adaptive agent search strategy | 3 | Agent changes bounded strategies on evidence | planned | future trace tests |
| A3 | Candidate retrieval at scale | 3 | BM25, semantic and hybrid top-k with cursors | foundation | search port; future retrieval tests |
| A4 | Experience and evidence assessment | 4 | Exact spans, dates, three-valued status | foundation | rubric and domain tests; future assessment eval |
| A5 | Ranking and shortlist quality | 5 | Qualified ordering and relevance metrics | foundation | rubric; future ranking eval |
| A6 | Human approval and persistent state | 6 | Version-bound approval before idempotent save | foundation | domain contracts; future workflow tests |
| A7 | MCP tools and HTTP service | 6–7 | Supported MCP/HTTP workflows and error handling | planned | future integration tests |
| A8 | Evaluation, reliability and scalability | 1, 8 | Human labels frozen; benchmarks and load evidence | in progress | samples and docs; future reviewed labels and reports |

Slice 1 also maps data quality to D1 (250 deterministic profiles; dataset test), ambiguity to D2 (five briefs; brief test), and reproducibility to D3 (manifest, split and checksum tests). All later category implementations remain planned.

## Slice 2 progress

| ID | Requirement | Slice | Acceptance evidence | Status |
|---|---|---:|---|---|
| R2-LEX | Indexed BM25 and bounded search | 2 | `retrieval/lexical.py`, retrieval tests | implemented |
| R2-SEM | Offline MiniLM embeddings and HNSW | 2 | `retrieval/semantic.py`, index snapshot | implemented |
| R2-HYB | RRF hybrid and six strategy IDs | 2 | `retrieval/engine.py`, retrieval tests | implemented |
| R2-IDX | Incremental index lifecycle | 2 | CLI, incremental benchmark | implemented |
| R2-EVAL | Development-only retrieval evaluation | 2 | `outputs/development_retrieval.json` | measured locally |
| R2-SCALE | 250/10k/100k synthetic-vector benchmark | 2 | `outputs/vector_scaling.json` when run | measured locally where completed |
| R2-HUMAN | Hand-labelled evaluation data | 1–2 | Human freeze and reviewer evidence | incomplete; AI-adjudicated only |

## Slice 3 progress

| ID | Requirement | Status | Evidence |
|---|---|---|---|
| S3-EVIDENCE | Exact source segments, chronology and citations | implemented | `assessment/evidence.py`, `test_assessment.py` |
| S3-AI | MiniLM plus interpretable capability features | implemented | `assessment/scoring.py`, `docs/assessment.md` |
| S3-ASSESS | Three-valued rules and deterministic eligibility | implemented | `assessment/rules.py`, `domain/models.py` |
| S3-MODEL | Configurable async provider and selective adjudication | implemented; live comparison unmeasured | `infrastructure/models/openai_compatible.py`, `assessment/engine.py` |
| S3-BASELINE | Same-model LLM-only baseline | implemented; live comparison unmeasured | `assessment/engine.py`, `scripts/evaluate_assessment.py --live` |
| S3-RANK | Qualified-only top five and separate provisional group | implemented | `assessment/ranking.py` |
| S3-EVAL | Development-only evaluation and failure analysis | measured locally | `outputs/development_assessment.json`, `docs/assessment.md` |
| S3-HUMAN | Independent hand-labelled ground truth | incomplete | Frozen evaluation remains AI_ADJUDICATED |

## Slice 4 progress

| ID | Requirement | Status | Evidence |
|---|---|---|---|
| S4-GRAPH | Typed LangGraph loop with conditional planning | implemented | `agent/graph.py`, `agent/state.py`, `test_agent.py` |
| S4-INTERPRET | Structured brief interpretation and clarification | implemented; live provider unavailable | `agent/interpret.py`, B002/B005 traces |
| S4-ADAPT | Observation-driven strategies, deduplication and budgets | demonstrated locally | B004 and failure-recovery traces, `agent/policy.py` |
| S4-MCP | Official SDK stdio search/read/save contracts and client | tested over real transport | `mcp_tools.py`, `agent/mcp_client.py`, `mcp_demo.json` |
| S4-ASSESS | Reuse Slice 3 assessment and qualified/provisional ranking | implemented | `agent/graph.py`, five brief traces |
| S4-SAVE | Human-approved durable shortlist save | disabled pending Slice 5 | approval port rejects all saves without persistence |
| S4-LIVE | OpenAI live reasoning with TalentScout .env key | measured on one bounded synthetic-data run | `outputs/openai_connectivity.json`, `outputs/agent_B001_live.json`; no held-out labels |

## Slice 5 progress

| ID | Requirement | Status | Evidence |
|---|---|---|---|
| S5-API | Versioned typed FastAPI contract, OpenAPI, structured errors, pagination | implemented | `api/app.py`, `api/schemas.py`, `docs/openapi.json`, `tests/integration/test_api_flow.py` |
| S5-DB | SQLAlchemy models, Alembic migration, 15 tables, indexes, constraints | implemented; PostgreSQL untested | `persistence/`, `test_migrations_and_integrity.py` |
| S5-STATE | Explicit session/execution state machines, invalid transitions rejected | implemented | `domain/lifecycle.py`, invalid-transition tests |
| S5-ASYNC | Non-blocking executions: durable jobs, bounded workers, leases, cancel, deadline, recovery | implemented locally | `application/executor.py`, `runner.py`, `test_executor_and_recovery.py` |
| S5-CKPT | Persistent compact checkpoints, stale-write rejection, budgets preserved on resume | implemented | `CheckpointRepository`, recovery tests, `test_real_process_restart.py` |
| S5-RESTART | Real process restart/crash recovery | demonstrated (SIGKILL) | `outputs/slice5_demo/transcript.json`, `test_real_process_restart.py` |
| S5-APPROVE | Deterministic version-bound recruiter approval, prototype token auth | implemented; auth not production-grade | `application/approvals.py`, `application/auth.py` |
| S5-MCP-SAVE | Approval-gated, idempotent, transactional MCP save validated independently | implemented over real stdio MCP | `persistence/shortlist_store.py`, `mcp_tools.py`, approval tests |
| S5-REQCHG | Versioned mandatory-requirement change with recruiter approval and reassessment | implemented | `application/requirements.py`, `executions.py`, `outputs/slice5_demo_feedback/transcript.json` |
| S5-IDEMP | Scoped idempotency and key-conflict handling | implemented | `application/idempotency.py`, duplicate/conflict tests |
| S5-CONC | Optimistic concurrency, unique constraints, concurrent approval/start tests | implemented on SQLite | concurrency tests |
| S5-ISO | Recruiter isolation | implemented | isolation test (10 routes) |
| S5-TRACE | Persisted, paginated traces with correlation IDs | implemented | trace pagination test |
| S5-SCALE | Scalability mapping | documented, not measured | `docs/scalability.md` |
| S5-LIVE | Live-model execution through the API | code path present; NOT exercised in Slice 5 | no live run performed |
| A6 (earlier matrix) | Human approval and persistent state before save | implemented in Slice 5 (matrix row said slice 6) | see above |

## Slice 6 progress
| ID | Requirement | Status | Evidence |
|---|---|---|---|
| S6-RES | Reusable per-worker resources, health, graceful shutdown | implemented | `docs/resources.md`, `tests/integration/test_resources.py`, `test_pooled_runtime.py` |
| S6-REC | Bounded recovery, retryable vs permanent | implemented | `application/resilience.py`, `test_resources.py` |
| S6-EXE | Fair/atomic admission, fenced leases, overload | implemented | `test_executor_hardening.py`, load test D |
| S6-PRV | Provider resilience, global limit, budgets | implemented; live check passed once (`check-provider`) | `test_provider_resilience.py` |
| S6-CFG | No cross-project credentials, safe `.env.example`, config check | implemented | `cli.py`, `test_maintenance_and_config.py` |
| S6-CRASH | 8 crash-consistency points | implemented (at-least-once, idempotent effects) | `test_crash_consistency.py` |
| S6-PREF | Recruiter-feedback preference reranking | implemented | `scripts/demo_slice6_preferences.py`, `test_preferences.py` |
| S6-SEC | Security tests | implemented | `test_security.py` |
| S6-MAINT | Retention command with dry run | implemented | `docs/retention.md` |
| S6-LOAD | HTTP load test A-D and before/after | local probe only | `outputs/slice6/` |
| S6-CAP | Capacity model | assumptions only, not verified | `docs/scalability.md` |
| S6-DIST | Distributed rate limiting | NOT implemented (documented) | `docs/execution.md` |

## Slice 7.2: generic V2 assessment (default runtime engine; diagnostic evidence only)

`assessment_v2` is now the default engine in the LangGraph agent: semantic when a live model is configured, an explicitly identified deterministic mode otherwise, never a silent substitution; V1 remains selectable (`TALENTSCOUT_ASSESSMENT_ENGINE=v1`) and verifiable through the historical manifest and `archive/v1_assessment/`. Frozen current configuration: `outputs/slice72/v2_runtime_manifest.json`. On the challenge set (development data, not held-out) the final semantic run scored 0.81 requirement accuracy (V1 0.69 to 0.70) with 10.8% unsupported MET (V1 22 to 23%), no unsupported qualified candidate, and still 0 qualified recall. Annotation policy v2: `evaluation/annotation_policy_v2.md`. See `docs/assessment_generalization_v2.md`.

## Slice 7.1: independent challenge benchmark (reported separately)

A new 50-profile / 5-brief / 60-pair benchmark was labelled by independent AI annotators (INDEPENDENT_AI, not human) and frozen before any prediction. The unchanged configs scored requirement accuracy 0.700 (LLM-only), 0.689 (improved) and 0.687 (deterministic), versus 0.995/0.997 on the original held-out set. Errors are mostly over-conservative UNKNOWN; no unsupported MET. Details: `docs/generalization_audit.md`.

## Slice 7 progress
| ID | Requirement | Status | Evidence |
|---|---|---|---|
| S7-LIVE | Genuine live LLM execution | done: smoke, 5 traces, HTTP workflow, dev and held-out predictions | `outputs/slice7/`, `docs/evaluation_report.md` |
| S7-BASE | Fair LLM-only baseline vs improved on the same pool | done on development (A 0.888 vs B 0.992 accuracy; deterministic-only 0.996); first baseline run was flawed and is disclosed | report section 3 |
| S7-COST | Cost reduction measured | measured -80% (dev) and -78% (held-out usage) for assessment only; not a general claim | report sections 4, 6 |
| S7-ANN | ANN recall improvement | Recall@10 0.77/0.56 -> 0.96/0.93 (in-index/unseen, synthetic vectors); target 0.90 met at 8 ms p50 | report section 9 |
| S7-RET | Retrieval regression | no change on 250 profiles | report section 9 |
| S7-FAIL | Failure analysis with fix and before/after | chronology gate, evidence-format, planner budget; adjudication value negative on dev | report section 5 |
| S7-HELD | Held-out evaluation | done: frozen predictions scored with the recovered original labels (SHA-256 identical to the original). B 0.995 accuracy, A 0.916; qualified P/R B 1.0/1.0 (7 qualified), A 0.67/0.57; labels are AI-adjudicated | report sections 0, 6; `outputs/slice7/held_out_metrics.json` |
| S7-HUMAN | Hand-labelled ground truth | **NOT satisfied** (labels are AI_ADJUDICATED) | `docs/ai_adjudication.md` |

## Slice 7.3: final independent validation (V2.2)

V2.2 (narrow fix: non-production environments cannot establish production evidence) is the default engine; frozen in `outputs/slice73/v2_2_runtime_manifest.json`. On a fresh AI-annotated set (152 pairs, 8 briefs; kappa 0.905, not human ground truth) V2.2 semantic scored 0.841 requirement accuracy (V1 improved 0.784, LLM-only 0.794) but recovered 0 of 14 reference-qualified candidates and had 21% unsupported MET. See `docs/final_validation_report.md`.
