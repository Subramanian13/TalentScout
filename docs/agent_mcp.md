# Slice 4 adaptive agent and MCP

## Architecture

`RecruitingAgent` compiles a LangGraph `StateGraph` with `interpret → plan → search → assess → observe → plan` and conditional exits to clarification or shortlist. State is a JSON-serializable typed dictionary containing brief, requirements, versions, questions, strategy history, fingerprints, candidate IDs, assessments, budgets, usage, traces and proposal. The graph receives compact observations rather than full profiles. The MCP client keeps one stdio session open for the execution. The server loads the existing retrieval snapshot once, exposes search/read/save schemas, and returns bounded IDs, diagnostics and original profile fields. The save tool rejects every call unless the server was started with a database (Slice 5 activates it; see `docs/api.md`). The agent never calls it: its MCP client is created with an allow-list that excludes `save_approved_shortlist` and without the database URL.

The parser asks an OpenAI-compatible model for structured requirements when available, validates its output, and falls back to a conservative phrase parser. The fallback does not use brief IDs or evaluation labels. It detects explicit location, years, named skills and work contexts and asks for clarification when critical details remain unknown. The planner may use the model's validated action proposal, but deterministic policy bounds actions, prevents repeated query fingerprints and provides a fallback based on observed new hits, duplicate rate, unknown requirements, recruiter feedback and budgets. Search strategies map to the existing exact, alias, semantic, hybrid, adjacent and work-context retrieval modes. Candidate assessment uses the Slice 3 engine only on newly discovered IDs. Mandatory eligibility remains deterministic, qualified results are capped at five, and provisional or transferable candidates remain separate.

`AgentLimits` provides local step, search, read, unique assessment, logical model-call, token, cost and time caps. The execution state records consumption. MCP tool arguments have separate allowlists and bounds. Search/read failures are recorded and the planner can choose a different strategy. No profile text is passed to the planner; only counts and requirement failure summaries are. The model can propose an action but cannot change tool schemas, approval status or mandatory eligibility. These boundaries reduce obvious prompt injection routes without proving complete immunity.

This prototype serializes live candidate assessment for a shared model-call budget. At 10 million profiles, the retrieval service must continue to return a bounded page; agent workers should hydrate only those IDs, hold durable checkpoints and reserve budgets atomically in shared storage. MCP servers, retrieval, embeddings and assessment workers can scale independently. Stdio is local-only; a future remote transport and shared session store need operational hardening. The local traces do not establish 10-million-profile or 1,000-user capacity.

## OpenAI configuration and credential boundary

`scripts/run_agent.py` reads `LLM_API_KEY` from TalentScout's ignored `.env` or process environment, with no Reo.Dev dependency. The provider uses `https://api.openai.com/v1` and `gpt-5-mini` by default. The key is never written to outputs or traces. The OpenAI-compatible provider handles structured JSON, deadlines, retries and request-level token/cost accounting, including responses rejected during schema validation. The safe `--check-openai` command sends only a fixed connectivity prompt. On 2026-12-09 it succeeded: one request, 27 input and 14 output tokens, 1,246 ms model latency and $0.00003475 estimated cost. The earlier 401 was caused by the adapter omitting its bearer header; the key was valid. [OpenAI's GPT-5 mini page](https://developers.openai.com/api/docs/models/gpt-5-mini) lists $0.25 per million input tokens and $2 per million output tokens, the rates used for estimates here.

The user explicitly authorized export of the **synthetic TalentScout** briefs, profiles and evidence for this execution. No real candidate data, unrelated documents, credentials or held-out labels were sent. `--mode live` now raises on model interpretation/planning failures instead of silently switching to the deterministic demo. Intermediate live attempts stopped during schema validation or unnecessary clarification; they are preserved as before-correction outputs where a complete trace existed. The final measured trace is `outputs/agent_B001_live.json`.

### Final bounded live B001 run

`gpt-5-mini` interpreted the brief with Bengaluru, 5–8 years, Java, Kafka and scalable distributed systems as mandatory and product engineering as preferred. It proposed semantic search, which returned 20 IDs. One MCP batch read supplied five original profiles for assessment. The engine produced 0 qualified, 2 provisional and 3 excluded candidates; it did not fill the shortlist with provisional candidates. It rejected one model MET claim based on weak source evidence and preserved a model-budget-exhausted assessment as unresolved. The deterministic stop policy ended the run at the five-unique-candidate cap; that policy action is labelled `deterministic_fallback` in the trace but was not a simulated model replacement.

The run made **4 actual OpenAI HTTP requests**, all HTTP 200, with provider-reported **1,343 input / 1,274 output tokens** and **$0.00288375** estimated model cost. End-to-end execution latency was **41,045.7 ms**; individual model request latencies and usage are in the output. All 40 returned evidence references validated exactly against the synthetic source profiles. These are single-run observations, not a quality estimate over the full development set. The earlier live output with incomplete failed-response accounting was superseded.

An attempted live agent execution was rejected by automatic approval review because candidate/profile-derived content would be sent to OpenAI without specific authorization for that data export. It was not run or bypassed. Live candidate execution remains pending a working credential and explicit approval for sending that content to OpenAI. The code path is implemented but unmeasured.

## Observed deterministic paths

Machine-readable outputs are in `outputs/agent_B001_deterministic.json` through `agent_B005_deterministic.json`, plus `agent_B005_resumed.json`, `agent_failure_recovery.json`, `agent_feedback_demo.json` and `mcp_demo.json`. These use the real local MCP transport and retrieval/assessment engines, but no live LLM.

| Brief | Path and stop | Qualified | Provisional |
|---|---|---:|---:|
| B001 | exact (20 new) → work context (0 new) → no meaningful new evidence | 0 | 12 |
| B002 | ambiguous minimum experience/mandatory scope → clarification pause | 0 | 0 |
| B003 | exact (20 new) → sufficient qualified | 5 | 8 |
| B004 | exact (20 new) → work context (2 new) → semantic (10 new) → search cap | 4 | 14 |
| B005 | alternatives unclear → clarification pause; resumed exact → work context → semantic → search cap | 0 | 29 (24 flagged transferable) |

B004 demonstrates two observation-driven changes: unresolved depth/ownership after exact search caused work-context search; only two new candidates from work-context search caused semantic broadening. Exact search found 20 with four qualified and ten provisional; work context added two candidates, no additional qualified; semantic added ten, no additional qualified. Search latency was 87.5, 89.3 and 107.8 ms respectively. Semantic broadened discovery but did not improve the qualified shortlist in this local run. The agent did not relax the mandatory requirements to reach five.

The B002 trace illustrates a pause without search. The B005 resume records a simulated recruiter clarification while preserving mandatory requirements. A feedback demo requested stronger production ownership; after exact search the next action was work-context search. A one-time simulated search timeout appears in `agent_failure_recovery.json`: exact search failed, then semantic search retrieved 20, with 10 unique candidates assessed before the assessment cap. `mcp_demo.json` records three discovered tools, an exact lexical search over the real snapshot, profile reads and rejection of a fabricated approval reference. Its lexical test mode skips loading MiniLM; the agent traces exercise the normal semantic-capable server.

## Limits and deviations

The deterministic fallback parser is intentionally conservative but cannot capture all nuanced requirements; a recruiter must review interpreted requirements before operational use. Simulated clarification responses are stored and permit continuation; they do not silently rewrite mandatory requirements. Mandatory-change feedback creates a pending proposal and requires explicit approval. Preference feedback changes session planning; this is not model training. The score and local shortlist are prototypes on AI-adjudicated data, not human-reviewed hiring decisions. The live run is one bounded observation, not a held-out or human-quality evaluation. Slice 4 persisted checkpoints only as JSON export/import; Slice 5 adds durable checkpoints and the approval-gated save (the Slice 4 statements about a disabled save describe that slice's outputs).

## Reproduction

```sh
PYTHONPATH=.:src .venv/bin/python -m scripts.freeze_ai_adjudicated verify
PYTHONPATH=.:src .venv/bin/python -m scripts.run_agent --check-openai
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 PYTHONPATH=.:src .venv/bin/python -m scripts.demo_mcp --lexical-test-only > outputs/mcp_demo.json
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 PYTHONPATH=.:src .venv/bin/python -m scripts.run_agent --brief-id B004 --mode deterministic --output outputs/agent_B004_deterministic.json
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 PYTHONPATH=.:src .venv/bin/python -m scripts.run_agent --resume outputs/agent_B005_deterministic.json --brief-id B005 --clarification-response 'RabbitMQ and Kotlin are transferable only; mandatory depth remains' --mode deterministic --output outputs/agent_B005_resumed.json
PYTHONPATH=.:src .venv/bin/pytest -q
.venv/bin/ruff check src scripts tests
```

Start the MCP server independently with `PYTHONPATH=src .venv/bin/python -m talentscout.mcp_tools`; it uses stdio, so run it through an MCP client rather than typing into its terminal. The independent client is `scripts.demo_mcp`. Live execution uses `--mode live` with the key supplied in TalentScout `.env`, subject to the credential and data-export conditions above.
