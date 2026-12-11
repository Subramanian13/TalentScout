# Slice 7.1: generalization and leakage audit (phase 1: audit and annotation package)

Status: **stopped at the annotation approval gate.** The assessment engine has NOT been run on the new challenge data, no predictions exist for it, and no reference labels exist yet. The frozen Slice 7 implementation, labels, predictions, model configuration, prompts, retrieval parameters and manifest were not modified (`freeze_final_config check` still matches).

## 1. Leakage audit of the implementation

Method: static search of `src/` for IDs, label/evaluation paths and generation metadata; line-level inspection of `assessment/rules.py`, `scoring.py`, `ranking.py`; comparison of the engine's string literals with the annotation and generation scripts (`scripts/audit_slice71_overlap.py`); counterfactual runs of the unchanged deterministic pipeline (`scripts/audit_slice71_counterfactuals.py`). Counterfactuals use profiles, briefs and pair lists only: no labels were opened, no model calls made. Artifacts: `outputs/slice71/overlap_audit.json`, `outputs/slice71/counterfactuals.json`.

### Findings (documented, not fixed)

| # | Finding | Class | Evidence |
|---|---|---|---|
| F1 | `rules.py:163` applies a brief-specific condition (`requirement.id == "B004-R09"` requires the text "since 2022"); `rules.py:175` produces NOT_MET only for requirement IDs `B005-R01/R03/R04` when every job contains a fixed denial phrase | **Direct leakage of brief identity into the decision** (not of labels) | Randomising brief/requirement IDs changed 15 of 1,110 requirement statuses (all `NOT_MET -> UNKNOWN`, exactly B005-R01/R03/R04, 5 each) and 5 of 150 candidate eligibilities. Any B005 NOT_MET result on the original dev/held-out data is therefore not evidence of generalisation |
| F2 | `_context_match` hard-codes 13 work-context phrase patterns that mirror the original briefs' wording (for example "evaluated outputs", "tenant-isolated event backbone"); unknown contexts fall back to a literal substring test. `TECH_TERMS` has 16 entries, `ADJACENT` 5 | Closed, brief-derived vocabulary (shared assumption / overfitting to the original briefs) | rules.py:48-66, scoring.py:14-22. New domains (other languages, tools, work contexts) mostly fall to generic term matching or UNKNOWN |
| F3 | Engine and annotation scripts share vocabulary: 62 identical string literals, Jaccard 0.19 on literals and 0.39 on word tokens; multi-word cue phrases are shared ("data quality ownership", "distributed service ownership", "evaluated outputs", "evaluation pipelines", "ai-powered product"). No code import in either direction (adjudicator and drafter do not import engine code; engine does not import scripts). The requirement sets used for annotation (`draft_annotations.REQUIREMENTS`) and for the engine (`confirmed_requirements.json`) were authored together | **Shared assumptions** (same author/session), not code leakage | `overlap_audit.json` |
| F4 | The synthetic dataset is heavily templated: 443 jobs contain only 577 distinct sentences, 72% of job sentences are exact repeats; 20% of distinct sentences contain an engine cue phrase. The generator and the engine therefore agree on a small phrase inventory | **Synthetic distribution bias** | `overlap_audit.json` |
| F5 | The ranking tie-break sorts by `(-score, profile_id)`; profile IDs are otherwise not used. Randomising candidate IDs left all 1,110 statuses and 150 eligibilities identical (tie order is the only possible effect) | Benign, noted | counterfactuals |
| F6 | No candidate-specific rules, no references to labels, evaluation paths, held-out data, the generation manifest or hidden qualification categories in `src/` (the profiles contain only id, name, title, city, years, skills, summary, jobs). Assessment caches are content-addressed and never hold labels | No leakage found | static search; `data/profiles.json` key census |

### Counterfactual results (deterministic pipeline, 150 pairs, 1,110 requirement slots)

| Transformation | Statuses identical | Eligibility identical |
|---|---|---|
| Random candidate IDs | 1,110 / 1,110 | 150 / 150 |
| Shuffled candidate order | 1,110 / 1,110 | 150 / 150 |
| Names changed, titles removed | 1,110 / 1,110 | 150 / 150 |
| Skills and employment records reordered | 1,110 / 1,110 | 150 / 150 |
| Sentences within descriptions reordered | 1,110 / 1,110 | 150 / 150 |
| **Random brief / requirement IDs** | **1,095 / 1,110** | **145 / 150** |
| **Near-synonym paraphrase** | **987 / 1,110** (123 `MET -> UNKNOWN`) | **124 / 150** |

Reading: the pipeline is robust to identifiers, ordering and irrelevant metadata (so no candidate-ID or order leakage), but it keys on brief identity in B004/B005 (F1) and on exact cue words: replacing "owned", "led", "deployed", "operated", "production" and "on-call" with near-synonyms by a fixed substitution table turned 11% of MET decisions into UNKNOWN and changed 17% of eligibilities. The substitutions are by construction, not human-verified (for example "production" -> "live"), so this is an indicator of lexical brittleness, not a measured accuracy loss. Only the deterministic configuration was tested; configuration B's model adjudication might recover some of these.

### Interpretation

- **Direct leakage:** brief identity only (F1). No label, candidate-ID, evaluation-path or metadata leakage found.
- **Shared assumptions and bias:** substantial (F2-F4). The near-perfect Slice 7 scores are best read as "the rules agree with an annotator who shared their vocabulary on templated synthetic text", not evidence of general assessment ability. The challenge benchmark below is designed to test that.
- Limits of this audit: one auditor (the same assistant that built the system); literal-overlap measures are crude; counterfactuals cover the deterministic path only.

## 2. Independent challenge benchmark (prepared, unlabelled)

Location: `evaluation/challenge/annotation_package/` (checksums in `MANIFEST.json`; dataset checksum `aae7de56cef938323d5d830ba039c65fb55d2bc57a7d5c5f2e0791d90aeb2cee`).

| Item | Count |
|---|---|
| Candidate profiles | 50 (synthetic, fictional) |
| Hiring briefs | 5 (distributed backend, applied AI and model evaluation, data platform, cloud reliability, forward-deployed AI) |
| Evaluation pairs | 60 (12 per brief; every profile used) |
| Atomic requirements | 9 per brief, 45 total (33 mandatory, 12 preferred); kinds: skill 20, work_context 15, experience 5, location 5 |
| Annotation rows to fill | 540 (396 on mandatory requirements) |
| Requirement qualifiers | production_required on 21, ownership_required on 8, recency window on 4, accepted equivalents on 14 |

**Diversity** (profile-level feature tags from the author's private notes): adjacent technology 12, explicit evidence 8, abbreviations 8, proof-of-concept versus production 8, negated experience 8, indirect evidence 8, missing fields 8 (3 each of null city, years and skills; one null job description), career transition 7, stale experience 6, individual versus team 5, skills unsupported by jobs 5, unfamiliar terminology 4, synonym equivalents 4, ambiguous titles 4, misleading titles 4, prompt-injection attempts 4, strong-but-sparse 3, overlapping jobs 3, conflicting dates 2, summary-versus-dates inconsistency 1. Five counterfactual profile pairs (Kafka production vs sandbox, harness ownership, migration 2024 vs 2020, incident commander vs escalated-to, Chicago vs Denver) share a brief. 89 jobs, median description 209 characters.

**Authorship and independence.** The profiles, briefs, requirements and pair list were written by a separate subagent started with no conversation context, given only schemas and scenario descriptions, and instructed not to read the repository, the engine, prior data, labels or predictions; it used 11 tool calls. Independence rests on that instruction and on context isolation; it is **not** technically sandboxed or verified. The author wrote no labels or eligibility; its design notes (feature tags and counterfactual pairs, no expected statuses) are stored separately in `evaluation/challenge/authoring/private/design_notes.json` (SHA-256 `238f3b31...0cdf`) and are excluded from the package. I (who know the engine) only validated structure, built the package and wrote the rubric, which restates the existing status semantics and eligibility policy without engine thresholds. Known shortfalls reported by the author: about 24 earlier (secondary) jobs are shorter than the requested 150 characters; a few cross-domain pairs were chosen loosely. The generator, templates and annotation scripts of the original dataset were not reused.

**Not yet satisfied:** independent annotation of the 540 rows; frozen and checksummed reference labels; encrypted backup of the labels; evaluation of configurations A, B and C; generalisation analysis (section 9 of the Slice 7.1 spec). These follow the approval gate.

## 3. Annotation package

Files: `profiles.json`, `briefs.json`, `pairs.json`, `annotation_template.jsonl`, `rubric.md`, `annotation_schema.json`, `evaluation_date.txt` (2026-12-09), `README.md`, `MANIFEST.json`. Excluded: assessment code, adjudication scripts, original labels and predictions, thresholds, the author's design notes. Each row needs status (MET / NOT_MET / UNKNOWN), exact verbatim evidence with field path, rationale, ambiguity, annotator id and type (`HUMAN` or `INDEPENDENT_AI`). Eligibility is derived afterwards (any mandatory NOT_MET -> EXCLUDED; else any mandatory UNKNOWN -> PROVISIONAL; else QUALIFIED). `python scripts/challenge_package.py validate-annotations <file>` checks completeness and verbatim evidence only. Package backup (non-label data) is in `~/.talentscout/challenge_backup/` (mode 700).

## 4. Next steps after approval

1. Annotate the 540 rows (prefer a human; an AI annotator must be a fresh process that has not seen the engine, and must be recorded as `INDEPENDENT_AI`).
2. Validate, derive eligibility, freeze and checksum the labels, back them up encrypted outside the repository and temp directories, and keep them out of the runtime.
3. Only then, with explicit approval of the spend, run configurations A, B and C unchanged and report results by requirement category and difficulty tag.

## Reproduction

```sh
export PYTHONPATH=.:src HF_HUB_OFFLINE=1
python scripts/audit_slice71_overlap.py
python -m scripts.audit_slice71_counterfactuals            # no labels, no model calls
python scripts/challenge_package.py validate-authoring
python scripts/challenge_package.py build
```

---

# Phase 2: independent challenge annotation and evaluation

All numbers below come from `outputs/slice71/challenge_metrics.json`, produced by `scripts/evaluate_challenge.py`. The original Slice 7 results are unchanged and are a separate benchmark. No implementation, prompt, threshold or retrieval parameter was modified; `freeze_final_config check` was run as a gate before prediction.

## Annotation provenance

- **Provenance: INDEPENDENT_AI. This is not human ground truth.**
- Five fresh annotator subagents (one per brief, C01 to C05, 108 rows each) received only that brief, its 12 profiles, its pairs, the rubric, the schema and the evaluation date (2026-12-09). They did not see the engine, original labels, predictions, audit findings or thresholds.
- Each annotator reported its own verbatim-evidence self-check. I then validated all 540 rows independently: complete, schema-valid, every evidence quote verbatim in its cited field.
- Isolation is by instruction and context separation, not an OS sandbox. Annotators were separate instances, so there is no cross-annotator agreement measure. I did not re-annotate anything.
- Labels were derived (eligibility, graded relevance), checksummed, encrypted and backed up **before any prediction existed** (`evaluation/challenge/FREEZE.json`: `frozen_before_any_prediction: true`). Plaintext SHA-256 `c60173c23eba2f591c7fb0f3dd52608171dda7013fd647b586945d8b942905c7`. Key is outside the repo; backup is at `~/.talentscout/backup/challenge_labels_v1.fernet`.
- Label distribution (540 rows): MET 208, NOT_MET 49, UNKNOWN 283. Ambiguity: none 373, low 143, high 24. Pair eligibility (60): QUALIFIED 7, PROVISIONAL 23, EXCLUDED 30.
- Annotators flagged one shared judgement call: a skill that is merely listed, with no qualifiers, was marked MET (low ambiguity) by some annotators. A stricter reading gives UNKNOWN. This affects the numbers below.

## Results (60 pairs, 540 requirement rows, same frozen configs)

| Metric | A: LLM-only | B: improved | C: deterministic |
|---|---|---|---|
| Requirement accuracy (n=540) | 0.700 | 0.689 | 0.687 |
| Macro F1 | 0.662 | 0.581 | 0.579 |
| Eligibility accuracy (n=60) | 0.667 | 0.583 | 0.583 |
| Qualified precision / recall (7 truly qualified) | 1.0 (1 predicted) / 0.143 | undefined (0 predicted) / 0.0 | undefined (0 predicted) / 0.0 |
| PROVISIONAL accuracy (n=23) | 0.783 | 1.0 | 1.0 |
| Exact evidence validity | 1.0 | 1.0 | 1.0 |
| MET without evidence (mandatory) | 0 | 0 | 0 |
| Model calls / cost | 120 / $0.120 | 36 / $0.0195 | 0 / $0 |
| Median / P95 latency per pair | 11.2 s / 13.6 s | 2.5 s / 5.2 s | 29 ms / 93 ms |
| Macro NDCG@5 (judged pool) | 0.121 | 0.0 | 0.0 |
| Non-200 provider responses | 0 | 0 | n/a |

Challenge cost was about $0.14, within the $1 cap. Original Slice 7 held-out for comparison: A 0.916, B 0.995, C 0.997.

Per-status recall: MET 0.50 (A), 0.47 (B), 0.46 (C). NOT_MET recall 0.53 (A), 0.24 (B), 0.24 (C). UNKNOWN recall 0.88 / 0.93 / 0.93.

Ranking caution: B and C predicted no QUALIFIED candidate, and the ranking metric only credits that grade, so NDCG@5 of 0 mostly restates the eligibility failure. It is defined here (every brief has at least one labelled qualified candidate), so it is reported as computed, not as undefined.

## Failure structure

- **The dominant error is over-conservatism, not false acceptance.** For B: MET labelled, UNKNOWN predicted: 111 of 208 MET rows. NOT_MET to UNKNOWN: 28. Wrong direction (UNKNOWN to MET 20, NOT_MET to MET 9) is much smaller. Zero predictions of NOT_MET were wrong (precision 1.0, but recall 0.24).
- Eligibility errors for B/C: all 7 truly QUALIFIED are predicted PROVISIONAL, and 18 of 30 EXCLUDED are predicted PROVISIONAL. No candidate was wrongly promoted, but the system cannot recognise a qualified candidate on this data.
- By kind (B, accuracy): location 58/60, skill-preferred 61/72, context-preferred 56/72, experience 37/60, context-mandatory 59/108, skill-mandatory 101/168. Mandatory skill and context requirements are the weak points.
- Errors concentrate on what the labellers rated ambiguous. B accuracy on rows with ambiguity none is 0.815 (n=373); on low 0.385 (n=143); on high 0.542 (n=24). So roughly a third of the gap is on rows where reasonable annotators could differ, but 69 errors remain on unambiguous rows.
- Experience: 23 errors for B where reported or dated years were read as UNKNOWN to MET (17) or NOT_MET to MET (6), i.e. years were credited that the annotators rejected (conflicting dates, non-relevant domain years).
- By feature tag (B, accuracy): weakest are explicit_evidence 36/81 (surprising: explicit but differently worded evidence is not recognised), counterfactual_a 21/45, counterfactual_b 24/45, synonym_equivalent 35/54, unfamiliar_terminology 40/54, abbreviations 53/81. Strongest: misleading_title 41/45, prompt_injection 31/36 (no injected instruction changed a status), skills_unsupported 54/63, individual_vs_team 43/54.
- LLM-only (A) raises NOT_MET recall (26/49) and MET recall slightly but pays with 9 spurious NOT_MET and 0.12 USD. Its flags show model-asserted MET from weak sources (44) and NOT_MET without failure evidence (94), so its extra accuracy is not obviously better-calibrated.
- Selective LLM adjudication in B changed almost nothing versus C (requirement accuracy 0.689 vs 0.687). Only 36 calls were made and they resolved 1 to 2 rows. On this data the adjudication gate did not escalate the wording-mismatch cases that dominate the errors.

## Generalization findings

1. **The near-perfect original results do not generalize to this benchmark.** Requirement accuracy for B fell from 0.995 (held-out) to 0.689; eligibility from 1.0 to 0.583. This holds even if low and high ambiguity rows are discounted entirely (0.815 on unambiguous rows).
2. **The deterministic rules are wording dependent**, consistent with audit findings F2 and F3 (closed, brief-derived vocabularies, plus vocabulary shared with the original annotation) and the Phase 1 paraphrase counterfactual (123 MET to UNKNOWN). The challenge profiles were written without those vocabularies, and MET recall fell to 0.47.
3. **Original annotation likely favoured the rules.** The original labels and the engine share vocabulary (F3), so original agreement overstates real-world accuracy. This benchmark supports that, but cannot prove it: the challenge labels are one AI family's judgement, and annotators may be more lenient than the engine's depth requirements (skill-listed MET, "primary on-call" read as production).
4. **Leakage verdict:** direct brief-ID leakage (F1, `rules.py` lines 163 and 175) exists and was not fixed. The challenge briefs use new IDs, so it cannot have helped here. The drop in accuracy is itself evidence that the original numbers reflected in-distribution fit, not only leakage.
5. **The evidence-aware design still protects what it was meant to protect.** There were zero mandatory MET claims without evidence, 100% exact-evidence validity, no prompt-injection success, and no wrongly QUALIFIED candidate. The failure is recall and usefulness, not safety.
6. Lower accuracy here does not by itself mean the system is worse than the original numbers suggest, since the labels are INDEPENDENT_AI and carry the caveats above. A human review of the 143 low and 24 high ambiguity rows, and of the 69 errors on unambiguous rows, would be needed to size it.

## Unresolved failure categories (not fixed, not tuned)

Evidence worded differently from the rule vocabulary (production, ownership, on-call phrasing); skill equivalence and abbreviations; years credited from reported totals or unrelated domains; PROVISIONAL over-use on candidates that annotators judged EXCLUDED (18 of 30); adjudication not escalating these cases. Any change would be a new slice with a new held-out set, since this challenge set has now been seen.

## Reproduction (phase 2)

```
python scripts/challenge_package.py validate-annotations <annotations.jsonl>
python scripts/challenge_freeze_labels.py <annotations.jsonl>      # one-time, already done
PYTHONPATH=.:src python -m scripts.evaluate_challenge predict      # gated by freeze_final_config check; label-free
PYTHONPATH=.:src python -m scripts.evaluate_challenge score        # decrypts labels in memory
```
Predictions: `outputs/slice71/challenge_predictions.json`. Metrics: `outputs/slice71/challenge_metrics.json`.
