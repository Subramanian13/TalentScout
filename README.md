# TalentScout — adaptive recruiting agent (HireSense assignment)

An agent that reads a hiring brief, asks for clarification when it must, searches a synthetic candidate corpus adaptively, assesses candidates
against each requirement **with exact evidence**, proposes a shortlist, and saves it **only after explicit human approval**.
Final runtime: **V2.3.1** (`assessment_v2` + bounded qualification verification, configurable). All data are synthetic.
Reference labels are **AI-generated annotations, not human ground truth**.

Where to start: [`submission/README.md`](submission/README.md) (the three deliverables) · [`submission/ENGINEERING_NOTE.md`](submission/ENGINEERING_NOTE.md) ·
[`docs/v2_3_qualified_recall_report.md`](docs/v2_3_qualified_recall_report.md) · slice-by-slice history: [`docs/history/README_slice_log.md`](docs/history/README_slice_log.md).

## Setup (about 10 minutes, no credentials needed)

Requires Python 3.11+ (developed on 3.14, macOS). The first run downloads the public MiniLM embedding model (~90 MB, pinned revision).

```sh
python3 -m venv .venv && source .venv/bin/activate
python -m pip install -e '.[dev,retrieval,agent,server]'          # 3-6 min
export PYTHONPATH=.:src
python -m scripts.retrieval_index build --index outputs/retrieval_index --cache outputs/embedding_cache   # ~1-2 min, builds the 250-profile index
python -m pytest -q -m "not slow"                                   # fast tests
python -m scripts.slice8_smoke --mode deterministic                 # HTTP + LangGraph + MCP + approval, zero model calls
```

Run the service and open the API docs:

```sh
export TALENTSCOUT_RECRUITER_TOKENS='{"change-me-long-random-token":"alice@example.com"}'
python -m uvicorn talentscout.api.main:app_factory --factory --port 8000      # http://127.0.0.1:8000/docs
```

Live model (optional, paid): copy `.env.example` to `.env` and set `LLM_API_KEY` (OpenAI-compatible; default model `gpt-5-mini`). Live runs are never part of the test suite.
Bounded qualification verification is on by default in semantic mode and can be switched off with `TALENTSCOUT_QUALIFICATION_VERIFICATION=false`; its limits are in
`VerificationConfig` (`src/talentscout/assessment_v2/verification.py`).

## Verify everything

```sh
python -m pytest -q                                   # full suite incl. real-process tests (~4 min)
python -m ruff check src scripts tests
# Freeze checks compare model settings (gpt-5-mini, pricing) with the recorded manifests,
# so create .env from the example first (no API key needed): cp .env.example .env
python -m scripts.freeze_final_config check           # V1 historical freeze
python -m scripts.freeze_v2_config check              # current V2.3.1 freeze
python -m scripts.freeze_v2_config check-historical   # V2.1 / V2.2 / V2.3 archives
python -m scripts.freeze_ai_adjudicated verify
python -m scripts.verify_datasets                     # package, ciphertext and published-label checksums
python -m scripts.portable_records verify             # publication-safe FREEZE records
python -m scripts.reproduce_scores                    # re-scores saved predictions from the published labels (credential-free)
```

## Reference labels (published) and scoring reproduction

The synthetic reference labels for all five datasets are published as plaintext in [`evaluation/public_labels/`](evaluation/public_labels/README.md):
original development and held-out, challenge, validation and validation2. Each file is verified against its **original frozen checksum**.
They are **AI-generated annotations** (`AI_ADJUDICATED` for the original split; `INDEPENDENT_AI` for the later sets), not human ground truth.
The encrypted `evaluation/*/sealed/*.fernet` files stay in the repository as the historical sealed copies (their ciphertext hashes are still checked);
private encryption keys and backups live outside the repository and are **not needed** for anything below.

`python -m scripts.reproduce_scores` needs no credentials, keys or network. It verifies the label checksums and re-scores the saved predictions:
the independent V2.3 evaluation (with and without verification), the post-hoc V2.3.1 location overlay, and the original V1 held-out split.
`python -m scripts.portable_records verify` checks the publication-safe `FREEZE.json` records (see [`evaluation/PORTABLE_RECORDS.json`](evaluation/PORTABLE_RECORDS.json)).

## Reading the results (what each number is)

| Claim | Status |
|---|---|
| Independent V2.3 results (152 pairs, 1,444 rows) | measured once on a frozen dataset the system never saw; deliberately qualification-enriched |
| V2.3.1 location correction (42/52, 80.8% precision, 66.7% recall) | **post-hoc overlay**, not a fresh independent evaluation |
| 50% cost reduction vs LLM-only | **historical V2.2** result on identical pairs; not attributed to V2.3.1 |
| Reference annotations | **AI-generated**, with measured agreement; not human labels |
| Local scalability benchmarks ([`docs/retrieval.md`](docs/retrieval.md), 250-profile index plus a synthetic-vector test up to 100,000 vectors, one laptop) | **measured locally**, small scale; no 1,000-user claim |
| 10M-profile / 1,000-concurrent-user architecture | **proposed design with capacity arithmetic**, not built or load-tested |
| Live smoke test | verification **executed** (5 candidates, 5 calls) but **promoted no candidate**; it does not demonstrate a successful promotion |

## Timing notes

- Cached setup (wheels already in the local pip cache, MiniLM already downloaded) took about **254 s** end to end in a clean copy: install ≈86 s, index build ≈56 s, fast tests 84 s (266 passed, 6 deselected).
- A **first install** also downloads every dependency wheel and the ~90 MB MiniLM model (including the sentence-transformers/torch stack), so it takes longer; plan on the stated ~10 minutes on a normal connection.
- Full suite on the final tree: **272 passed** in 215 s. Intermittent timeout: in one earlier full run,
  `tests/integration/test_real_process_restart.py::test_sigkill_mid_execution_then_restart_recovers_approves_and_persists` failed with "server did not become ready" (60 s startup limit)
  while other heavy jobs ran concurrently. It passed when re-run alone and in the clean full rerun, so it is a load-sensitive startup timeout, not a logic failure. Re-run it by itself if it ever fails on a busy machine.

## Layout

`src/talentscout/` retrieval (BM25 + MiniLM + HNSW, RRF) · `assessment/` (V1, historical) · `assessment_v2/` (final) · `agent/` (LangGraph) · `mcp_tools.py` (MCP stdio tools) ·
`api/`, `application/`, `persistence/` (FastAPI, SQLAlchemy, Alembic) · `data/` synthetic corpus (250 profiles, 5 briefs) · `evaluation/` datasets, published labels, policies ·
`archive/` byte-identical historical code (V1, V2.1, V2.2, V2.3) · `scripts/` tooling · `tests/` · `submission/` deliverables.
