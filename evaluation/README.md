> **Publication note.** The labels described below as sealed are now also published as plaintext in `evaluation/public_labels/` (see its README), verified against the original frozen checksums. The sealed files remain as historical copies. Text below describes the state during development.

# AI freeze active

The AI-adjudicated dataset is frozen in `evaluation/ai_freeze.json`. Do not rerun generation, sampling, draft preparation or adjudication during implementation or tuning. Held-out labels and source artifacts are encrypted in `evaluation/sealed/held_out.fernet`; the key is outside this repository. See `docs/ai_adjudication.md`. The human-review gate remains separate and has not been satisfied.

# Evaluation preparation

`python scripts/annotations.py prepare` creates 150 unlabelled pairs: 100 development and 50 held-out. Sampling uses seeded profile IDs, never retrieval results. Profiles are disjoint between splits and each brief has 30 pairs. The Slice 1.2 sampler uses a documented stratified frame; reviewers must verify actual relevance from profile evidence.

Copy `evaluation/annotation/template.jsonl` to `evaluation/labels/reviewed.jsonl` and enter one row per atomic requirement per pair. `python scripts/annotations.py review` checks shape; `freeze` records checksums only after human review. The tool cannot authenticate a reviewer, verify completeness or validate every cited span automatically. Held-out labels must stay inaccessible during tuning.

Metrics: judged-pool Recall@K, Precision@K, coverage and unjudged rate; NDCG@5, Precision@5 and qualified count; classification, assessment, attribution, exact evidence, mandatory violation and provisional accuracy; calls, tokens, estimated cost, assessments, median and P95 latency; search latency by size, concurrent throughput, P95/P99, queue wait, cache hit and memory. Partially labelled pools cannot establish full-corpus recall.

Future baseline: fixed lexical top-k plus deterministic requirements. Improved: adaptive hybrid bounded retrieval and selective evidence assessment. Compare on identical briefs, profile snapshot, model configuration, budgets, judging pool and hardware conditions. Report uncertainty and unjudged rates; do not report benchmarks until labels are reviewed and frozen.

## Slice 1.1 draft review

Run `python scripts/draft_annotations.py build` and `python scripts/draft_annotations.py audit`. Separate `development_review.html` and `held_out_review.html` show briefs, raw profiles, normalized requirements, highlighted draft evidence, flags and eligibility. Draft JSONL files have `AI_DRAFT` and `PENDING_REVIEW`; they are not labels. Open each local HTML file in a browser for inspection. To approve or correct each requirement without editing JSON, run `python scripts/review_annotations.py review --split development --reviewer YOUR_ID`, then separately for `held_out`. The terminal reviewer resumes from saved progress and validates cited spans. After every assessment and complete pair has been confirmed, `python scripts/review_annotations.py export` writes the existing `reviewed.jsonl` format. Then run `python scripts/annotations.py review`, manually audit provenance and evidence, and only then `freeze`. Keep held-out review separate and do not use its labels for implementation decisions.

The generated drafts are deliberately conservative and fallible. They use literal evidence cues and explicit rubric interpretation; they cannot establish production depth or resolve all contradictions. The initial split has few or no draft positives for most briefs. Preserve it, then create a separately named, reviewer-approved positive/near-match challenge set before tuning if human review confirms this imbalance.

## Slice 1.2 replacement and evaluation perspectives

The Slice 1.1 manifest, split files and audit are archived under `evaluation/archive/slice_1_1/`. No human-reviewed labels or freeze existed when the dataset and sample were replaced. The new sampler uses seeded design-pool, hard-case and ordinary frames, with global candidate disjointness and 20/10 pairs per brief. Frames guide sampling only; final labels must come from raw evidence and the rubric. This judged set is stratified and does not estimate natural candidate prevalence.

Use two separate views: (1) stratified judged-set ranking, evidence accuracy and difficult-case analysis; (2) full-corpus retrieval with the proportion of unjudged candidates explicitly reported. Treat unjudged candidates as unknown, never irrelevant. Full-corpus recall cannot be claimed until the entire corpus is judged. Freeze the dataset, rubric, sampling methodology and genuinely reviewed labels before tuning. Future implementation code must not read held-out labels; do not tune generation or retrieval against held-out outcomes after freeze.

The review CLI now presents one complete brief-profile pair at a time, mandatory then preferred requirements. The reviewer must inspect and approve or correct each assessment, assign a pair relevance grade, and type `CONFIRM` before the pair is saved. Export no longer asks for a second pass over relevance grades. Development and held-out progress files remain separate.
