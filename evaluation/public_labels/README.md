# Published reference labels

Synthetic data only. These are the exact plaintext labels that were frozen (encrypted) before any evaluation, exported without change.
**They are AI-generated annotations, not human ground truth.** Each file's SHA-256 equals the checksum recorded in the original freeze record
(listed below), and `python -m scripts.reproduce_scores` re-checks that on every run.

| File | Rows | Dataset | Annotation provenance | Frozen checksum recorded in |
|---|---|---|---|---|
| `original_development.jsonl` | 740 | original development split (100 pairs) | `AI_ADJUDICATED`, review status `AI_ADJUDICATED` (AI drafts adjudicated by AI; **no human review**) | `evaluation/ai_freeze.json` (`public_sha256`) |
| `original_held_out.jsonl` | 370 | original held-out split (50 pairs) | same as above. The original key was lost with temporary storage; the owner recovered the exact labels by replaying the original adjudication code, and the SHA-256 equals the original sealed member (see `docs/ai_adjudication.md`) | `evaluation/ai_freeze.json` (`sealed_member_sha256`) |
| `challenge.jsonl` | 540 | Slice 7.1 challenge set | `INDEPENDENT_AI` (five independent AI annotators) | `evaluation/challenge/FREEZE.json` |
| `validation.jsonl` | 1,482 | Slice 7.3 validation set | `INDEPENDENT_AI`: 523 rows confirmed by a second annotator, 936 primary only, 23 adjudicated | `evaluation/validation/FREEZE.json` |
| `validation2.jsonl` | 1,444 | independent validation2 set used for the final V2.3 evaluation (152 pairs, 8 briefs) | `INDEPENDENT_AI`: 508 confirmed by a second annotator, 912 primary only, 24 adjudicated | `evaluation/validation2/FREEZE.json` |

Row format: one JSON object per requirement per candidate-brief pair (status MET / NOT_MET / UNKNOWN, eligibility, evidence, rationale, annotator id). The later sets
carry `annotator_id`, `annotator_type` and `label_source`; agreement statistics are in `submission/outputs/evaluation/v2_3_independent/annotation_agreement.json`.
Independence limits: the annotators are AI models; agreement between AI annotators does not establish correctness, and no human reviewed these labels.

`CHECKSUMS.json` lists each file's SHA-256 and row count. The private encryption keys and backups used to export these files are not part of the repository.
