# AI-adjudicated evaluation freeze

The imported ZIP contained 740 development and 370 held-out requirement rows, matching all 150 current split pairs and requirement IDs. Its own scope stated that semantic judgment remained pending. All 1,110 imported primary evidence spans validated against the current profiles. The ZIP did not contain original dataset or rubric checksums, so its origin cannot be authenticated beyond structural and source-span compatibility. Imported rows were retained as provenance, then the AI adjudication recomputed statuses from raw profile work and the rubric.

The adjudication evaluated dated employment, production ownership, direct customer collaboration, skill depth, pilot-only work, summary/tenure conflicts, missing and contradictory dates, and Scala/Pulsar transferability. It did not treat a skills list as proof of production work. Known city failures and explicit all-role denials are NOT_MET; missing or conflicting evidence is UNKNOWN. Candidate eligibility follows mandatory status; relevance 3 requires all mandatory MET, an evidenced preference and owned work. These are AI judgments and may still contain semantic errors.

| Split | Brief | Qualified | Provisional | Excluded | Strongly qualified |
|---|---|---:|---:|---:|---:|
| Development | B001 | 1 | 8 | 11 | 1 |
| Development | B002 | 5 | 14 | 1 | 5 |
| Development | B003 | 5 | 9 | 6 | 0 |
| Development | B004 | 2 | 11 | 7 | 0 |
| Development | B005 | 6 | 11 | 3 | 3 |
| Held-out | B001 | 0 | 2 | 8 | 0 |
| Held-out | B002 | 2 | 6 | 2 | 2 |
| Held-out | B003 | 2 | 8 | 0 | 0 |
| Held-out | B004 | 1 | 3 | 6 | 0 |
| Held-out | B005 | 2 | 6 | 2 | 0 |

Compared with the imported audit, 67 development and 35 held-out requirement statuses changed. Pair-level eligibility changed on 155 development rows and 60 held-out rows; relevance changed on 189 development rows and 60 held-out rows. All 1,110 final rows and 602 exact evidence references validated against the original profile fields and raw job dates. These counts are validation results, not human agreement or measured model accuracy.

## Separate freeze and held-out isolation

`python -m scripts.freeze_ai_adjudicated freeze` validates complete split and requirement coverage, eligibility, relevance, provenance and exact evidence. It records SHA-256 checksums for profiles, briefs, generation manifest, rubric, split files and methodology manifest, development labels, and the sealed held-out bundle in `evaluation/ai_freeze.json`. The existing `scripts/annotations.py freeze` remains a separate human-reviewed gate and is unchanged. AI labels never use `HUMAN_REVIEWED` or a reviewer identity.

The held-out AI labels, held-out drafts/reports, imported held-out audit, and both source ZIPs containing held-out material are encrypted into `evaluation/sealed/held_out.fernet`; plaintext copies are removed from the repository after round-trip verification. The decryption key is stored at `/private/tmp/talentscout_ai_heldout.key` with mode 0600, outside the repository. Do not mount or copy that key into an implementation or tuning process. `python -m scripts.freeze_ai_adjudicated verify` checks public checksums, ciphertext integrity and absence of plaintext held-out files without opening the labels. This is a local access barrier, not a security guarantee against a process that can read the external key or conversation aggregates. Back up the key securely if later held-out evaluation is required; temporary storage may be cleared by the host.

## Hand-labelling deviation and limitations

HireSense requires hand-labelled data before tuning. AI-adjudicated labels do **not** meet that requirement. No human reviewed these rows, and no human verification is claimed. The appropriate next gate is genuine independent human review and adjudication under the existing human-review workflow. The current stratified set also cannot establish full-corpus recall; unjudged candidates must not be treated as irrelevant. The B001 held-out set has no AI-qualified positives, limiting its ranking assessment. Do not tune against held-out outcomes, and do not run the one-time adjudication script during implementation.

## Label recovery (Slice 7)
The external key `/private/tmp/talentscout_ai_heldout.key` was lost with temporary storage. The owner recovered the exact original held-out labels by replaying the original adjudication code; the recovered `held_out.jsonl` was verified against the original frozen member checksum in `evaluation/ai_freeze.json` (SHA-256 `06118f70a2cb24a63c636b9c75b5223df19b6b7fdfcd03296719315e2e1e797c`). `evaluation/ai_freeze.json` and `evaluation/sealed/held_out.fernet` were left unchanged. An encrypted backup with a new key was created outside the repository and temporary directories (see `outputs/slice7/held_out_label_backup.json`, which records paths and checksums but no key). The labels remain AI_ADJUDICATED, not human reviewed.
