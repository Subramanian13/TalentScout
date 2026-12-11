# Publication security review (working tree, before any commit)

Scope: the proposed publication set (`python -m scripts.publication_checks files`; `.gitignore` and the script mirror each other). The tree is not yet a git repository.
Automated: `python -m scripts.publication_checks scan` (secrets, key blocks, local paths, personal e-mail) over every text file in the set.

| Check | Result |
|---|---|
| Provider API key, cloud keys, private-key blocks, GitHub tokens, bearer literals, Fernet key literals | **No findings.** Three deliberately fake test fixtures (`sk-test-…`, `sk-live-ABCDEFGH…SECRET`, `super-secret-bearer-token-xyz`) exist only to prove log redaction; the scanner whitelists exactly those literals |
| `.env` | Exists locally, mode 600, **excluded**. `.env.example` has an empty `LLM_API_KEY` and only public model/pricing settings |
| Label-encryption keys and backups | Live under `~/.talentscout/` (outside the repository), **never published**. The repository holds only ciphertext (`evaluation/*/sealed/*.fernet`) and, by the owner's decision, the plaintext synthetic labels in `evaluation/public_labels/` |
| Published labels | Exported byte-for-byte; each file's SHA-256 equals the original frozen checksum (`reproduce_scores` re-checks). Content is synthetic candidate/brief data and AI annotation rationales; the scan found no credentials, paths or e-mail addresses |
| Local absolute paths | Four historical `FREEZE.json` records that held `/Users/<user>/.talentscout/...` now carry `~/.talentscout/...`. Originals are kept privately (`~/.talentscout/private_records/`, not published). `evaluation/PORTABLE_RECORDS.json` + `python -m scripts.portable_records verify` prove only the two path fields differ. One archive checksum entry (`archive/v1_assessment/SHA256SUMS.json`) was updated to the portable copy's hash and is recorded in the ledger. The scan finds no `/Users/`, `/home/` or scratch-directory path in any published file outside this review folder |
| Credentials in outputs/traces | `submission/outputs` contains no key, token or `Authorization` header; the provider adapter never logs the key (tested); demo bearer tokens are fixed fake values |
| Personal data | The account e-mail address appears nowhere in the set. All candidate data are synthetic |
| Authoring material | Per-batch scratch design notes (`evaluation/validation2/authoring/a*/private/design_notes.json`) are **excluded** (kept privately). Retained: the merged `authoring/private/design_notes.json` files (read by the evaluation scripts), the generation scripts in `a3/private/`, briefs, pairs, profiles and package manifests. None contains secrets |
| Prompt injection | Candidate text is delimited and untrusted; covered by tests and injection-bearing synthetic profiles |
| Auth | Prototype bearer-token map with owner-scoped repositories (another recruiter gets 404); **not production authentication** |
| macOS metadata | `.DS_Store`, `__MACOSX/` and AppleDouble `._*` files are excluded by `.gitignore` and by the publication scanner; none exist in the tree |
| Scratch artifacts | Caches, databases, logs, generated indexes, virtual environments and the scratch `outputs/` tree are excluded (only the six freeze manifests under `outputs/` are tracked) |

Residual risks: the held-out labels were originally meant to stay sealed during development; evaluation is finished and the owner asked for publication, so the sealed copies are now only historical. SQLite and the local executor are prototype-grade.
