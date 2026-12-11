"""Slice 7.4: benchmark requirement mapping v2 (a mapping correction, separate from any assessment change).

The mapping used so far (`scripts.evaluate_challenge.to_requirement`, kept unchanged for the frozen V2.2 results) dropped
structured fields: the capability (`skill`) of non-skill requirements, `ownership_required` as an attribute, the working
context of skill requirements, and any `exclusions` / `evidence_expectation` the authored requirement carries. This
version preserves every structured field that exists in the authored record and never changes the requirement meaning.
For the Slice 7.3 validation briefs the authored records contain no exclusions or evidence_expectation keys and
`skill` is null for experience requirements, so the correction is expected to have a small or no measured effect."""
from scripts.evaluate_challenge import parse_since
from talentscout.domain.models import Classification, HiringRequirement


def to_requirement_v2(r: dict) -> HiringRequirement:
    depth = ("production_ownership" if r["production_required"] and r["ownership_required"] else
             "ownership" if r["ownership_required"] else "production" if r["production_required"] else None)
    base = {"id": r["id"], "text": r["text"], "classification": Classification(r["classification"]),
            "min_years": r["min_years"], "max_years": r["max_years"], "recency_after": parse_since(r["since"]),
            "production_required": bool(r["production_required"]), "ownership_required": bool(r["ownership_required"]),
            "required_skill": r.get("skill") or None,
            "accepted_alternatives": list(r.get("accepted_equivalents") or []),
            "exclusions": list(r["exclusions"]) if r.get("exclusions") else None,
            "evidence_expectation": r.get("evidence_expectation") or None}
    if r["kind"] == "location":
        return HiringRequirement(**base, kind="location", location=r["location"])
    if r["kind"] == "experience":
        return HiringRequirement(**base, kind="experience")
    if r["kind"] == "skill":
        return HiringRequirement(**base, kind="skill", required_depth=depth, work_context=r.get("context") or None)
    return HiringRequirement(**base, kind="context", work_context=r["context"] or r["text"], required_depth=depth)
