# Slice 2 retrieval engineering report

## Implementation

The local engine is a modular retrieval adapter, not an agent. `LocalSearchProvider` adapts it to the existing async domain port with version checks and bounded write admission. It normalizes current and previous titles, claimed skills, job descriptions and dates, with original field paths. Names, candidate summaries, arbitrary extra fields, generation metadata and evaluation labels are excluded from scoring; a reported-tenure conflict in the summary is used only to mark experience metadata unknown. Technical tokenization preserves `C++`, `C#`, `.NET` and `Node.js`; aliases normalize Postgres/PostgreSQL, K8s/Kubernetes, AWS/Amazon Web Services and JS/JavaScript. Pulsar and Kafka, or Scala and Java, remain distinct. Profile claims help discovery but never prove eligibility.

BM25 uses term posting lists, configurable k1=1.2 and b=.75, stable score/ID ordering and bounded top-k. Query work is proportional to traversed postings plus ranking of matched documents, not all profiles. Index loading, snapshot serialization, exact vector reference, filtered-vector fallback and current metadata rebuilding on incremental writes still have linear costs. The local 250-profile dataset needs no distributed service.

Semantic search uses `sentence-transformers/all-MiniLM-L6-v2` at pinned revision `1110a243fdf4706b3f48f1d95db1a4f5529b4d41`, producing normalized 384-dimensional float32 vectors. Each title, skills field, job description and job date is chunked separately; long passages are split into overlapping 64-word chunks, and tokenizer length is checked before model encoding so truncation is not silent. One mean-pooled normalized profile vector is indexed. This is cheap and incremental, but can dilute a decisive job with unrelated history; employment-level ANN chunks would improve quality at higher storage and query cost. The content cache keys each passage by text plus model version, and the index tracks profile content hashes and versions. The model is downloaded once and can be used offline thereafter. No paid embedding API is used.

HNSW settings: cosine, M=16, efConstruction=100, efSearch=64, one native query thread, capacity resized geometrically. Raw profile vectors at 10M would be 15.36 GB before graph and replicas. HNSW inserts are incremental, but physical deletion is not efficient: removed/updated labels are tombstoned, and `compact` rebuilds from active vectors. Snapshot publication writes a new version directory then atomically replaces `CURRENT`. Loads reject model, normalization, dimension or source-checksum mismatch and verify SHA-256 checksums of snapshot components. A damaged snapshot requires `rebuild`; no auto-repair is claimed.

Hybrid combines BM25 and cosine ranks through reciprocal-rank fusion (default k=60, equal weights), never by adding raw scores. Search modes: exact, alias, semantic, hybrid, adjacent (expands retrieval terms without changing requirements), and work-context (job-description lexical index). Results preserve individual scores/ranks, strategy, profile/index versions and diagnostics. Cursors bind query, filters, fusion settings and index version. Structured city and experience filters treat missing/malformed/contradictory values as unknown, retained by default. Selective vector filters (at most 10,000 candidates) use exact cosine on the prefiltered subset. Broader filters use a filter predicate inside HNSW rather than global top-k post-filtering. The local exact fallback costs O(filtered candidates × 384) and is capped at 10,000; broad-filter HNSW remains approximate.

A bounded executor runs CPU search away from the async event loop. The semaphore caps submitted work and rejects excess queue waits with `OverloadedError`. Deadlines and cancellation are checked before/within posting traversal and before/after vector search. Model encoding cannot be interrupted mid-call; capacity stays reserved until it finishes. A read lock protects concurrent index reads and mutation but serializes substantial search work. Benchmark thread counts therefore show safety, not linear throughput scaling. A production service needs read-only replicas, writer publication, request cancellation and separate indexing workers.

## Development-only judged-set evaluation

Inputs: frozen AI-adjudicated development labels, the five original briefs plus their fixed evaluation requirements, identical filters and top-50 depth for each method; three strategies, 10 warm query repetitions per brief/strategy. The held-out key and labels were not opened. Reported values below are macro means of defined brief metrics. Precision divides by judged retrieved candidates; unjudged hits are excluded from the denominator and reported separately. NDCG@10 condenses away unjudged hits; undefined zero-positive metrics are null. The full machine-readable per-brief and aggregate report is `outputs/development_retrieval.json`. These are judged-set metrics, not full-corpus recall.

| Method | Judged Recall@10 | @20 | @50 | Judged Precision@10 | Condensed NDCG@10 | Unjudged@50 | Median ms | P95 ms |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| BM25 | .420 | .893 | 1.000 | .700 | .780 | .844 | 1.563 | 2.109 |
| Semantic | .280 | .580 | 1.000 | .750 | .804 | .868 | 52.251 | 93.467 |
| Hybrid | .380 | .927 | 1.000 | .800 | .828 | .856 | 42.055 | 75.848 |

Per-brief judged Recall@10 (BM25 / semantic / hybrid): B001 0 / 0 / 0 (one judged positive), B002 .40 / 0 / .20, B003 .20 / .40 / .20, B004 1 / .50 / 1, B005 .50 / .50 / .50. Hybrid improves macro NDCG@10, Precision@10 and Recall@20, but does **not** improve Recall@10 over BM25. The long, generic query and mean-pooled profile vector appear to dilute B002 and B001 signals; B003 benefits from semantic retrieval. The high unjudged rate and scarce B001 positives limit conclusions. No held-out tuning was performed.

## Measured local indexing and scaling

The first 250-profile text build took 12.253 s, of which 12.056 s was embedding work; 656 distinct chunks were encoded and 517 chunk cache hits occurred. Unchanged rebuilds after normalization and snapshot-format revisions took 2.517 s and 0.560 s respectively, each with 0 new embeddings and 1,378 cache hits. The current snapshot occupies about 1.2 MiB; the chunk cache about 2.6 MiB. A separate cold-process observation took 13.959 s to load the model, 0.044 s to load the 250-profile index, and showed 482.4 MB RSS afterward. These are local measurements, not production capacity estimates.

A distinct deterministic 10,000-profile **text-to-embedding-only** run took 102.411 s with 10,000 new embeddings, batch size 32, 384 dimensions and no cache hits. Its RSS was 480.7 MB immediately before inference and 277.0 MB afterward; neither is a sampled peak. A 100,000-profile text-to-embedding run was not performed because CPU time and disk churn would be substantial; the command is documented below.

Synthetic-vector-only benchmark (24 seeded clusters plus noise; 384-dimensional normalized float32, 100 requests per concurrency level, 10 warm-ups, 10 exact-reference ANN queries; **not** end-to-end text retrieval):

| Vectors | Build s | Disk MB | Observed RSS MB | Cold load s | ANN Recall@10 | P50/P95/P99 ms, 1 worker | QPS, 1 worker |
|---:|---:|---:|---:|---:|---:|---|---:|
| 250 | .062 | .8 | 64.3 | .019 | 1.00 | .24/.26/.47 | 3,218 |
| 10,000 | 19.484 | 32.5 | 163.4 | .568 | .87 | 1.70/2.80/3.90 | 530 |
| 100,000 | 330.814 | 325.2 | 926.7 | .607 | .62 | 6.78/8.87/9.46 | 138.9 |

At 100,000 vectors, 10/25/50-worker P95 latencies were 102/292/641 ms and throughput about 131/81/77 QPS; the read lock and one native thread constrain scaling. ANN Recall@10 of .62 is inadequate for high-stakes candidate coverage; increasing efSearch/M, chunk-level indexing and filter-aware production search require development-only evaluation before deployment. Peak RSS is the process high-water mark captured across vector generation, index build and query phases. Runs are sequential, so the high-water mark for each larger case includes any earlier high-water value; each case exceeded the previous one. Candidate output remained capped at 10 at every size. The full concurrency table is in `outputs/vector_scaling.json`.

Incremental benchmark on a temporary copy of the 250-profile index: one unchanged upsert re-embedded nothing (0.0023 s); one changed profile, five additions and one deletion took 1.439 s and generated 11 new chunks, with 25 cache hits. Publication took .437 s, reload .849 s, and stale checksum detection succeeded. A full 254-profile rebuild against the shared warmed cache took 4.147 s and generated zero new chunks. Thus the timing comparison includes a warm cache for the full rebuild; it does not compare two cold embedding workloads. The frozen source profiles were not modified. See `outputs/incremental_benchmark.json`.

Measurements ran on macOS 15.6.1 arm64 with Python 3.14.4, NumPy 2.5.5 and sentence-transformers 6.3.0. Hardware CPU/RAM details were unavailable through sandboxed `sysctl`. The local HNSW benchmark used one native thread and Python thread pools of 1/10/25/50. Runs were made on the shared development machine; background activity and cache state can affect latency. No 1,000-concurrent-user claim is made.

## Reproduction and boundaries

```sh
python -m pip install -e '.[dev,retrieval]'
python -m scripts.freeze_ai_adjudicated verify
python -m scripts.retrieval_index build
python -m scripts.retrieval_index validate
python -m scripts.evaluate_retrieval --repeats 10
python -m scripts.benchmarks.vector_scaling --sizes 250 10000 100000 --requests 100
python -m scripts.benchmarks.text_embedding --size 10000
python -m scripts.benchmarks.text_embedding --size 100000 --cache outputs/text_100k_cache --output outputs/text_100k.json
python -m scripts.benchmarks.incremental
python -m pytest -q && python -m ruff check .
```

The separate text benchmark is intentionally not included in the vector-only capacity numbers. The frozen 250 profiles, briefs, rubric and splits were not changed. AI-adjudicated labels still do not satisfy HireSense's hand-labelling requirement. No evidence assessment, adaptive agent, MCP server, workflow API or UI is implemented in this slice.

## Preserving the held-out key

The AI freeze key currently resides at `/private/tmp/talentscout_ai_heldout.key` with owner-only permissions. Before temporary storage is cleared, copy it into a password-manager secure file attachment or a mounted encrypted volume outside this repository. For a mounted encrypted volume, use `install -m 600 /private/tmp/talentscout_ai_heldout.key /Volumes/YOUR_ENCRYPTED_VOLUME/talentscout_ai_heldout.key`, then verify the copy with `cmp -s` while the volume is mounted. After confirming the external copy and an organizational recovery procedure, remove the temporary copy. Never paste the key into a command argument, report, log, Git repository or model prompt. The Slice 2 evaluator does not read the key or decrypted held-out labels.

## Slice 7 ANN operating point
`VectorConfig` defaults are now M=32, efConstruction=200, efSearch=512 (was 16/100/64). On 100k synthetic vectors Recall@10 rose from 0.77/0.56 (in-index/unseen queries) to 0.96/0.93 at about 8 ms p50. Rebuild existing indexes with `scripts/retrieval_index.py rebuild` (the saved index stores its own config). On the 250-profile corpus, development retrieval metrics for BM25, semantic and hybrid are unchanged. Evidence and caveats: `docs/evaluation_report.md` section 9.
