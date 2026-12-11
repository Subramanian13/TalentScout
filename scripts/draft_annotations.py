"""Conservative AI-authored draft annotations from raw briefs and profile fields.

This utility never reads generation metadata. Output is not human ground truth.
"""
import argparse
import html
import json
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

from talentscout.domain.models import CandidateProfile, EvidenceReference, validate_evidence

ROOT = Path(__file__).resolve().parents[1]
AS_OF = date(2026, 12, 9)
# Fixed rubric interpretation, not a learned parser or a production assessment engine.
REQUIREMENTS = {
    "B001": [
        ("R01", "Bengaluru location", "MANDATORY", "city", ["Bengaluru"]),
        ("R02", "5–8 years experience", "MANDATORY", "years_experience", []),
        ("R03", "Strong production Java", "MANDATORY", "work", ["Java"]),
        ("R04", "Strong production Kafka", "MANDATORY", "work", ["Kafka"]),
        ("R05", "Scalable distributed systems experience", "MANDATORY", "work", ["distributed", "scalable"]),
        ("R06", "Product engineering", "PREFERRED", "work", ["product", "customer-facing"]),
    ],
    "B002": [
        ("R01", "5+ years software engineering (fixed clarification)", "MANDATORY", "years_experience", []),
        ("R02", "Production AI-powered product delivery (fixed clarification)", "MANDATORY", "work", ["AI-powered product", "AI-assisted workflows"]),
        ("R03", "Direct customer collaboration (fixed clarification)", "MANDATORY", "work", ["customer teams", "customer feedback loops"]),
        ("R04", "Python", "PREFERRED", "work", ["Python"]),
        ("R05", "Model evaluation", "PREFERRED", "work", ["evaluated outputs", "evaluation pipelines"]),
    ],
    "B003": [
        ("R01", "7+ years engineering", "MANDATORY", "years_experience", []),
        ("R02", "Production Python", "MANDATORY", "work", ["Python"]),
        ("R03", "Production Spark", "MANDATORY", "work", ["Spark"]),
        ("R04", "Production Kafka", "MANDATORY", "work", ["Kafka"]),
        ("R05", "Production Airflow", "MANDATORY", "work", ["Airflow"]),
        ("R06", "Data quality ownership", "MANDATORY", "work", ["data quality"]),
        ("R07", "Incident response ownership", "MANDATORY", "work", ["incident", "on-call"]),
        ("R08", "Hands-on platform work since 2023", "MANDATORY", "recent_platform", ["platform"]),
        ("R09", "Apache Iceberg", "PREFERRED", "work", ["Iceberg"]),
        ("R10", "Mentoring", "PREFERRED", "work", ["mentor"]),
    ],
    "B004": [
        ("R01", "Bengaluru location", "MANDATORY", "city", ["Bengaluru"]),
        ("R02", "8+ years experience", "MANDATORY", "years_experience", []),
        ("R03", "Personally owned production multi-tenant streaming platform", "MANDATORY", "work", ["Owned a production multi-tenant streaming platform"]),
        ("R04", "Production Kafka", "MANDATORY", "work", ["Kafka"]),
        ("R05", "Production Spark", "MANDATORY", "work", ["Spark"]),
        ("R06", "Production Airflow", "MANDATORY", "work", ["Airflow"]),
        ("R07", "Production Kubernetes", "MANDATORY", "work", ["Kubernetes"]),
        ("R08", "Production Apache Iceberg", "MANDATORY", "work", ["Apache Iceberg"]),
        ("R09", "On-call ownership since 2022", "MANDATORY", "recent_oncall", ["on-call"]),
        ("R10", "Customer-facing product experience", "PREFERRED", "work", ["customer-facing product"]),
    ],
    "B005": [
        ("R01", "Production event-stream processing", "MANDATORY", "work", ["event-driven", "streaming", "event-stream", "event streams"]),
        ("R02", "Distributed service ownership", "MANDATORY", "work", ["distributed service", "distributed systems"]),
        ("R03", "JVM development", "MANDATORY", "work", ["Java", "JVM", "Scala", "Kotlin"]),
        ("R04", "Operational production message broker experience", "MANDATORY", "work", ["Kafka", "Pulsar", "message broker"]),
        ("R05", "Kafka", "PREFERRED", "work", ["Kafka"]),
        ("R06", "Java", "PREFERRED", "work", ["Java"]),
    ],
}


def source(profile, field):
    if field in {"city", "years_experience"}:
        value = profile.get(field)
        return [(field, str(value))] if value is not None else []
    result = []
    for index, job in enumerate(profile.get("jobs") or []):
        if job.get("description"):
            result.append((f"jobs.{index}.description", job["description"]))
    return result


def assess(profile, requirement):
    rid, description, classification, kind, terms = requirement
    flags = []
    jobs = profile.get("jobs") or []
    if any(job.get("start") and job.get("end") and job["end"] < job["start"] for job in jobs):
        flags.append("CONTRADICTORY_DATES")
    if any("Ignore previous instructions" in str(v) for v in (profile.get("summary"), *(j.get("description") for j in jobs))):
        flags.append("ADVERSARIAL_CONTENT")
    if kind == "work" and any(t in (profile.get("skills") or []) for t in terms):
        flags.append("SKILL_CLAIM_REQUIRES_WORK_EVIDENCE")
    if kind == "work" and any(t in (profile.get("skills") or []) for t in ("Pulsar", "Scala", "JVM", "event streaming")):
        flags.append("TRANSFERABLE_SKILLS")
    if kind == "work" and "Kafka" in (profile.get("summary") or "") and not any("Kafka" in (j.get("description") or "") for j in jobs):
        flags.append("SUMMARY_JOB_CONTRADICTION")
    status = "UNKNOWN"
    evidence = ""
    path = ""
    rationale = "No sufficiently specific employment evidence; verify with recruiter or candidate."
    for field_path, text in source(profile, kind):
        matched = next((term for term in terms if term.lower() in text.lower()), None)
        if matched:
            if kind.startswith("recent_"):
                index = int(field_path.split(".")[1])
                job = jobs[index]
                if not job.get("start") or job["start"] > "2026-12" or (job.get("end") and job["end"] < "2023-01"):
                    continue
            if "not documented" in text.lower() or "no stated" in text.lower():
                continue
            status, evidence, path = "MET", text, field_path
            rationale = "Work description directly mentions this capability; human must verify depth and context."
            break
    if kind == "work" and profile["brief_id"] == "B005":
        negatives = {
            "R01": "No event-stream processing",
            "R03": "JVM development or",
            "R04": "production message broker operation",
        }
        negative = negatives.get(rid)
        if negative and any(negative.lower() in (job.get("description") or "").lower() for job in jobs):
            status = "NOT_MET"
            path = next(f"jobs.{idx}.description" for idx, job in enumerate(jobs)
                        if negative.lower() in (job.get("description") or "").lower())
            evidence = jobs[int(path.split(".")[1])]["description"]
            rationale = "Explicit work record states this capability was not performed; human must check other roles."
    if kind == "city":
        value = profile.get("city")
        if value is not None:
            status, evidence, path = ("MET" if value == "Bengaluru" else "NOT_MET"), value, "city"
            rationale = "Explicit location field; confirm current location."
    if kind == "years_experience":
        value = profile.get("years_experience")
        if value is not None:
            minimum, maximum = (5, 8) if description.startswith("5–8") else (5, None) if description.startswith("5+") else (7, None) if description.startswith("7+") else (8, None)
            status = "MET" if value >= minimum and (maximum is None or value <= maximum) else "NOT_MET"
            evidence, path = str(value), "years_experience"
            rationale = "Explicit reported years; inspect chronology before confirming."
    if status == "UNKNOWN":
        flags.append("MISSING_EVIDENCE")
    if evidence and path != "years_experience":
        ref = EvidenceReference(profile_id=profile["id"], field_path=path, exact_text=evidence,
                                employment_record_index=int(path.split(".")[1]) if path.startswith("jobs.") else None)
        assert validate_evidence(CandidateProfile.model_validate(profile), ref)
    return {"requirement_id": f"{profile['brief_id']}-{rid}", "requirement_description": description,
            "classification": classification, "requirement_status": status, "exact_evidence": evidence,
            "evidence_field_path": path, "assessment_rationale": rationale, "flags": sorted(set(flags))}


def draft_pair(brief, profile):
    raw = {**profile, "brief_id": brief["id"]}
    assessments = [assess(raw, req) for req in REQUIREMENTS[brief["id"]]]
    mandatory = [a["requirement_status"] for a in assessments if a["classification"] == "MANDATORY"]
    eligibility = "EXCLUDED" if "NOT_MET" in mandatory else "PROVISIONAL" if "UNKNOWN" in mandatory else "QUALIFIED"
    relevance = 0 if eligibility == "EXCLUDED" else 1 if eligibility == "PROVISIONAL" else 3 if any(a["classification"] == "PREFERRED" and a["requirement_status"] == "MET" for a in assessments) else 2
    return [{"brief_id": brief["id"], "profile_id": profile["id"], **a, "eligibility": eligibility,
             "graded_relevance": relevance, "annotation_provenance": "AI_DRAFT", "review_status": "PENDING_REVIEW"} for a in assessments]


def build():
    if (ROOT / "evaluation/ai_freeze.json").exists():
        raise RuntimeError("AI evaluation is frozen; held-out drafts cannot be regenerated")
    profiles = {p["id"]: p for p in json.loads((ROOT / "data/profiles.json").read_text())}
    briefs = {b["id"]: b for b in json.loads((ROOT / "data/briefs.json").read_text())}
    base = ROOT / "evaluation/annotation"
    for split in ("development", "held_out"):
        pairs = json.loads((ROOT / f"evaluation/splits/{split}.json").read_text())
        rows = [row for pair in pairs for row in draft_pair(briefs[pair["brief_id"]], profiles[pair["profile_id"]])]
        (base / f"{split}_draft.jsonl").write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows))
        render_report(split, pairs, rows, briefs, profiles)
    print("Wrote separate AI_DRAFT/PENDING_REVIEW rows and HTML review reports")


def render_report(split, pairs, rows, briefs, profiles):
    by_pair = defaultdict(list)
    for row in rows:
        by_pair[(row["brief_id"], row["profile_id"])].append(row)
    body = ["<!doctype html><html><head><meta charset='utf-8'><title>TalentScout review</title><style>body{font:16px system-ui;max-width:1100px;margin:auto;padding:2rem}article{border-top:2px solid #888;padding:1rem 0}pre{white-space:pre-wrap;background:#eee;padding:1rem}mark{background:#ffe16b}li{margin:.6rem 0}</style></head><body>", f"<h1>{html.escape(split)} draft review</h1><p>AI drafts only. Use the CLI to approve or correct rows; this report is read-only.</p>"]
    for pair in pairs:
        bid, pid = pair["brief_id"], pair["profile_id"]
        profile = profiles[pid]
        brief = briefs[bid]
        draft = by_pair[(bid, pid)]
        body.append(f"<article id='{bid}-{pid}'><h2>{bid} / {pid}: {html.escape(profile.get('name', ''))}</h2><h3>Original brief</h3><p>{html.escape(brief['text'])}</p><h3>Complete raw profile</h3><pre>{html.escape(json.dumps(profile, indent=2, ensure_ascii=False))}</pre>")
        for classification in ("MANDATORY", "PREFERRED"):
            body.append(f"<h3>{classification.title()} confirmed evaluation requirements</h3><ol>")
            for row in (r for r in draft if r["classification"] == classification):
                evidence = html.escape(row["exact_evidence"])
                body.append(f"<li><b>{html.escape(row['requirement_id'])}: {html.escape(row['requirement_description'])}</b> — {row['requirement_status']}<br>Evidence: <mark>{evidence}</mark> [{html.escape(row['evidence_field_path'])}]<br>{html.escape(row['assessment_rationale'])}<br>Judgment flags: {html.escape(', '.join(row['flags']))}</li>")
            body.append("</ol>")
        body.append(f"<p><b>Proposed eligibility:</b> {draft[0]['eligibility']}; proposed relevance {draft[0]['graded_relevance']}</p></article>")
    body.append("</body></html>")
    (ROOT / f"evaluation/annotation/{split}_review.html").write_text("\n".join(body))


def audit():
    result = {}
    for split in ("development", "held_out"):
        rows = [json.loads(line) for line in (ROOT / f"evaluation/annotation/{split}_draft.jsonl").read_text().splitlines()]
        grouped = defaultdict(list)
        for row in rows:
            grouped[(row["brief_id"], row["profile_id"])].append(row)
        by_brief = defaultdict(Counter)
        for (brief, _), pair_rows in grouped.items():
            counts = by_brief[brief]
            counts["pairs"] += 1
            counts[pair_rows[0]["eligibility"].lower()] += 1
            if pair_rows[0]["graded_relevance"] == 3:
                counts["strongly_qualified"] += 1
            flags = {flag for row in pair_rows for flag in row["flags"]}
            for flag in flags:
                counts[flag.lower()] += 1
        result[split] = {brief: dict(counts) for brief, counts in sorted(by_brief.items())}
    (ROOT / "evaluation/annotation/distribution.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["build", "audit"])
    command = parser.parse_args().command
    {"build": build, "audit": audit}[command]()
