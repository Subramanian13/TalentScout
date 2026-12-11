# Slice 7.3: final independent validation

All labels in this report are **AI-generated reference annotations, not human ground truth**. Nothing here is a verified production-scale
result. No tuning followed these results; the V2.2 runtime was frozen before any fresh prediction (`outputs/slice73/v2_2_runtime_manifest.json`).

## 1. Headline

On a fresh, independently authored and annotated set (97 candidates, 8 briefs, 152 pairs, 1,482 requirement rows, **14 reference-qualified candidates**),
the final V2.2 semantic configuration was the most accurate per requirement (0.841 vs 0.784 for V1 improved, 0.794 for the LLM-only baseline)
but **no configuration recovered a single reference-qualified candidate (qualified recall 0/14 for all five)**, and V2.2 semantic accepted
21% of its MET claims without reference support (70/333). The system is a conservative evidence-bounded screener, not yet a reliable
finder of fully qualified candidates for demanding briefs. Original near-perfect scores (development and held-out sets) are **not** evidence of
generalization; that is exactly what this set tests, and the gap is large.

## 2. Dataset provenance and independence limits

* **Authoring**: four fresh authoring agents (two briefs each: iOS/Toronto, application security/Dublin, embedded firmware/Munich, healthcare
  interoperability/Boston, frontend design systems/Amsterdam, bioinformatics pipelines/Cambridge UK, quantitative risk/Singapore, SAP integration/Chicago).
  They were instructed not to read the repository, the engine, diagnostics, earlier labels or thresholds, and wrote realistic text with diverse structure
  (no label-like keys, no repeated sentences; checked by `scripts/validation_package.py validate-authoring`). Coverage tags recorded by authors
  (private, not given to annotators): strong explicit evidence, insufficient evidence, negation, transferable skills, prompt injection (13 profiles),
  proof-of-concept vs production, individual vs team ownership, indirect/paraphrase, missing/null fields, contradictory dates, skills-list-only,
  stale experience, coursework-only, unfamiliar terminology and more. Authors reported the clear-qualified / clear-unqualified / insufficient mix as approximate;
  cross-brief pairs skew toward wrong-field candidates.
* **Counts**: 97 profiles, 8 briefs (9-10 requirements each; 1,121 of 1,482 rows are mandatory), 19 pairs per brief.
* **Independence limit (honest)**: isolation was by instruction, not a technical sandbox. The authors and annotators are agents of the same model family as
  the engine's tooling and as this session; they had tool access and were told not to look outside their directory. The authors were given the requirement field schema (`REQ_KEYS`), which matches the engine's input format. Therefore: independent in process, **not** independent in model family and **not** human.
* **Package**: `evaluation/validation/annotation_package/` (checksum `cea1057e...`, `MANIFEST.json`); private design notes stay outside the package.

## 3. Annotation, agreement and adjudication

Annotators saw only the brief, the profiles, a verbatim extract of the frozen annotation policy v2 (`rubric.md`, hash recorded), the schema and the fixed evaluation date
(2026-12-09). Each brief had a primary annotator on all rows (separate fresh context per brief) and an independent second annotator on 7 of its 19 pairs
(seeded selection): **546 of 1,482 rows (36.8%)**.

| Measure (before any resolution) | Value |
|---|---|
| Raw status agreement | 95.8% (523/546) |
| Cohen's kappa (MET / NOT_MET / UNKNOWN) | 0.905 |
| Eligibility agreement on the 56 doubly-annotated pairs | 91.1% (kappa 0.825) |
| Disagreements | 23: 13 MET vs UNKNOWN, 10 NOT_MET vs UNKNOWN, **0 MET vs NOT_MET** |
| Agreement by kind | location 100%, experience 95.2%, skill 95.6%, work context 93.7% |
| Per-brief raw agreement | 91.4% (V02) to 98.6% (V07); per-brief kappa 0.77 to 0.97 |

Disagreements concentrate where evidence is partial (location had none). All 23 involved at least one annotator grading ambiguity `low` or `high`. A third fresh adjudicator,
shown the two annotations anonymised and in random order, resolved all 23 using only the policy: it sided with the second annotator 17 times and the primary 6 times
(`outputs/slice73/adjudication_outcome.json`). The 936 rows outside the second sample rely on a single annotator, so label noise there is unmeasured; the measured
rate (4.2% disagreement) is an estimate of it. Ambiguity grades in the final labels: none 1,218, low 215, high 49. Provenance on every row: `INDEPENDENT_AI`.
Validation: complete, schema-valid, verbatim evidence references, eligibility derived by the documented rule (any mandatory NOT_MET excludes; else any mandatory UNKNOWN is provisional; else qualified).

Final reference labels: MET 366, UNKNOWN 985, NOT_MET 131; eligibility QUALIFIED 14, PROVISIONAL 49, EXCLUDED 89.
Frozen and checksummed before any prediction (`evaluation/validation/FREEZE.json`, labels sha256 `9a9c11f3...`); ciphertext in the repository, key in `~/.talentscout/keys/` (mode 600) and an encrypted backup of labels and raw annotations in `~/.talentscout/backup/`; plaintext scratch deleted.

## 4. Configurations and cost

A LLM-only baseline, B V1 improved (selective LLM), C V1 deterministic, D V2.2 deterministic, E V2.2 semantic, evaluated on identical pairs with fresh caches and no reused predictions.
Spend $0.5667 of the $0.70 cap (ledger `outputs/slice73/spend_ledger.json`); all five completed, none omitted.

## 5. Results (152 pairs, 1,482 requirement rows)

| | A LLM-only | B V1 improved | C V1 det. | D V2.2 det. | E V2.2 semantic |
|---|---|---|---|---|---|
| Requirement accuracy | 0.794 | 0.784 | 0.781 | 0.800 | **0.841** |
| Macro F1 | 0.727 | 0.722 | 0.712 | 0.704 | **0.783** |
| MET precision / recall | 0.81 / 0.59 | 0.65 / 0.52 | 0.65 / 0.52 | **0.92** / 0.43 | 0.79 / **0.72** |
| NOT_MET precision / recall | 0.55 / 0.77 | 0.84 / 0.65 | 0.84 / 0.60 | 0.69 / 0.63 | 0.71 / 0.70 |
| UNKNOWN precision / recall | 0.83 / 0.87 | 0.82 / 0.90 | 0.81 / 0.90 | 0.79 / 0.96 | 0.88 / 0.91 |
| Eligibility accuracy | **0.822** | 0.770 | 0.763 | 0.717 | 0.737 |
| Qualified precision | undefined (none returned) | undefined | undefined | undefined | undefined |
| Qualified recall (14 reference-qualified) | 0/14 | 0/14 | 0/14 | 0/14 | 0/14 |
| False UNKNOWN (reference MET, predicted UNKNOWN) | 148 | 164 | 164 | 197 | **90** |
| Unsupported MET (of predicted MET) | 50/266 (18.8%) | 104/295 (35.2%) | 103/294 (35.0%) | **14/170 (8.2%)** | 70/333 (21.0%) |
| Mandatory violations (MET where reference NOT_MET) | 3 | 9 | 9 | **0** | 2 |
| Exact evidence validity | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| Evidence attribution overlap | 0.34 | 0.32 | 0.32 | **0.67** | 0.59 |
| Model calls / tokens in+out | 304 / 262k+137k | 79 / 51k+22k | 0 | 0 | 157 / 165k+64k |
| Cost (USD) | 0.340 | 0.056 | 0 | 0 | 0.170 |
| Latency median / P95 per candidate | 8.6 s / 9.8 s | 1.8 s / 4.5 s | 64 / 188 ms | **29 / 109 ms** | 4.2 s / 9.3 s |

Per-brief requirement accuracy (E / D / B): V01 .863/.832/.795, V02 .858/.837/.821, V03 .874/.826/.800, V04 .860/.813/.784, V05 .879/.863/.811, V06 .784/.725/.749, V07 .753/.716/.737, V08 .858/.784/.774
(all five configurations per brief, confusion matrices, eligibility confusion and breakdowns by kind, candidate tag, ambiguity are in `outputs/slice73/validation_metrics.json`).
Per-brief reference-qualified counts are 1 to 3, so per-brief qualified metrics are not statistically meaningful.

Confusion (rows = reference, columns = predicted MET / NOT_MET / UNKNOWN), E: MET 263 / 13 / 90; NOT_MET 2 / 92 / 37; UNKNOWN 68 / 25 / 892. D: MET 156 / 13 / 197; NOT_MET 0 / 82 / 49; UNKNOWN 14 / 23 / 948.
Qualified ranking quality: **undefined** for every configuration, because none returned a QUALIFIED candidate (nDCG@5 over the judged pool reads 0.0 by construction).
Eligibility confusion for the 14 reference-qualified: all are PROVISIONAL (12) or EXCLUDED (2) under D and E; under A all 14 are PROVISIONAL.

Escalation (E): 660 requirements escalated, 175 model-resolved, 145 rejected by structural validation (acceptance 54.7%); 32 provider/format failures (`ModelResponseError`) and 61 `MODEL_NOT_MET_WITHOUT_EXPLICIT_CONTRADICTION` rejections. Only 55 of 152 candidates completed without any model failure flag.
Of 103 reference-MET requirements E did not mark MET, 36 were never escalated.

## 6. Comparison with earlier benchmarks

| Set | Status | Requirement accuracy (best V1 / final V2) | Qualified recall |
|---|---|---|---|
| Original development and held-out sets | tuned on / leaked (Slice 7.1 audit); near-perfect | not evidence of generalization | n/a |
| Slice 7.1 challenge (50 profiles, V1 brief-ID branches removed from the question) | diagnostic development data | V1 ~0.69-0.70 / V2.1 semantic 0.809 | 0/7 |
| **Slice 7.3 fresh validation** | not seen by any developer decision | B 0.784 / **E 0.841** | **0/14** |

V1 improved scores ~0.78 on these unseen briefs (higher than on the challenge set, partly because 66% of rows here are UNKNOWN, which all engines find easiest); V2.2 semantic is +5.7 points over V1 improved, at 3x its cost, with
fewer false UNKNOWNs (90 vs 164) but also a higher unsupported-MET share than D. Qualified recall did not improve on any benchmark.

## 7. Remaining failure categories

Confirmed implementation defects (reference label unambiguous, `ambiguity=none`):
1. **Over-accepted partial evidence as MET in semantic mode** (43 of E's 70 unsupported MET; another 25 sit on rows where annotators themselves graded ambiguity `low`/`high`, i.e. a label-quality question, not a defect). The model resolves adjacent or partial wording as MET (a skills-list or "supported the team" sentence for "led", "worked embedded with product teams", familiarity with MASVS for OWASP Top 10/ASVS) and the structural validator accepts it because the cited passage is real, present and non-negated. This is the price of keeping validation structural (the Slice 7.2 decision); a sufficiency judge is not implemented.
2. **Domain-duration and experience requirements** (experience:MANDATORY accuracy 0.497 for E): capability-specific years are rarely established, so most are UNKNOWN even when the reference is MET, and some are wrongly NOT_MET (25 UNKNOWN to NOT_MET).
3. **Under-recognition of valid paraphrase and indirect evidence in the deterministic engine** (D false UNKNOWN 197; 210 reference-MET rows never escalated because D has no model). E still mislabels 90.
4. **Compound requirements and equivalent tools** (equivalent-tool tags 0.60-0.74 accuracy, "cambridge_not_boston" 0.67, "academic_only" 0.65).
5. **Provider/format failures** (`ModelResponseError`, 32) and strict structural rejections (61 NOT_MET without explicit contradiction): both lower yield, neither creates unsupported claims.
6. **Qualified recall**: 14 reference-qualified candidates need *every* mandatory requirement correct; E missed 28 mandatory rows across the 14 reference-qualified candidates (2 on average; 4 candidates had exactly one miss, 11 had at most two). With per-row recall around 0.7 for MET the joint probability across 7-8 mandatory rows is low, which is why qualified recall is 0 for all configurations including the LLM-only baseline.

Annotation disagreement (not defects): 23 doubly-annotated rows, all UNKNOWN-boundary cases; 25 of E's unsupported MET rows have reference ambiguity low/high.
Not analysed row by row: the 13 prompt-injection profiles (no dedicated metric was computed). The staging-sandbox defect fixed in V2.2 fired as designed (`MODEL_MET_NON_PRODUCTION_ENVIRONMENT`, 5 rejections).

## 8. Cost and latency trade-offs

V2.2 deterministic is free, 29 ms median, and has the fewest unsupported claims (8.2%, zero mandatory violations) but recalls only 43% of MET rows. V2.2 semantic costs $0.0011 per candidate-brief pair
($0.17 for 152 pairs, 157 calls), takes 4.2 s median, and recovers 72% of MET rows. The LLM-only baseline costs 2x V2.2 semantic ($0.0022/pair), is slowest, and still produces 79 UNKNOWN-to-NOT_MET errors.
V1 improved is cheapest of the live options ($0.0004/pair) but reproduces V1's 35% unsupported MET.

## 9. Qualified-recall limitations

With zero reference-qualified candidates recovered, the shortlist workflow can only present PROVISIONAL candidates for demanding briefs; it correctly refuses to fabricate qualified candidates and nothing
is bypassed. On basic briefs (two to three simple requirements) the live run did produce qualified candidates (section 10). Do not claim that the system finds fully qualified candidates for demanding briefs.

## 10. Live runtime validation (V2.2 semantic through HTTP, LangGraph and MCP)

Script `scripts/slice73_live_http.py`, transcript `outputs/slice73/live_http/transcript.json` (an earlier trial with a simpler brief is kept in `live_http_preliminary/`; it showed no escalation, so a brief
with a production requirement was used). Brief: data engineer in Bengaluru, 3+ years, Python and SQL, pipelines run in production. Real uvicorn server, real SQLite store, live gpt-5-mini.

* Brief interpretation and adaptive search were live (`source: live_model`); trace recorded `engine v2`, `mode semantic`, `assessment-v2.2`, `candidate-evidence-v2.2`, `evidence-policy-v2.2`, model `gpt-5-mini`, fingerprint `10003475fc41658b` (equal to the frozen manifest).
* V2.2 semantic assessment ran: 20 candidates, 20 requirements escalated, 17 model-resolved, 1 structurally rejected (`MODEL_MET_WITHOUT_DEMONSTRATED_EMPLOYMENT`); 22 model calls, $0.0078, 43 s.
* Proposal: 5 QUALIFIED (all mandatory MET) and 8 PROVISIONAL (each with at least one mandatory UNKNOWN); explicit recruiter approval (simulated, labelled) saved the shortlist through MCP (`saved_via: mcp`); a repeat approval with the same idempotency key returned the same shortlist id; a second recruiter received 404 on the session.
* Budget enforcement: a second execution with `max_model_calls=2` made exactly 2 calls, recorded `MODEL_BUDGET_EXHAUSTED`, and proceeded deterministically without exceeding the limit.
* Spend: $0.0089 (+ $0.0025 preliminary) of the separate $0.10 cap. Qualified candidates in this live run were *not* checked against reference labels (the corpus has none), so they are evidence of the workflow, not of accuracy.

## 11. Regression and integrity (final)

Full suite 219 passed; ruff clean; `scripts.freeze_final_config check` (V1 historical), `scripts.freeze_ai_adjudicated verify` (original AI-adjudicated dataset), `scripts.verify_datasets` (challenge and validation packages, ciphertext and decrypted label checksums),
`scripts.freeze_v2_config check` (V2.2) and `check-historical` (V2.1 archive, `archive/v2_1_assessment/`) all pass. The default runtime engine is V2.2 (`AppSettings.assessment_engine = "v2"`) and credential-free deterministic execution remains available (explicitly identified in traces).
V2.1 measured results (`outputs/slice72/*`) are unchanged.

## 12. Reproduction

```
PYTHONPATH=.:src HF_HUB_OFFLINE=1 .venv/bin/python -m scripts.freeze_v2_config check
PYTHONPATH=.:src .venv/bin/python scripts/validation_package.py validate-authoring
PYTHONPATH=.:src .venv/bin/python -m scripts.verify_datasets
PYTHONPATH=.:src HF_HUB_OFFLINE=1 .venv/bin/python -m scripts.evaluate_validation predict --spend-cap-usd 0.70   # needs the frozen labels; $0.57 spent
PYTHONPATH=.:src HF_HUB_OFFLINE=1 .venv/bin/python -m scripts.evaluate_validation score                         # needs the key outside the repository
PYTHONPATH=.:src HF_HUB_OFFLINE=1 .venv/bin/python -m scripts.slice73_live_http                                  # live; < $0.02
```
Agreement: `scripts/validation_agreement.py`; merge and freeze: `scripts/validation_merge_labels.py`, `scripts/validation_freeze_labels.py`. Predictions: `outputs/slice73/validation_predictions.json`; metrics: `outputs/slice73/validation_metrics.json`.
