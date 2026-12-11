import hashlib
import json
from collections import Counter
from datetime import date
from pathlib import Path

import pytest

from scripts import annotations
from scripts.draft_annotations import REQUIREMENTS, draft_pair
from scripts.generate_data import SEED, canonical, generate
from scripts.review_annotations import eligibility, validate_span
from talentscout.config import Settings
from talentscout.domain.models import (
    CandidateAssessment,
    CandidateProfile,
    Classification,
    Employment,
    EvidenceReference,
    ExecutionBudget,
    RequirementAssessment,
    RequirementStatus,
    SearchStrategy,
    employment_date_flags,
    validate_evidence,
)
from talentscout.domain.ports import ProfileRepository, SearchProvider, SessionRepository

ROOT = Path(__file__).resolve().parents[2]


def test_exact_profile_count_and_unique_ids():
    rows = json.loads((ROOT / "data/profiles.json").read_text())
    assert len(rows) == 250
    assert len({row["id"] for row in rows}) == 250


def test_seeded_generation_and_dataset_checksum():
    rows, _ = generate()
    manifest = json.loads((ROOT / "data/generation_manifest.json").read_text())
    assert manifest["seed"] == SEED
    assert canonical(rows) == (ROOT / "data/profiles.json").read_bytes()
    assert hashlib.sha256(canonical(rows)).hexdigest() == manifest["dataset_checksum_sha256"]


def test_five_brief_categories():
    briefs = json.loads((ROOT / "data/briefs.json").read_text())
    assert len(briefs) == 5
    assert {b["category"] for b in briefs} == {
        "clear", "vague", "complex", "hard-to-fill", "transferable-skills",
    }


def test_optional_fields_and_required_id():
    assert CandidateProfile(id="P999", jobs=[Employment(end=None)]).city is None
    with pytest.raises(ValueError):
        CandidateProfile(id="")


def test_bad_dates_preserved_and_flagged():
    bad = Employment(start="2026-99", end="2022-01")
    assert bad.start == "2026-99"
    assert "invalid_start" in employment_date_flags(bad, date(2026, 12, 9))
    reversed_job = Employment(start="2025-09", end="2022-03")
    assert "end_before_start" in employment_date_flags(reversed_job, date(2026, 12, 9))
    assert employment_date_flags(Employment(start="2022-01", end=None), date(2026, 12, 9)) == []


def test_messy_case_coverage_present():
    manifest = json.loads((ROOT / "data/generation_manifest.json").read_text())
    expected = {
        "missing_fields", "contradictory_dates", "inconsistent_terminology",
        "unsupported_skill_claims", "ambiguous_titles", "stale_experience",
        "prompt_injection", "overlapping_employment", "missing_job_descriptions",
        "duplicate_skill_aliases", "summary_employment_contradiction",
        "adjacent_transferable_skills",
    }
    assert expected <= manifest["messy_case_coverage"].keys()
    assert all(manifest["messy_case_coverage"][name] > 0 for name in expected)


def test_three_valued_mandatory_eligibility():
    def row(status):
        return RequirementAssessment(requirement_id="R", classification=Classification.MANDATORY,
                                     status=status)
    for status, result in ((RequirementStatus.MET, "QUALIFIED"),
                           (RequirementStatus.UNKNOWN, "PROVISIONAL"),
                           (RequirementStatus.NOT_MET, "EXCLUDED")):
        assert CandidateAssessment(profile_id="P", assessments=[row(status)]).eligibility == result
    assert CandidateAssessment(profile_id="P", assessments=[row(RequirementStatus.UNKNOWN),
                               row(RequirementStatus.NOT_MET)]).eligibility == "EXCLUDED"


def test_exact_evidence_and_review_span_validation():
    profile = {"id": "P", "jobs": [{"description": "Owned Kafka pipelines"}]}
    reference = EvidenceReference(profile_id="P", field_path="jobs.0.description",
                                  exact_text="Kafka pipelines", employment_record_index=0)
    assert validate_evidence(CandidateProfile.model_validate(profile), reference)
    assert not validate_evidence(CandidateProfile.model_validate(profile),
                                 reference.model_copy(update={"exact_text": "Spark"}))
    assert validate_span(profile, {"exact_evidence": "Owned Kafka pipelines",
                                   "evidence_field_path": "jobs.0.description"})
    assert not validate_span(profile, {"exact_evidence": "Spark",
                                       "evidence_field_path": "jobs.0.description"})


def test_sampling_split_isolation_and_checksums():
    profiles = json.loads((ROOT / "data/profiles.json").read_text())
    briefs = json.loads((ROOT / "data/briefs.json").read_text())
    first = annotations.sample(profiles, briefs)
    assert first == annotations.sample(profiles, briefs)
    assert Counter(p["brief_id"] for p in first["development"]) == dict.fromkeys(REQUIREMENTS, 20)
    assert Counter(p["brief_id"] for p in first["held_out"]) == dict.fromkeys(REQUIREMENTS, 10)
    assert not {(p["brief_id"], p["profile_id"]) for p in first["development"]} & {
        (p["brief_id"], p["profile_id"]) for p in first["held_out"]
    }
    assert not {p["profile_id"] for p in first["development"]} & {
        p["profile_id"] for p in first["held_out"]
    }
    manifest = json.loads((ROOT / "evaluation/splits/manifest.json").read_text())
    for split, pairs in first.items():
        path = ROOT / f"evaluation/splits/{split}.json"
        assert json.loads(path.read_text()) == pairs
        assert annotations.digest(path) == manifest[f"{split}_sha256"]


def test_drafts_are_separate_pending_and_complete():
    development = ROOT / "evaluation/annotation/development_draft.jsonl"
    rows = [json.loads(line) for line in development.read_text().splitlines()]
    assert len({(r["brief_id"], r["profile_id"]) for r in rows}) == 100
    assert all(r["annotation_provenance"] == "AI_DRAFT" and
               r["review_status"] == "PENDING_REVIEW" for r in rows)
    held_out = ROOT / "evaluation/annotation/held_out_draft.jsonl"
    if (ROOT / "evaluation/ai_freeze.json").exists():
        assert not held_out.exists()
        assert (ROOT / "evaluation/sealed/held_out.fernet").exists()
    else:
        held_rows = [json.loads(line) for line in held_out.read_text().splitlines()]
        assert len({(r["brief_id"], r["profile_id"]) for r in held_rows}) == 50
        assert all(r["annotation_provenance"] == "AI_DRAFT" and
                   r["review_status"] == "PENDING_REVIEW" for r in held_rows)
    brief = json.loads((ROOT / "data/briefs.json").read_text())[0]
    profile = json.loads((ROOT / "data/profiles.json").read_text())[0]
    assert draft_pair(brief, profile) == draft_pair(brief, profile)


def test_freeze_rejects_unreviewed_labels(tmp_path, monkeypatch):
    monkeypatch.setattr(annotations, "ROOT", tmp_path)
    labels = tmp_path / "evaluation/labels"
    labels.mkdir(parents=True)
    with pytest.raises(SystemExit):
        annotations.freeze()
    draft = {
        "brief_id": "B001", "profile_id": "P001", "requirement_id": "R01",
        "requirement_status": "UNKNOWN", "exact_evidence": "", "evidence_field_path": "",
        "assessment_rationale": "No evidence", "eligibility": "PROVISIONAL",
        "graded_relevance": 1, "reviewer_id": "", "reviewed_at": "",
        "annotation_provenance": "AI_DRAFT", "review_status": "PENDING_REVIEW",
    }
    (labels / "reviewed.jsonl").write_text(json.dumps(draft) + "\n")
    with pytest.raises(ValueError):
        annotations.freeze()


def test_separate_budgets_and_contracts():
    budget = ExecutionBudget(max_candidates=50, max_model_calls=10)
    assert budget.max_assessments != budget.max_model_calls
    assert budget.max_profiles_in_memory <= 1000
    assert SearchStrategy(query="backend", top_k=20, cursor="abc").cursor == "abc"
    assert hasattr(ProfileRepository, "get_many") and hasattr(ProfileRepository, "delete")
    assert hasattr(SearchProvider, "update_profile") and hasattr(SearchProvider, "delete_profile")
    assert hasattr(SessionRepository, "save")
    assert eligibility([{"classification": "MANDATORY", "requirement_status": "UNKNOWN"}]) == "PROVISIONAL"


def test_secret_excluded_from_repr_and_dump():
    settings = Settings(_env_file=None, llm_api_key="do-not-print")
    assert "do-not-print" not in repr(settings)
    assert "llm_api_key" not in settings.model_dump()
