"""Sample unlabelled pairs, validate manual reviews, and freeze only reviewed labels."""
import argparse
import hashlib
import json
import random
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SEED = 84017


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sample(profiles, briefs):
    """Stratify by generation design frames; these are sampling cues, never labels."""
    valid = {p["id"] for p in profiles}
    rng = random.Random(SEED)
    positive_frames = {
        "B001": (list(range(1, 25)), 6, 2),
        "B002": (list(range(25, 55)), 6, 2),
        "B003": (list(range(55, 71)), 5, 2),
        "B004": (list(range(71, 75)), 2, 1),
        "B005": (list(range(77, 97)), 6, 2),
    }
    challenge = list(range(97, 150))
    ordinary = list(range(150, 251))
    rng.shuffle(challenge)
    rng.shuffle(ordinary)
    used = set()
    output = {"development": [], "held_out": []}
    for brief in briefs:
        bid = brief["id"]
        ids, dev_positive, held_positive = positive_frames[bid]
        ids = ids.copy()
        rng.shuffle(ids)
        for split, count, positive_count, near_count in (
            ("development", 20, dev_positive, 4),
            ("held_out", 10, held_positive, 2),
        ):
            selected = ids[:positive_count]
            del ids[:positive_count]
            selected += challenge[:near_count]
            del challenge[:near_count]
            ordinary_count = count - positive_count - near_count
            selected += ordinary[:ordinary_count]
            del ordinary[:ordinary_count]
            for number in selected:
                pid = f"P{number:03d}"
                if pid not in valid or pid in used:
                    raise ValueError("Sampling frame has missing or duplicate profile")
                used.add(pid)
                output[split].append({"brief_id": bid, "profile_id": pid})
    return output


def prepare():
    if (ROOT / "evaluation/ai_freeze.json").exists():
        raise RuntimeError("AI evaluation is frozen; sampling cannot be regenerated")
    profiles = json.loads((ROOT / "data/profiles.json").read_text())
    briefs = json.loads((ROOT / "data/briefs.json").read_text())
    for split, pairs in sample(profiles, briefs).items():
        path = ROOT / f"evaluation/splits/{split}.json"
        path.write_text(json.dumps(pairs, indent=2) + "\n")
    manifest = {"seed": SEED, "method": "seeded stratified frame: design-pool candidates, hard-case pool P097-P149 and ordinary pool P150-P250; global candidate disjointness; no retrieval or final labels", "development_pairs": 100, "held_out_pairs": 50, "prevalence_warning": "Stratified judged set does not represent natural candidate prevalence",
                "development_sha256": digest(ROOT / "evaluation/splits/development.json"),
                "held_out_sha256": digest(ROOT / "evaluation/splits/held_out.json")}
    (ROOT / "evaluation/splits/manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print("Prepared 100 development and 50 held-out unlabelled pairs")


def review():
    required = {"brief_id", "profile_id", "requirement_id", "requirement_status", "exact_evidence", "evidence_field_path", "assessment_rationale", "eligibility", "graded_relevance", "reviewer_id", "reviewed_at"}
    labels = ROOT / "evaluation/labels/reviewed.jsonl"
    if not labels.exists():
        print("No reviewed labels exist; use review_annotations.py to confirm pairs and export")
        return False
    rows = [json.loads(line) for line in labels.read_text().splitlines() if line.strip()]
    if not rows or any(required - row.keys() for row in rows):
        raise ValueError("Reviewed labels are empty or missing required fields")
    if any(row["requirement_status"] not in {"MET", "NOT_MET", "UNKNOWN"} or row["graded_relevance"] not in range(4) for row in rows):
        raise ValueError("Invalid status or relevance")
    if any(not row["reviewer_id"].strip() or not row["reviewed_at"].strip() or "REPLACE" in row["assessment_rationale"] or row.get("review_status") != "REVIEWED" or row.get("annotation_provenance") != "HUMAN_REVIEWED" for row in rows):
        raise ValueError("Reviewer identity, review time and actual rationale are required")
    expected = {(p["brief_id"], p["profile_id"]) for split in ("development", "held_out") for p in json.loads((ROOT / f"evaluation/splits/{split}.json").read_text())}
    observed = {(row["brief_id"], row["profile_id"]) for row in rows}
    if observed != expected:
        raise ValueError("Reviewed labels must cover exactly all sampled brief-profile pairs")
    from scripts.draft_annotations import REQUIREMENTS

    expected_requirements = {(bid, pid, f"{bid}-{requirement[0]}") for bid, pid in expected for requirement in REQUIREMENTS[bid]}
    observed_requirements = [(row["brief_id"], row["profile_id"], row["requirement_id"]) for row in rows]
    if len(observed_requirements) != len(set(observed_requirements)) or set(observed_requirements) != expected_requirements:
        raise ValueError("Reviewed labels must cover each sampled requirement exactly once")
    print(f"Validated {len(rows)} annotation rows; human provenance requires manual verification")
    return True


def freeze():
    if not review():
        raise SystemExit("Cannot freeze unreviewed labels")
    paths = [ROOT / p for p in ("data/profiles.json", "data/briefs.json", "data/generation_manifest.json", "evaluation/rubric.md", "evaluation/labels/reviewed.jsonl", "evaluation/splits/development.json", "evaluation/splits/held_out.json", "evaluation/splits/manifest.json")]
    manifest = {str(path.relative_to(ROOT)): digest(path) for path in paths}
    (ROOT / "evaluation/freeze.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print("Recorded freeze checksums. Reviewer provenance must be verified outside this utility.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["prepare", "review", "freeze"])
    command = parser.parse_args().command
    {"prepare": prepare, "review": review, "freeze": freeze}[command]()
