"""Slice 7.3: validate, derive eligibility for, checksum, encrypt and back up the independent fresh-validation labels.

Independent of the assessment engine. Eligibility policy (documented in the rubric): any MANDATORY NOT_MET ->
EXCLUDED; else any MANDATORY UNKNOWN -> PROVISIONAL; else QUALIFIED. The plaintext labels are written only to a
temporary path the caller supplies; the repository gets the ciphertext and the checksum manifest only.
Usage: validation_freeze_labels.py <annotations.jsonl>
"""
import hashlib
import json
import os
import sys
from collections import Counter
from pathlib import Path

from cryptography.fernet import Fernet

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.validation_package import PKG, ROOT, VALSET, validate_annotations

HOME = Path.home() / ".talentscout"
KEY = HOME / f"keys/{VALSET}_labels_v1.key"
BACKUP = HOME / f"backup/{VALSET}_labels_v1.fernet"
SEALED = ROOT / f"evaluation/{VALSET}/sealed/{VALSET}_labels.fernet"
FREEZE = ROOT / f"evaluation/{VALSET}/FREEZE.json"


def derive(rows: list[dict]) -> list[dict]:
    by_pair: dict[tuple, list[dict]] = {}
    for r in rows:
        by_pair.setdefault((r["brief_id"], r["profile_id"]), []).append(r)
    out = []
    for items in by_pair.values():
        mandatory = [r["status"] for r in items if r["classification"] == "MANDATORY"]
        eligibility = ("EXCLUDED" if "NOT_MET" in mandatory else "PROVISIONAL" if "UNKNOWN" in mandatory else "QUALIFIED")
        relevance = {"EXCLUDED": 0, "PROVISIONAL": 1, "QUALIFIED": 2}[eligibility]
        for r in items:
            out.append({**r, "requirement_status": r["status"], "eligibility": eligibility,
                        "graded_relevance": relevance, "evidence_references": r["evidence"]})
    order = {(r["brief_id"], r["profile_id"], r["requirement_id"]): i for i, r in enumerate(rows)}
    return sorted(out, key=lambda r: order[(r["brief_id"], r["profile_id"], r["requirement_id"])])


def main(path: Path) -> None:
    errors = validate_annotations(path)
    if errors:
        sys.exit("annotation validation failed:\n" + "\n".join(errors[:40]))
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    if {r["annotator_type"] for r in rows} != {"INDEPENDENT_AI"}:
        sys.exit("provenance must be INDEPENDENT_AI for every row")
    labels = derive(rows)
    plain = ("\n".join(json.dumps(r, sort_keys=True) for r in labels) + "\n").encode()
    digest = hashlib.sha256(plain).hexdigest()
    for d in (HOME, HOME / "keys", HOME / "backup"):
        d.mkdir(mode=0o700, exist_ok=True)
        os.chmod(d, 0o700)
    if KEY.exists() or SEALED.exists() or FREEZE.exists():
        sys.exit("already frozen; refusing to overwrite")
    key = Fernet.generate_key()
    fd = os.open(KEY, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.write(fd, key)
    os.close(fd)
    blob = Fernet(key).encrypt(plain)
    SEALED.parent.mkdir(parents=True, exist_ok=True)
    SEALED.write_bytes(blob)
    BACKUP.write_bytes(blob)
    os.chmod(BACKUP, 0o600)
    assert hashlib.sha256(Fernet(KEY.read_bytes().strip()).decrypt(BACKUP.read_bytes())).hexdigest() == digest
    pairs = {(r["brief_id"], r["profile_id"]): r["eligibility"] for r in labels}
    manifest = {
        "label_provenance": "INDEPENDENT_AI (not human ground truth)",
        "annotators": sorted({r["annotator_id"] for r in rows}),
        "rows": len(rows), "pairs": len(pairs),
        "package_dataset_checksum_sha256": json.loads((PKG / "MANIFEST.json").read_text())["dataset_checksum_sha256"],
        "labels_plaintext_sha256": digest, "sealed_ciphertext_sha256": hashlib.sha256(blob).hexdigest(),
        "sealed_path": str(SEALED.relative_to(ROOT)), "backup_path": str(BACKUP), "key_path": str(KEY),
        "key_in_repository": False,
        "status_counts": dict(Counter(r["status"] for r in rows)),
        "eligibility_counts": dict(Counter(pairs.values())),
        "ambiguity_counts": dict(Counter(r["ambiguity"] for r in rows)),
        "derivation": "any MANDATORY NOT_MET -> EXCLUDED; else any MANDATORY UNKNOWN -> PROVISIONAL; else QUALIFIED; "
                      "graded_relevance = 0/1/2 (no 'strongly qualified' grade)",
        "label_sources": dict(Counter(r.get("label_source", "primary") for r in rows)),
        "agreement_report": json.loads((ROOT / ("outputs/slice73" if VALSET == "validation" else f"outputs/slice74/{VALSET}") / "annotation_agreement.json").read_text()),
        "frozen_before_any_prediction": True}
    FREEZE.write_text(json.dumps(manifest, indent=2) + "\n")
    print(json.dumps({k: v for k, v in manifest.items() if k not in ("annotators",)}, indent=1))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
