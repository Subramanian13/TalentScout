# Slice 7.4 — V2.3 qualified-recall correction: report

Labels everywhere are **AI-generated reference annotations** (INDEPENDENT_AI), not human ground truth. Nothing here is production-scale evidence.
Root-cause analysis: `docs/qualified_recall_investigation.md`.

## 1. Confirmed defects fixed (Phase A, deterministic, free)
1. **Domain-duration rows** ignored `required_skill`, used whole-sentence stems (numerals, "professional", the exclusion clause). New `domain.py` separates capability, minimum duration,
   alternatives, professional context, exclusions and recency; roles are credited by title or by two or more relevant sentences; the code does the date arithmetic (overlaps merged, open-ended
   roles exclude the current partial month, undated roles stay UNKNOWN).
2. **Location**: exact-string match replaced by `geo.py` (case, punctuation, abbreviations, city/region/country; Cambridge MA never satisfies Cambridge UK; a bare ambiguous city is UNKNOWN unless profile text resolves it).
3. **Batched citation handling**: passage ids were global across batched requirements but validated per requirement. Ids are now stable and shared, duplicates deduplicated, and the failure codes are
   distinct (`MODEL_NO_CITATION`, `MODEL_CITED_PASSAGE_NOT_PROVIDED`). Neither new code occurred in either paid run (V2.2 had 32 `MODEL_UNCITED_OR_UNKNOWN_PASSAGE`). Fabricated or unrelated evidence is still rejected.
4. **Benchmark mapping** (separate from the assessment): `scripts/validation_mapping.py` preserves `required_skill`, `exclusions`, `evidence_expectation`. The original `to_requirement` is untouched.

## 2. Bounded qualification verification (Phase B)
At most 5 provisional candidates per execution (no mandatory NOT_MET, ≤3 unresolved mandatory; ranked by unresolved count then job-relevant evidence; labels never used). One batched reassessment call per candidate over the
complete bounded history; the model names roles/evidence, code computes duration. Every proposed MET goes through the unchanged deterministic gates, then a separate adversarial verifier call that sees only the requirement and quoted
evidence. Anything not established stays UNKNOWN; NOT_MET is never created; the budget (calls, tokens, cost, time, outer execution budget) is checked before every call; results are cached under the verification config. Integrated in the LangGraph `assess` step with trace records and usage counters.

## 3. Diagnostic results (152-pair set, now development data; paid cap $0.15, spent $0.1325 → stopped before V07/V08)
All configurations compared on the same six briefs (V01–V06, 114 pairs, 11 reference-qualified):

| Config | req. accuracy | macro F1 | qualified correct / predicted | unsupported qualified |
|---|---|---|---|---|
| V2.2 deterministic (frozen) | 0.818 | 0.706 | 0 / 0 | 0 |
| V2.2 semantic (frozen) | 0.854 | 0.785 | 0 / 0 | 0 |
| V2.3 deterministic | 0.836 | 0.747 | 0 / 0 | 0 |
| V2.3 semantic, no verification | 0.888 | 0.842 | 5 / 6 | 1 |
| V2.3 semantic + verification | 0.892 | 0.846 | **8 / 9** | 1 |

Mapping correction alone changed nothing on this set (the authored records have no exclusions and a null `skill` for experience rows). Verification: 21 candidates selected, 17 requirements proposed, 8 accepted, 9 rejected, 1 model error; ~$0.016.
The single unsupported qualified candidate came from the first pass, not from verification. Questionable reference rows (not modified): a3-d5s1k and a4-m7d2p carry `high` ambiguity; V06 candidates with bare "Cambridge" stay UNKNOWN by the ambiguity rule.

## 4. Independent validation (frozen V2.3; spent $0.1690 of $0.30)
New set: 152 pairs, 8 briefs (data engineering/Seattle, SRE/London, ML platform/Austin, payments/Amsterdam, cloud networking/Sydney, game engine/Montreal, clinical biostatistics/Cambridge UK, detection engineering/Singapore),
authored by four fresh agents; **deliberately qualification-enriched**: 63 QUALIFIED / 47 PROVISIONAL / 42 EXCLUDED (reference). Annotation: one primary annotator per brief on all 1,444 rows, an independent second on 56 pairs (532 rows): raw agreement 95.5%,
kappa 0.893 (eligibility agreement 91.1%, kappa 0.865), 24 disagreements (22 MET vs UNKNOWN, 2 NOT_MET vs UNKNOWN, none MET vs NOT_MET), all resolved by blind adjudicators. 912 rows rest on a single annotator. Labels were frozen (encrypted, checksummed) before any prediction.
Independence limit: same model family as this tooling, isolation by instruction, not a sandbox; not human.

| Config (frozen V2.3) | req. accuracy | macro F1 | qualified correct / predicted | precision | recall | unsupported qualified |
|---|---|---|---|---|---|---|
| deterministic (original mapping) | 0.632 | 0.621 | 0 / 0 | – | 0 | 0 |
| deterministic (corrected mapping) | 0.659 | 0.639 | 3 / 3 | 1.00 | 0.048 | 0 |
| semantic, no verification | 0.861 | 0.800 | 28 / 33 | 0.848 | 0.444 | 5 |
| **semantic + verification** | **0.868** | **0.804** | **37 / 47** | **0.787** | **0.587** | **10** |

Verification added 9 correctly qualified candidates **and 5 unsupported ones**: recall rose, precision fell. In 7 of the 10 unsupported candidates the blocking reference row is graded `low`/`high` ambiguity by the annotators; in 3 it is `none` (genuine false MET). Per-candidate detail: `outputs/slice74/validation2/`; the human-approval gate remains the safeguard.
Verification: 40 candidates selected, 30 requirements proposed, 18 accepted, 12 rejected, 60 calls, $0.0255. Run cost $0.169 / 152 pairs ≈ $0.0011 per pair; median 4.6 s per pair (parallelism 1), p95 13.6 s. Cache and per-brief batching keep calls ≈ 1.4 per pair.
No claim of superiority over V2.2 or V1 is made on this set: they were not evaluated on these pairs.

## 5. Defect found by the independent set, and a labelled post-hoc fix
The independent set exposed **21 wrong location rows** in the frozen V2.3 (several false NOT_METs, which exclude people): diacritics ("Montréal"), a region without a comma ("Sydney NSW"), "Singapore, SG", "Singapore (Jurong East)", "Remote (US)".
`geo.py` was corrected (diacritic folding, trailing region/country peeling, ISO codes, city-states, parentheticals, remote/country-only → UNKNOWN, partial-name → UNKNOWN). Overlaying only the corrected location rows on the frozen predictions (no model call, **post-hoc, not independent evidence**) gives
accuracy 0.878, macro F1 0.834, **42 / 52 qualified correct (precision 0.808, recall 0.667)**, 10 unsupported. The frozen V2.3 sources are archived byte-for-byte (`archive/v2_3_assessment/`); the corrected configuration is V2.3.1 (`outputs/slice74/v2_3_1_runtime_manifest.json`).
Remaining misses (26 of 63 on frozen V2.3): mostly experience (21 rows still UNKNOWN), work-context and bare-city rows that annotators accepted as MET (London) but the conservative rule leaves UNKNOWN.
The V2.3 manifest was re-written twice before any independent prediction (output-directory switch; integer `since` year); the first write is preserved.

## 6. Runtime (Phase E, spent $0.0108 of $0.05)
Live HTTP + LangGraph + MCP run, brief "data engineer, Bengaluru, ≥3 years, Python, SQL, production pipelines": semantic V2.3 traced (config, fingerprint, verification config); 5 candidates selected for verification, 0 accepted, 5 QUALIFIED + 8 PROVISIONAL proposed;
explicit (simulated) approval saved via MCP; idempotent retry returned the same shortlist; another recruiter got 404; a second execution with `max_model_calls=2` made exactly 2 calls. This run happened before the final small refactor that moved the per-execution cap from `AgentLimits` to `VerificationConfig` (same default of 5; the V1 freeze forbids changing `AgentLimits`); behaviour is covered by unit tests, not re-run live.
Observed: `verification_candidates` counts candidates selected, including ones for which the exhausted budget allowed no call.

## 7. Limitations and scalability
AI reference annotations; one annotator for 63% of rows; qualification-enriched set, so precision/recall are not population rates; one provider model; independent set used once. Verification is bounded (≤5 candidates, ≤12 calls, ≤$0.10 per execution), so cost is O(1) in pool size; the remaining recall gap
is mainly inference-heavy experience and ambiguous-city rows. Spend: diagnostic $0.1325, independent $0.1690, live $0.0108; total $0.3123 of $0.55 (contingency untouched).
