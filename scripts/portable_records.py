"""Portable (publication-safe) historical FREEZE records.

The original FREEZE.json files contained absolute paths into the original developer's home directory. Originals are kept
privately (~/.talentscout/private_records/, never published). The public copies differ ONLY in the path fields listed in
evaluation/PORTABLE_RECORDS.json; the ledger records, per file, the sha256 of the original, the sha256 of the public copy,
and a path-neutral digest (sha256 of the canonical JSON with those fields removed) that is identical for both.

  python -m scripts.portable_records verify    credential-free: public copies match the ledger, are path-free, and the
                                               path-neutral digests are intact; the archived-sums entry matches too
  python -m scripts.portable_records redact    owner-only, one-time: redact in place and write the ledger (needs the originals)
"""
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LEDGER = ROOT / "evaluation/PORTABLE_RECORDS.json"
PRIVATE = Path.home() / ".talentscout/private_records"
FILES = ["evaluation/challenge/FREEZE.json", "evaluation/validation/FREEZE.json", "evaluation/validation2/FREEZE.json",
         "archive/v1_assessment/results/evaluation/challenge/FREEZE.json"]
PATH_FIELDS = ("backup_path", "key_path")
ABSOLUTE = re.compile(r"/Users/|/home/|C:\\\\|/private/")
sha = lambda b: hashlib.sha256(b).hexdigest()


def neutral(data: dict) -> str:
    return sha(json.dumps({k: v for k, v in data.items() if k not in PATH_FIELDS}, sort_keys=True).encode())


def replacement(field: str, original: str) -> str:
    return "~/.talentscout/" + original.split("/.talentscout/", 1)[1]


def redact() -> None:
    ledger = {"purpose": "FREEZE.json records originally held absolute local paths; public copies carry '~/.talentscout/...' instead",
              "path_fields": list(PATH_FIELDS), "private_originals": "~/.talentscout/private_records/<same relative path> (not published)",
              "files": {}}
    for rel in FILES:
        path = ROOT / rel
        original = path.read_bytes()
        data = json.loads(original)
        keep = PRIVATE / rel
        keep.parent.mkdir(parents=True, exist_ok=True)
        if not keep.exists():
            keep.write_bytes(original)
        data_out = dict(data)
        for f in PATH_FIELDS:
            data_out[f] = replacement(f, data[f])
        text = json.dumps(data_out, indent=2) + "\n"
        path.write_text(text)
        ledger["files"][rel] = {"original_sha256": sha(original), "public_sha256": sha(text.encode()),
                                "path_neutral_sha256": neutral(data), "redacted_fields": {f: data_out[f] for f in PATH_FIELDS}}
        assert neutral(json.loads(text)) == neutral(data)
    sums = ROOT / "archive/v1_assessment/SHA256SUMS.json"
    entries = json.loads(sums.read_text())
    key = "results/evaluation/challenge/FREEZE.json"
    ledger["archive_sums_entry"] = {"file": "archive/v1_assessment/SHA256SUMS.json", "key": key,
                                    "original_sha256": entries[key], "updated_to_public_sha256": ledger["files"][FILES[3]]["public_sha256"]}
    sums.write_text(sums.read_text().replace(entries[key], ledger["files"][FILES[3]]["public_sha256"]))  # that one digest only
    LEDGER.write_text(json.dumps(ledger, indent=2) + "\n")
    print("redacted", len(FILES), "records; originals kept in", PRIVATE)


def verify() -> int:
    ledger = json.loads(LEDGER.read_text())
    errors = []
    for rel, rec in ledger["files"].items():
        raw = (ROOT / rel).read_bytes()
        if sha(raw) != rec["public_sha256"]:
            errors.append(f"{rel}: public copy changed")
        data = json.loads(raw)
        if neutral(data) != rec["path_neutral_sha256"]:
            errors.append(f"{rel}: content other than path fields differs from the original")
        if ABSOLUTE.search(raw.decode()):
            errors.append(f"{rel}: absolute local path present")
        private = PRIVATE / rel
        if private.exists() and sha(private.read_bytes()) != rec["original_sha256"]:
            errors.append(f"{rel}: private original does not match the ledger")
    entry = ledger["archive_sums_entry"]
    if json.loads((ROOT / entry["file"]).read_text())[entry["key"]] != entry["updated_to_public_sha256"]:
        errors.append("archive checksum entry does not match the ledger")
    print("portable historical records verified (public copies match the ledger; only path fields differ from the originals)"
          if not errors else "\n".join(errors))
    return 1 if errors else 0


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "verify"
    if cmd == "redact":
        redact()
    else:
        sys.exit(verify())
