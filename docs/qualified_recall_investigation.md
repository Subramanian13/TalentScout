# Slice 7.4, phases 1 and 4: qualified-recall root cause investigation and improvement plan

Status: **investigation only.** No paid model calls were made, no source file under `src/` or `tests/` was changed, V2.2 and every evaluation artifact are untouched, nothing was committed.
Labels were read (decrypted in memory) for diagnosis only and were not modified. The final validation set is now **diagnostic data**: anything built from this analysis needs a new, independent test.
Diagnostic scripts (read-only except a clearly labelled in-memory monkeypatch): `outputs/slice74/diagnostics/q_inv.py`, `diag_exp.py`.

## 1. Short answer

Qualified recall is zero because of **a small number of shared, mostly deterministic defects, not because the reference-qualified candidates are weak**:

1. **Every one of the 14 reference-qualified candidates is blocked by a domain-duration requirement** ("at least N years of X specifically"). D and E scored 0 of 16 such mandatory rows on these candidates (A, B and C differ; see section 3). The duration logic never satisfied *any* domain-duration requirement on the whole set (reference MET rows: 0 of 61 recovered by the deterministic engine; E's model-resolved attempts are rejected by the duration validator, 25 times). Cause: a code defect, below.
2. **Location matching is an exact string match** ("Cambridge" vs "Cambridge, UK"), blocking 2 more candidates in V1, V2.2 deterministic and V2.2 semantic.
3. **Semantic adjudication and validation reject MET answers** for 1 to 3 other mandatory rows on 7 candidates (32 `MODEL_UNCITED_OR_UNKNOWN_PASSAGE`, 9 employment-not-demonstrated, 5 non-production rejections).
4. **The LLM-only baseline is not an LLM failure**: V1's post-validation gates discarded 617 of 1,482 baseline rows (42%); the model's answers for the skill requirements were thrown away and replaced by `Awaiting LLM-only baseline assessment` (UNKNOWN).
5. No evaluation or scoring error was found. 8 of the 14 labels are firm; 2 are questionable (contain a `high`-ambiguity mandatory row) and 4 lean on inference (4+ `low` rows).

**7 of the 14 are blocked only by duration and location** (deterministic fixes; one of them, a3-d5s1k, is label-questionable); the other 7 also need one to three semantic rows recovered (one of them, a4-m7d2p, is label-questionable). Realistic recoverable range: **6 to 10 of 14**, not 14.

## 2. Scoring and mapping checks

* The scorer derives predicted eligibility from the engine's own per-requirement statuses with the same rule as the labels (any mandatory NOT_MET excludes; else any mandatory UNKNOWN is provisional; else qualified). The classification used comes from the brief, row by row. I found no scoring defect; qualified recall 0/14 is faithful to the predictions.
* `scripts.evaluate_challenge.to_requirement` (the mechanical mapping reused for this benchmark) **drops information the runtime interpreter may supply**: for `kind: experience` it passes no domain term, and it never passes `exclusions` or `evidence_expectation`. In the runtime, `interpretation.py` may fill `required_skill` for an experience requirement, but see defect 1: the experience path ignores `required_skill` even when present. So the benchmark mapping is a *limitation* but not the root cause; the engine would fail on a runtime-interpreted requirement too.
* The reference labels follow the frozen annotation policy; for domain-duration rows the label rationale cites dated roles that clearly satisfy the minimum (for example V01 a1-q7d2w: iOS Engineer 2019-09 to present, ~7 years).

## 3. The 14 reference-qualified candidates

"Mandatory MET" counts rows (of the mandatory total) each configuration got right (all mandatory rows are reference MET for these candidates).

| Candidate | Mand. | Mandatory MET: A / B / C / D / E | Rows blocking E (cause) |
|---|---|---|---|
| V01 a1-k4m9x | 7 | 4 / 3 / 3 / 2 / 5 | R02 duration; R03 skill (`ESCALATED_DEPTH_UNCERTAIN`, claim unsupported by deterministic rule, not resolved) |
| V01 a1-q7d2w | 7 | 4 / 3 / 3 / 4 / 6 | R02 duration |
| V02 a1-f1l6q | 8 | 3 / 2 / 2 / 2 / 7 | R02 duration |
| V02 a1-g7z1m | 8 | 2 / 2 / 2 / 1 / 4 | R02 duration; R05, R06 model cited non-provided passage; R08 employment not demonstrated (label ambiguity: 6 of 8 rows `low`) |
| V03 a2-k7q3x | 7 | 3 / 2 / 2 / 1 / 5 | R02 duration; R04 model cited non-provided passage / stale-job gate |
| V04 a2-c5m8t | 7 | 3 / 4 / 4 / 3 / 6 | R02 duration |
| V05 a3-k7m2q | 8 | 3 / 4 / 4 / 2 / 7 | R02 duration |
| V05 a3-p0w5n | 8 | 4 / 3 / 3 / 2 / 6 | R02 duration; R03 cited non-provided passage (5 of 8 rows `low`) |
| V05 a3-x4d9b | 8 | 5 / 4 / 4 / 3 / 6 | R02 duration; R03 claim needs demonstration (deterministic) |
| V06 a3-d5s1k | 7 | 5 / 3 / 3 / 1 / 5 | R01 location string; R02 duration (contains a `high`-ambiguity row) |
| V06 a3-t6j3e | 7 | 5 / 3 / 3 / 2 / 5 | R01 location string; R02 duration |
| V07 a4-k3x9q | 8 | 4 / 4 / 4 / 2 / 6 | R02 and R08 duration |
| V07 a4-m7d2p | 8 | 3 / 4 / 4 / 2 / 5 | R02 and R08 duration; R05 non-production-environment rejection (label `high` ambiguity) |
| V08 a4-g7n4v | 7 | 4 / 4 / 4 / 2 / 4 | R02 duration; R06, R07 cited non-provided passage |

Totals for E (frozen): of 105 mandatory rows on these candidates, E got 77 right; the 28 misses are 16 duration (all 16), 2 location, 10 skill/context (all caused by validation/citation rejection or the deterministic depth rule, none by an explicit contradiction).
Scoring by cause: duration 14 of 14 candidates blocked; location 2; semantic/validation 7; deterministic depth 2.

## 4. Root causes (by component)

**Duration calculation (primary, shared by C, D, E, and V1's B):**
`policy._experience` builds the domain from `matcher.content or matcher.fallback_content`. `Matcher.content` is empty whenever a `required_skill` exists, so the code falls to the stems of the **entire requirement sentence**: numerals ("five" becomes "fiv"), generic words ("professional", "development", "years"), and the *exclusion clause* ("bootcamp work, coursework and personal apps do not count"). A role must then cover at least half of these words to be considered, which valid roles never do. `required_skill` set by an interpreter is ignored for experience requirements.
Diagnostic (in memory only, not in the repository): stripping the exclusion clause recovers 4 of 61 reference-MET duration rows; additionally using a hand-supplied domain head term (an oracle interpreter) with the unchanged "central role" rule recovers 26 of 61 (7 false MET against 61+ rows, 5 of them on reference-UNKNOWN rows, which is a precision cost to be controlled). Remaining misses are the "central role" rule (capability must be in the title or two sentences) and the missing treatment of a title that names the domain.
**Eligibility logic:** correct. **Requirement interpretation:** contributes (no domain term and exclusions never separated in the mapping); the experience path would not use them anyway.

**Location:** `_location` is `city.casefold() == req.location.casefold()`. "Cambridge" vs "Cambridge, UK" is NOT_MET. The reference says MET. A (LLM-only) got it right. Risk: a naive containment rule would also match "Cambridge, MA"; the policy needs country/region handling (the benchmark has a `cambridge_not_boston` candidate where D scored 0.33).

**Semantic adjudication and validation (E):** 660 escalations, 175 resolved, 145 rejected. Rejection reasons that hit reference-qualified candidates: `MODEL_UNCITED_OR_UNKNOWN_PASSAGE` (the model answered MET but cited passage ids that were not in the batch; to be inspected, likely the batching of several requirements per call mixing passage ids), `MODEL_MET_WITHOUT_DEMONSTRATED_EMPLOYMENT`, `MODEL_MET_DURATION_NOT_ESTABLISHED` (a consequence of the duration defect), and one `MODEL_MET_NON_PRODUCTION_ENVIRONMENT` on a reference-ambiguous row. Validation correctly protects precision (it is structural, as decided), but it is currently discarding correct answers for citation-format reasons.

**Retrieval:** not a cause for the 14. The deterministic engine finds the relevant passages (D's evidence overlap 0.67) and the model had them. Misses are decision/validation misses, not missing text, in the cases examined.

**LLM-only baseline:** `AssessmentEngine(baseline=True)` applies V1's validators to the model output: 390 `MODEL_NOT_MET_WITHOUT_FAILURE`, 88 `UNSUPPORTED_SKILL_EQUIVALENCE`, 75 `MET_FROM_WEAK_SOURCE`, 60 invalid evidence, 51 missing production context. 617 of 1,482 rows ended as `Awaiting LLM-only baseline assessment`. On the 14 qualified candidates A got 2 to 5 of 7 to 8 mandatory rows MET. Experience rows were MET by A for all 16 (it uses total `years_experience`, which the policy forbids as domain evidence for domain requirements but happens to agree with the reference here). Conclusion: baseline qualified recall 0 mostly reflects V1 gating of model answers, not model capability. This is a property of the "same gates" baseline design; an ungated LLM baseline would be a different, less safe comparison.

## 5. Are the labels sound?

Under the frozen policy and my reading of the 14 profiles: 8 candidates are firm (all mandatory rows `none`/`low` with explicit statements: a1-q7d2w, a2-k7q3x, a2-c5m8t, a3-t6j3e, a4-k3x9q, a4-g7n4v, and with some inference a1-k4m9x, a1-f1l6q); **2 are questionable** (a3-d5s1k has a `high` row where "DSL2" implies Nextflow; a4-m7d2p has two `high` rows where production and Monte Carlo use are inferred from "platform behind regulatory capital numbers, run nightly"); **4 lean heavily on inference** (a1-g7z1m, a3-k7m2q, a3-p0w5n, a3-x4d9b; 4 to 6 `low` rows each, mostly "library consumed by N squads, i.e. in live use"). Mandatory-row ambiguity over the 14: none 63, low 39, high 3. Labels are not changed. A conservative reading would count 8 firm, so a maximum honest target is 8 to 12 of 14.

## 6. Shared implementation defects (confirmed)

1. Experience duration ignores `required_skill` and builds the domain from the full requirement sentence (defect also present in V1/V2.1/V2.2; the V2.2 narrow fix did not touch it).
2. Exact-string location equality.
3. Passage citation validation drops answers citing ids outside the provided batch (cause to be confirmed in code before changing).
4. Baseline gates (V1 validators) discard 42% of model rows.
No defect in eligibility derivation, scoring, or label loading.

## 7. Proposed architectural correction (not implemented)

**A. Deterministic corrections (no model, new version V2.3, V2.2 preserved):**
* Experience requirements take their domain from `required_skill`, `accepted_alternatives` and an exclusion-stripped head phrase (clauses after "do not count", "not ...", ";" are `exclusions`, not domain); numerals and generic filler are removed; a title that names the domain makes a role central.
* Location matching compares normalised place components, accepts a profile city that equals the requirement's first component when no conflicting country/region is stated, and stays UNKNOWN (not NOT_MET) when only a conflicting country/state is absent; `Cambridge, MA` vs `Cambridge, UK` must remain NOT_MET.
* Inspect and, if confirmed, fix the batched-citation mismatch so correct model answers are not discarded.

**B. Bounded qualification verification stage (new, optional, after initial assessment):**
1. Selection: from the candidates already assessed, take at most `verify_max_candidates` (default 5 per execution, per-brief configurable) that have **no mandatory NOT_MET**, and at most `verify_max_unresolved` (default 3) unresolved mandatory rows; rank by (fewest unresolved, most MET). Never the whole pool.
2. Context: reuse the existing per-profile segments/embeddings; build the candidate's *complete* chronological history (bounded by a token budget) and attach the deterministic duration computation (dated roles, de-duplicated months) so the model chooses roles, but **code computes months**.
3. One batched call per candidate for all unresolved rows; the prompt returns for each row MET/UNKNOWN with cited role/passage ids, explicit exclusion and equivalence checks (only `accepted_alternatives` count; adjacent skills do not).
4. **Independent verification**: a second, adversarial call (different prompt, sees only the claimed evidence and the requirement, asked for reasons the evidence does not establish the requirement) on every proposed MET. MET stands only if (a) the verifier agrees, (b) citations are exact and in the provided history, (c) the unchanged deterministic gates still pass (production/ownership/non-production/negation/duration/recency). Otherwise the row stays UNKNOWN. The stage never produces NOT_MET unless the existing explicit-contradiction rule fires, never converts UNKNOWN to MET without both passes, and never relaxes mandatory handling or eligibility derivation.
5. Limits: `verify_max_candidates`, `verify_max_model_calls`, `verify_max_tokens`, `verify_max_cost_usd`, `verify_max_seconds`, all inside the existing execution budget (tripping any limit leaves rows UNKNOWN and records `VERIFICATION_BUDGET_EXHAUSTED`). Reuses embeddings, segments, assessment cache (cache key adds verifier version, candidate content hash and requirement fingerprint), the persistent model connection and the existing concurrency, trace, persistence and explicit-approval mechanisms. Trace records engine/mode/versions/candidates verified/calls/outcomes.

## 8. Expected quality and cost (estimates, not measurements)

* Promising pool in the frozen predictions: with E, 23 candidates have no mandatory NOT_MET and at most 3 unresolved mandatory rows (11 of them reference-qualified, 5 provisional, 2 excluded); of their 43 unresolved rows 29 are reference MET, 12 UNKNOWN, 2 NOT_MET. So the verifier must correctly **reject** about a quarter of unresolved rows (12 UNKNOWN) to keep precision. With verification applied to the top 5 per brief (≤40 candidates in 8 briefs), at most ~23 candidates qualify for it here.
* Expected qualified recall after A+B: **6 to 10 of 14** (best case 12 if the two `low`-heavy and two `high` candidates are verified). Qualified precision is the risk; target no unsupported qualified candidate, and the independent test must measure it with enough reference-qualified candidates (the next set should be authored with more fully qualified candidates, for example 8 to 10 per brief rather than 1 to 3).
* Cost: deterministic fixes cost $0; verification adds about 2 calls per verified candidate: roughly 23 x 2 x $0.0011 ≈ $0.05 per 152 pairs (about $0.0003 per pair averaged), and 4 to 8 s extra latency only for verified candidates.
* **Estimated evaluation spend**, only after your approval: $0.15 for at most two diagnostic runs of E+verification on the (now diagnostic) validation set; $0.30 for one semantic run of V2.3 on a **new independent test set** of about 150 pairs (E at $0.17 plus verification $0.05, margin; B/A baselines can reuse their frozen cost from this validation only if the same data is reused, which it will not be, so rerun B at $0.06 if wanted); live runtime check $0.05. Total ask: **$0.55 including margin.** Authoring and annotation of the new set use no provider spend.

## 9. Process constraints for the next step

* V2.2 stays frozen; V2.3 is a new version with a new manifest; V2.2 results remain the baseline for comparison.
* The frozen validation set is development data once any change is tuned on it. No claim of generalization from it; the final claim comes from a new independent set (fresh authors, fresh annotators, policy unchanged, labels frozen before predictions).
* Do not weaken precision: the verification stage must report unsupported-qualified count explicitly, and a false qualified is worse than a missed one.

## 10. Decisions requested

1. Approve implementing deterministic fixes (duration domain, location normalisation, citation handling) as V2.3.
2. Approve the bounded verification stage as designed, or limit to deterministic fixes first and re-measure recall without paid calls on the diagnostic set.
3. Approve the $0.55 evaluation spend (or a smaller phase-1 cap for diagnostic runs only).
4. Decide whether the new independent set should be authored with more fully qualified candidates per brief (recommended).
