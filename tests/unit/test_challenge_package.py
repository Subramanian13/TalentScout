"""Slice 7.1: the independent challenge package is internally consistent and carries no labels or runtime code."""
import hashlib
import json
from pathlib import Path

PKG = Path(__file__).resolve().parents[2] / "evaluation/challenge/annotation_package"


def test_manifest_checksums_match_and_private_notes_are_excluded():
    manifest = json.loads((PKG / "MANIFEST.json").read_text())
    for name, digest in manifest["files_sha256"].items():
        assert hashlib.sha256((PKG / name).read_bytes()).hexdigest() == digest, name
    assert "design_notes.json" not in manifest["files_sha256"]
    assert not list(PKG.rglob("design_notes*")) and not list(PKG.rglob("private"))
    assert (manifest["profiles"], manifest["briefs"], manifest["pairs"]) == (50, 5, 60)
    assert manifest["requirement_rows"] == 540


def test_template_is_unlabelled_and_package_has_no_label_fields():
    rows = [json.loads(line) for line in (PKG / "annotation_template.jsonl").read_text().splitlines()]
    assert len(rows) == 540 and all(r["status"] == "" and r["evidence"] == [] for r in rows)
    forbidden = {"expected_status", "eligibility", "relevance", "ground_truth", "label", "labels"}

    def keys(obj):
        if isinstance(obj, dict):
            for k, v in obj.items():
                yield k
                yield from keys(v)
        elif isinstance(obj, list):
            for v in obj:
                yield from keys(v)

    for name in ("profiles.json", "briefs.json", "pairs.json"):
        assert not forbidden & set(keys(json.loads((PKG / name).read_text()))), name
