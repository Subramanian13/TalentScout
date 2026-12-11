"""Publication step (run once by the dataset owner, needs the private keys): export the frozen synthetic evaluation labels
to evaluation/public_labels/ as plaintext, verifying each file against its ORIGINAL frozen checksum first.
Keys and backups stay outside the repository (~/.talentscout). Reviewers never need to run this script."""
import hashlib
import json
from pathlib import Path

from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[1]
HOME = Path.home() / ".talentscout"
OUT = ROOT / "evaluation/public_labels"
sha = lambda b: hashlib.sha256(b).hexdigest()


def main() -> None:
    OUT.mkdir(exist_ok=True)
    files = {}
    ai = json.loads((ROOT / "evaluation/ai_freeze.json").read_text())
    dev = (ROOT / "evaluation/labels/ai_adjudicated/development.jsonl").read_bytes()
    files["original_development.jsonl"] = (dev, ai["public_sha256"]["evaluation/labels/ai_adjudicated/development.jsonl"],
                                           "evaluation/ai_freeze.json public_sha256")
    held = Fernet((HOME / "keys/held_out_labels_v2.key").read_bytes().strip()).decrypt(
        (HOME / "backup/held_out_labels_v2.fernet").read_bytes())
    files["original_held_out.jsonl"] = (held, ai["sealed_member_sha256"]["evaluation/labels/ai_adjudicated/held_out.jsonl"],
                                        "evaluation/ai_freeze.json sealed_member_sha256")
    for name in ("challenge", "validation", "validation2"):
        freeze = json.loads((ROOT / f"evaluation/{name}/FREEZE.json").read_text())
        plain = Fernet((HOME / f"keys/{name}_labels_v1.key").read_bytes().strip()).decrypt(
            (ROOT / f"evaluation/{name}/sealed/{name}_labels.fernet").read_bytes())
        files[f"{name}.jsonl"] = (plain, freeze["labels_plaintext_sha256"], f"evaluation/{name}/FREEZE.json labels_plaintext_sha256")
    manifest = {}
    for fname, (data, expected, source) in files.items():
        if sha(data) != expected:
            raise SystemExit(f"{fname}: does not match the frozen checksum; nothing published")
        (OUT / fname).write_bytes(data)
        manifest[fname] = {"sha256": sha(data), "rows": len(data.splitlines()), "frozen_checksum_source": source}
    (OUT / "CHECKSUMS.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print("exported", ", ".join(manifest))


if __name__ == "__main__":
    main()
