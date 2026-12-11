import json
from collections import Counter
from pathlib import Path

import pytest

from scripts import annotations
from scripts.draft_annotations import draft_pair
from scripts.generate_data import generate

ROOT = Path(__file__).resolve().parents[2]


def test_employment_description_diversity_and_career_history():
    profiles, _ = generate()
    jobs = [job for profile in profiles for job in profile["jobs"]]
    descriptions = [job["description"] for job in jobs if job.get("description")]
    assert len(descriptions) >= 400
    assert len(set(descriptions)) / len(descriptions) >= 0.90
    assert sum(len(profile["jobs"]) >= 2 for profile in profiles) >= 150
    prefixes = Counter(" ".join(text.split()[:6]) for text in descriptions)
    assert prefixes.most_common(1)[0][1] / len(descriptions) < 0.15


def test_stratified_sample_counts_and_candidate_isolation():
    profiles = json.loads((ROOT / "data/profiles.json").read_text())
    briefs = json.loads((ROOT / "data/briefs.json").read_text())
    splits = annotations.sample(profiles, briefs)
    assert len(splits["development"]) == 100
    assert len(splits["held_out"]) == 50
    assert len({p["profile_id"] for rows in splits.values() for p in rows}) == 150
    for split, count in (("development", 20), ("held_out", 10)):
        assert set(Counter(p["brief_id"] for p in splits[split]).values()) == {count}
        assert any(71 <= int(p["profile_id"][1:]) <= 74 for p in splits[split] if p["brief_id"] == "B004")


def test_draft_provenance_and_no_runtime_metadata():
    profiles = json.loads((ROOT / "data/profiles.json").read_text())
    brief = json.loads((ROOT / "data/briefs.json").read_text())[0]
    allowed = {"id", "name", "title", "city", "years_experience", "skills", "summary", "jobs"}
    assert all(set(profile) <= allowed for profile in profiles)
    assert all("scenario" not in json.dumps(profile).lower() for profile in profiles)
    rows = draft_pair(brief, profiles[0])
    assert all(row["annotation_provenance"] == "AI_DRAFT" and row["review_status"] == "PENDING_REVIEW" for row in rows)
    source = (ROOT / "scripts/draft_annotations.py").read_text()
    assert "generation_manifest.json" not in source
    assert "sampling_frame" not in source


def test_freeze_rejects_unreviewed_draft_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(annotations, "ROOT", tmp_path)
    labels = tmp_path / "evaluation/labels"
    labels.mkdir(parents=True)
    row = {"brief_id": "B001", "profile_id": "P001", "requirement_id": "B001-R01",
           "requirement_status": "MET", "exact_evidence": "Bengaluru",
           "evidence_field_path": "city", "assessment_rationale": "Draft only",
           "eligibility": "QUALIFIED", "graded_relevance": 2,
           "reviewer_id": "", "reviewed_at": "", "annotation_provenance": "AI_DRAFT",
           "review_status": "PENDING_REVIEW"}
    (labels / "reviewed.jsonl").write_text(json.dumps(row) + "\n")
    with pytest.raises(ValueError):
        annotations.freeze()
