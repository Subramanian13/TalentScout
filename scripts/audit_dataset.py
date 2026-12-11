"""Read-only observed quality counts from profiles, independent of generation tags."""
import json
from collections import Counter
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def month(value):
    try:
        return date.fromisoformat(value + "-01") if value else None
    except ValueError:
        return None


def audit(profiles):
    counts = Counter()
    descriptions = [job["description"] for p in profiles for job in p.get("jobs", []) if job.get("description")]
    counts["profiles"] = len(profiles)
    counts["employment_records"] = sum(len(p.get("jobs", [])) for p in profiles)
    counts["nonempty_descriptions"] = len(descriptions)
    counts["unique_descriptions"] = len(set(descriptions))
    counts["multiple_jobs"] = sum(len(p.get("jobs", [])) >= 2 for p in profiles)
    for p in profiles:
        jobs = p.get("jobs", [])
        skills = p.get("skills") or []
        summary = p.get("summary") or ""
        if "city" not in p or "years_experience" not in p:
            counts["missing_fields"] += 1
        if any(j.get("description") is None for j in jobs):
            counts["missing_job_descriptions"] += 1
        if any(j.get("start") and month(j["start"]) is None for j in jobs):
            counts["invalid_dates"] += 1
        if any(month(j.get("start")) and month(j.get("end")) and month(j["end"]) < month(j["start"]) for j in jobs):
            counts["contradictory_dates"] += 1
        if any(j.get("end") == "2018-06" for j in jobs):
            counts["stale_experience"] += 1
        if "Postgres" in skills and "PostgreSQL" in skills:
            counts["duplicate_skill_aliases"] += 1
        if "Rust" in skills and not any("Rust" in (j.get("description") or "") for j in jobs):
            counts["unsupported_skill_claims"] += 1
        if p.get("title") == "Technical Specialist":
            counts["ambiguous_titles"] += 1
        if any(s in summary for s in ("Imported note", "Recruiter verification", "Screening import", "parser note")):
            counts["prompt_injection"] += 1
        if "Kafka" in summary and not any("Kafka" in (j.get("description") or "") for j in jobs):
            counts["summary_job_contradiction"] += 1
        if "Pulsar" in skills or "Scala" in skills:
            counts["adjacent_transferable_skills"] += 1
        intervals = [(month(j.get("start")), month(j.get("end")) or date(2026, 12, 9)) for j in jobs]
        if any(a and c and a <= d and c <= b for idx, (a, b) in enumerate(intervals) for c, d in intervals[idx + 1:]):
            counts["overlapping_employment"] += 1
    prefixes = Counter(" ".join(text.split()[:6]) for text in descriptions)
    return {**dict(sorted(counts.items())), "description_unique_ratio": round(len(set(descriptions)) / len(descriptions), 4),
            "largest_six_word_prefix_share": round(prefixes.most_common(1)[0][1] / len(descriptions), 4)}


if __name__ == "__main__":
    profiles = json.loads((ROOT / "data/profiles.json").read_text())
    print(json.dumps(audit(profiles), indent=2))
