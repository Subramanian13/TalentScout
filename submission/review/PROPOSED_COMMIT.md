# Proposed commit (NOT executed)

The message is in [`COMMIT_MESSAGE.txt`](COMMIT_MESSAGE.txt) (ends with `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`); the exact commands are in [`GIT_PUBLICATION_PLAN.md`](GIT_PUBLICATION_PLAN.md).

Notes
- The freeze manifests under `outputs/` are tracked through `.gitignore` negations so the freeze checks work on a fresh clone.
- Not committed by design: `.env`, `.venv/`, caches, databases, logs, scratch `outputs/`, private keys and backups.
- Use a GitHub no-reply address for the commit author.
