# V1 assessment archive (Slice 7 / 7.1)

Read-only snapshot of the frozen V1 assessment implementation (`assessment-v4`, prompt `candidate-evidence-v3`)
and of the Slice 7 and 7.1 result artifacts, taken at the start of Slice 7.2.

The live V1 source files are still in `src/talentscout/assessment/` and still verified by
`python -m scripts.freeze_final_config check`; this copy exists as a second tamper-evident record
(`SHA256SUMS.json`). V1 still contains the documented brief-ID branches (`rules.py`); they are deliberately
left unmodified because V1 is the historical baseline. V2 (`src/talentscout/assessment_v2/`) has none.
Encrypted label files are not copied here (they stay in `evaluation/sealed/` and `evaluation/challenge/sealed/`).
