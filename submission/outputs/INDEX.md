# Outputs and traces index

Everything here was produced by the **final V2.3.1 runtime** unless the folder says *historical*. Provider-free (deterministic) runs use
synthetic data and cost $0. Files are checksummed in [`CHECKSUMS.json`](CHECKSUMS.json). Reference labels are AI-generated annotations, not human ground truth.

## `current/` — V2.3.1 outputs for the five original briefs

| Required behaviour | Brief | Trace | Outcome |
|---|---|---|---|
| Normal run | B001 senior backend engineer, Bengaluru, Java + Kafka | [five_briefs/agent_B001_deterministic.json](current/five_briefs/agent_B001_deterministic.json) | stopped (no meaningful new evidence) with 0 qualified / 12 provisional |
| Clarification | B002 vague "AI-powered products" brief | [five_briefs/agent_B002_deterministic.json](current/five_briefs/agent_B002_deterministic.json) | awaits clarification, 0 searches, 2 questions |
| Adaptation / scenarios | B003 data platform engineer | [five_briefs/agent_B003_deterministic.json](current/five_briefs/agent_B003_deterministic.json) | 5 qualified / 8 provisional, sufficient |
| Adaptation / scenarios | B004 Bengaluru senior data platform engineer | [five_briefs/agent_B004_deterministic.json](current/five_briefs/agent_B004_deterministic.json) | 3 qualified / 14 provisional, 4 searches, profile-read budget reached |
| Clarification then resume | B005 backend platform engineer | [agent_B005_deterministic.json](current/five_briefs/agent_B005_deterministic.json), [agent_B005_resumed.json](current/five_briefs/agent_B005_resumed.json) | paused, then resumed with the answers; search-call budget reached |
| Recruiter feedback | brief adapted with feedback "prioritize stronger production ownership" | [five_briefs/agent_feedback_demo.json](current/five_briefs/agent_feedback_demo.json) | feedback recorded in state, searches adapted; stopped at the assessment budget |
| Failure recovery | B001 with an injected tool failure | [five_briefs/agent_failure_recovery.json](current/five_briefs/agent_failure_recovery.json) | a search tool call timed out (`TimeoutError` in the trace), the agent switched strategy and still produced a shortlist; stopped at the search-call budget |
| HTTP: recovery and approval | restart, approval, idempotency | [http_recovery_approval/transcript.json](current/http_recovery_approval/transcript.json) | completed |
| HTTP: feedback | | [http_feedback/transcript.json](current/http_feedback/transcript.json) | completed |
| HTTP: preferences | | [http_preferences/transcript.json](current/http_preferences/transcript.json) | completed |
| Smoke, credential-free | HTTP / LangGraph / MCP | [smoke_deterministic/transcript.json](current/smoke_deterministic/transcript.json) | 0 model calls, $0 |
| Smoke, bounded live (synthetic data, cap $0.05) | | [smoke_live_v2_3_1/transcript.json](current/smoke_live_v2_3_1/transcript.json) | $0.011. The verification stage **ran** (5 candidates, 5 calls) but **promoted no candidate**. The smoke test does not demonstrate a successful promotion. |

## `evaluation/` — measured evaluation artifacts

| Folder | What it is | Status |
|---|---|---|
| [v2_3_independent/](evaluation/v2_3_independent/) | frozen V2.3 on the independent validation2 dataset: predictions, metrics, spend, annotation agreement | primary independent result |
| [v2_3_diagnostic/](evaluation/v2_3_diagnostic/) | matched diagnostic on V01–V06 and the V2.3.1 location overlay inputs | diagnostic / post hoc, not independent validation |
| [v2_3_live_http_before_refactor/](evaluation/v2_3_live_http_before_refactor/) | live HTTP check before the LangGraph integration | historical |
| [v2_2_validation_historical/](evaluation/v2_2_validation_historical/) | V2.2 five-configuration validation, including the 50% cost comparison on identical pairs | historical V2.2 |

## `historical/` — earlier engines, kept unchanged

[original_held_out/](historical/original_held_out/) (frozen V1 held-out predictions and metrics), [slice4_agent_traces/](historical/slice4_agent_traces/), [slice5_http_demo/](historical/slice5_http_demo/), [slice5_feedback_demo/](historical/slice5_feedback_demo/), [slice6_preferences_demo/](historical/slice6_preferences_demo/). They are not V2.3.1 output.

Reproduce the reported scores from the saved predictions and the published labels: `python -m scripts.reproduce_scores` (see the top-level README).
