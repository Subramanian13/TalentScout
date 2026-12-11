# Independent challenge benchmark: annotation package

Contents: `profiles.json` (50 synthetic candidates), `briefs.json` (5 briefs, each with atomic `requirements`),
`pairs.json` (60 brief-candidate pairs), `annotation_template.jsonl` (540 rows to fill, one per pair x requirement),
`rubric.md`, `annotation_schema.json`, `evaluation_date.txt` (2026-12-09), `MANIFEST.json` (checksums).

Instructions: fill every row of the template following `rubric.md` and `annotation_schema.json`, using only these files.
Return a completed JSON Lines file (same order, same ids). Check it with
`python scripts/challenge_package.py validate-annotations <file>` (a structural and verbatim-evidence check only; it
does not judge correctness). Do not consult any assessment system, predictions, earlier labels or scoring code.
Say honestly who annotated (`HUMAN` or `INDEPENDENT_AI`); eligibility is derived afterwards, not annotated.
