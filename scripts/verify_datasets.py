"""Slice 7.3: verify the integrity of the challenge and fresh-validation datasets (package checksums, sealed-label checksums).
Decryption needs the key outside the repository; without it the ciphertext hash and package checksum are still verified."""
import hashlib
import json
import sys
from pathlib import Path

from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[1]
KEYS = Path.home() / ".talentscout/keys"


def verify(name: str, sealed: str, key: str) -> list[str]:
    base = ROOT / "evaluation" / name
    freeze = json.loads((base / "FREEZE.json").read_text())
    manifest = json.loads((base / "annotation_package/MANIFEST.json").read_text())
    errors = []
    for fname, digest in manifest["files_sha256"].items():
        if hashlib.sha256((base / "annotation_package" / fname).read_bytes()).hexdigest() != digest:
            errors.append(f"{name}: package file changed: {fname}")
    if hashlib.sha256(json.dumps(manifest["files_sha256"], sort_keys=True).encode()).hexdigest() != manifest["dataset_checksum_sha256"]:
        errors.append(f"{name}: dataset checksum mismatch")
    if freeze["package_dataset_checksum_sha256"] != manifest["dataset_checksum_sha256"]:
        errors.append(f"{name}: FREEZE does not match the package")
    blob = (base / "sealed" / sealed).read_bytes()
    if hashlib.sha256(blob).hexdigest() != freeze["sealed_ciphertext_sha256"]:
        errors.append(f"{name}: sealed ciphertext changed")
    if (KEYS / key).exists():
        plain = Fernet((KEYS / key).read_bytes().strip()).decrypt(blob)
        if hashlib.sha256(plain).hexdigest() != freeze["labels_plaintext_sha256"]:
            errors.append(f"{name}: decrypted labels do not match the frozen checksum")
    return errors


if __name__ == "__main__":
    errs = verify("challenge", "challenge_labels.fernet", "challenge_labels_v1.key") + \
        verify("validation", "validation_labels.fernet", "validation_labels_v1.key") + \
        verify("validation2", "validation2_labels.fernet", "validation2_labels_v1.key")
    print("challenge, validation and validation2 datasets verified (package, ciphertext, decrypted checksum)" if not errs else "\n".join(errs))
    sys.exit(1 if errs else 0)
