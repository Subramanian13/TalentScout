import hashlib
import json
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from scripts.annotations import digest, sample
from scripts.generate_data import canonical, generate
from talentscout.config import Settings
from talentscout.domain.models import (
    CandidateAssessment,
    CandidateProfile,
    Classification,
    Eligibility,
    Employment,
    EvidenceReference,
    RequirementAssessment,
    RequirementStatus,
    employment_date_flags,
    validate_evidence,
)

ROOT = Path(__file__).resolve().parents[2]


def test_dataset_reproducible_and_unique():
    profiles, coverage = generate()
    assert len(profiles) == len({p["id"] for p in profiles}) == 250
    assert canonical(profiles) == (ROOT / "data/profiles.json").read_bytes()
    manifest = json.loads((ROOT / "data/generation_manifest.json").read_text())
    assert manifest["dataset_checksum_sha256"] == hashlib.sha256(canonical(profiles)).hexdigest()
    assert all(count > 0 for count in coverage.values())
    assert any("city" not in p for p in profiles)
    assert any(j["end"] is None for p in profiles for j in p.get("jobs", []))
    assert all(CandidateProfile.model_validate(p).id for p in profiles)


def test_briefs_and_splits():
    briefs = json.loads((ROOT / "data/briefs.json").read_text())
    assert len(briefs) == 5
    assert {b["category"] for b in briefs} == {"clear", "vague", "complex", "hard-to-fill", "transferable-skills"}
    profiles = json.loads((ROOT / "data/profiles.json").read_text())
    splits = sample(profiles, briefs)
    assert len(splits["development"]) == 100
    assert len(splits["held_out"]) == 50
    assert not {tuple(p.values()) for p in splits["development"]} & {tuple(p.values()) for p in splits["held_out"]}
    assert not {p["profile_id"] for p in splits["development"]} & {p["profile_id"] for p in splits["held_out"]}
    for name, pairs in splits.items():
        path = ROOT / f"evaluation/splits/{name}.json"
        assert pairs == json.loads(path.read_text())
        manifest = json.loads((ROOT / "evaluation/splits/manifest.json").read_text())
        assert digest(path) == manifest[f"{name}_sha256"]


def test_dates_and_optional_fields():
    assert CandidateProfile(id="X").city is None
    with pytest.raises(ValidationError):
        CandidateProfile()
    bad = Employment(start="2025-09", end="2022-03")
    assert bad.start == "2025-09"
    assert employment_date_flags(bad, date(2026, 12, 9)) == ["end_before_start"]
    assert employment_date_flags(Employment(start="2022-99", end=None), date(2026, 12, 9)) == ["invalid_start"]


def test_eligibility_and_exact_evidence():
    def assessment(status):
        return RequirementAssessment(requirement_id="R", classification=Classification.MANDATORY, status=status)
    assert CandidateAssessment(profile_id="X", assessments=[assessment(RequirementStatus.MET)]).eligibility == Eligibility.QUALIFIED
    assert CandidateAssessment(profile_id="X", assessments=[assessment(RequirementStatus.UNKNOWN)]).eligibility == Eligibility.PROVISIONAL
    assert CandidateAssessment(profile_id="X", assessments=[assessment(RequirementStatus.NOT_MET)]).eligibility == Eligibility.EXCLUDED
    p = CandidateProfile(id="X", jobs=[Employment(description="Built Kafka pipelines")])
    e = EvidenceReference(profile_id="X", field_path="jobs.0.description", exact_text="Kafka pipelines", employment_record_index=0)
    assert validate_evidence(p, e)
    assert not validate_evidence(p, e.model_copy(update={"exact_text": "Spark"}))
    assert not validate_evidence(p, e.model_copy(update={"profile_id": "Y"}))


def test_settings_secret():
    settings = Settings(_env_file=None, llm_api_key="example-secret")
    assert "example-secret" not in repr(settings)
    assert "llm_api_key" not in settings.model_dump()
