"""Slice 7.4 Phase A: V2.3 deterministic corrections (domain duration, location, passage citation, mapping)."""
import json

import pytest

from scripts.evaluate_challenge import to_requirement
from scripts.validation_mapping import to_requirement_v2
from talentscout.assessment_v2 import geo
from talentscout.assessment_v2.domain import parse_requirement
from talentscout.domain.models import Classification, HiringRequirement
from tests.unit.test_assessment_v2 import FakeModel, cand, job, run


def exp_req(text, rid="e1", **kw):
    base = {"id": rid, "text": text, "classification": Classification.MANDATORY, "kind": "experience", "min_years": 3}
    base.update(kw)
    return HiringRequirement(**base)


def status(out, n=0):
    return out.assessment.assessments[n].status.value


# ---- requirement decomposition -------------------------------------------------------------------------------

def test_structured_capability_wins_over_text_extraction():
    r = exp_req("At least three years of professional Quillform work; coursework does not count.", required_skill="Quillform design",
                accepted_alternatives=["Quillform"], exclusions=["bootcamp"])
    parts = parse_requirement(r)
    assert parts.structured and ("quillform", "design") in [g.stems for g in parts.groups]
    assert "bootcamp" in parts.exclusions and "coursework" in parts.exclusions


def test_text_extraction_drops_duration_filler_and_exclusion_clauses():
    r = exp_req("At least five years of professional Zephyrdb development; bootcamp work, coursework and personal apps do not count.")
    parts = parse_requirement(r)
    stems_flat = {s for g in parts.groups for s in g.stems}
    assert stems_flat == {"zephyrdb"}  # no duration, "professional", "development", or exclusion words
    assert {"bootcamp work", "coursework", "personal apps"} <= set(parts.exclusions)


def test_extraction_handles_alternatives_examples_and_production_context():
    r = exp_req("At least four years of hands-on work building or maintaining quill libraries or fold systems in production; "
                "side projects do not count.")
    parts = parse_requirement(r)
    from talentscout.assessment_v2.lang import stems
    assert {g.stems for g in parts.groups} == {tuple(stems("quill libraries")), tuple(stems("fold systems"))}
    assert parts.professional_context and "production" in parts.professional_context
    r2 = exp_req("At least three years of ledger-risk work, such as Varnex, tail loss or Stressk stress.")
    from talentscout.assessment_v2.lang import stems
    assert tuple(stems("varnex")) in {g.stems for g in parse_requirement(r2).groups}


def test_total_experience_requirement_has_no_domain():
    assert not parse_requirement(exp_req("At least five years of experience.", min_years=5)).is_domain_specific


# ---- domain-specific duration -------------------------------------------------------------------------------

def test_domain_title_establishes_duration_and_code_calculates_it(tmp_path):
    c = cand(jobs=[job("Maintained dashboards.", "2019-01", "2023-01", title="Zephyrdb Engineer")])
    out = run(tmp_path, c, [exp_req("At least three years of Zephyrdb work.")])
    assert status(out) == "MET"
    assert out.assessment.assessments[0].evidence[0].exact_text == "Zephyrdb Engineer"


def test_exclusion_clause_removes_non_professional_roles(tmp_path):
    c = cand(jobs=[job("Learned Zephyrdb in a course project.", "2019-01", "2024-01", title="Bootcamp Student")])
    r = exp_req("At least three years of Zephyrdb work; bootcamp study does not count.")
    assert status(run(tmp_path, c, [r])) != "MET"


def test_modifier_is_not_optional_in_a_multiword_domain(tmp_path):
    c = cand(jobs=[job("Reviewed code.", "2018-01", "2024-01", title="Cloud Security Engineer")])
    assert status(run(tmp_path, c, [exp_req("At least four years in application security specifically.", min_years=4)])) != "MET"


def test_technology_mentioned_once_is_not_credited_for_the_whole_role(tmp_path):
    c = cand(jobs=[job("Maintained billing. Used Zephyrdb once for a report.", "2016-01", "2024-01")])
    r = HiringRequirement(id="s1", text="Three years of Zephyrdb.", classification=Classification.MANDATORY, kind="skill",
                          required_skill="Zephyrdb", min_years=3, required_depth="hands_on")
    assert status(run(tmp_path, c, [r])) != "MET"


def test_overlapping_roles_are_merged_not_added(tmp_path):
    c = cand(jobs=[job("Ran Zephyrdb clusters. Tuned Zephyrdb queries.", "2019-01", "2021-12", title="Zephyrdb Engineer"),
                   job("Contract Zephyrdb work. Zephyrdb migrations.", "2020-01", "2022-12", title="Zephyrdb Consultant")])
    assert status(run(tmp_path, c, [exp_req("At least five years of Zephyrdb work.", min_years=5)])) != "MET"  # 48 months, not 72
    assert status(run(tmp_path / "ok", c, [exp_req("At least four years of Zephyrdb work.", min_years=4)])) == "MET"


def test_explicit_capability_start_date_narrows_the_credited_period(tmp_path):
    c = cand(jobs=[job("Worked on the platform. Zephyrdb ownership since 2024-03. Zephyrdb tuning.", "2015-01", None,
                       title="Engineer")])
    assert status(run(tmp_path, c, [exp_req("At least five years of Zephyrdb work.", min_years=5)])) != "MET"


def test_missing_and_contradictory_dates_never_meet_and_never_exclude(tmp_path):
    undated = cand(jobs=[job("Zephyrdb integration. Zephyrdb interfaces.", None, None, title="Zephyrdb Engineer")])
    assert status(run(tmp_path, undated, [exp_req("At least three years of Zephyrdb work.")])) == "UNKNOWN"
    backwards = cand(jobs=[job("Zephyrdb work. Zephyrdb tuning.", "2024-01", "2019-01", title="Zephyrdb Engineer")])
    assert status(run(tmp_path / "b", backwards, [exp_req("At least three years of Zephyrdb work.")])) != "MET"


def test_open_ended_role_does_not_credit_the_current_partial_month(tmp_path):
    c = cand(jobs=[job("Zephyrdb ownership. Zephyrdb operations.", "2023-01", None, title="Zephyrdb Engineer")])
    # 2023-01 .. 2026-11 = 47 completed months at the fixed evaluation date
    assert status(run(tmp_path, c, [exp_req("At least four years of Zephyrdb work.", min_years=4)])) != "MET"
    assert status(run(tmp_path / "t", c, [exp_req("At least three years of Zephyrdb work.", min_years=3)])) == "MET"


def test_unseen_technology_and_wording(tmp_path):
    c = cand(jobs=[job("Built Quasarflux pipelines.", "2018-01", "2023-06", title="Quasarflux Developer")])
    assert status(run(tmp_path, c, [exp_req("Minimum 4 years in Quasarflux engineering.", min_years=4)])) == "MET"


def test_ids_do_not_change_duration_outcome(tmp_path):
    jobs = [job("Zephyrdb ops. Zephyrdb tuning.", "2018-01", "2023-01", title="Zephyrdb Engineer")]
    a = run(tmp_path / "a", cand("one", jobs), [exp_req("At least three years of Zephyrdb work.", "alpha")])
    b = run(tmp_path / "b", cand("zzz-9", jobs), [exp_req("At least three years of Zephyrdb work.", "Q-77")])
    assert status(a) == status(b) == "MET"


def test_no_dates_at_all_is_unknown_not_a_shortfall(tmp_path):
    c = cand(jobs=[])
    assert status(run(tmp_path, c, [exp_req("At least three years of Zephyrdb work.")])) == "UNKNOWN"


# ---- location -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("required,have,context,expected", [
    ("Cambridge, UK", "Cambridge", [], "UNKNOWN"),
    ("Cambridge, UK", "Cambridge, MA", [], "NOT_MET"),
    ("Cambridge, Massachusetts", "Cambridge, UK", [], "NOT_MET"),
    ("Cambridge, UK", "Cambridge, England", [], "MET"),
    ("Cambridge, UK", "Cambridge", ["Worked for a clinic in the UK."], "MET"),
    ("Cambridge, UK", "Cambridge", ["Moved from Massachusetts."], "NOT_MET"),
    ("Toronto, Canada", "toronto", [], "MET"),
    ("Dublin, Ireland", "Dublin, OH", [], "NOT_MET"),
    ("Munich", " MUNICH ", [], "MET"),
    ("Boston", "Cambridge, MA", [], "NOT_MET"),
    ("Washington, DC", "Washington, D.C.", [], "MET"),
    ("Springfield, IL", "Springfield, Missouri", [], "NOT_MET"),
    ("Toronto", None, [], "UNKNOWN"),
    ("Montreal", "Montréal", [], "MET"),
    ("Montreal, Quebec, Canada", "Montréal, QC", [], "MET"),
    ("Sydney", "Sydney NSW", [], "MET"),
    ("Sydney", "Melbourne VIC", [], "NOT_MET"),
    ("Singapore", "Singapore, SG", [], "MET"),
    ("Singapore", "Singapore (Jurong East)", [], "MET"),
    ("Seattle, Washington", "Remote (US)", [], "UNKNOWN"),
    ("London, United Kingdom", "United Kingdom (remote)", [], "UNKNOWN"),
    ("Seattle, Washington", "Seattle WA", [], "MET"),
    ("Portland, Oregon", "Portland OR", [], "UNKNOWN"),
])
def test_location_normalisation(required, have, context, expected):
    assert geo.compare(required, have, context)[0] == expected


def test_location_through_the_engine(tmp_path):
    r = HiringRequirement(id="l1", text="Based in Cambridge, UK.", classification=Classification.MANDATORY,
                          kind="location", location="Cambridge, UK")
    c = cand(jobs=[job("Genome pipelines.")])
    c = c.model_copy(update={"city": "Cambridge"})
    assert status(run(tmp_path, c, [r])) == "UNKNOWN"
    c2 = c.model_copy(update={"city": "Cambridge, MA"})
    assert status(run(tmp_path / "2", c2, [r])) == "NOT_MET"


# ---- batched passage identifiers ----------------------------------------------------------------------------

def _two_reqs():
    c = cand(jobs=[job("Owned the production Zephyrdb cluster. On call for the Zephyrdb estate.", "2019-01", "2024-01"),
                   job("Maintained the Quillform renderer.", "2015-01", "2018-12")])
    r1 = HiringRequirement(id="a", text="Production Zephyrdb ownership", classification=Classification.MANDATORY, kind="skill",
                           required_skill="Zephyrdb", production_required=True, required_depth="production_ownership")
    r2 = HiringRequirement(id="b", text="Quillform renderer work", classification=Classification.MANDATORY, kind="skill",
                           required_skill="Quillform", required_depth="hands_on")
    return c, r1, r2


def test_model_may_cite_any_shown_passage_for_the_requirement_it_supports(tmp_path):
    c, r1, r2 = _two_reqs()

    def decide(body):
        by_req = {r["requirement_id"]: r for r in body["requirements"]}
        other = by_req["r1"]["passage_ids"][0]
        return [{"requirement_id": "r1", "status": "MET", "evidence_passage_ids": [by_req["r1"]["passage_ids"][0]],
                 "justification": "ok", "remaining_uncertainty": ""},
                {"requirement_id": "r2", "status": "UNKNOWN", "evidence_passage_ids": [other], "justification": "", "remaining_uncertainty": ""}]
    out = run(tmp_path, c, [r1, r2], model=FakeModel(decide))
    assert out.assessment.assessments[0].status.value in {"MET", "UNKNOWN"}


def test_fabricated_and_missing_citations_are_rejected_with_distinct_codes(tmp_path):
    c, r1, _ = _two_reqs()
    # make r1 unresolved deterministically: ask for ownership the text only implies
    r1 = r1.model_copy(update={"required_skill": "Zephyrdb", "text": "Zephyrdb stewardship in production"})
    c = cand(jobs=[job("Kept the Zephyrdb estate healthy under heavy traffic.", "2019-01", "2024-01", title="Analyst")])
    for ids, code in ((["p99"], "MODEL_CITED_PASSAGE_NOT_PROVIDED"), ([], "MODEL_NO_CITATION")):
        model = FakeModel(lambda body, ids=ids: [{"requirement_id": "r1", "status": "MET", "evidence_passage_ids": ids,
                                                   "justification": "x", "remaining_uncertainty": ""}])
        out = run(tmp_path / code, c, [r1], model=model)
        assert status(out) != "MET" and code in out.flags[r1.id]


def test_passage_id_formatting_and_duplicates_are_normalised(tmp_path):
    r = HiringRequirement(id="a", text="Production Zephyrdb ownership", classification=Classification.MANDATORY, kind="skill",
                          required_skill="Zephyrdb", production_required=True, required_depth="production_ownership")
    c2 = cand(jobs=[job("Kept the Zephyrdb estate healthy under heavy traffic. Was paged for Zephyrdb incidents.", "2019-01", "2024-01", title="Analyst")])

    def decide(body):
        pid = body["requirements"][0]["passage_ids"][0]
        return [{"requirement_id": "r1", "status": "MET", "evidence_passage_ids": [pid.upper(), f" {pid} "],
                 "justification": "paged", "remaining_uncertainty": ""}]
    out = run(tmp_path, c2, [r], model=FakeModel(decide))
    assert "MODEL_CITED_PASSAGE_NOT_PROVIDED" not in out.flags[r.id] and "MODEL_NO_CITATION" not in out.flags[r.id]
    assert json.dumps(out.flags[r.id])  # flags are serialisable


# ---- requirement mapping --------------------------------------------------------------------------------------

RECORD = {"id": "X-R1", "text": "At least four years of Zephyrdb.", "classification": "MANDATORY", "kind": "experience",
          "location": None, "min_years": 4, "max_years": None, "skill": "Zephyrdb", "accepted_equivalents": ["Quillform"],
          "production_required": True, "ownership_required": True, "since": "2022", "context": None,
          "exclusions": ["coursework"], "evidence_expectation": "demonstrated"}


def test_mapping_v2_preserves_structured_fields_without_changing_meaning():
    new, old = to_requirement_v2(RECORD), to_requirement(RECORD)
    assert new.required_skill == "Zephyrdb" and new.exclusions == ["coursework"] and new.evidence_expectation == "demonstrated"
    assert new.accepted_alternatives == ["Quillform"] and new.ownership_required is True
    for key in ("text", "classification", "kind", "min_years", "max_years", "recency_after", "production_required"):
        assert getattr(new, key) == getattr(old, key)
    assert old.required_skill is None  # the original mapping dropped it (documented)


def test_mapping_v2_is_identical_for_records_without_extra_fields():
    rec = {**RECORD, "kind": "skill", "skill": "Zephyrdb", "context": None}
    rec.pop("exclusions")
    rec.pop("evidence_expectation")
    a, b = to_requirement(rec), to_requirement_v2(rec)
    for key in ("text", "required_skill", "required_depth", "accepted_alternatives", "production_required", "kind"):
        assert getattr(a, key) == getattr(b, key)
