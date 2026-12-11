# Slice 7 evaluation report

Machine-readable artifacts are in `outputs/slice7/` (listed at the end). Everything below is copied from them.

## 0. Status and blockers

| Item | Status |
|---|---|
| Live model (gpt-5-mini, TalentScout key from this repo's `.env`) | Exercised: smoke test, 5 live agent traces, 1 live HTTP workflow, dev baseline vs improved, held-out prediction |
| Development evaluation (100 pairs, 740 requirement labels) | Complete |
| Held-out **predictions** (50 pairs, frozen config, 3 approaches) | Complete and saved before any label access |
| Held-out **scoring** | **Done** (section 6). The original external key was lost; the exact original labels were later recovered by replaying the original adjudication code and verified byte-for-byte against the original frozen SHA-256 (`06118f70...e797c`, the `held_out.jsonl` member checksum in `evaluation/ai_freeze.json`). Scoring used the unchanged development scorer on the existing frozen predictions, with no model calls and no regenerated predictions |
| Labels | `AI_ADJUDICATED`, not `HUMAN_REVIEWED`. The hand-labelling requirement is **not** satisfied |
| Spend | about $1.1 of the authorised $5 (section 11); scoring made no model calls |

Held-out results (scored and label-free) are in section 6. The original frozen manifest, sealed artifact, predictions and implementation configuration were not modified.

## 1. Integrity and freeze

- `python -m scripts.freeze_ai_adjudicated verify` passes (profiles, briefs, rubric, splits, development labels, sealed bundle checksum, no plaintext held-out files).
- Before the held-out run, `scripts/freeze_final_config.py write` recorded SHA-256 of 18 source files and 7 frozen inputs, the retrieval/ANN configuration, assessment algorithm and prompt versions, model id and pricing, agent limits, budgets and commands in `outputs/slice7/final_config_manifest.json`. `evaluate_held_out predict` refuses to run if anything differs (`freeze_final_config check`), and it matched after the run.
- Held-out isolation: the `predict` phase never reads labels or the key (a unit test enforces this by inspecting its source); `score` reads saved predictions from disk first and only then decrypts in memory; labels are never written out.
- Development optimisation used development data only. Nothing was tuned against held-out outcomes: all development work, the freeze manifest and the held-out predictions were completed before any held-out label was opened, and no code or configuration changed afterwards (`freeze_final_config check` still matches).
- **Label recovery and backup.** The original key `/private/tmp/talentscout_ai_heldout.key` was lost with temporary storage. The owner recovered the exact original labels by replaying the original adjudication code; the recovered `held_out.jsonl` (370 rows) hashes to the original frozen member checksum. An encrypted backup was created outside the repository and temporary directories with a new key (`~/.talentscout/{backup,keys}`, mode 600; details without the key in `outputs/slice7/held_out_label_backup.json`). `evaluation/ai_freeze.json`, `evaluation/sealed/held_out.fernet`, the frozen predictions and the manifest are unchanged. The scorer `scripts/score_held_out_recovered.py` verifies the checksum before use, writes only aggregate metrics, and is separate from the hashed implementation files.

## 2. Live smoke test (development brief B001)

`outputs/slice7/smoke_B001_live.json`: status STOPPED / `MAX_PROFILE_READS`; 15 model calls, 5,091 input and 3,581 output tokens (provider-reported), $0.0084, 74.6 s; 4 searches; 3 qualified, 18 provisional.

- **LLM-selected:** brief interpretation (7 requirements, structured, validated and grounded), 4 planner actions (semantic, semantic, semantic, hybrid), candidate adjudication calls.
- **Deterministic policy:** clarification detection, validation and bounding of every proposed action, the final shortlist step, stop reasons, MCP reads, deterministic assessment, eligibility.
- Defects found and fixed during smoke testing (development data only):
  1. The planner and assessment adjudication share one model-call budget. Assessment consumed it and the next planning call crashed the execution in strict-live mode. Budget exhaustion is now a recorded deterministic fallback (`planner_fallback: model_budget_exhausted` in the trace). Provider failures still raise. Regression test added.
  2. The live planner returned `query` as an object. The prompt now requires a plain string, and a malformed proposal falls back to the deterministic action with `planner_fallback: invalid_model_action`.

## 3. Development assessment: baseline A vs improved B

Same model (gpt-5-mini), same 100 development pairs, same 740 requirement labels, same structured requirements, same schema, same final eligibility policy, same candidate pool (20 per brief). Profiles are about 1,000 characters, so the baseline receives the **whole profile** with no truncation. Deterministic-only (no model) is reported as an ablation.

| Metric | A: LLM-only | B: improved (selective LLM) | Ablation: deterministic only |
|---|---|---|---|
| Requirement accuracy (n=740) | 0.888 | 0.992 | 0.996 |
| Macro F1 | 0.834 | 0.993 | 0.997 |
| MET precision / recall | 0.853 / 0.799 | 0.971 / 1.000 | 0.990 / 0.995 |
| NOT_MET precision / recall | 0.643 / 0.900 | 1.000 / 1.000 | 1.000 / 1.000 |
| UNKNOWN precision / recall | 0.929 / 0.923 | 1.000 / 0.988 | 0.998 / 0.996 |
| Candidate eligibility accuracy (n=100) | 0.74 | 1.00 | 1.00 |
| Qualified precision / recall (19 AI-qualified) | 0.684 / 0.684 | 1.00 / 1.00 | 1.00 / 1.00 |
| Provisional accuracy (53 AI-provisional) | 0.623 | 1.00 | 1.00 |
| Mandatory MET without evidence | 0 | 0 | 0 |
| Exact evidence validity | 1.00 | 1.00 | 1.00 |
| Evidence attribution overlap (see below) | 0.440 | 0.754 | 0.825 |
| Model calls | 140 | 62 | 0 |
| Input / output tokens | 111,627 / 61,925 | 29,692 / 11,505 | 0 |
| Estimated cost | $0.152 | $0.030 | $0 |
| Median / P95 latency per candidate | 8.4 s / 15.0 s | 2.6 s / 4.9 s | about 0 |

Requirement confusion (rows = AI label, columns = prediction): A: MET 163/8/33, NOT_MET 2/36/2, UNKNOWN 26/12/458. B: MET 204/0/0, NOT_MET 0/40/0, UNKNOWN 6/0/490.

Ranking on the judged pool (qualified candidates returned; Qualified P@5; NDCG@5 over the judged pool, per brief; small n):

| Brief | A | B |
|---|---|---|
| B001 | 5 returned, P@5 0.2, NDCG 1.00 | 1 returned, P@5 1.0, NDCG 0.78 |
| B002 | 5, 0.8, 0.89 | 5, 1.0, 1.00 |
| B003 | 5, 1.0, 1.00 | 5, 1.0, 1.00 |
| B004 | 2, 1.0, 0.79 | 2, 1.0, 0.79 |
| B005 | 0 returned, NDCG 0.00 | 5, 1.0, 1.00 |

Exact-span validity is not semantic correctness. "Evidence attribution overlap" is the share of cited spans overlapping a span the adjudicator chose. A valid alternative span counts as a miss, so it is a lower bound on evidence correctness, not an independently verified accuracy. Exact validity is 1.0 largely because invalid model citations are rejected by construction and replaced by UNKNOWN.

**Reading these results honestly.**
- B's advantage over A comes mostly from the deterministic evidence pipeline. Adding live adjudication to it did **not** beat deterministic-only on development data (0.992 vs 0.996).
- A is penalised partly by shared validators (a model MET must cite a dated job, production/ownership cues, no weak sources). Only 10 of A's 100 candidates finished with no rejected model proposal (82 NOT_MET and 99 MET proposals were rejected by these validators). These validators encode the same rubric assumptions as the adjudicator, so the comparison is partly shared-assumption.
- The first baseline run (v1) was **flawed**: the shared prompt never specified the evidence path format, so all 100 candidates' citations failed validation (accuracy 0.670, $0.248). That is an integration defect, not model weakness. It was fixed for both configurations (section 7) and the v1 result is kept at `dev_assessment_live_v1_prompt_flawed.json` for transparency. It must not be cited as the baseline.
- Labels are AI-adjudicated from the same rubric the rules implement; near-perfect development numbers for the deterministic pipeline likely reflect that shared design and development overfitting, not generalisation.

## 4. Cost and context

Measured, provider-reported usage (`context_efficiency.json`); assessment-only, development split, 100 candidates / 740 requirements:

| | A (full profile) | B (evidence only) |
|---|---|---|
| Cost | $0.152 | $0.030 (-80%) |
| Total tokens | 173,552 | 41,197 (-76%) |
| Cost per assessed candidate | $0.00152 | $0.00030 |
| Cost per brief (20 candidates) | about $0.030 | about $0.006 |
| Tokens per requirement (in+out) | 234.5 | 55.7 |
| Average / max input tokens per call | 803 / 892 | 479 / 1,179 |
| Candidates needing a model call | 100 | 62 (38 avoided) |

The 80% cost reduction is **measured** for this configuration pair on this workload; it is not a general claim. Caveats: synthetic profiles are short, so full-profile context is not much larger than evidence-only context here (real resumes would widen the gap, unmeasured); output tokens dominate cost; the cost ratio is for assessment only. Total live agent execution cost is separate: one live agent run costs $0.006-$0.015 (B001 $0.0096, B002 $0.0059, B003 $0.0057, B004 $0.0089, B005 $0.0091; HTTP run $0.0153, 21 calls) and mixes interpretation, planning and adjudication calls.

Context is bounded: at most 6,000 characters and 24 evidence segments per call, at most 8 requirements per call; the corpus is never sent. Model calls scale with candidates assessed (capped by `max_assessments` and `max_model_calls`), not with database size; ANN retrieval selects the pool.

Cache: re-running improved with a populated cache avoids all model calls for completed candidates (candidates whose result had a rejected model proposal are not cached, 56% completed in the latest run).

## 5. Failure analysis (development data)

| Area | Finding |
|---|---|
| Baseline schema defect | Evidence path format unspecified. Before: accuracy 0.670, eligibility 0.53, 697 invalid citations, 100/100 candidates affected. After (prompt `candidate-evidence-v3`): 0.876-0.888, eligibility 0.72-0.74. Remaining limitation: baseline MET recall 0.80 |
| **Substantive: model MET bypassed the chronology gate** | **Original:** deterministic rules only accept evidence from jobs with valid dates; model-proposed MET did not. **Example:** P195 (B002-R04, Python) cited a job whose end (2022-03) precedes its start (2025-09), flag `END_BEFORE_START`; the model said MET, the label is UNKNOWN. **Root cause:** `_validate_model_row` never applied `_valid_job` (and did not mirror the `production_operation` depth gate). **Fix:** both gates applied to model MET in both configurations (`MODEL_MET_INVALID_CHRONOLOGY`, `MODEL_MISSING_OPERATION`); regression test added. **Before / after (same prompt, fresh runs):** B false-MET 7 -> 6, accuracy 0.9905 -> 0.9919; A false-MET 36 -> 26, accuracy 0.876 -> 0.888. The model is non-deterministic, so part of that movement may be run-to-run noise. **Remaining:** B still has 6 false MET (2 deterministic, 4 model-introduced from weak or incidental co-mentions such as "Python with production monitoring") |
| Unnecessary model calls | Of 62 adjudication calls ($0.030), 57 changed no outcome; 5 changed one: 1 corrected a deterministic error, 4 introduced a false MET (`adjudication_value.json`). Net effect on this development set is negative. Not tuned further, to avoid overfitting the development labels |
| Planner budget starvation | Fixed (section 2) |
| Malformed planner action | Fixed (section 2) |
| Poor live search diversity | The live planner repeated near-duplicate semantic queries (yields 20, 3, 1). The deterministic policy diversified by observation. Not changed |
| Interpretation differences | Live interpretation asked no clarification for the vague brief B002 (3 requirements, 0 questions) but asked for B003/B004; the deterministic interpreter asks for B002 and B005 |
| ANN recall degradation | Slice 2 default configuration had Recall@10 0.77 (in-index queries) / 0.56 (unseen queries) at 100k synthetic vectors; see section 9 |
| Excess UNKNOWN | UNKNOWN is the dominant label (496 of 740); B recall on UNKNOWN 0.988 |

## 6. Held-out: label-free results (frozen configuration, 50 pairs, 370 requirements)

`held_out_usage_summary.json`. No label or key was used.

| | A: LLM-only | B: improved | deterministic only |
|---|---|---|---|
| Model calls / HTTP requests | 70 / 70 | 27 / 27 | 0 |
| Tokens in / out | 55,674 / 30,142 | 14,873 / 6,348 | 0 |
| Estimated cost | $0.0742 | $0.0164 (-78%) | $0 |
| Cost per candidate | $0.00148 | $0.00033 | $0 |
| Median / P95 latency per candidate | 7.5 s / 14.7 s | 1.3 s / 7.9 s | 27 ms / 103 ms |
| Non-200 provider responses | 0 | 0 | n/a |
| Exact evidence validity | 1.0 (245 items) | 1.0 (250) | 1.0 (217) |
| Mandatory MET without evidence | 0 | 0 | 0 |
| Predicted MET / UNKNOWN / NOT_MET | 79 / 259 / 32 | 82 / 262 / 26 | 81 / 263 / 26 |

### Held-out quality (scored; 50 pairs, 370 requirement labels, `outputs/slice7/held_out_metrics.json`)

Same frozen configuration and saved predictions; no tuning, no extra model calls.

| Metric | A: LLM-only | B: improved | Deterministic only |
|---|---|---|---|
| Requirement accuracy (n=370) | 0.916 | 0.995 | 0.997 |
| Macro F1 | 0.876 | 0.995 | 0.997 |
| MET precision / recall | 0.861 / 0.850 | 0.976 / 1.000 | 0.988 / 1.000 |
| NOT_MET precision / recall | 0.750 / 0.923 | 1.000 / 1.000 | 1.000 / 1.000 |
| UNKNOWN precision / recall | 0.954 / 0.936 | 1.000 / 0.992 | 1.000 / 0.996 |
| Candidate eligibility accuracy (n=50) | 0.86 | 1.00 | 1.00 |
| Qualified precision / recall (7 AI-qualified) | 0.667 / 0.571 | 1.00 / 1.00 | 1.00 / 1.00 |
| Provisional accuracy (25 AI-provisional) | 0.84 | 1.00 | 1.00 |
| Mandatory MET without evidence | 0 | 0 | 0 |
| Exact evidence validity | 1.00 (245) | 1.00 (250) | 1.00 (217) |
| Evidence attribution overlap | 0.412 | 0.732 | 0.843 |
| Macro NDCG@5 over defined briefs (B002-B005) | 0.509 | 0.782 | 0.782 |
| Cost / model calls | $0.0742 / 70 | $0.0164 / 27 | $0 / 0 |

Requirement confusion (rows = AI label; MET, NOT_MET, UNKNOWN): A: MET 68/2/10, NOT_MET 0/24/2, UNKNOWN 11/6/247. B: MET 80/0/0, NOT_MET 0/26/0, UNKNOWN 2/0/262. Deterministic: MET 80/0/0, NOT_MET 0/26/0, UNKNOWN 1/0/263. Eligibility confusion (QUALIFIED/PROVISIONAL/EXCLUDED rows): A: Q 4/3/0, P 2/21/2, E 0/0/18; B and deterministic: all 7 / 25 / 18 correct.

**Undefined metrics.** B001 has no AI-qualified held-out candidate, so its NDCG@5, qualified recall and qualified precision are undefined. The raw formula emits 0.0 there, which would penalise a correct "return no qualified candidate" outcome, so ranking is aggregated over B002-B005 only (per-brief NDCG@5 for B / deterministic: 0.897, 0.788, 0.658, 0.788; A: 0.897, 0.483, 0.658, 0.000, where A's 0.000 is genuine: it returned no qualified candidate for B005 although 2 exist). A returned 2 qualified candidates for B001, both wrong (qualified precision 0.0 for that brief, whereas the AI label set contains none). NDCG here is over the judged pool only; a candidate pool of this size (50 pairs, 10 per brief) gives coarse values.

**Development vs held-out** (requirement accuracy / eligibility accuracy / qualified P and R):

| | Development (n=740, 100 pairs) | Held-out (n=370, 50 pairs) |
|---|---|---|
| A: LLM-only | 0.888 / 0.74 / 0.68, 0.68 | 0.916 / 0.86 / 0.67, 0.57 |
| B: improved | 0.992 / 1.00 / 1.00, 1.00 | 0.995 / 1.00 / 1.00, 1.00 |
| Deterministic only | 0.996 / 1.00 / 1.00, 1.00 | 0.997 / 1.00 / 1.00, 1.00 |

The improved and deterministic pipelines did not degrade on the sealed split, so there is no sign of development overfitting on this measure. This is weak evidence of generalisation: both splits come from the same synthetic generator and the same AI adjudicator (shared assumptions), the held-out set has only 7 AI-qualified candidates, and a perfect score on 7 qualified candidates has a very wide uncertainty range. The error counts are tiny (B: 2 false MET; deterministic: 1; A: 11 false MET, 8 false NOT_MET and 12 false UNKNOWN). Selective LLM adjudication again did not beat deterministic-only (0.995 vs 0.997; one extra false MET).

**Assessment cost reduction (measured).** Held-out: $0.0742 -> $0.0164 (-77.9%), 70 -> 27 calls, 85,816 -> 21,221 total tokens; development: $0.152 -> $0.030 (-80%). Median latency 7.5 s -> 1.3 s (held-out). The quality of B is also higher than A, so there is no quality-for-cost trade on these data, but note the caveats in section 3 (shared validators, AI labels).

## 7. Live agent traces (five brief categories)

`outputs/slice7/agents/{B001..B005}_{live,deterministic}.json`, plus `summary.json`. Simulated recruiter answers are labelled `SIMULATED` in the inputs and flagged `clarification_simulated`.

| Brief (category) | Live: searches (new candidates) | Live result | Deterministic: searches | Det. result |
|---|---|---|---|---|
| B001 clear | semantic 20, semantic +3, semantic +1, hybrid +4 | 3 Q / 18 P, `MAX_PROFILE_READS`, 17 calls, $0.0096 | exact 20, work_context +0 | 0 Q / 12 P, no meaningful new evidence |
| B002 vague | semantic 20 (no clarification asked) | 5 Q / 0 P, 11 calls | clarification asked (simulated answer), exact 20 | 5 Q / 0 P |
| B003 complex | clarification (3 questions, simulated), semantic 20 | 5 Q / 7 P, 8 calls | exact 20 | 5 Q / 8 P |
| B004 hard-to-fill | clarification (3, simulated), semantic 20, semantic +2, exact +6, hybrid +0 | 3 Q / 13 P, `MAX_SEARCH_CALLS`, 12 calls | exact 20, work_context +2, semantic +10, hybrid +1 | 4 Q / 14 P |
| B005 transferable | semantic 20, semantic +3, semantic +3, hybrid +0 | 0 Q / 26 P, 13 calls | clarification (simulated), exact 20, work_context +1, semantic +8, adjacent +0 | 0 Q / 29 P |

(Q = qualified, P = provisional.) B005 yields no qualified candidate in either mode: mandatory depth is unmet and transferable candidates stay provisional, as designed.

**Observation-driven strategy changes** (none hardcoded per brief; the policy reads the compact observation): deterministic B004 exact -> work_context (unresolved depth) -> semantic (fewer than 3 new) -> hybrid; deterministic B005 exact -> work_context -> semantic -> adjacent (duplicate rate at least 0.6); live B004 semantic -> exact after low yield; live B001 semantic -> hybrid after yields of 3 then 1. **Differences:** the live planner starts with semantic search, the deterministic policy with exact; the final shortlist step is always the deterministic policy (a SHORTLIST fallback is never delegated to the model).

**HTTP workflow** (`outputs/slice7/live_http/transcript.json`): B003, live mode, real server and MCP processes. Execution succeeded in 100.8 s (21 model calls, 12,213 in / 6,107 out tokens, $0.0153), stop reason `SUFFICIENT_QUALIFIED`, 5 qualified (P073, P061, P069, P068, P057) and 6 provisional. A second recruiter received 404. The approval step was performed by the script as a **simulated** recruiter; the shortlist was saved through the MCP persistence role and read back as `saved_via: mcp`.

## 8. Hard-to-fill brief (B004), two search approaches

`hard_to_fill_comparison.json`; same assessment pipeline; development split; mandatory requirements untouched; unjudged candidates (the majority) are unknown, not irrelevant.

| | A1: hybrid top 20 | A2: hybrid top 60 | B: exact + work_context + semantic + hybrid (20 each) |
|---|---|---|---|
| Candidates retrieved | 20 | 60 | 26 |
| New vs A1 | - | +40 | +6 |
| System qualified / provisional / excluded | 4 / 14 / 2 | 4 / 48 / 8 | 4 / 20 / 2 |
| AI-qualified judged found (of 2) | 2 | 2 | 2 |
| Search latency | 132 ms (cold) | 12 ms | 20 ms |
| Assessment model calls / cost | 20 / $0.020 | 58 / $0.055 | 26 / $0.026 |
| Most common unresolved mandatory | R07, R08, R02, R03 | R07, R08, R03, R06 | R07, R08, R03, R02 |
| Evidence coverage of MET | 1.0 | 1.0 | 1.0 |

All qualified candidates were already found by the single hybrid search; the extra candidates from diversification and depth were all provisional or excluded. B is a subset of A2 and costs less. Diversified search is still useful for hard-to-fill briefs because it surfaces additional provisional candidates (with identified unresolved requirements, mainly on-call ownership and dated depth) that a recruiter may choose to clarify, and because it avoids paying for the 34 extra candidates A2 retrieves. It did not increase the qualified shortlist here. Single brief, 250-profile corpus: indicative only.

## 9. ANN recall and latency

`ann_tuning.json`, `scripts/benchmarks/ann_tuning.py`. 100,000 synthetic 384-dim vectors (24 clusters, Slice 2 generator and seed), 300 queries per set, exact reference by brute force. "in-index" queries are existing vectors (the Slice 2 method, where the query itself is a trivial hit); "unseen" queries are fresh draws that are not in the index (harder). Single-threaded latency, throughput with 8 threads. Hardware: Apple M3, 8 cores. **Synthetic vectors only; this does not measure end-to-end candidate retrieval recall.**

| M / efC | efSearch | Recall@10 in-index | Recall@10 unseen | Recall@20 unseen | p50 / p95 / p99 ms (unseen) | QPS 1 thread / 8 threads |
|---|---|---|---|---|---|---|
| 16 / 100 (Slice 2) | 64 (default) | 0.766 | 0.564 | 0.535 | 0.92 / 1.56 / 2.00 | 953 / 4,944 |
| 16 / 100 | 128 | 0.820 | 0.729 | 0.693 | 1.5 / 2.3 / 2.5 | 610 / 3,564 |
| 16 / 100 | 256 | 0.867 | 0.826 | 0.799 | 2.3 / 3.3 / 3.6 | 404 / 2,739 |
| 16 / 100 | 512 | 0.896 | 0.871 | 0.848 | 3.3 / 4.9 / 5.7 | 280 / 1,846 |
| 32 / 200 | 256 | 0.934 | 0.893 | 0.867 | 4.2 / 5.5 / 5.8 | 229 / 1,497 |
| **32 / 200** | **512** | **0.956** | **0.929** | **0.916** | **7.5 / 10.2 / 10.5** | **129 / 526** |

The Slice 2 figure of 0.62 came from 10 queries; with 300 queries the same configuration measures 0.77 (in-index) and 0.56 (unseen). Raising efSearch alone (M=16) reaches 0.896/0.871 at 512, short of the 0.90 target on unseen queries. The selected operating point is **M=32, efConstruction=200, efSearch=512**: Recall@10 at least 0.90 on both query sets, about 8 ms p50 single-threaded, about 4x lower throughput than the old default and 3x longer index build (643 s vs 210 s for 100k, single-threaded; per-vector graph memory about 8% higher by hnswlib's layout, computed not measured). CPU per query rises in proportion to latency (0.64 ms to 7.7 ms). Synthetic noisy clusters in 384 dimensions are a hard case; real embedding structure will differ.

The selected parameters are now the `VectorConfig` defaults; the local index was rebuilt. **Retrieval regression (development, 250 profiles):** BM25 (exact), semantic and hybrid metrics are identical per brief before and after (hybrid: judged Recall@10 0.38, @20 0.93, @50 1.0, Precision@10 0.80, condensed NDCG@10 0.83, unjudged rate at 10 = 0.78, at 50 = 0.86; semantic 0.28/0.58/1.0, P@10 0.75, NDCG 0.80; BM25 0.42/0.89/1.0, P@10 0.70, NDCG 0.78). On a 250-vector index, efSearch exceeds the corpus size, so this confirms there is no regression but shows no ANN benefit; recall is judged-pool recall on a partially judged corpus, not full-corpus recall.

## 10. Limitations

Synthetic profiles; AI-adjudicated labels from the same rubric the rules implement (shared assumptions, no independent human ground truth); small samples (100 development pairs, 50 held-out pairs, 5 briefs, one run per configuration, a non-deterministic model); likely development overfitting for the deterministic pipeline; high unjudged retrieval rates (78-86%); B001 has no AI-qualified held-out candidate; held-out labels are AI-adjudicated and were recovered by replaying the original adjudication code (checksum-identical, but the replay itself is not independent evidence of label quality); local single-machine hardware; synthetic-vector ANN results only; PostgreSQL untested; the 10M-profile and 1,000-user capacity in `scalability.md` is unverified. The live provider's behaviour may vary between runs; costs use configured pricing applied to provider-reported tokens.

## 11. Spend

Authorised cap $5; user approved on 2026-12-10. Sum of measured components: development evaluations (including the flawed v1 and pre-gate v2 reruns) $0.65, agent runs $0.039, held-out predictions $0.091, plus smoke, debugging, HTTP run, hard-to-fill (two runs) and connectivity of roughly $0.25 (estimated). Total about $1.0-1.1.

## Reproduction

```sh
export PYTHONPATH=.:src HF_HUB_OFFLINE=1
python -m scripts.freeze_ai_adjudicated verify
python -m scripts.run_agent --brief-id B001 --mode live --max-model-calls 24 --output outputs/slice7/smoke_B001_live.json
python -m scripts.evaluate_assessment --live --cache outputs/slice7/dev_cache --output outputs/slice7/dev_assessment_live.json --dump outputs/slice7/dev_live_outcomes.json
python -m scripts.slice7_context_report
python -m scripts.slice7_adjudication_value
python -m scripts.slice7_live_agents
python -m scripts.slice7_live_http --brief B003
python -m scripts.slice7_hard_to_fill
python -m scripts.benchmarks.ann_tuning --alt 32 200
python -m scripts.retrieval_index rebuild && python -m scripts.evaluate_retrieval --output outputs/slice7/dev_retrieval_after_ann.json
python -m scripts.freeze_final_config write
python -m scripts.evaluate_held_out predict      # no labels, no key
python -m scripts.held_out_usage_summary         # label-free
python -m scripts.score_held_out_recovered       # recovered labels via encrypted backup; aggregate metrics only; no model calls
python -m pytest -q                              # no credentials or network required
```
