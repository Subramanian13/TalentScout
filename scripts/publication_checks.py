"""Publication checks (credential-free, read-only except `inventory`, which writes submission/review/ARTIFACT_INVENTORY.md).

  python -m scripts.publication_checks files        list the proposed publication files (mirrors .gitignore)
  python -m scripts.publication_checks scan         secret / private-key / local-path / personal-data scan of those files
  python -m scripts.publication_checks links        every relative Markdown link and every referenced submission artifact exists
  python -m scripts.publication_checks checksums    submission/outputs/CHECKSUMS.json matches the files on disk
  python -m scripts.publication_checks inventory    regenerate submission/review/ARTIFACT_INVENTORY.md
"""
import hashlib
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXCLUDED_DIRS = {".venv", ".uv-cache", "__pycache__", ".pytest_cache", ".ruff_cache", ".git", ".claude", "node_modules"}
EXCLUDED_DIRS.add("__MACOSX")
EXCLUDED_NAMES = {".env", ".DS_Store"}
TRACKED_OUTPUTS = {"outputs/.gitkeep", "outputs/slice7/final_config_manifest.json", "outputs/slice72/v2_runtime_manifest.json",
                   "outputs/slice73/v2_2_runtime_manifest.json", "outputs/slice74/v2_3_runtime_manifest.json",
                   "outputs/slice74/v2_3_runtime_manifest.first_write.json", "outputs/slice74/v2_3_1_runtime_manifest.json"}
SECRET_PATTERNS = {
    "OpenAI-style key": re.compile(r"sk-(?!test)[A-Za-z0-9_-]{20,}"),
    "AWS access key": re.compile(r"AKIA[0-9A-Z]{16}"),
    "GitHub token": re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}"),
    "private key block": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "bearer literal": re.compile(r"Bearer\s+[A-Za-z0-9._-]{30,}"),
    "Fernet key literal": re.compile(r"\b[A-Za-z0-9_-]{43}=(?![A-Za-z0-9=])"),
    "generic API key assignment": re.compile(r"(?i)(api[_-]?key|secret|password)\s*[:=]\s*[\"'][A-Za-z0-9_\-]{24,}[\"']"),
}
FAKE_FIXTURES = ("sk-test-VERYSECRETVALUE1234567890abcdef", "sk-live-ABCDEFGH12345678SECRET", "super-secret-bearer-token-xyz")  # test inputs for log-redaction tests
LOCAL_PATH = re.compile(r"/Users/[A-Za-z0-9._-]+|/home/[A-Za-z0-9._-]+|C:\\Users\\|/private/tmp/claude|Documents/Hiresense")
# optional: PUBLICATION_PRIVATE_PATTERN="regex of personal strings that must not be published" (kept out of the repository)
PERSONAL = re.compile(os.environ.get("PUBLICATION_PRIVATE_PATTERN") or r"(?!x)x")
TEXT_SUFFIXES = {".py", ".md", ".json", ".jsonl", ".toml", ".txt", ".ini", ".html", ".yml", ".yaml", ".example", ".cfg", ""}


def publish_files() -> list[Path]:
    out = []
    for p in sorted(ROOT.rglob("*")):
        rel = p.relative_to(ROOT)
        if not p.is_file() or EXCLUDED_DIRS & set(rel.parts) or p.name in EXCLUDED_NAMES or p.name.startswith("._") or p.suffix == ".zip":
            continue
        if rel.parts[0] == "outputs" and str(rel) not in TRACKED_OUTPUTS:
            continue
        if re.fullmatch(r"evaluation/[^/]+/authoring/a\d/private/design_notes\.json", str(rel)):
            continue  # per-batch scratch notes; the merged notes are published
        out.append(p)
    return out


def is_text(p: Path) -> bool:
    return p.suffix in TEXT_SUFFIXES or p.name == ".gitignore" or p.name == ".env.example"


def scan() -> int:
    findings = []
    for p in publish_files():
        rel = str(p.relative_to(ROOT))
        if p.suffix == ".fernet" or not is_text(p):
            continue
        text = p.read_text(errors="ignore")
        for fake in FAKE_FIXTURES:
            text = text.replace(fake, "FAKE")
        for name, pattern in SECRET_PATTERNS.items():
            for m in pattern.finditer(text):
                findings.append(f"{rel}: {name}")
                break
        if PERSONAL.search(text):
            findings.append(f"{rel}: personal e-mail address")
        # local paths are allowed only in review documents that describe the check itself
        if LOCAL_PATH.search(text) and not rel.startswith("submission/review/") and rel != "scripts/publication_checks.py":
            findings.append(f"{rel}: local machine path")
    env = ROOT / ".env.example"
    if re.search(r"(?m)^LLM_API_KEY=\S", env.read_text()):
        findings.append(".env.example: carries an API key value")
    for f in sorted(set(findings)):
        print("FINDING", f)
    print(f"scanned {len(publish_files())} files: {'no findings' if not findings else str(len(set(findings))) + ' finding(s)'}")
    return 1 if findings else 0


LINK = re.compile(r"(?<!\!)\[[^\]]*\]\(([^)\s]+)\)")


def links() -> int:
    bad, count = [], 0
    for p in publish_files():
        if p.suffix != ".md":
            continue
        for target in LINK.findall(re.sub(r"```.*?```", "", p.read_text(), flags=re.DOTALL)):
            if re.match(r"[a-z]+:", target) or target.startswith("#"):
                continue
            count += 1
            path = (p.parent / target.split("#")[0]).resolve()
            if not path.exists():
                bad.append(f"{p.relative_to(ROOT)} -> {target}")
    for b in bad:
        print("BROKEN", b)
    print(f"checked {count} relative Markdown links: {'all resolve' if not bad else str(len(bad)) + ' broken'}")
    return 1 if bad else 0


def checksums() -> int:
    base = ROOT / "submission/outputs"
    recorded = json.loads((base / "CHECKSUMS.json").read_text())
    actual = {str(p.relative_to(base)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(base.rglob("*"))
              if p.is_file() and p.name not in ("CHECKSUMS.json", "INDEX.md")}
    bad = [k for k in recorded.keys() | actual.keys() if recorded.get(k) != actual.get(k)]
    for b in sorted(bad):
        print("MISMATCH", b)
    print(f"submission/outputs checksums: {len(recorded)} files {'verified' if not bad else 'differ'}")
    return 1 if bad else 0


def inventory() -> int:
    files = publish_files()
    by_dir = Counter(); size = Counter()
    for p in files:
        top = p.relative_to(ROOT).parts[0] if len(p.relative_to(ROOT).parts) > 1 else "(root files)"
        by_dir[top] += 1; size[top] += p.stat().st_size
    total = sum(size.values())
    largest = sorted(files, key=lambda p: -p.stat().st_size)[:10]
    outs = json.loads((ROOT / "submission/outputs/CHECKSUMS.json").read_text())
    labels = json.loads((ROOT / "evaluation/public_labels/CHECKSUMS.json").read_text())
    lines = ["# Artifact inventory (generated by `python -m scripts.publication_checks inventory`)", "",
             (f"Final runtime **V2.3.1**. Proposed publication set: **{len(files)} files, {total / 1048576:.1f} MiB**. "
              "Excluded: virtual environments, `.env`, caches, local databases/logs, generated indexes and scratch `outputs/` (except the freeze manifests), private keys and backups."), "",
             "## Contents by top-level folder", "", "| Folder | Files | MiB |", "|---|---:|---:|"]
    lines += [f"| `{k}` | {by_dir[k]} | {size[k] / 1048576:.2f} |" for k in sorted(by_dir)]
    lines += ["", "## Three assignment deliverables", "",
              "| # | Deliverable | Path |", "|---|---|---|",
              "| 1 | Repository (code, data, labels, dependencies, tests, setup) | repository root; [`README.md`](../../README.md), `pyproject.toml`, `src/`, `tests/`, `data/`, `evaluation/public_labels/` |",
              "| 2 | Consolidated engineering note | [`submission/ENGINEERING_NOTE.md`](../ENGINEERING_NOTE.md)" + (" and [`ENGINEERING_NOTE.pdf`](../ENGINEERING_NOTE.pdf)" if (ROOT / "submission/ENGINEERING_NOTE.pdf").exists() else "") + " |",
              "| 3 | Outputs and traces for the five original briefs | [`submission/outputs/INDEX.md`](../outputs/INDEX.md) (`current/five_briefs/`, `current/http_*`) |", "",
              "## Published reference labels (`evaluation/public_labels/`, AI-generated, not human labels)", "",
              "| File | Rows | SHA-256 |", "|---|---:|---|"]
    lines += [f"| `{k}` | {v['rows']} | `{v['sha256']}` |" for k, v in labels.items()]
    lines += ["", f"## Outputs and traces (`submission/outputs/`, {len(outs)} checksummed files; checksums in `submission/outputs/CHECKSUMS.json`)", "",
              "| Folder | Files |", "|---|---:|"]
    folders = Counter("/".join(k.split("/")[:2]) for k in outs)
    lines += [f"| `{k}` | {v} |" for k, v in sorted(folders.items())]
    lines += ["", "## Largest files", "", "| File | KiB |", "|---|---:|"]
    lines += [f"| `{p.relative_to(ROOT)}` | {p.stat().st_size / 1024:.0f} |" for p in largest]
    lines += ["", "## Reproduction and verification commands", "", "```sh",
              "cp .env.example .env                                  # no API key needed",
              "export PYTHONPATH=.:src",
              "python -m pytest -q                                   # full suite",
              "python -m ruff check src scripts tests",
              "python -m scripts.verify_datasets",
              "python -m scripts.portable_records verify",
              "python -m scripts.freeze_final_config check",
              "python -m scripts.freeze_v2_config check",
              "python -m scripts.freeze_v2_config check-historical",
              "python -m scripts.freeze_ai_adjudicated verify",
              "python -m scripts.reproduce_scores                    # credential-free, from the published labels",
              "python -m scripts.publication_checks scan",
              "python -m scripts.publication_checks links",
              "python -m scripts.publication_checks checksums",
              "```", "",
              "Not in the repository by design: provider API key, private label-encryption keys and backups, original (path-bearing) FREEZE records, caches, databases."]
    (ROOT / "submission/review/ARTIFACT_INVENTORY.md").write_text("\n".join(lines) + "\n")
    print(f"inventory written: {len(files)} files, {total / 1048576:.1f} MiB")
    return 0


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "scan"
    if cmd == "files":
        print("\n".join(str(p.relative_to(ROOT)) for p in publish_files()))
        sys.exit(0)
    sys.exit({"scan": scan, "links": links, "checksums": checksums, "inventory": inventory}[cmd]())
