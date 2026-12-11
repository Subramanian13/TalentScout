import json

import pytest

from scripts.adjudicate_ai_annotations import adjudicate, validate_references
from scripts.freeze_ai_adjudicated import FREEZE_PATH, ROOT, SENSITIVE, validate_labels


def test_ai_adjudication_uses_raw_evidence_and_no_human_identity():
    profile = {"id": "P900", "city": "Bengaluru", "jobs": []}
    row = {"brief_id": "B001", "profile_id": "P900", "requirement_id": "B001-R01",
           "requirement_status": "UNKNOWN", "exact_evidence": "", "evidence_field_path": "",
           "classification": "MANDATORY", "eligibility": "PROVISIONAL", "graded_relevance": 1}
    result = adjudicate(profile, row)
    assert result["requirement_status"] == "MET"
    assert result["annotation_provenance"] == "AI_ADJUDICATED"
    assert result["review_status"] == "AI_ADJUDICATED"
    assert not result.get("reviewer_id")
    assert validate_references(profile, result)


def test_ai_freeze_validator_rejects_unreviewed_and_invalid_evidence():
    profile = {"id": "P900", "city": "Bengaluru", "jobs": []}
    row = {"brief_id": "B001", "profile_id": "P900", "requirement_id": "B001-R01",
           "classification": "MANDATORY", "requirement_status": "MET",
           "exact_evidence": "Bengaluru", "evidence_field_path": "city",
           "evidence_references": [{"profile_id": "P900", "field_path": "city", "exact_text": "Bengaluru"}],
           "eligibility": "QUALIFIED", "graded_relevance": 2,
           "annotation_provenance": "AI_DRAFT", "review_status": "PENDING_REVIEW"}
    key = {("B001", "P900", "B001-R01")}
    with pytest.raises(ValueError, match="provenance"):
        validate_labels("development", [row], {"P900": profile}, key)
    row["annotation_provenance"] = "AI_ADJUDICATED"
    row["review_status"] = "AI_ADJUDICATED"
    row["exact_evidence"] = "Mumbai"
    with pytest.raises(ValueError, match="evidence"):
        validate_labels("development", [row], {"P900": profile}, key)


def test_frozen_manifest_and_no_plaintext_held_out():
    if not FREEZE_PATH.exists():
        pytest.skip("Freeze not yet created")
    manifest = json.loads(FREEZE_PATH.read_text())
    assert manifest["freeze_kind"] == "AI_ADJUDICATED_NOT_HUMAN_REVIEWED"
    assert manifest["validation"]["development"]["pairs"] == 100
    assert manifest["validation"]["held_out"]["pairs"] == 50
    assert all(not (ROOT / path).exists() for path in SENSITIVE)
    assert (ROOT / "evaluation/sealed/held_out.fernet").exists()
