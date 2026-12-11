# Requirements compliance matrix

Status legend: **Met** (implemented and evidenced) · **Met with limitation** · **Deviation** (documented). Evidence paths are relative to the repository root.

| ID | Requirement | Status | Evidence |
|---|---|---|---|
| A1 | Brief understanding, requirement classification, versioning, clarification | Met with limitation (deterministic fallback parser is conservative; live parser validated against schema) | `src/talentscout/agent/interpret.py`; `submission/outputs/current/five_briefs/agent_B002_deterministic.json` (pauses, 0 searches), `agent_B005_resumed.json`; `docs/agent_mcp.md` |
| A2 | Adaptive search strategy changing on evidence | Met | B004 trace (4 searches, strategies change on observed duplicates/unknowns); `src/talentscout/agent/policy.py`; failure-recovery trace |
| A3 | Retrieval at scale: BM25, semantic, hybrid, cursors | Met locally; 10M-scale is design only | `src/talentscout/retrieval/`; `docs/retrieval.md`; ANN recall/latency at 100k synthetic vectors in `docs/evaluation_report.md` §9 |
| A4 | Experience and evidence assessment with exact spans, dates, three-valued status | Met with limitation | `src/talentscout/assessment_v2/`; independent benchmark 86.8% requirement accuracy (AI labels) |
| A5 | Ranking and shortlist quality (qualified ordering) | Met with limitation: independent qualified precision 78.7%, recall 58.7%, 10 unsupported qualifications | `submission/ENGINEERING_NOTE.md` §4; `docs/v2_3_qualified_recall_report.md` |
| A6 | Human approval and persistent state; version-bound approval before idempotent save | Met | `docs/persistence.md`; `current/http_recovery_approval`, `current/http_feedback`; tests `tests/integration/` |
| A7 | MCP tools and HTTP service; errors | Met | `src/talentscout/mcp_tools.py`, `src/talentscout/api/`; `docs/api.md`, `docs/openapi.json`; smoke transcripts |
| A8 | Evaluation, reliability, scalability | Met with limitation: labels AI-generated, not human; no load test beyond a local probe; PostgreSQL untested | `docs/evaluation_report.md`, `docs/final_validation_report.md`, `docs/v2_3_qualified_recall_report.md`, `docs/scalability.md`, ENGINEERING_NOTE §6 |
| D1–D3 | Synthetic data quality, ambiguity, reproducibility | Met | `data/`, `data/generation_manifest.json`, `scripts/verify_datasets.py`, dataset tests |
| Deviation | Hand-labelled ground truth | **Deviation, disclosed**: all labels are AI-generated (AI-adjudicated development/held-out; INDEPENDENT_AI challenge and validation sets) | `docs/ai_adjudication.md`; ENGINEERING_NOTE §4; labels published in `evaluation/public_labels/` |
| Publication | Reproducible public labels, portable records, PDF, git plan | Met | `evaluation/public_labels/`, `evaluation/PORTABLE_RECORDS.json`, `submission/ENGINEERING_NOTE.pdf`, `submission/review/GIT_PUBLICATION_PLAN.md` |
| Failure handling | Worker interruption, duplicate requests, stale state, tool/model failure, budget exhaustion | Met (local) | `current/http_recovery_approval` (SIGKILL + restart), failure-recovery trace, budget-capped live run (2 calls, 0 verification calls), idempotent-retry steps |
| Concurrency | Bounded execution, backpressure, deadlines, cancellation | Met locally; distributed behaviour is design only | `docs/execution.md`, `docs/resources.md`; ENGINEERING_NOTE §6 |
| Slice 8 §1 | V2.3.1 final runtime; history preserved; verification configurable | Met | `outputs/slice74/v2_3_1_runtime_manifest.json` (also in submission evaluation folder); `archive/v2_*`; `TALENTSCOUT_QUALIFICATION_VERIFICATION`, `VerificationConfig` |
| Slice 8 §2–3 | Primary benchmark, provenance, ablation, trade-off, why approval remains | Met | ENGINEERING_NOTE §4; `scripts.reproduce_scores` |
| Slice 8 §4–5 | Root-cause case study; diagnostic V01–V06 labelled non-independent; post-hoc V2.3.1 overlay labelled post-hoc | Met | ENGINEERING_NOTE §4 |
| Slice 8 §6 | Cost claims: historical 50% reduction kept and not attributed to V2.3.1; V2.3 measured cost/latency; verification limits | Met | ENGINEERING_NOTE §4 |
| Slice 8 §7 | Credential-free smoke and one bounded live smoke ≤$0.05 | Met: $0.011 spent; verification ran (5 candidates, 5 calls) but promoted none, reported as such | `current/smoke_deterministic`, `current/smoke_live_v2_3_1` |
| Slice 8 §8 | Three deliverables; diagrams include verification stage; historical traces labelled | Met | `submission/`; `docs/architecture.md`; `submission/outputs/INDEX.md` |
| Slice 8 §9 | Full verification, security review, clean setup, inventory, commit, email, no commit/push/deploy | Met (see FINAL_VERIFICATION.md); nothing committed, pushed or deployed | `submission/review/` |
