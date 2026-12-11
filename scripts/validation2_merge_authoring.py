"""Slice 7.4: merge the four author directories of the independent V2.3 benchmark into evaluation/validation2/authoring.
Structural only (no labels exist). Historical: the per-batch scratch notes (a*/private/design_notes.json) are not published; the merged
result (authoring/private/design_notes.json, checksummed through the package) is. Usage: TALENTSCOUT_VALSET=validation2 python -m scripts.validation2_merge_authoring"""
import json
from pathlib import Path

AUTH = Path(__file__).resolve().parents[1] / "evaluation/validation2/authoring"


def main() -> None:
    profiles, briefs, pairs, notes = [], [], [], []
    for d in sorted(AUTH.glob("a[0-9]")):
        profiles += json.loads((d / "profiles.json").read_text())
        briefs += json.loads((d / "briefs.json").read_text())
        pairs += json.loads((d / "pairs.json").read_text())
        notes += json.loads((d / "private/design_notes.json").read_text())
    briefs.sort(key=lambda b: b["id"])
    (AUTH / "profiles.json").write_text(json.dumps(profiles, indent=1, ensure_ascii=False) + "\n")
    (AUTH / "briefs.json").write_text(json.dumps(briefs, indent=1, ensure_ascii=False) + "\n")
    (AUTH / "pairs.json").write_text(json.dumps(pairs, indent=1) + "\n")
    (AUTH / "private").mkdir(exist_ok=True)
    (AUTH / "private/design_notes.json").write_text(json.dumps(notes, indent=1, ensure_ascii=False) + "\n")
    print(len(profiles), "profiles", len(briefs), "briefs", len(pairs), "pairs")


if __name__ == "__main__":
    main()
