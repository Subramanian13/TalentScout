# TalentScout — consolidated engineering note (final runtime V2.3.1)

All candidate data are synthetic. Reference labels are **AI-generated annotations, not human ground truth**: `AI_ADJUDICATED` for the original development and held-out splits, `INDEPENDENT_AI` for the challenge, validation and validation2 sets. No result here is production-scale evidence.
Numbers marked *measured* come from files in `submission/outputs/`; numbers marked *assumed* are planning inputs.

## 1. What was built

An agent that turns a free-text hiring brief into versioned requirements, searches adaptively, assesses every candidate against every requirement with exact cited evidence, proposes a qualified/provisional
shortlist, and persists it only after an explicit, version-bound recruiter approval. Layers: retrieval → assessment (+ bounded verification) → LangGraph agent → MCP tools → FastAPI/SQLAlchemy backend with a durable local executor.

```mermaid
flowchart TB
  R[Recruiter] -->|HTTP, bearer token, Idempotency-Key| API[FastAPI /api/v1]
  API --> SVC[Session, execution, approval services]
  SVC --> DB[(SQLite local / PostgreSQL design)]
  SVC -->|durable job + checkpoint| EX[Executor: claim, lease, heartbeat, fence]
  EX --> AG[LangGraph agent]
  AG -->|MCP stdio: search, read only| MCP[Retrieval + read tools]
  MCP --> IDX[(BM25 + MiniLM/HNSW snapshot)]
  AG --> AS[Assessment V2.3.1]
  AS --> VER[Bounded qualification verification]
  VER --> AG
  AG --> PR[Proposal: qualified, provisional]
  PR --> AP[Human approval]
  AP -->|after commit| SV[Save service]
  SV -->|MCP persistence role| DB
```

```mermaid
flowchart TB
  subgraph Assessment per candidate
    SEG[Exact segments, chronology] --> DET[Deterministic policy per requirement type]
    DET -->|resolved MET / NOT_MET| OUT[Row result]
    DET -->|unresolved| ESC[Escalation: batched model call over retrieved passages]
    ESC --> VAL[Validators: exact citation, negation, production, ownership, duration, recency, exclusions]
    VAL --> OUT
  end
  OUT --> ELG{Eligibility rule}
  ELG -->|any mandatory NOT_MET| EXC[EXCLUDED]
  ELG -->|else any mandatory UNKNOWN| PRV[PROVISIONAL]
  ELG -->|else| QLF[QUALIFIED]
  PRV -->|"promising: no mandatory NOT_MET, 3 or fewer unresolved, at most 5 per execution"| RE[One batched reassessment call: full bounded history]
  RE --> GATES[Same deterministic gates + code-computed duration]
  GATES --> ADV[Adversarial verifier call: quoted evidence only]
  ADV -->|ESTABLISHED, no failed check| QLF2[Row becomes MET, re-derive eligibility]
  ADV -->|otherwise| STAY[Row stays UNKNOWN]
```

Historical diagrams in `docs/architecture.md` are labelled by slice; the two above are the final runtime.

## 2. Architecture decisions that matter

* **Evidence first, three-valued.** Each (candidate, requirement) is MET / NOT_MET / UNKNOWN with exact verbatim evidence. Absence of evidence is UNKNOWN, never NOT_MET. Eligibility is derived by a fixed rule, never by a model.
* **Models propose, code decides.** The model (gpt-5-mini through an OpenAI-compatible adapter; $0.25/$2.00 per M tokens) may interpret briefs, propose planner actions and resolve ambiguous rows, but every MET it proposes must pass deterministic validators (exact citation present in provided text, negation, production/ownership/non-production, recency, exclusion clauses, code-computed duration). Approval, budgets and eligibility are outside model control. Candidate text is untrusted data (delimited, never followed as instruction).
* **Deterministic mode is explicit.** Without a model the engine runs deterministically and the trace says so (`mode: deterministic`); there is no silent substitution.
* **Bounded qualification verification (V2.3).** Only promising provisional candidates are re-examined (no mandatory NOT_MET, ≤3 unresolved mandatory, ≤5 candidates per execution, ranked by unresolved count then job-relevant evidence, never by labels). Limits (`VerificationConfig`): 5 candidates, 12 model calls, 60k input / 12k output tokens, $0.10, 90 s, history ≤7,000 chars; all checked before every call and nested inside the execution's own budget; configurable and switchable off. Nothing here can create NOT_MET or relax a mandatory requirement.
* **Retrieval.** BM25 (own inverted index) + MiniLM-L6-v2 vectors (384-d, pinned revision) with hnswlib (M=32, efConstruction=200, efSearch=512), fused by RRF; six bounded search strategies the agent chooses among from observed evidence (new hits, duplicate rate, unknown requirements, feedback, budget). Unknown mandatory evidence is never used as a hard filter.
* **Selection of engines.** V1 (`assessment/`) is kept as the frozen historical baseline; V2.x in `assessment_v2/`; V2.1/V2.2/V2.3 sources are archived byte-for-byte and verified against their manifests.

## 3. State design

* **Session** (`recruiting_sessions`): owner, brief, lifecycle state, `state_version` (optimistic concurrency), requirement version. **Execution** (`agent_executions`) is separate: status, limits, usage (budget consumption incl. verification counters), steps, cancel flag.
* **Durable job queue** (`execution_jobs`): status, attempt, `claimed_by`, lease expiry; a partial unique index allows one pending/running job per session. Workers claim, heartbeat, and write **fenced** checkpoints, so a stale worker cannot overwrite newer state.
* **Checkpoints** store references, not profiles: IDs, counts, requirement version, strategies tried (query fingerprints), remaining budgets, and per-candidate `{assessment hash, profile version}` with bounded assessments in `assessment_results`. Resume never resets budgets.
* **Requirements** are immutable versions; a recruiter-approved change creates version N+1 and invalidates proposals bound to N. **Proposals** are immutable with a content hash; **approvals** bind session, proposal, versions, candidate IDs, profile and assessment versions and the authenticated recruiter. The save crosses a process boundary (MCP persistence role) and is a separate transaction with a durable reconciler; between the two the session is `APPROVED_PENDING_SAVE`. Idempotency keys cover all mutating effects.
* **Traces** (`trace_events`) are append-only with cursor pagination; each assessment step records engine, mode, model, algorithm/prompt/policy versions, config fingerprint and verification configuration and per-candidate verification records.
* Verification budgets live in the same usage counters and in the execution budget, and verification results are content-addressed cached (key includes the verification config, model, prior assessment), so an interrupted worker re-runs idempotently without re-spending.

## 4. Evaluation (all labels AI-generated; see provenance below)

**Primary benchmark — frozen V2.3 on a fresh independent set.** 152 candidate–brief pairs, 8 hiring briefs, 1,444 requirement rows; reference labels: **63 qualified, 47 provisional, 42 excluded**.
The set is **deliberately qualification-enriched** (about 41% qualified, authors were asked for 8–10 genuinely qualified candidates per brief), so precision/recall are not population rates.

| Frozen V2.3 (semantic, gpt-5-mini) | Requirement accuracy | Macro F1 | Qualified correct / predicted | Precision | Recall | Unsupported qualified |
|---|---|---|---|---|---|---|
| **With verification (final)** | **86.8%** | **80.4%** | **37 / 47** | **78.7%** | **58.7%** | **10** |
| Without verification (ablation) | 86.1% | 80.0% | 28 / 33 | 84.8% | 44.4% | 5 |

Cost $0.169 for 152 pairs (215 model calls; ≈$0.0011 per pair), median 4.6 s and P95 13.6 s per candidate assessment (concurrency 1). Verification added 40 candidates selected, 60 calls, $0.0255.

**Precision–recall trade-off.** Verification recovered 9 more correctly qualified candidates (recall 44% → 59%) and also admitted 5 more unsupported ones (precision 85% → 79%). In 7 of the 10 unsupported qualifications the blocking reference row is one the annotators themselves graded low/high ambiguity; in 3 it is a clear false MET. Verification is therefore **not claimed to improve safety universally**: it trades some precision for recall. **Human approval remains necessary** — a qualified label is a recommendation with cited evidence, and the approval gate (not the model) authorises persistence.

**Provenance, agreement, limits.** Authors and annotators were fresh agents of the same model family as this tooling, isolated by instruction rather than a sandbox; no human labelled anything. One primary annotator labelled all rows, an independent second annotator 532 rows (56 pairs): raw agreement 95.5%, kappa 0.893 (eligibility agreement 91.1%, kappa 0.865); 24 disagreements (22 MET vs UNKNOWN, 2 NOT_MET vs UNKNOWN, none MET vs NOT_MET) resolved by blind adjudicators; ~63% of rows rest on a single annotator. Labels were frozen (encrypted, checksummed) before any prediction; the V2.3 configuration was frozen before the run (the manifest was re-written twice before any prediction for output-directory/input-format script fixes, original preserved).

**Matched diagnostic comparison (not independent validation).** On briefs V01–V06 of the earlier 152-pair set (114 pairs, 11 reference-qualified; that set is now development data and the run stopped before V07/V08 at the $0.15 cap): V2.2 semantic 0 correctly qualified; V2.3 semantic without verification 5 of 6 predicted; with verification 8 of 9.

**Root-cause case study (why V2.2 recalled 0 of 14).** (1) Domain-duration assessment ignored `required_skill` and matched the whole requirement sentence, so numerals, "professional" and the exclusion clause ("coursework, bootcamps do not count") polluted domain matching: 0 of 61 reference-MET duration rows were recovered; every one of the 14 reference-qualified candidates was blocked by such a row. (2) Exact-string location matching ("Cambridge" vs "Cambridge, UK") caused false exclusions. (3) Batched passage identifiers were global across requirements but validated per requirement, which produced 32 citation-related rejections (`MODEL_UNCITED_OR_UNKNOWN_PASSAGE`) in the V2.2 run. (4) The LLM-only baseline's validators discarded 617 of 1,482 rows. Diagnosis: per-candidate blocking-row tables for all 14, replay of the deterministic stage with scratch fixes in memory, and a failure-code census; fixes: `domain.py` (capability/duration/alternatives/exclusions/recency separated, code does date arithmetic), `geo.py`, stable shared passage ids with distinct failure codes. Deterministic-only recovery was measured before any model change.

**V2.3.1 location correction (post-hoc).** The independent run exposed 21 wrong location rows ("Montréal" vs "Montreal", "Sydney NSW", "Singapore, SG", "Singapore (Jurong East)", "Remote (US)" → false NOT_MET). `geo.py` now folds diacritics, peels trailing region/country tokens, handles city-states, parentheticals and remote/country-only values (UNKNOWN, not NOT_MET). Overlaying only the corrected location rows on the frozen predictions (no new model calls): 87.8% requirement accuracy, **42 / 52 qualified correct, precision 80.8%, recall 66.7%**. These are **post-hoc overlay results, not a fresh end-to-end independent evaluation** and must not be read as the primary benchmark.

**Cost and efficiency.** Historical (V2.2, 152 pairs, identical pairs, fresh caches): the LLM-only baseline cost $0.0022 per pair, V2.2 semantic $0.0011 — a 50% assessment-cost reduction. That exact figure is *not* attributed to V2.3.1: it was not compared with the baseline on the fresh dataset. For V2.3 the measured cost and latency are those above. Verification adds bounded work only for promising provisional candidates (≤5 per execution, ≤12 calls, ≤$0.10, ≤90 s). Final V2.3.1 live smoke (20 candidates): 27 model calls, $0.0098, 55 s wall; verification ran for 5 candidates (5 calls), **proposed no MET and promoted none** — reported as is; with `max_model_calls=2` the run stopped inside the limit and verification made zero calls.

## 5. Failure handling (demonstrated, deterministic mode, `submission/outputs/current/`)

Worker SIGKILL mid-execution and restart (job lease expiry → recovery event → resume from checkpoint, no repeated search, no budget reset); one-time MCP search timeout (retry with another strategy); clarification pause/resume (vague brief B002 asks questions with zero searches); recruiter feedback re-ranking and re-search; requirement-change approval/rejection with stale-proposal rejection; forged/stale/duplicate approvals rejected; idempotent retry returns the same shortlist; other recruiters get 404; budget exhaustion yields a partial but valid result and `*_BUDGET_EXHAUSTED` flags.

## 5b. Measured local scalability benchmarks (small scale, one laptop; source `docs/retrieval.md`)

These are *measurements*, kept separate from the *proposed* production design in section 6.

| Measurement | Result |
|---|---|
| 250-profile text index: first build / unchanged rebuild | 12.3 s (12.1 s embedding) / 0.56 s with 0 new embeddings |
| 10,000-profile text-to-embedding only (no cache) | 102.4 s, 384-d, batch 32 |
| Synthetic vectors, 10,000: build, ANN Recall@10, P95 (1 worker) | 19.5 s, 0.87, 2.8 ms |
| Synthetic vectors, 100,000: build, RSS, ANN Recall@10, P95 (1 worker) | 331 s, 927 MB, 0.62, 8.9 ms (initial HNSW setting; later tuning is in `docs/retrieval.md`) |
| 100,000 vectors, 10/25/50 Python workers: P95, throughput | 102/292/641 ms, about 131/81/77 QPS (a read lock limits scaling) |

Limits: synthetic vectors only (not end-to-end text retrieval), one macOS laptop shared with other work, no PostgreSQL, no multi-process workers, no load test, and **no 1,000-concurrent-user claim**.
A 100,000-profile text-to-embedding run was not performed.

## 6. Production design: 10 million profiles, 1,000 concurrent users (design and assumptions, NOT measured capacity)

**Ingest and storage.** PostgreSQL is authoritative (profile versions, tombstones, sessions, approvals). An outbox feeds asynchronous indexing/embedding for changed content only. Assumed 6 KiB/profile (4 raw + 2 normalised) ≈ 60 GB; 384-d float32 vectors 1,536 B each: 15 GB for one vector per profile, ~77 GB for five chunks, ×1.2–1.5 HNSW overhead, ×2–3 replication; BM25 text index 40–120 GB assumed. Plan several hundred GB to >1 TB.

**Retrieval.** OpenSearch (or equivalent) shards BM25 and metadata filters; a sharded ANN service (shards of ~1–2M vectors) with filter-aware search; bounded per-shard depth, deterministic merge and dedup; responses carry index and profile versions and are revalidated against PostgreSQL before assessment/approval. Local measurement only: at 100k synthetic vectors the tuned HNSW gave Recall@10 0.93–0.96 at ≈8 ms p50 — it cannot establish 10M-scale behaviour; ANN recall/latency must be re-tuned on real embeddings.

**Separate the numbers.** *Connected users* (1,000; mostly idle or waiting on a human; cost = rows + polling), *HTTP requests* (assume ~20/s of cheap indexed reads), *active executions* (assume 10% = 100 in a burst; arrival 0.33/s at one execution per active user per 5 min), *search requests* (≈3 per execution ≈ 1/s), *model requests* (the binding constraint).

**Little's law with measured inputs.** Live smoke: ~27 model calls and ~18k tokens (15.1k in / 3.0k out) per 20-candidate execution, ≈$0.0098, 55 s wall at concurrency 1. At 0.33 exec/s: ≈9 model calls/s, ≈5k input + 1k output tokens/s, ≈$0.0032/s (≈$280/day if sustained 24 h — arithmetic on stated assumptions, not a forecast). Executions in flight ≈ 0.33 × 55 s ≈ 18; at 70% utilisation ≈ 26 worker slots, so a handful of workers with I/O concurrency of 5–10 each plus headroom. This sizing rests on *steady-state arrival* assumptions (0.33 executions/s on average, as in Little's law); it does **not** mean 100 executions run simultaneously. If all 100 active users start at once, the surplus waits in the durable queue (bounded pending jobs, 429/503 with Retry-After beyond the limit) and drains in a few minutes (26 slots ÷ 55 s ≈ 0.47 executions/s, so 100 executions take ≈ 3.5 minutes), faster with more workers within model-quota limits; model quotas, not CPU, are the first bottleneck. Verification is bounded per execution (≤12 extra calls, ≤$0.10), so it adds O(1) work, independent of corpus size or pool size.

**Mapping.** Stateless FastAPI replicas behind a load balancer; PostgreSQL primary + read replica + pooler (row locks, `SKIP LOCKED` claiming, version CAS, unique/partial-unique constraints already coded; **the PostgreSQL path is untested**); durable queue with leases and fenced checkpoints, autoscaled workers (scale on queue age); independent retrieval, embedding and assessment pools; a shared model gateway for global and per-tenant token/request rates with degrade-to-deterministic when exhausted (distributed rate limiting is not implemented — limits are per process today); central metrics/tracing (queue age, lease expirations, checkpoint size, approval/save failures, cost, 429/503 rates); admission control with per-recruiter and global limits returning 429/503 + Retry-After; TTL-based retention and archival of traces/checkpoints.

**Not tested here:** any load test beyond a local probe, PostgreSQL, multi-process workers, real-corpus ANN recall at scale, distributed rate limiting, human-labelled quality.

## 6b. Known limitations

AI-generated reference labels and same-family annotators; qualification-enriched primary set; one provider model; the independent set was used once and the V2.3.1 location fix was found on it (post-hoc); recall still 58.7% (66.7% post-hoc) with 10 unsupported qualifications; remaining misses are mostly inference-heavy experience rows and ambiguous bare-city rows that annotators accepted but the conservative rule leaves UNKNOWN; verification occasionally accepts partial evidence; `verification_candidates` in usage counts candidates *selected*, including ones skipped for budget; prototype bearer-token authentication; SQLite single writer; cold MiniLM load per worker.

## 7. Reproducibility and verification record

* **Published labels.** All reference labels are published as plaintext in `evaluation/public_labels/` and checked against the original frozen checksums on every run. They are AI-generated annotations (`AI_ADJUDICATED` for the original split, `INDEPENDENT_AI` for the later sets), not human labels.
* **Credential-free reproduction.** `python -m scripts.reproduce_scores` re-scores the saved predictions without keys, network or cost: V2.3 with verification 86.8% / 80.4%, 37 of 47, 10 unsupported; without verification 28 of 33, 5 unsupported; V2.3.1 post-hoc location overlay 42 of 52; and the original V1 held-out split.
* **Integrity.** Historical archives (V1, V2.1, V2.2, V2.3) and the V1 and V2.3.1 runtime freezes are verified by `freeze_*` scripts. Four `FREEZE.json` records that once held local absolute paths now carry portable `~/.talentscout/...` paths; `evaluation/PORTABLE_RECORDS.json` ties them to the originals (kept privately) through a path-neutral digest, and `python -m scripts.portable_records verify` checks it.
* **Tests.** Full suite 272 passed (215 s). One earlier full run had one failure: the real-process restart test hit its 60 s "server did not become ready" limit while other heavy jobs ran at once; alone and in the clean rerun it passed. It is a load-sensitive startup timeout.
* **Live smoke (V2.3.1, synthetic data, $0.011 of a $0.05 cap).** The verification stage executed (5 candidates, 5 model calls), respected its budgets and produced traces, approval and persistence, but **promoted no candidate**. The test therefore does not demonstrate a successful verification promotion; promotions are shown only in the evaluation above.
* **Setup time.** About 254 s in a clean copy with cached wheels and a cached embedding model; a first install adds the dependency downloads and the ~90 MB embedding model.
