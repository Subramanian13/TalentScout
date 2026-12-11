# TalentScout Slice 1

Architecture, typed domain contracts, synthetic data and evaluation preparation. No HTTP API, agent, retrieval engine, MCP server or deployment is implemented in this slice.

Requires Python 3.11+. Commands from repository root:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
python scripts/generate_data.py
python scripts/annotations.py prepare
python scripts/annotations.py review
python scripts/annotations.py freeze  # only after actual human review
python -m pytest -q
python -m ruff check .
```

Configure `.env` from `.env.example` when a later slice needs a model. Never commit credentials. Slice 1 installs only Pydantic, Pydantic Settings, Pytest and Ruff. Planned later dependencies: FastAPI, SQLAlchemy, Alembic, LangGraph, official Python MCP SDK, OpenAI-compatible client, BM25 implementation, Sentence Transformers and NumPy. Annotation review and freeze remain a human gate before Slice 2.

Slice 1.1 review: `python scripts/draft_annotations.py build`, `python scripts/draft_annotations.py audit`, then open `evaluation/annotation/development_review.html` and `held_out_review.html`. Use `python scripts/review_annotations.py review --split development --reviewer YOUR_ID` and the analogous held-out command. Export only after genuine per-requirement review with `python scripts/review_annotations.py export`.

Slice 1.2 regenerated the synthetic dataset and stratified samples before human review. Previous manifests and sampling audit are in `evaluation/archive/slice_1_1/`. Review now saves one confirmed pair at a time; it never auto-approves assessments. See `evaluation/README.md` for the two evaluation perspectives and held-out restrictions.

AI-adjudicated labels are frozen separately in `evaluation/ai_freeze.json`; verify with `python -m scripts.freeze_ai_adjudicated verify`. This does not satisfy the HireSense hand-labelling requirement. Held-out labels are sealed outside the tuning workspace; see `docs/ai_adjudication.md`.

## Slice 2 retrieval

Install retrieval dependencies with `python -m pip install -e '.[dev,retrieval]'`. The public `sentence-transformers/all-MiniLM-L6-v2` model is pinned to revision `1110a243fdf4706b3f48f1d95db1a4f5529b4d41` and downloads once from Hugging Face (about 90 MB of weights); subsequent runs can use `HF_HUB_OFFLINE=1`. No paid API is used.

```sh
python -m scripts.freeze_ai_adjudicated verify
python -m scripts.retrieval_index build --index outputs/retrieval_index --cache outputs/embedding_cache
python -m scripts.retrieval_index inspect --index outputs/retrieval_index
python -m scripts.retrieval_index validate --index outputs/retrieval_index
python -m scripts.retrieval_index search --query 'Java Kafka distributed systems' --strategy hybrid --top-k 10
python -m scripts.evaluate_retrieval --repeats 5
python -m scripts.benchmarks.vector_scaling --sizes 250 10000 100000 --requests 100
python -m scripts.benchmarks.text_embedding --size 10000
python -m scripts.benchmarks.incremental
python -m pytest -q && python -m ruff check .
```

The development evaluator reads only `evaluation/labels/ai_adjudicated/development.jsonl`. Keep `/private/tmp/talentscout_ai_heldout.key` outside the repository and any implementation/tuning process. Preserve a secure external copy before the host clears temporary files; do not print or check in the key. See `docs/retrieval.md` for index behavior and measured limits. The AI labels remain a documented deviation from HireSense's hand-labelling requirement.
# Slice 3 assessment

The evidence-first assessment engine, deterministic development evaluation and optional same-model LLM baseline are documented in [docs/assessment.md](../assessment.md). Run `PYTHONPATH=.:src .venv/bin/python -m scripts.evaluate_assessment` for frozen development labels only. Live comparison requires configured `LLM_BASE_URL`, `LLM_MODEL` and `LLM_API_KEY` and the `--live` flag. No held-out labels are opened by the runner.

# Slice 4 adaptive agent and MCP

The LangGraph agent, MCP stdio tools/client, deterministic demonstration traces and bounded live OpenAI run are documented in [docs/agent_mcp.md](../agent_mcp.md). Run `PYTHONPATH=.:src .venv/bin/python -m scripts.demo_mcp` for tool discovery, search/read and approval rejection. Run `PYTHONPATH=.:src .venv/bin/python -m scripts.run_agent --brief-id B004 --mode deterministic` for a local adaptive trace. The live path reads `LLM_API_KEY` from the ignored TalentScout `.env`; `outputs/agent_B001_live.json` records the synthetic-data run.


# Slice 5 persistent API

FastAPI + SQLAlchemy + Alembic backend with durable executions, checkpoints, recruiter approval and the approval-gated MCP save. Docs: [docs/api.md](../api.md), [docs/persistence.md](../persistence.md), [docs/execution.md](../execution.md), [docs/openapi.json](../openapi.json).

```sh
UV_CACHE_DIR=.uv-cache uv pip install --python .venv/bin/python -e '.[dev,retrieval,agent,server]'
export TALENTSCOUT_RECRUITER_TOKENS='{"change-me-long-random-token":"alice@example.com"}'
export TALENTSCOUT_DATABASE_URL=sqlite:///outputs/talentscout.db   # migrations run at start-up
HF_HUB_OFFLINE=1 PYTHONPATH=src .venv/bin/python -m uvicorn talentscout.api.main:app_factory --factory --port 8000
# docs: http://127.0.0.1:8000/docs      manual migration: PYTHONPATH=src .venv/bin/alembic upgrade head
PYTHONPATH=.:src .venv/bin/python -m scripts.demo_slice5            # crash + restart + approval + MCP save
PYTHONPATH=.:src .venv/bin/python -m scripts.demo_slice5_feedback   # feedback + requirement-change approval
PYTHONPATH=.:src .venv/bin/python -m pytest -q                      # 104 tests (incl. slow real-process test)
PYTHONPATH=.:src .venv/bin/python -m pytest -q -m "not slow"        # skips the real-process restart test
.venv/bin/ruff check src scripts tests
PYTHONPATH=.:src .venv/bin/python -m scripts.freeze_ai_adjudicated verify
```

Demos and tests use the deterministic agent (no LLM calls). Authentication is a prototype bearer-token map, not production-grade. The model key stays in the ignored `.env` (`LLM_API_KEY`).

## Slice 6: reliability, concurrency, scalability
```sh
PYTHONPATH=.:src .venv/bin/python -m talentscout.cli check-config            # never prints credentials
PYTHONPATH=.:src .venv/bin/python -m talentscout.cli check-provider          # one tiny live request, no profile data
PYTHONPATH=.:src .venv/bin/python -m talentscout.cli maintenance [--apply]   # dry run by default
PYTHONPATH=.:src .venv/bin/python -m scripts.benchmarks.slice6_workload --label after   # add --no-reuse for per-job
PYTHONPATH=.:src HF_HUB_OFFLINE=1 .venv/bin/python -m scripts.loadtest_http --out outputs/slice6/loadtest.json
PYTHONPATH=.:src .venv/bin/python -m scripts.demo_slice6_preferences
```
See `docs/resources.md`, `docs/retention.md`, `docs/scalability.md`, `docs/execution.md`. Credentials come only from this repo's `.env` (see `.env.example`). Load tests are separate from the normal suite.

## Slice 7.2: generic V2 assessment (default runtime engine; diagnostic evidence only)

`assessment_v2` is now the default engine in the LangGraph agent: semantic when a live model is configured, an explicitly identified deterministic mode otherwise, never a silent substitution; V1 remains selectable (`TALENTSCOUT_ASSESSMENT_ENGINE=v1`) and verifiable through the historical manifest and `archive/v1_assessment/`. Frozen current configuration: `outputs/slice72/v2_runtime_manifest.json`. On the challenge set (development data, not held-out) the final semantic run scored 0.81 requirement accuracy (V1 0.69 to 0.70) with 10.8% unsupported MET (V1 22 to 23%), no unsupported qualified candidate, and still 0 qualified recall. Annotation policy v2: `evaluation/annotation_policy_v2.md`. See `docs/assessment_generalization_v2.md`.

## Slice 7.1: independent challenge benchmark (reported separately)

A new 50-profile / 5-brief / 60-pair benchmark was labelled by independent AI annotators (INDEPENDENT_AI, not human) and frozen before any prediction. The unchanged configs scored requirement accuracy 0.700 (LLM-only), 0.689 (improved) and 0.687 (deterministic), versus 0.995/0.997 on the original held-out set. Errors are mostly over-conservative UNKNOWN; no unsupported MET. Details: `docs/generalization_audit.md`.

## Slice 7: final evaluation
Report: `docs/evaluation_report.md`; artifacts: `outputs/slice7/`. Paid live runs are separate from the normal test suite (`pytest` needs no credentials). Held-out scoring uses the original frozen labels (recovered by replaying the original adjudication code and verified against the original SHA-256) from an encrypted backup outside the repository: `python -m scripts.score_held_out_recovered` (no model calls; aggregate metrics only). Reproduction commands are at the end of the report.

## Slice 7.4: V2.3 qualified-recall correction

Domain-duration, location and batched-citation corrections, plus bounded qualification verification (`docs/v2_3_qualified_recall_report.md`). On a fresh independent AI-annotated set
(152 pairs, qualification-enriched) V2.3 correctly qualified 37 of 63 reference-qualified candidates (precision 0.79, 10 unsupported); a post-hoc location fix gives 42/63. Not human ground truth.

## Slice 7.3: final independent validation (V2.2)

V2.2 (narrow fix: non-production environments cannot establish production evidence) is the default engine; frozen in `outputs/slice73/v2_2_runtime_manifest.json`. On a fresh AI-annotated set (152 pairs, 8 briefs; kappa 0.905, not human ground truth) V2.2 semantic scored 0.841 requirement accuracy (V1 improved 0.784, LLM-only 0.794) but recovered 0 of 14 reference-qualified candidates and had 21% unsupported MET. See `docs/final_validation_report.md`.
