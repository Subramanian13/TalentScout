# Slice 1.1 audit

## Architecture gaps and resolution

The original contracts had bounded top-k and cursor fields, profile/index versions, session expected-version save and idempotent shortlist save. Added batch profile reads, versioned deletion and index update/delete/freshness hooks, deadline and cancellation fields, retryable/permanent/version-conflict errors, and separate search, assessment, model, concurrency and memory limits. No adapter or distributed service was implemented.

## Dataset quality

The 250-profile JSON has 256 jobs, 13 distinct nonempty job descriptions, 10 titles and seven named cities plus missing city. It contains missing fields, contradictory and malformed dates, unsupported skills claims, adjacent technology, summary/job mismatch and six prompt-injection cases. Keyword presence alone cannot establish depth or recency, and skills lists sometimes lack job support. The hard-to-fill pool includes P198 as a nominal full match and P199/P200 as near matches, but none appears in the existing 30 B004 samples. The injection text is an overt instruction in a summary; it tests trust boundaries but is less subtle than realistic résumé-borne instructions.

The principal weakness is repetitive employment prose: 13 unique descriptions for 256 jobs do not support a robust diversity claim. Many profiles have only one job despite long reported experience. The current split is also poor for positive-case ranking evaluation. We did not change data or silently rebalance the split; any future dataset revision must regenerate the manifest, drafts and split checksums before review. Generation metadata is only in the manifest and generator; the draft tool reads raw profiles, briefs and split IDs, not the manifest or scenario tags.

## Draft distribution

Counts are pair-level and based on fallible AI drafts, not verified labels. `Missing`, `contradictory`, `transferable`, and `adversarial` mean at least one assessment in the pair carried that flag.

| Split | Brief | Pairs | Qualified | Provisional | Excluded | Strong | Missing | Contradictory | Transferable | Adversarial |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Dev | B001 | 20 | 0 | 2 | 18 | 0 | 20 | 1 | 0 | 0 |
| Dev | B002 | 20 | 2 | 15 | 3 | 2 | 20 | 2 | 1 | 0 |
| Dev | B003 | 20 | 0 | 14 | 6 | 0 | 20 | 2 | 1 | 0 |
| Dev | B004 | 20 | 0 | 3 | 17 | 0 | 20 | 3 | 1 | 0 |
| Dev | B005 | 20 | 0 | 20 | 0 | 0 | 20 | 1 | 2 | 0 |
| Held | B001 | 10 | 0 | 0 | 10 | 0 | 10 | 1 | 0 | 0 |
| Held | B002 | 10 | 0 | 7 | 3 | 0 | 10 | 3 | 0 | 1 |
| Held | B003 | 10 | 0 | 6 | 4 | 0 | 10 | 0 | 1 | 0 |
| Held | B004 | 10 | 0 | 1 | 9 | 0 | 10 | 0 | 0 | 0 |
| Held | B005 | 10 | 0 | 10 | 0 | 0 | 10 | 1 | 1 | 0 |

B001, B003, B004 and B005 have no draft qualified examples; B002 has only two in development. Human reviewers may overturn these drafts. If the imbalance persists, create a *separate* challenge set with documented profile IDs, inclusion criteria and its own split/checksums. Do not replace the original 150 pairs or tune on held-out labels.

## Slice 1 verification mapping

| Scenario | Focused check |
|---|---|
| 1–2 count and unique IDs | `test_exact_profile_count_and_unique_ids` |
| 3 generation reproducibility | `test_seeded_generation_and_dataset_checksum` |
| 4 five categories | `test_five_brief_categories` |
| 5 optional fields | `test_optional_fields_and_required_id` |
| 6–7 invalid, contradictory and null dates | `test_bad_dates_preserved_and_flagged` |
| 8 messy cases | `test_messy_case_coverage_present` |
| 9 eligibility | `test_three_valued_mandatory_eligibility` |
| 10 exact evidence | `test_exact_evidence_and_review_span_validation` |
| 11 sampling reproducibility | `test_sampling_split_isolation_and_checksums` |
| 12 pair isolation | `test_sampling_split_isolation_and_checksums` |
| 13 profile leakage | `test_sampling_split_isolation_and_checksums` |
| 14 dataset and split checksums | `test_seeded_generation_and_dataset_checksum`; `test_sampling_split_isolation_and_checksums` |
| 15 secret handling | `test_secret_excluded_from_repr_and_dump` |
| Additional freeze gate | `test_freeze_rejects_unreviewed_labels` |
| Additional ports/budgets | `test_separate_budgets_and_contracts` |

Tests are structure and invariant checks, not semantic validation of the draft assessments. Human review remains necessary.
