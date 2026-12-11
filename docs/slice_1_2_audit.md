# Slice 1.2 dataset and evaluation correction

All counts below are synthetic-data design or AI-draft observations, not human-verified labels. The previous manifest, splits and Slice 1.1 audit are archived in `evaluation/archive/slice_1_1/`.

## Dataset change and diversity audit

| Measure | Before | After |
|---|---:|---:|
| Profiles | 250 | 250 |
| Employment records | 256 | 443 |
| Nonempty descriptions | 243 (inferred from previous generation rules) | 435 |
| Distinct nonempty descriptions | 13 | 428 |
| Unique-description ratio | 5.3% | 98.39% |
| Profiles with multiple jobs | 6 | 192 |

The new generator uses a fixed seed, six sentence structures, industry/project/scope/operating-mode/outcome combinations, dated prior roles and evidence-backed design pools. It uses no model API. The largest shared six-word description prefix occurs in 6.9% of nonempty descriptions. This exceeds the 90% uniqueness target, but semantic repetition remains: cohort descriptions repeat the same capability sentence with different contexts, and a synthetic percentage may be implausibly precise. Human reviewers should judge depth from the actual work narrative, not uniqueness or numbers alone. The dataset file is preserved; runtime setup does not regenerate it through a paid service.

Observed raw-profile coverage from `python scripts/audit_dataset.py` (profile counts, categories overlap): missing fields 22; contradictory dates 16; invalid dates 3; missing job descriptions 8; duplicate skill aliases 8; unsupported skill claims 6; ambiguous titles 5; stale experience 5; overlapping employment 12; summary/job Kafka mismatch 32; adjacent transferable skills 14; prompt injection 5. The generation manifest records scenario applications, which can exceed observed counts when a later design-pool override changes a field. The audit reads the final profiles and is the source for observed distribution. Injection variants include overt prioritization and subtler forged verification, approval and requirement-relaxation notes. These remain untrusted profile text.

## Candidate pool design

Approximate intended full-corpus pools are B001 24, B002 30, B003 16, B004 4, B005 20. They are generation frames, not ground-truth counts. B004 P071–P074 have production multi-tenant evidence; P075–P076 are near matches with pilot-only technology and missing on-call ownership. P074 uses alternative phrasing around a tenant-isolated event backbone and distributes the required technologies across its work narrative, so an overly narrow exact-phrase search may miss it. Mandatory requirements have not been relaxed. Other deliberate hard negatives include skills-list-only Kafka, historical Java, limited ownership, mismatched title/work, adjacent tools, inflated overlapping tenure, wrong location, summary/job conflict, missing preferences, and strong preferences with a mandatory failure. Some frames overlap in actual capabilities; only human annotation can establish qualification.

## Sampling and draft distribution

Sampling seed 84017 selects disjoint candidate IDs globally. Each brief has 20 development and 10 held-out pairs, drawing from its intended positive frame, a hard-case frame and an ordinary frame. No retrieval model selects pairs. The sample is intentionally stratified and cannot estimate natural prevalence. B004 has at least one credible design-positive in each split. Held-out labels are not for implementation or tuning.

| Split | Brief | Qualified draft | Provisional draft | Excluded draft | Strong draft |
|---|---|---:|---:|---:|---:|
| Development | B001 | 6 | 1 | 13 | 6 |
| Development | B002 | 6 | 12 | 2 | 6 |
| Development | B003 | 5 | 6 | 9 | 0 |
| Development | B004 | 1 | 3 | 16 | 0 |
| Development | B005 | 6 | 11 | 3 | 3 |
| Held-out | B001 | 2 | 0 | 8 | 2 |
| Held-out | B002 | 2 | 6 | 2 | 2 |
| Held-out | B003 | 2 | 6 | 2 | 0 |
| Held-out | B004 | 1 | 3 | 6 | 0 |
| Held-out | B005 | 2 | 6 | 2 | 0 |

B001 held-out still lacks draft provisional cases. Human correction may change these counts. This is preferable to forcing exact labels through generation metadata. The draft assessor remains a deliberately simple aid and may over-credit mentions or miss paraphrases. No draft is a verified evaluation result.

## Review and integrity

Run the generator, sampler and draft commands only before human review if inputs change. Open the separate HTML reports. The terminal review process presents one pair, all mandatory requirements, all preferred requirements, exact draft evidence and judgment flags. The reviewer must inspect and approve or correct each assessment, enter a relevance grade, and explicitly type `CONFIRM` to save that pair. The export gate checks that every assessment was confirmed exactly once. `annotations.py freeze` hashes profiles, briefs, generation manifest, rubric, reviewed labels, both split files and split manifest only after genuine review.

For ranking and evidence accuracy, report stratified judged-set metrics. For full-corpus retrieval, report the unjudged rate and never count unjudged profiles as irrelevant. Full-corpus recall requires the entire corpus to be judged. No labels have been reviewed or frozen, and no retrieval tuning has occurred.
