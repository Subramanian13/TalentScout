# Annotation package

Contents: `profiles.json` (synthetic candidates), `briefs.json` (8 briefs, each with atomic `requirements`), `pairs.json`
(brief-candidate pairs), `annotation_template.jsonl` (one row per pair x requirement), `rubric.md`, `annotation_schema.json`,
`evaluation_date.txt`, `MANIFEST.json` (checksums).

Instructions: fill the assigned rows following `rubric.md` and `annotation_schema.json`, using only these files. Return a completed
JSON Lines file (same order, same ids). Do not consult any assessment system, predictions, earlier labels or scoring code. Say
honestly who annotated (`INDEPENDENT_AI` or `HUMAN`); eligibility is derived afterwards, not annotated.
