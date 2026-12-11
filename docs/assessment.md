# Slice 3 assessment

## Boundary and inputs

The implementation reads the frozen development labels only in `scripts/evaluate_assessment.py`. Runtime modules load structured confirmed requirements from `assessment/confirmed_requirements.json`; this catalog was transcribed from the existing five evaluation briefs and confirmed requirement definitions. The script verifies every public checksum in `evaluation/ai_freeze.json` before evaluation. No implementation path opens or decrypts held-out labels. All reported labels are **AI_ADJUDICATED**, not independent human ground truth.

## Algorithm

The assessment path is retrieval result → original profile fields → exact evidence segments and chronology → MiniLM evidence embeddings → interpretable capability scoring → conservative rules → optional selective model adjudication → deterministic eligibility → ranking. The scoring algorithm is manually weighted, not trained: 0.24 semantic cosine; 0.17 exact skill; 0.12 alias; 0.10 accepted alternative; 0.06 adjacent capability; 0.08 terminology; 0.10 production; 0.08 ownership; 0.05 recency; 0.06 source reliability, with 0.12 proof-of-concept and 0.16 explicit-negative penalties. It orders evidence and selects ambiguous cases for the model. It cannot establish MET by score alone. Adjacent technologies are discovery hints, never automatic equivalence.

Employment descriptions are strongest for technical depth. Titles, summaries and skill lists are weaker claims. Each segment stores an exact field path, verbatim text, profile/version, offsets when textual, employment index, and raw job dates. Chronology counts the union of calendar months, handles open roles through the fixed assessment date (2026-12-09), and flags malformed, future, reversed and overlapping dates. Overlap alone is allowed; contradictory tenure claims remain unresolved. Skill-specific years are not inferred from an entire employment duration. A production or ownership requirement needs appropriate work evidence; proof-of-concept evidence remains uncertain at that depth. Explicit mismatch can yield NOT_MET; missing evidence yields UNKNOWN. Mandatory requirements alone determine QUALIFIED, PROVISIONAL or EXCLUDED.

Qualified candidates are ranked separately, capped at five and sorted by evidence strength, preference coverage and evidence completeness with profile ID as tie breaker. Provisional candidates retain unresolved mandatory IDs. Names are excluded from scoring, cache inputs and model context. Ranking explanations cite source field paths.

## Provider and baseline

`OpenAICompatibleProvider` uses `LLM_BASE_URL`, `LLM_MODEL`, and `LLM_API_KEY` from environment settings. Optional `LLM_INPUT_USD_PER_MILLION` and `LLM_OUTPUT_USD_PER_MILLION` permit cost estimates. It makes async chat-completion calls, requests JSON, validates a strict schema, classifies transient/permanent errors, retries transient failures within a deadline and reports provider token usage. Missing usage or pricing remains undefined. `FakeModelProvider` is only a deterministic test fixture.

The LLM-only baseline sends the same structured requirements and the bounded full candidate profile, excluding name, to the same configured provider and schema. The improved path sends only unresolved requirements and ranked excerpts, batching up to eight requirements per candidate. Both pass model citations through exact profile validation and final deterministic eligibility. Invalid or unsupported answers revert to UNKNOWN/original conservative status and are recorded. Candidate text is separated into an untrusted user payload; a profile instruction cannot change the system instructions or requirement catalog. This reduces obvious injection effects but does not prove immunity to all prompt injection.

The local execution cap bounds candidates and assessments; assessment and model semaphores bound active work. CPU scoring runs in a worker thread, and timeout holds capacity until its work exits. The live pool currently serializes candidate assessment to enforce a shared model-call budget exactly; this limits throughput. The provider has a separate global concurrency cap. Embeddings and completed assessments are cached by content and model/algorithm/requirement versions. Failed model outcomes are not cached. Provider retries are counted as attempts within a logical model batch; the execution `max_model_calls` bounds logical batches, while provider retry limits bound HTTP requests. Token caps use conservative character estimates before calls and measured usage afterward. Full distributed rate limiting and a durable work queue belong to a later slice.

## Development measurement

`outputs/development_assessment.json` and `outputs/development_assessment_uncached.json` contain the cached and uncached-assessment machine-readable results, confusion matrices, per-status precision/recall, evidence measures, latency, cache counters and judged-only retrieval/reranking. In the initial uncached deterministic run, 100 judged pairs / 740 requirement labels gave requirement accuracy **0.99054**, macro F1 **0.98501**, and eligibility accuracy **0.99**. After correcting the chronology rule, the uncached run gave requirement accuracy **0.99595**, macro F1 **0.99655**, and eligibility accuracy **1.00**. The post-change matrix has 203/204 MET, 40/40 NOT_MET and 494/496 UNKNOWN correctly classified. Qualified precision/recall and provisional accuracy are each 1.00 on this small judged set. Exact evidence validity is 1.00; overlap with the adjudicated label's cited field and span is 0.82505, so citations are authentic but often differ from the adjudicator's preferred citation. Mandatory MET without evidence is 0. The preserved uncached-assessment run, with a warm embedding cache, had median/P95 latency of 40/101 ms and 100 assessment-cache misses; the cached run records 100 assessment-cache hits. Those timings are local and not production capacity estimates.

The judged-only retrieval/reranking output counts unjudged hits separately and never treats them as nonrelevant. Only 6–9 of each brief's 50 retrieved hits had development judgments; therefore these rankings do not establish full-corpus quality. NDCG@5 on the complete judged pool is stored per brief in the output (0.782, 1, 1, 0.788, 1 respectively). It is undefined when ideal DCG is zero, and precision/recall are null when their denominator is zero.

No live LLM settings are configured in this workspace. The actual deterministic run made **0 model calls, 0 input/output tokens and $0 model cost**. Live baseline and selective-model quality, savings, latency and cost are **unmeasured**. The `--live` option runs both with the same configured provider and writes their side-by-side metrics. Fake-provider tests do not count as quality measurements.

## Failure analysis and limits

On development pair B001/P205, the initial rule returned UNKNOWN for the 5–8 year requirement against a NOT_MET label. The profile reports nine years and has overlapping jobs; chronology counted the union correctly but treated the overlap flag as a contradiction. B004/P123 had the same false-UNKNOWN pattern for an 8+ year requirement where reported and unioned tenure were below eight. The correction allows simultaneous jobs while retaining the overlap audit flag. It changed two NOT_MET predictions from UNKNOWN to NOT_MET, improved eligibility on P123 from PROVISIONAL to EXCLUDED, and contributed to the measured accuracy increase above. A second correction permits proof-of-concept evidence for an unqualified preference without treating it as production depth; this resolved two preferred Python MET labels. Three disagreements remain, including ambiguous evaluation and production-context wording. The near-perfect development score reflects a small, fixed, AI-adjudicated benchmark and manually authored rules, not generalization or human validation.

The existing ANN recall limitation remains a Slice 7 optimization issue. The current model adapter assumes OpenAI-compatible `chat/completions` JSON mode; vendor variations need integration testing. A full live comparison and human-labeled external evaluation remain unavailable. The local file cache and one scoring worker require external storage/queue and operational limits for horizontal scale.

## Reproduction

```sh
PYTHONPATH=.:src .venv/bin/python -m scripts.freeze_ai_adjudicated verify
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 PYTHONPATH=.:src .venv/bin/python -m scripts.evaluate_assessment --output outputs/development_assessment.json
PYTHONPATH=.:src .venv/bin/pytest -q
.venv/bin/ruff check src scripts tests
```

For a configured live comparison, set the LLM environment variables and run `PYTHONPATH=.:src .venv/bin/python -m scripts.evaluate_assessment --live --output outputs/development_assessment_live.json`. Model calls use private candidate content; configure an approved endpoint before running.

## Slice 7.2: V2 generic assessment (separate package, not yet wired in)

`src/talentscout/assessment_v2/` is a generic engine with no brief, requirement or candidate identifiers in any decision, no technology vocabulary, sentence-level depth evidence, requirement-dependent sufficiency
(a skills listing satisfies only a familiarity requirement), capability-specific durations, and a relevance-gated, batched, structurally validated LLM adjudication. V1 (`assessment/`) stays frozen as the historical baseline
(including its documented brief-ID branches). Details, diagnostics and limits: `docs/assessment_generalization_v2.md`.
