# Final verification (publication preparation, 2026-12-11, runtime V2.3.1)

No assessment behaviour, model, threshold or prediction was changed, and no paid model call was made in this step.

| Check | Result |
|---|---|
| Full test suite (`pytest -q`, nothing else running) | **272 passed**, 0 failed (228 s; the previous full run was 215 s) |
| Ruff (`src scripts tests`) | All checks passed |
| `verify_datasets` | PASS (package, ciphertext and decrypted checksums for challenge, validation, validation2) |
| Published labels vs original frozen checksums | PASS for all five files (`reproduce_scores` re-checks on each run) |
| `reproduce_scores` (published labels + saved predictions, no keys) | REPRODUCED: V2.3 with verification 86.8% / 80.4%, 37 of 47, 10 unsupported; without verification 28 of 33, 5; V2.3.1 post-hoc location overlay 42 of 52; original held-out deterministic 99.7%, improved 99.5%, baseline 91.6% |
| `portable_records verify` | PASS (four public FREEZE records differ from the private originals only in the two path fields) |
| `freeze_final_config check` (V1) / `freeze_v2_config check` (V2.3.1) | PASS |
| `freeze_v2_config check-historical` (V2.1, V2.2, V2.3) | PASS |
| `freeze_ai_adjudicated verify` | PASS |
| Submission artifact checksums (`submission/outputs`, 47 files) | PASS |
| Secret / key / local-path / personal-data scan over the publication set | No findings |
| Markdown links (48 relative links) and referenced artifacts | All resolve |
| Engineering note PDF | 6 pages; both diagrams, tables, code spans and page breaks inspected page by page |
| Isolated project copy (publication file list only, fresh venv, `.env` from `.env.example`, **empty HOME**, so no keys, backups or private records reachable) | PASS: label checks, `reproduce_scores`, dataset verification, portable-record verification, all freeze checks, scan, links, checksums |

## Notes
- The earlier intermittent failure was `tests/integration/test_real_process_restart.py::test_sigkill_mid_execution_then_restart_recovers_approves_and_persists`: "server did not become ready" within 60 s while other heavy jobs ran at once. It passed alone and in both clean full runs, so it is a load-sensitive startup timeout.
- Cached setup took about 254 s (install about 86 s, index build about 56 s, fast tests 84 s). A first install also downloads all dependency wheels and the ~90 MB MiniLM model.
- The final live smoke test ran verification on 5 candidates and promoted none; it is not evidence of a successful promotion.
- The isolated copy ran the credential-free verification commands but not the full test suite; the full suite was run in the main tree.

## Remaining decisions
1. Visibility of the GitHub repository (private or public).
2. Resolved: per-batch scratch notes excluded; merged notes and generation scripts retained.
