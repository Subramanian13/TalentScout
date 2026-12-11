"""Slice 7.3: merge primary annotations with blind adjudications into ONE label file (scratch path), recording each row's source.
Agreed second-annotated rows keep the primary row; disagreements take the adjudicated row; everything else is the primary row.
Usage: validation_merge_labels.py <workspace> <out.jsonl>"""
import json
import os
import sys
from pathlib import Path


def main(work: Path, out: Path) -> None:
    rows = []
    for bid in sorted(p.name for p in work.iterdir() if p.is_dir() and p.name[:1] in {"V", "W"}):
        adj = {}
        f = work / bid / "adjudication/adjudicated.json"
        if f.exists():
            adj = {(a["profile_id"], a["requirement_id"]): a for a in json.loads(f.read_text())}
        second = {(r["profile_id"], r["requirement_id"]) for r in
                  (json.loads(x) for x in (work / bid / "second/annotations.jsonl").read_text().splitlines() if x.strip())}
        for line in (work / bid / "primary/annotations.jsonl").read_text().splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            key = (r["profile_id"], r["requirement_id"])
            if key in adj:
                a = adj[key]
                r.update(status=a["final_status"], evidence=a["final_evidence"], rationale=a["final_rationale"],
                         ambiguity=a["final_ambiguity"], ambiguity_note=a["final_ambiguity_note"],
                         annotator_id="adjudicator-1", annotator_type="INDEPENDENT_AI", label_source="adjudicated")
            else:
                r["label_source"] = "primary_confirmed_by_second" if key in second else "primary_only"
            rows.append(r)
    order = {(r["brief_id"], r["profile_id"], r["requirement_id"]): i for i, r in enumerate(
        json.loads(x) for x in (Path(__file__).resolve().parents[1] / f"evaluation/{os.environ.get('TALENTSCOUT_VALSET', 'validation')}/annotation_package/annotation_template.jsonl")
        .read_text().splitlines())}
    rows.sort(key=lambda r: order[(r["brief_id"], r["profile_id"], r["requirement_id"])])
    out.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    print(len(rows), "rows")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
