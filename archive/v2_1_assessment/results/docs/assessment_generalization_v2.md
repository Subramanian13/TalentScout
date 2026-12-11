# Slice 7.2: generic evidence assessment (V2)

Status: **implemented and diagnostically evaluated in deterministic mode (sections 7) and, after approval, in semantic mode (section 12; $0.162 spent).**
Nothing here is held-out performance. The original development set and the Slice 7.1 challenge set are *diagnostic development data*
(their results were inspected, and V2 logic was iterated while looking at them; see section 7). The original held-out labels were not opened.

## 1. Root causes of the Slice 7.1 failures

| Root cause (V1) | Evidence | V2 response |
|---|---|---|
| Brief-ID branches in `rules.py` (`requirement.id == "B004-R09"`, `id in {"B005-R01",...}`) | Slice 7.1 audit F1; random brief IDs changed 15/1,110 statuses | No decision reads any id. A source scan test fails the build if V2 contains benchmark/brief/requirement/candidate id patterns |
| Closed vocabularies (13 hard-coded context phrases, 16 `TECH_TERMS`, 5 `ADJACENT` pairs) | F2 | Terms come only from the requirement's own fields; cue lists describe *kinds of statements* (ownership, production, negation, proof of concept), not subjects |
| Exact phrases and inflections (`owned` but not `owns`; `production`/`on-call` job-wide) | 111 MET labels read as UNKNOWN | Normalised stem matching, acronym forms, negation scope, sentence-level depth cues |
| Skills-list claims treated one way for every requirement | spec section 6 | `evidence_expectation`: a listing satisfies a requirement only when the requirement asks for familiarity; never production, ownership, operation or duration |
| Years inferred from total tenure | label review | Capability-specific durations count only dated roles that evidence the capability |
| LLM validation required cue words (`owned`, `led`, `operated`) so valid paraphrases were rejected, and escalation fired on cues rather than relevance | selective adjudication changed 0 to 2 rows | Section 5 |

## 2. What was preserved, what was added

* **V1 is untouched** and still frozen: `python -m scripts.freeze_final_config check` passes; the 18 manifest files, `evaluation/ai_freeze.json`,
  original labels and predictions, the Slice 7.1 labels/predictions/metrics and the leakage-audit outputs are unmodified.
  A second tamper-evident copy is in `archive/v1_assessment/` (`SHA256SUMS.json`).
* V1's documented brief-ID branches therefore **still exist in `src/talentscout/assessment/rules.py`**. Editing it would have broken the frozen V1 baseline and the freeze check
  the task says not to weaken; V1 is now labelled as the historical baseline and V2 is a separate package.
* **V2 is not wired into the agent/executor yet.** `agent/graph.py` is part of the frozen manifest. `AssessmentEngineV2` is a drop-in (same `assess_pool`/`assess_candidate`/`close`
  surface and bounded execution); wiring it in should follow fresh validation (section 10), not precede it. Runtime default is still V1.
* Added: `src/talentscout/assessment_v2/` (`lang.py`, `policy.py`, `retrieval.py`, `adjudication.py`, `interpretation.py`, `engine.py`), optional fields on
  `HiringRequirement` (`ownership_required`, `exclusions`, `evidence_expectation`; default `None`, so V1 serialisation and prompts are byte-identical),
  `scripts/evaluate_v2.py`, `scripts/audit_v2_counterfactuals.py`, `scripts/analyze_v2_failures.py`, `tests/unit/test_assessment_v2.py` (20 tests).
* Versioning: algorithm `assessment-v2.0`, prompt `candidate-evidence-v2.0`; the cache key also hashes the decision-logic source and the thresholds, so a code change can never be served from an older cache entry.

## 3. Requirement representation

Reused `HiringRequirement` and extended it: capability/technology (`required_skill` + `accepted_aliases` + `accepted_alternatives`, or free `work_context`), mandatory/preferred
(`classification`), depth (`required_depth`, `production_required`, `ownership_required`), duration (`min_years`/`max_years`), recency (`recency_after`), domain context (`work_context`),
explicit exclusions (`exclusions`), acceptable alternatives, evidence expectation (`claim` | `demonstrated`). No enumeration of technologies exists: `Quillmesh`/`Zephyrdb` style unseen names work (unit-tested).

`interpretation.py` lets a model fill structure from requirement text, but deterministic code enforces the approved requirement: id, text, classification and version cannot change; nothing can be added
or dropped; any `min_years`/`max_years`/`recency` must be a number stated in the text; production or ownership depth is accepted only if the text states it; a rejected proposal falls back to the unchanged approved requirement
(unit-tested). It is not used by the evaluation harness (requirements there are mapped mechanically).

## 4. Evidence retrieval and sufficiency

Per candidate, once: V1 evidence extraction (exact field paths, offsets, profile version), one cached MiniLM pass over the profile's segments. Per requirement: a bounded set (top 4 plus up to 2 negated/contradictory
passages) ranked by `0.45 lexical + 0.35 semantic + 0.15 source reliability + 0.05 negative`. Lexical = normalised stem match of the requirement's own terms (or the fraction of its content stems for term-less context requirements).
Query vectors are cached by content, never by requirement id. Semantic similarity only ranks and gates escalation; it can never create MET.

Sufficiency (`policy.py`): MET needs a valid-chronology, in-recency employment sentence that names the capability, is not negated, contains an action statement (a bare tool list or someone else's report is a claim),
and states the depth the requirement asks for **in that sentence** (production, ownership via verbs or a leadership title, operation, hands-on). A skills listing meets only a `claim` expectation. Explicit non-production
statements ("never deployed", "pilot only") block MET and, when they are the only matching work, give NOT_MET; weaker proof-of-concept wording stays UNKNOWN. NOT_MET otherwise needs negation adjacent to the capability and no positive evidence.
Duration counts only dated roles that evidence the capability; reported total years are never substituted. Location is the structured city (`Remote`/unknown stays UNKNOWN). Eligibility is unchanged: qualified only if every mandatory requirement is MET.

## 5. Why V1 adjudication was not useful, and the V2 policy

V1 escalated only when a rule found a keyword-level reason (`score >= .42 or flags`), then rejected a model MET unless the cited job text contained V1's own cue words. On the challenge set that changed 1 to 2 rows out of 540.

V2 escalates a requirement only if it is UNKNOWN **and** has plausible relevant evidence: depth not stated for a matched capability, a claim that needs demonstration, a partial terminology match, a contradictory statement,
or a passage with semantic similarity >= 0.40. Clearly irrelevant cases (no lexical overlap, low similarity, empty profile) are never sent. One call per candidate carries up to 8 unresolved requirements and only their retrieved passages
(cited by opaque ids, so every reference is an exact source span by construction). Required output: status, passage ids, justification, remaining uncertainty.

Validation uses structure, not cue words: ids must belong to that requirement's passages; MET must cite employment text unless a familiarity claim is allowed; cited jobs must have valid chronology and meet recency; no exclusion term, negation or explicit
non-production wording in what it cites; the cited text must be lexically or semantically tied to the requirement; duration is recomputed from the cited jobs' dates; NOT_MET needs an explicit contradiction. Rejections keep the deterministic result and are flagged
(`MODEL_*`). Verified chronology, exclusions, mandatory policy and approval controls are outside the model's reach. Unit tests cover indirect evidence resolved, claim-only citation rejected, unknown passage id rejected, broken dates and explicit non-production rejected, vibes-based NOT_MET rejected, budget exhaustion, no call when there is no relevant evidence.

## 6. Scalability

Cost scales with the number of *candidates assessed* and the number of their *unresolved relevant requirements*, never with corpus size: ANN retrieval selects the pool; each candidate gets one embedding pass (cached), `R` deterministic requirement evaluations over <= 256 segments, and at most `ceil(U / 8)` model calls where `U` is the number of unresolved relevant requirements (U <= R). Existing mechanisms are preserved: `max_candidates`/`max_assessments`, `max_model_calls` and token budgets (`BudgetState`), per-job deadline, global model semaphore and `ModelLimiter`, bounded in-flight assessments (`AssessmentOverloaded` backpressure), shared content-addressed embedding and assessment caches, serialized shared budgets when a model is present.
Measured diagnostic loads (dry run, section 9): challenge (60 candidates, 540 requirement slots) would make 52 to 56 calls vs V1-B's 36 and V1-A's 120; dev (100 candidates, 740 slots) 77 to 83 calls vs V1-B's 62 and V1-A's 140. Expect roughly 1.2 to 1.6x V1-B's calls and 2 to 3x its cost, but about 0.4 to 0.55x V1-A's calls and cost. No new infrastructure dependency was added.

## 7. Diagnostic results (deterministic mode)

`strict` = a skills listing never satisfies a requirement. `claim_mapped` = plain skill requirements (no depth/production/ownership/duration/recency) are declared familiarity-only, so a listing satisfies them. Both are reported because the two label sets disagree on this convention (below).
Unsupported MET = predicted MET where the reference label is not MET (denominator: predicted MET). V1 rows reuse saved predictions/metrics unchanged.

**Challenge set** (60 pairs, 540 rows; 7 reference-qualified pairs; labels INDEPENDENT_AI)

| Config | Req. acc. | Macro F1 | Elig. acc. | Qualified P / R | Evidence validity | Unsupported MET | Unsupp. qualified | Calls | Cost | Median latency/pair |
|---|---|---|---|---|---|---|---|---|---|---|
| A V1 LLM-only | 0.700 | 0.662 | 0.667 | 1.0 / 0.143 | 1.0 | 30/134 | 0/1 | 120 | $0.120 | 11.2 s |
| B V1 improved | 0.689 | 0.581 | 0.583 | n/a / 0.0 | 1.0 | 29/126 | 0/0 | 36 | $0.020 | 2.5 s |
| C V1 deterministic | 0.687 | 0.579 | 0.583 | n/a / 0.0 | 1.0 | 27/122 | 0/0 | 0 | $0 | 29 ms |
| D V2 deterministic, strict | 0.641 | 0.523 | 0.617 | n/a / 0.0 | 1.0 | **0/50** | 0/0 | 0 | $0 | 20 ms |
| D V2 deterministic, claim_mapped | 0.676 | 0.571 | 0.617 | n/a / 0.0 | 1.0 | 5/79 | 0/0 | 0 | $0 | 16 ms |
| E V2 semantic | not run, needs approval | | | | | | | | | |

**Original development set** (100 pairs, 740 rows, 19 reference-qualified; V1 was developed on it, so its scores there are in-distribution)

| Config | Req. acc. | Macro F1 | Elig. acc. | Qualified P / R | Unsupported MET | Unsupp. qualified | Calls | Cost |
|---|---|---|---|---|---|---|---|---|
| A V1 LLM-only | 0.888 | 0.834 | 0.74 | 0.684 / 0.684 | 28/191 | 6/19 | 140 | $0.152 |
| B V1 improved | 0.992 | 0.993 | 1.0 | 1.0 / 1.0 | 6/210 | 0/19 | 62 | $0.030 |
| C V1 deterministic | 0.996 | 0.997 | 1.0 | 1.0 / 1.0 | 2/205 | 0/19 | 0 | $0 |
| D V2 deterministic, strict | 0.880 | 0.872 | 0.81 | n/a / 0.0 | 4/126 | 0/0 | 0 | $0 |
| D V2 deterministic, claim_mapped | 0.859 | 0.857 | 0.81 | n/a / 0.0 | 19/141 | 0/0 | 0 | $0 |

Reading these honestly:

1. **Deterministic V2 alone is not an improvement in accuracy or qualified recall.** It is slightly below V1-C on the challenge set (0.641 to 0.676 vs 0.687) and clearly below V1 on dev (V1 was fitted to dev). Qualified recall is still 0 on both sets.
2. **What changed is safety and invariance.** Unsupported MET against the AI labels falls from 22 to 23% of predicted MET (V1, challenge) to 0% (strict) or 6% (claim_mapped); no unsupported qualified candidate on either set (V1-A produced 6 on dev). Mandatory MET without evidence stays 0.
3. The 111 V1-B false UNKNOWN rows: V2 deterministic **fixes none in strict mode** and 21 in claim_mapped (21 of the 24 basic-skill-claim rows). The remaining ~90 are exactly the cases the deterministic policy hands to the semantic adjudicator; whether that fixes them is the open question (section 9).
4. Most of the original gap on the challenge set is therefore not a bug a deterministic rule can remove without bringing back unsupported MET. Sections 8 and 10 say what has to be decided.

### Failure categories for the 111 V1-B false UNKNOWN rows (`outputs/slice72/v2_failure_analysis.json`; a row can be in several categories)

production experience 69, annotation ambiguity (low) 54, indirect evidence 27, ownership 26, transferability 24, basic skill claim 24, synonym/paraphrase 15, chronology 12, unfamiliar terminology 11, recency 8, proof-of-concept vs production 8, negation 4, prompt injection 3.
Requirement-interpretation (domain-specific years) and the model-adjudication-needed categories dominate; basic skill claims are the only category a deterministic policy rule fixes.

**Where the reference labels themselves look questionable (not altered; flagged for human review).** 57 of the 111 rows cite label evidence that contains none of the recognised action, ownership, operation or production statements (the check is cue-based and is only a triage). A manual sample of ten:
`Terraform for a handful of EC2 and S3 resources` (for "used in production"); `EKS clusters, IAM, VPCs` and `lift-and-shift of file servers to EC2` (for "production experience on AWS"); `Spark for compaction and heavy joins`; `ServiceNow via REST`; `Python` in the skills list for "professional experience using Python"; `Spark Structured Streaming from Kafka into Hudi tables` (for production Kafka). These read plausibly as "employment context implies real work" but none *states* production. The rubric did not settle whether employment context implies production, so this is a labelling-convention question to resolve before the next validation set, not something to optimise against.
Other conflicts: the original dev labels treat a skills-list-only preferred skill as UNKNOWN (25 dev rows), while several challenge annotators labelled it MET (their own report flagged this). The `strict` vs `claim_mapped` rows above bracket that disagreement.

### Counterfactual robustness (`outputs/slice72/v2_counterfactuals.json`, no labels, no model calls)

| Variant | dev status unchanged | challenge status unchanged | elig. unchanged (dev / challenge) |
|---|---|---|---|
| random candidate id / random brief+requirement id / shuffled candidate order / name+title removed / skills+jobs reordered / sentence order shuffled | 740/740 each | 540/540 each | 100/100, 60/60 each |
| synonym paraphrase (author-constructed substitution table, not independent) | 729/740 | 539/540 | 100/100, 60/60 |
| **sensitivity:** every job described negatively ("Never ...") | 648/740; capability MET lost 89/103 | 523/540; MET lost 8/8 | 88/100, 54/60 |
| **sensitivity:** job evidence replaced by an irrelevant sentence | 631/740; MET lost 103/103 | 530/540; MET lost 8/8 | 97/100, 59/60 |

V1 on the same invariance tests (Slice 7.1): random brief ids changed 15/1,110 statuses and 5/150 eligibilities; synonym paraphrase changed 123 MET to UNKNOWN. V2's paraphrase invariance is high mostly because V2 is now conservative about depth: a paraphrase test that substitutes cue words is only meaningful with independently authored paraphrases, which I did not have; the unit tests cover a few hand-written ones. The 14 dev capability-MET rows that survive the "Never ..." transform are the main residual sensitivity gap (negation scope across a long clause).
The 20 unit tests cover: unseen technologies and wording, claim vs production ownership, negation, stale and contradictory dates, transferable skills with and without accepted alternatives, prompt injection, ordering, missing information, unsupported/unsafe LLM claims, assessment-cache versioning and cache hit, model budget exhaustion, eligibility rule, and the interpretation guard rails.

**Transparency on iteration.** V2's deterministic policy was changed five times while looking at dev/challenge *diagnostics*: stem suffixes (`able`/`ible`), longer negation scope with a tight window for NOT_MET, sentence-local production/ownership cues, a requirement that the matching sentence contains an action statement, and removal of weak production cues (`release`, `incident`, `rollout`, latency metrics) after they produced unsupported MET on dev and challenge rows. The first claim_mapped version scored 0.735 on the challenge set with 12 unsupported MET; the final strict and claim_mapped versions score 0.641 and 0.676 with 0 and 5; the choice was to stop the unsupported MET, not to maximise agreement. There was no tuning of thresholds against held-out data.

## 8. Remaining limitations

* Deterministic V2 cannot recognise paraphrased or cross-sentence evidence; that is by design deferred to adjudication, which is unmeasured.
* All reference labels are AI judgements (original: same family as the V1 rules; challenge: independent AI, five annotators, no agreement measure). Neither is human ground truth.
* Both datasets are now diagnostic; V2 performance on them is development performance. Claim-sufficiency (`claim_mapped`) is a diagnostic mapping applied by the harness, not something requirement interpretation has been shown to infer reliably.
* The semantic adjudicator was designed after seeing the failure categories; its thresholds (0.40 relevance, 0.35 support, 0.67 content coverage) were chosen a priori and not tuned on labels.
* V1's `rules.py` still contains the brief-ID branches (kept for the frozen baseline); V2 is not wired into the runtime.

## 9. Cost control, approval requested

Nothing paid was run. Dry runs (`python -m scripts.evaluate_v2 --dataset X --variant Y --mode dryrun`) execute the real V2 pipeline with a fake model returning UNKNOWN and count what would be sent:

| Run | model calls | escalated requirements | est. input tokens | est. output tokens | est. cost (gpt-5-mini, $0.25/$2.00 per M) |
|---|---|---|---|---|---|
| challenge strict | 56 | 185 | 56,935 | 22,590 | $0.059 |
| challenge claim_mapped | 52 | 156 | 52,114 | 19,240 | $0.052 |
| dev strict | 83 | 158 | 64,338 | 20,700 | $0.058 |
| dev claim_mapped | 77 | 143 | 59,783 | 18,810 | $0.053 |
| **all four** | 268 | | | | **about $0.22** |

Output tokens assume about 110 per decision (V1 actual was about 205 per call). I propose a hard cap of **$0.35** for all four semantic runs (about 50% margin), enforced by `--approved-spend-usd`; the harness refuses to run in semantic mode without it. Within the original $5 Slice 7 cap about $1.25 has been used (including the $0.14 challenge run), so this is inside previously authorised spend, but you asked for explicit approval first.

## 10. Plan for Slice 7.3: fresh validation (no predictions generated in this slice)

1. **Author** a new dataset with a fresh subagent given only generic hiring-domain instructions: it must not see this report, V2 source, the V1 engine, or any challenge/dev result. At least 100 new profiles and 8 new briefs (a different domain mix, new technology names, deliberately varied terseness and phrasing, a spread of qualified/provisional/excluded outcomes with about 20% qualified so recall is measurable). No reuse of the Slice 7.1 cases or the original generator/templates.
2. **Annotate** with independent AI annotators that see only profiles, briefs, pairs, rubric, schema, fixed evaluation date; two annotators per row on at least 30% of rows to measure agreement; **adjudicate or exclude disagreements before freezing** and keep the labelling convention for skills-list claims and terse employment bullets written down *before* annotation. Ideally one human reviewer on a sample.
3. **Freeze**: checksum plus encrypted copy outside the repo and temporary directories, key outside the repo; a manifest of the V2 code/config hash recorded before predictions; label-free prediction phase, then scoring (same pattern as Slices 7 and 7.1).
4. **Evaluate** V1 A/B/C and V2 D/E once, unchanged, with approved spend (estimate from a dry run first). Report denominators, undefined metrics as undefined, per-category breakdowns, unsupported MET and unsupported qualified counts.
5. Only then decide on wiring V2 into `graph.py`/`executor.py` (re-freezing the manifest deliberately as a new V2 manifest, never by editing V1's).

## 11. Reproduction

```
PYTHONPATH=.:src python -m scripts.evaluate_v2 --dataset dev|challenge --variant strict|claim_mapped              # deterministic, free
PYTHONPATH=.:src python -m scripts.evaluate_v2 --dataset dev|challenge --variant strict|claim_mapped --mode dryrun # cost estimate, free
PYTHONPATH=.:src python -m scripts.evaluate_v2 ... --mode semantic --approved-spend-usd 0.35                       # PAID: only after approval
PYTHONPATH=.:src python -m scripts.audit_v2_counterfactuals ; python -m scripts.analyze_v2_failures
```
Outputs: `outputs/slice72/`. V1 archive and checksums: `archive/v1_assessment/`.

## 12. Semantic-mode results (approved run, diagnostic development data; no tuning followed)

Run with `--mode semantic --approved-spend-usd 0.0875` per run (cap $0.35 in total). Actual provider-reported spend: challenge strict $0.0435, challenge claim_mapped $0.0376, dev strict $0.0422, dev claim_mapped $0.0386; **total $0.162**, 268 model calls, 0 non-200 responses, evidence validity 1.0 in every run. Provider gpt-5-mini; the code and thresholds were not changed between the dry run and these runs.

| Set / variant | Req. acc. | Macro F1 | Elig. acc. | Qualified P / R | Unsupported MET | Unsupp. qualified | Calls | Cost | Median / P95 latency per pair |
|---|---|---|---|---|---|---|---|---|---|
| Challenge, E strict | 0.761 | 0.658 | 0.617 | n/a / 0.0 (7 qualified) | 12/138 | 0/0 | 56 | $0.0435 | 4.1 s / 7.8 s |
| Challenge, E claim_mapped | 0.781 | 0.677 | 0.617 | n/a / 0.0 | 16/157 | 0/0 | 52 | $0.0376 | 3.7 s / 6.7 s |
| Dev, E strict | 0.861 | 0.879 | 0.87 | 1.0 / 0.316 (19 qualified) | 45/191 | 0/6 | 83 | $0.0422 | 2.6 s / 5.0 s |
| Dev, E claim_mapped | 0.837 | 0.861 | 0.87 | 1.0 / 0.316 | 61/205 | 0/6 | 77 | $0.0386 | 2.6 s / 4.6 s |

Challenge reference points (from section 7): V1 A 0.700, B 0.689, C 0.687; V2 D strict 0.641, claim_mapped 0.676. Dev: V1 B 0.992, C 0.996, A 0.888; V2 D 0.880 / 0.859.

What the numbers say:

1. **Adjudication helps on unseen-style data.** Challenge accuracy rises from D to E by 0.12 (strict) and 0.11 (claim_mapped), and is now the highest of any configuration on that set (0.78 vs V1-A 0.70). MET recall rises from 50/208 to 126/208 (strict) and 141/208 (claim_mapped); 88 and 78 model decisions were accepted. This is development data, not held-out, so it shows the mechanism works, not that V2 generalises.
2. **Unsupported MET came back.** From 0/50 (D strict) to 12/138 on the challenge set (8.7%, vs 22 to 23% for V1) and 45/191 on dev (23.6%). Of the 12 challenge cases, 4 are low and 4 high ambiguity labels; 3 are labelled with no ambiguity. On dev the false MET are concentrated in 5 requirements (B005-R02, B001-R06, B003-R02, B004-R10, B003-R06), mostly *preferred* or context requirements where the model read a plausible employment sentence as sufficient and the original labels did not; several arrive via `ESCALATED_CLAIM_NEEDS_DEMONSTRATION`. No unsupported QUALIFIED candidate on either set.
3. **Qualified recall is still 0 on the challenge set.** Each of the 7 reference-qualified candidates still has 1 to 4 mandatory requirements not MET (strict: 1,1,1,2,2,4,4; claim_mapped: 1,1,1,2,2,3,3). Eligibility accuracy is unchanged at 0.617 (D strict was 0.617). Dev qualified recall 0.316 (6/19) is back to what the strict deterministic pass reached before the dev-sentence-local rule, and below V1-B/C (1.0, which were fitted to dev).
4. **Where recall is still lost** (challenge, strict, 82 MET to UNKNOWN): **49 were never escalated** (no escalation condition fired, a gap in the relevance gate); 18 were escalated but the model's MET was rejected as `MODEL_MET_WITHOUT_DEMONSTRATED_EMPLOYMENT` (it cited the skills list or summary for a requirement needing demonstrated work); 4 `MODEL_MET_INVALID_CHRONOLOGY`; 2 unknown passage ids. Rejections across the four runs: 88 in total, all safe rejections (no accepted decision violated a structural check); 37 of them were NOT_MET attempts without explicit contradiction.
5. **Experience requirements got worse than V1.** `experience:MANDATORY` accuracy is 26/60 (strict) and 25/60 (claim_mapped) vs 37/60 for V1-B. Cause: V2 refuses to credit domain-specific years from total tenure (spec section 6) and capability-specific duration is rarely established by dated roles. Whether the labels or V2 are right here is the "requirement interpretation" question, flagged for the next slice.
6. **Cost and latency vs V1** (challenge): 52 to 56 calls vs V1-B's 36 and V1-A's 120; $0.038 to $0.044 vs $0.020 and $0.120; median latency 3.7 to 4.1 s vs 2.5 s and 11.2 s. Dev: 77 to 83 calls vs 62 and 140; $0.039 to $0.042 vs $0.030 and $0.152. The dry-run estimate ($0.22) was about 35% high.

Open decisions (no tuning performed, awaiting review): `strict` vs `claim_mapped` as the default familiarity convention; whether to widen escalation (49 never-escalated misses) and how that trades against unsupported MET; whether total-tenure may satisfy domain-years requirements; and whether to resolve the label-convention questions in section 7 before choosing a final configuration.
Raw outputs: `outputs/slice72/v2_{dev,challenge}_semantic_{strict,claim_mapped}[_predictions].json`, `outputs/slice72/semantic_runs.log`.

## 13. Final correction, runtime integration and last diagnostic (assessment-v2.1)

Approved decisions implemented, with no threshold iteration after the first run of the corrected code:

* **Requirement-dependent evidence.** A skills listing satisfies a *basic skill* requirement (no production, ownership, operation, hands-on, duration or recency) or anything declared `evidence_expectation="claim"`; `"demonstrated"` turns it off; it never satisfies stronger depth or duration. The `strict` / `claim_mapped` harness variants are retired (v2.1 behaves as `claim_mapped`).
* **Experience.** Total tenure never satisfies a domain or technology duration. A dated role counts only when the capability is central to it (named in its title or evidenced in at least two of its sentences); a stated `since <date>` narrows the start; overlaps are unioned; contradictory, invalid or missing dates exclude the role; otherwise UNKNOWN (`CAPABILITY_USE_PERIOD_UNCERTAIN`). The adjudicator's duration claims are recomputed with the same rule.
* **Escalation widened.** An unresolved requirement now escalates on any plausible relevance: lexical overlap with the requirement's own terms in employment, skills or summary, or employment-passage similarity of at least 0.30 for mandatory (0.40 for preferred) requirements. Retrieval also attaches up to 3 adjacent sentences of the best employment passages and keeps negated passages. Still one batched call per candidate (at most 8 requirements per call); nothing escalates when there is no lexical or semantic relevance. Existing call, token, cost, candidate and deadline limits apply unchanged.
* **Validation** is still structural (exact passage ids, chronology, recency, exclusions, negation, explicit non-production, duration arithmetic, lexical or semantic tie to the cited text). Exact citation validity and sufficiency are now reported separately: validity (always 1.0) and the share of model proposals that survived sufficiency checks.
* **Annotation policy** frozen in `evaluation/annotation_policy_v2.md` (convention differences from earlier label sets are tabulated there; no earlier label was changed).

### Runtime integration

* `RecruitingAgent(assessment_engine="v2")` is the default; `TALENTSCOUT_ASSESSMENT_ENGINE=v1` selects the frozen historical baseline. A live model gives **semantic** mode; no model gives an explicit **deterministic** mode. There is no silent substitution: strict live jobs still raise on provider failure, a non-strict permanent provider error still records `deterministic_fallback` in the interpretation trace, and the assessment trace records the actual engine, mode, model id, algorithm/prompt/evidence-policy versions and config fingerprint plus per-batch stats (escalated, model-resolved, model failures, cache hits).
* V2 shares the worker-slot embedding cache, scorer, assessment cache and thread (`shared.reuse_count` preserved). Cache keys include the algorithm, prompt, decision-logic hash, thresholds, model id, requirement fingerprint and version.
* **Manifests.** Historical: `outputs/slice7/final_config_manifest.json` (unchanged). Current: `outputs/slice72/v2_runtime_manifest.json` (`python -m scripts.freeze_v2_config write|check`). The only V1-manifest file the runtime evolved is `agent/graph.py`; `freeze_final_config check` now accepts that single file only if the byte-identical archived V1 copy matches the historical hash **and** the live file matches the current manifest. Every other V1 file must still match exactly.
* **Verification.** The full suite exercises V2 as the default through the real LangGraph agent: brief interpretation, clarification, adaptive search, recruiter-preference reranking, requirement-change reassessment, execution budgets, trace generation, pooled resources, MCP retrieval and persistence, crash recovery (SIGKILL), restart. `tests/integration/test_v2_runtime_e2e.py` runs real uvicorn + MCP processes in deterministic V2 mode on two briefs: traces identify `engine v2`, `mode deterministic`, the config fingerprint and prompt version; the demanding brief yields 0 qualified and 24 provisional candidates and approval is refused with `nothing_to_approve` (nothing fabricated or persisted); the basic brief yields qualified candidates, which persist through the MCP save only after explicit approval. Two older integration tests pin `assessment_engine="v1"` because they assert V1's deterministic qualified outcomes on a demanding brief; they test recovery and resource reuse, not assessment. A live-model HTTP run was not made (the authorised $0.15 was for the diagnostic run); the live adjudicator path is exercised by the diagnostic through the same engine and provider.

### Final diagnostic (challenge set, one run, $0.0687 of the $0.15 authorised, 65 calls, 0 non-200 responses)

| Challenge set | Req. acc. | Macro F1 | Elig. acc. | Qualified P / R (7 ref. qualified) | Unsupported MET | Unsupported qualified | Calls | Cost | Median / P95 latency per pair |
|---|---|---|---|---|---|---|---|---|---|
| V1 A LLM-only | 0.700 | 0.662 | 0.667 | 1.0 / 0.143 | 30/134 | 0/1 | 120 | $0.120 | 11.2 s / 13.6 s |
| V1 B improved | 0.689 | 0.581 | 0.583 | n/a / 0 | 29/126 | 0/0 | 36 | $0.020 | 2.5 s / 5.2 s |
| V1 C deterministic | 0.687 | 0.579 | 0.583 | n/a / 0 | 27/122 | 0/0 | 0 | $0 | 29 ms |
| V2.0 D deterministic (strict / claim_mapped) | 0.641 / 0.676 | 0.523 / 0.571 | 0.617 | n/a / 0 | 0/50, 5/79 | 0/0 | 0 | $0 | 20 ms |
| V2.0 E semantic (strict / claim_mapped) | 0.761 / 0.781 | 0.658 / 0.677 | 0.617 | n/a / 0 | 12/138, 16/157 | 0/0 | 56 / 52 | $0.044 / $0.038 | 4.1 s / 3.7 s |
| **V2.1 final, semantic** | **0.809** | **0.714** | **0.633** | n/a / **0** | **19/176 (10.8%)** | **0/0** | 65 | $0.0687 | 7.4 s / 11.0 s |

Details of the final run: per-status MET P/R 0.89/0.75, NOT_MET 0.94/0.33, UNKNOWN 0.76/0.93; PROVISIONAL accuracy 1.0; 69,029 input and 25,708 output tokens; exact evidence validity 1.0; mandatory MET without evidence 0.

* **False UNKNOWN fell** from 82 (V2.0 strict semantic) to **51** reference-MET rows. Reference MET rows never escalated fell from 49 to **21**; 30 were escalated and still unresolved. 289 of 540 requirements escalated (53%); the model resolved 99 and 59 of its proposals were rejected by the sufficiency checks (acceptance 63%; 30 were NOT_MET attempts without explicit contradiction; 7 were malformed responses, which are retried once and not cached).
* **Unsupported MET rose to 19/176 (10.8%)**, the cost of widening. Ambiguity of those 19: 6 none, 9 low, 4 high. At least four are the approved basic-skill convention meeting a labeller who left a listed skill UNKNOWN (`Python`, `nDCG`, `Red Teaming`). One is a real defect: a cited weak proof-of-concept sentence (`Prototyped a settlement event pipeline ... in our staging sandbox`) was accepted for a production requirement, because the adjudication validator rejects only *explicit* non-production wording, while the deterministic policy already treats weak proof-of-concept wording as insufficient. This is recorded, not fixed here, because the configuration is frozen and measured.
* **No unsupported qualified candidate**, but **qualified recall is still 0.** Each of the 7 reference-qualified candidates is now missing 1 mandatory requirement (five of them), 2 or 3 (one each), against 1 to 4 before, so five are one requirement short of qualifying. Eligibility accuracy 0.633 (7 qualified candidates predicted PROVISIONAL; 15 of 30 excluded candidates predicted PROVISIONAL; 15 correctly excluded).
* **Experience requirements regressed again** to 23/60 (V1 B 37/60), the deliberate cost of refusing total-tenure substitution (labels credit it for some rows); mandatory skill 133/168, mandatory context 88/108, location 58/60, preferred 135/144.
* **Cost and latency:** 65 calls, $0.0687 (3.4 times V1-B, 0.57 times V1-A), median 7.4 s per pair (about 3 times V1-B, 0.66 times V1-A). The dry-run estimate was $0.087; actual was 21% lower.

Reading: the corrected semantic V2 is the most accurate configuration on the challenge set (0.81 against 0.69 to 0.70 for V1; MET recall 0.75 against 0.50), keeps unsupported MET at roughly half of V1's rate, and fabricates no qualified candidate. It still cannot clear a candidate through every mandatory requirement, so on this data the qualified shortlist stays empty and candidates remain PROVISIONAL with evidence: safe, but not yet useful for ranking-by-qualification. This is development data (the challenge set has now guided three rounds of changes), so none of it is held-out evidence.

### Remaining limitations

1. Qualified recall 0 on the challenge set; the next gains are the 51 remaining false UNKNOWN rows (30 escalated-unresolved, 21 never escalated) and mandatory experience requirements.
2. The adjudication validator accepts weak proof-of-concept evidence for production requirements (one confirmed instance); the fix is to apply the deterministic weak-non-production check to cited text.
3. Seven malformed model responses (retried once) mean some candidates are recomputed on every run until the model answers cleanly; they are recorded as failures and not cached.
4. Median latency 7.4 s per candidate batch is acceptable for one job but not for large pools without a higher global model concurrency than the current serialised pool assessment (V1 also serialises when a model is present).
5. All labels are AI judgements; the experience and terse-bullet conventions differ across label sets (see `evaluation/annotation_policy_v2.md`).
6. No live-model HTTP end-to-end job was run.

### Fresh-validation cost estimate (Slice 7.3, not run)

Predictions on about 150 new pairs (8 briefs): V1-A about $0.30, V1-B about $0.05, V2 semantic about $0.17 (scaling this run's $0.0011 per pair and V1's measured per-pair costs), total about **$0.55** plus a $0.10 margin; deterministic configurations are free. Annotation is done by separate subagents and has no provider cost. Recommended approval cap: $0.70 for the whole fresh validation.

Raw outputs: `outputs/slice72/v2_challenge_semantic_default*.json`; the frozen runtime manifest: `outputs/slice72/v2_runtime_manifest.json`.
