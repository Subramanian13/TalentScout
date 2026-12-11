"""Separate AI-label freeze. Human-review freeze in annotations.py is untouched."""
import argparse
import hashlib
import io
import json
import os
from collections import defaultdict
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from cryptography.fernet import Fernet

from scripts.adjudicate_ai_annotations import validate_references

ROOT = Path(__file__).resolve().parents[1]
KEY_PATH = Path("/private/tmp/talentscout_ai_heldout.key")
FREEZE_PATH = ROOT / "evaluation/ai_freeze.json"
SENSITIVE = [
    "evaluation/labels/ai_adjudicated/held_out.jsonl",
    "evaluation/annotation/held_out_draft.jsonl",
    "evaluation/annotation/held_out_review.html",
    "evaluation/annotation/imported_audit/held_out_audited.jsonl",
    "talentscout_ai_annotation_audit.zip",
    "talentscout_annotation_review.zip",
]
PUBLIC = [
    "data/profiles.json", "data/briefs.json", "data/generation_manifest.json",
    "evaluation/rubric.md", "evaluation/splits/development.json",
    "evaluation/splits/held_out.json", "evaluation/splits/manifest.json",
    "evaluation/labels/ai_adjudicated/development.jsonl",
    "evaluation/labels/ai_adjudicated/adjudication_summary.json",
]


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read_rows(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def validate_labels(split, rows, profiles, expected_keys):
    keys = [(r["brief_id"], r["profile_id"], r["requirement_id"]) for r in rows]
    if len(keys) != len(set(keys)) or set(keys) != expected_keys:
        raise ValueError(f"{split}: missing, extra or duplicate requirement labels")
    grouped = defaultdict(list)
    references = 0
    for row in rows:
        if row.get("annotation_provenance") != "AI_ADJUDICATED" or row.get("review_status") != "AI_ADJUDICATED":
            raise ValueError("AI label provenance invalid")
        if row.get("reviewer_id") or row.get("reviewed_at"):
            raise ValueError("Human reviewer identity must not be fabricated")
        if row["requirement_status"] not in {"MET", "NOT_MET", "UNKNOWN"}:
            raise ValueError("Invalid requirement status")
        if not validate_references(profiles[row["profile_id"]], row):
            raise ValueError(f"Invalid exact evidence: {row['profile_id']} {row['requirement_id']}")
        references += len(row["evidence_references"])
        grouped[(row["brief_id"], row["profile_id"])].append(row)
    for pair, group in grouped.items():
        mandatory = [r["requirement_status"] for r in group if r["classification"] == "MANDATORY"]
        eligibility = "EXCLUDED" if "NOT_MET" in mandatory else "PROVISIONAL" if "UNKNOWN" in mandatory else "QUALIFIED"
        grades = {r["graded_relevance"] for r in group}
        if any(r["eligibility"] != eligibility for r in group) or len(grades) != 1:
            raise ValueError(f"Inconsistent pair: {pair}")
        grade = grades.pop()
        if (eligibility == "EXCLUDED" and grade != 0 or eligibility == "PROVISIONAL" and grade != 1 or
                eligibility == "QUALIFIED" and grade not in {2, 3}):
            raise ValueError(f"Invalid relevance: {pair}")
    return {"rows": len(rows), "pairs": len(grouped), "validated_references": references}


def freeze():
    if FREEZE_PATH.exists():
        raise FileExistsError("AI freeze already exists; refusing to overwrite")
    profiles = {p["id"]: p for p in json.loads((ROOT / "data/profiles.json").read_text())}
    split_pairs = {split: json.loads((ROOT / f"evaluation/splits/{split}.json").read_text()) for split in ("development", "held_out")}
    if len({p["profile_id"] for pairs in split_pairs.values() for p in pairs}) != 150:
        raise ValueError("Candidate-level split isolation failed")
    split_manifest = json.loads((ROOT / "evaluation/splits/manifest.json").read_text())
    for split, pairs in split_pairs.items():
        if len(pairs) != (100 if split == "development" else 50):
            raise ValueError("Split pair count changed")
        if sha((ROOT / f"evaluation/splits/{split}.json").read_bytes()) != split_manifest[f"{split}_sha256"]:
            raise ValueError("Split checksum mismatch")
    dataset_manifest = json.loads((ROOT / "data/generation_manifest.json").read_text())
    if sha((ROOT / "data/profiles.json").read_bytes()) != dataset_manifest["dataset_checksum_sha256"]:
        raise ValueError("Dataset checksum mismatch")
    validation = {}
    for split in ("development", "held_out"):
        draft = read_rows(ROOT / f"evaluation/annotation/{split}_draft.jsonl")
        expected = {(r["brief_id"], r["profile_id"], r["requirement_id"]) for r in draft}
        rows = read_rows(ROOT / f"evaluation/labels/ai_adjudicated/{split}.jsonl")
        validation[split] = validate_labels(split, rows, profiles, expected)
    sensitive_files = [ROOT / item for item in SENSITIVE if (ROOT / item).exists()]
    if len(sensitive_files) != len(SENSITIVE):
        raise FileNotFoundError("Held-out source artifact missing before sealing")
    if KEY_PATH.exists():
        raise FileExistsError(f"External key already exists: {KEY_PATH}")
    key = Fernet.generate_key()
    payload = io.BytesIO()
    with ZipFile(payload, "w", ZIP_DEFLATED) as bundle:
        for path in sensitive_files:
            bundle.write(path, path.relative_to(ROOT).as_posix())
    encrypted = Fernet(key).encrypt(payload.getvalue())
    sealed_path = ROOT / "evaluation/sealed/held_out.fernet"
    sealed_path.parent.mkdir(parents=True, exist_ok=True)
    sealed_path.write_bytes(encrypted)
    if Fernet(key).decrypt(sealed_path.read_bytes()) != payload.getvalue():
        raise ValueError("Sealed payload failed round-trip verification")
    descriptor = os.open(KEY_PATH, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(key)
    manifest = {
        "freeze_kind": "AI_ADJUDICATED_NOT_HUMAN_REVIEWED",
        "dataset_version": dataset_manifest["dataset_version"],
        "validation": validation,
        "public_sha256": {name: sha((ROOT / name).read_bytes()) for name in PUBLIC},
        "sealed_sha256": sha(encrypted),
        "sealed_plaintext_sha256": sha(payload.getvalue()),
        "sealed_member_sha256": {str(path.relative_to(ROOT)): sha(path.read_bytes()) for path in sensitive_files},
        "key_location": str(KEY_PATH),
        "held_out_access": "Encrypted bundle; key outside repository; never mount key in implementation/tuning process",
        "hand_label_deviation": "AI adjudication does not satisfy HireSense hand-labelling requirement",
    }
    FREEZE_PATH.write_text(json.dumps(manifest, indent=2) + "\n")
    for path in sensitive_files:
        path.unlink()
    print(f"AI freeze written to {FREEZE_PATH}; {sum(v['validated_references'] for v in validation.values())} exact references verified")


def verify():
    manifest = json.loads(FREEZE_PATH.read_text())
    if manifest["freeze_kind"] != "AI_ADJUDICATED_NOT_HUMAN_REVIEWED":
        raise ValueError("Wrong freeze kind")
    for name, expected in manifest["public_sha256"].items():
        if sha((ROOT / name).read_bytes()) != expected:
            raise ValueError(f"Changed frozen file: {name}")
    if sha((ROOT / "evaluation/sealed/held_out.fernet").read_bytes()) != manifest["sealed_sha256"]:
        raise ValueError("Changed sealed held-out payload")
    if any((ROOT / name).exists() for name in SENSITIVE):
        raise ValueError("Plaintext held-out artifact remains in repository")
    print("AI freeze checksums and held-out isolation verified")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["freeze", "verify"])
    command = parser.parse_args().command
    {"freeze": freeze, "verify": verify}[command]()
