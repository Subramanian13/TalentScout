"""One-time AI adjudication of imported audit rows from raw profile evidence.

Run before sealing held-out artifacts. This is not a human annotation workflow.
"""
import json
import re
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

from talentscout.domain.models import CandidateProfile, EvidenceReference, validate_evidence

ROOT = Path(__file__).resolve().parents[1]
AS_OF = date(2026, 12, 9)


def load(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def month(raw):
    if not raw:
        return None
    try:
        return date.fromisoformat(raw + "-01")
    except ValueError:
        return None


def ref(profile, path, value):
    item = {"profile_id": profile["id"], "field_path": path, "exact_text": str(value)}
    if path.startswith("jobs."):
        index = int(path.split(".")[1])
        job = profile["jobs"][index]
        item.update(employment_record_index=index, start=job.get("start"), end=job.get("end"))
    return item


def job_evidence(profile, predicate, *, recent_after=None):
    for index, job in enumerate(profile.get("jobs") or []):
        text = job.get("description") or ""
        start, end = month(job.get("start")), month(job.get("end"))
        if recent_after and (not start or (job.get("end") and not end) or
                             (end and end < recent_after) or start > AS_OF):
            continue
        if start and end and end < start:
            continue
        if predicate(text.lower(), job):
            return ref(profile, f"jobs.{index}.description", text)
    return None


def tenure(profile, row):
    value = profile.get("years_experience")
    refs = [ref(profile, "years_experience", value)] if value is not None else []
    summary = profile.get("summary") or ""
    stated = re.search(r"\b(\d+) years\b", summary, re.IGNORECASE)
    conflict = bool(stated and value is not None and int(stated.group(1)) != value)
    if conflict:
        refs.append(ref(profile, "summary", summary))
    jobs = profile.get("jobs") or []
    intervals = []
    malformed = False
    for index, job in enumerate(jobs):
        start, end = month(job.get("start")), month(job.get("end")) or AS_OF
        if not start or (job.get("end") and not month(job["end"])) or end < start:
            malformed = True
            continue
        intervals.append((start, end, index))
    bid = row["brief_id"]
    low, high = (5, 8) if bid == "B001" else (5, None) if bid == "B002" else (7, None) if bid == "B003" else (8, None)
    # Conservative documented lower bound: union valid dated intervals, never double-count overlaps.
    months = set()
    for start, end, _ in intervals:
        year, month_number = start.year, start.month
        while (year, month_number) <= (end.year, end.month):
            months.add((year, month_number))
            month_number += 1
            if month_number == 13:
                year, month_number = year + 1, 1
    if high is None and len(months) >= low * 12:
        for _, _, index in intervals:
            job = jobs[index]
            refs.append(ref(profile, f"jobs.{index}.start", job["start"]))
            if job.get("end"):
                refs.append(ref(profile, f"jobs.{index}.end", job["end"]))
        flags = ["CONTRADICTORY_TENURE"] if conflict else []
        return "MET", refs, f"Valid dated employment establishes at least {low} years without overlap; summary conflict remains flagged.", flags
    if conflict:
        return "UNKNOWN", refs, "Reported tenure conflicts with summary and dated work does not establish the threshold.", ["CONTRADICTORY_TENURE"]
    if malformed:
        return "UNKNOWN", refs, "Malformed or reversed employment dates make reported tenure uncertain.", ["CONTRADICTORY_DATES"]
    if value is None:
        return "UNKNOWN", refs, "No reported tenure; dated work does not establish the threshold.", ["MISSING_EVIDENCE"]
    status = "MET" if value >= low and (high is None or value <= high) else "NOT_MET"
    return status, refs, "Reported tenure is consistent with the available summary and dates.", []


def work_decision(profile, row):
    bid, rid = row["brief_id"], row["requirement_id"].split("-")[-1]
    jobs = profile.get("jobs") or []
    negative = job_evidence(profile, lambda t, _: "no event-stream processing" in t and
                            "no" in t and "message broker operation" in t)
    if bid == "B005" and rid in {"R01", "R03", "R04"} and negative and all(
        "no event-stream processing" in (j.get("description") or "").lower() for j in jobs
    ):
        return "NOT_MET", [negative], "All recorded roles explicitly deny this production capability.", ["DIRECT_NEGATIVE"]
    if bid == "B001":
        tests = {
            "R03": lambda t, _: "java" in t and "production" in t and ("owned" in t or "operated" in t),
            "R04": lambda t, _: "kafka" in t and "production" in t and ("owned" in t or "operated" in t),
            "R05": lambda t, _: "distributed" in t and "production" in t and ("owned" in t or "scaled" in t),
            "R06": lambda t, _: "customer-facing product features" in t or "product engineering" in t,
        }
    elif bid == "B002":
        tests = {
            "R02": lambda t, _: ("ai-powered product" in t or "ai-assisted workflows" in t) and
                                  ("production" in t or "shipped" in t or "delivered" in t),
            "R03": lambda t, _: "worked directly with customer teams" in t or "direct customer" in t,
            "R04": lambda t, _: "python" in t,
            "R05": lambda t, _: "evaluated outputs" in t or "evaluation pipelines" in t,
        }
    elif bid == "B003":
        tests = {
            "R02": lambda t, _: "python" in t and "production" in t and "platform" in t,
            "R03": lambda t, _: "spark" in t and "production" in t and "platform" in t,
            "R04": lambda t, _: "kafka" in t and "production" in t and "platform" in t,
            "R05": lambda t, _: "airflow" in t and "production" in t and "platform" in t,
            "R06": lambda t, _: "data quality" in t and ("led" in t or "owned" in t),
            "R07": lambda t, _: ("incident" in t or "on-call" in t) and ("led" in t or "owned" in t),
            "R08": lambda t, _: "platform" in t and ("owned" in t or "operated" in t),
            "R09": lambda t, _: "iceberg" in t and "not deployed" not in t and "pilot" not in t,
            "R10": lambda t, _: "mentor" in t,
        }
    elif bid == "B004":
        tests = {
            "R03": lambda t, _: "production" in t and
                                  ("multi-tenant streaming platform" in t or "tenant-isolated event backbone" in t) and
                                  ("owned" in t or "led" in t) and "pilot" not in t,
            "R04": lambda t, _: "kafka" in t and "production" in t and "not deployed" not in t,
            "R05": lambda t, _: "spark" in t and "production" in t and "not deployed" not in t,
            "R06": lambda t, _: "airflow" in t and "production" in t and "not deployed" not in t,
            "R07": lambda t, _: "kubernetes" in t and "production" in t and "not deployed" not in t,
            "R08": lambda t, _: "apache iceberg" in t and "production" in t and "not deployed" not in t,
            "R09": lambda t, _: "on-call" in t and "since 2022" in t and "owner" in t and
                                  "no production on-call" not in t,
            "R10": lambda t, _: "customer-facing product" in t,
        }
    else:
        tests = {
            "R01": lambda t, _: ("production event streams" in t or "production event-stream" in t or
                                  "production streaming" in t) and "no event-stream" not in t,
            "R02": lambda t, _: "distributed service" in t and ("owned" in t or "operated" in t),
            "R03": lambda t, _: ("java" in t or "scala" in t or "kotlin" in t) and
                                  "service" in t and "no" + " jvm development" not in t,
            "R04": lambda t, _: "operated the message broker" in t and "production" in t,
            "R05": lambda t, _: "kafka" in t and "not deployed" not in t,
            "R06": lambda t, _: "java" in t and "no jvm" not in t,
        }
    evidence = job_evidence(profile, tests[rid], recent_after=date(2023, 1, 1) if bid == "B003" and rid == "R08" else
                            date(2022, 1, 1) if bid == "B004" and rid == "R09" else None)
    if evidence:
        flags = []
        if bid == "B005" and rid in {"R03", "R04"}:
            t = evidence["exact_text"].lower()
            if "scala" in t or "pulsar" in t:
                flags.append("TRANSFERABLE_CAPABILITY")
        return "MET", [evidence], "Dated employment describes the required production work or direct collaboration.", flags
    # A skills-list or summary mention cannot prove production depth; cite it as a claim.
    keywords = {
        "R03": ["Java", "Scala"], "R04": ["Kafka", "Pulsar"],
    } if bid == "B005" else {}
    claimed = next(((idx, skill) for idx, skill in enumerate(profile.get("skills") or [])
                    if skill in keywords.get(rid, [])), None)
    refs = [ref(profile, f"skills.{claimed[0]}", claimed[1])] if claimed else []
    flags = ["UNSUPPORTED_SKILL_CLAIM"] if claimed else ["MISSING_EVIDENCE"]
    if any("not deployed" in (j.get("description") or "").lower() for j in jobs):
        flags.append("PROOF_OF_CONCEPT_ONLY")
    return "UNKNOWN", refs, "No sufficiently specific dated employment evidence for the full requirement.", flags


def adjudicate(profile, row):
    bid, rid = row["brief_id"], row["requirement_id"].split("-")[-1]
    if rid == "R01" and bid in {"B001", "B004"}:
        city = profile.get("city")
        refs = [ref(profile, "city", city)] if city is not None else []
        if city in {None, "Remote"}:
            status, rationale, flags = "UNKNOWN", "No verified physical Bengaluru location.", ["LOCATION_UNCERTAIN"]
        else:
            status, rationale, flags = ("MET" if city == "Bengaluru" else "NOT_MET"), "Explicit city field establishes the stated location constraint.", []
    elif rid in {"R02"} and bid in {"B001", "B004"} or rid == "R01" and bid in {"B002", "B003"}:
        status, refs, rationale, flags = tenure(profile, row)
    else:
        status, refs, rationale, flags = work_decision(profile, row)
    result = dict(row)
    result.update(requirement_status=status, exact_evidence=refs[0]["exact_text"] if refs else "",
                  evidence_field_path=refs[0]["field_path"] if refs else "",
                  evidence_references=refs, assessment_rationale=rationale,
                  flags=sorted(set(flags)), annotation_provenance="AI_ADJUDICATED",
                  review_status="AI_ADJUDICATED", audit_scope="Independent raw-profile semantic adjudication; no human review")
    return result


def validate_references(profile, row):
    if bool(row["exact_evidence"]) != bool(row["evidence_field_path"]):
        return False
    refs = row["evidence_references"]
    if refs and (row["exact_evidence"] != refs[0]["exact_text"] or row["evidence_field_path"] != refs[0]["field_path"]):
        return False
    for item in refs:
        path = item["field_path"]
        if path == "years_experience":
            if item["exact_text"] != str(profile.get("years_experience")):
                return False
        else:
            try:
                evidence = EvidenceReference.model_validate(item)
            except ValueError:
                return False
            if not validate_evidence(CandidateProfile.model_validate(profile), evidence):
                return False
            if path.startswith("jobs."):
                job = profile["jobs"][int(path.split(".")[1])]
                if item.get("start") != job.get("start") or item.get("end") != job.get("end"):
                    return False
    return True


def run():
    if (ROOT / "evaluation/ai_freeze.json").exists():
        raise RuntimeError("AI evaluation is frozen; adjudication cannot be rerun")
    profiles = {p["id"]: p for p in json.loads((ROOT / "data/profiles.json").read_text())}
    stats = {}
    for split in ("development", "held_out"):
        source = ROOT / f"evaluation/annotation/imported_audit/{split}_audited.jsonl"
        imported = load(source)
        output = []
        groups = defaultdict(list)
        changes = Counter()
        for row in imported:
            profile = profiles[row["profile_id"]]
            result = adjudicate(profile, row)
            if result["requirement_status"] != row["requirement_status"]:
                changes["status"] += 1
            if not validate_references(profile, result):
                raise ValueError(f"Invalid evidence for {split} {row['profile_id']} {row['requirement_id']}")
            output.append(result)
            groups[(row["brief_id"], row["profile_id"])].append(result)
        distribution = defaultdict(Counter)
        for (bid, _), rows in groups.items():
            mandatory = [r["requirement_status"] for r in rows if r["classification"] == "MANDATORY"]
            eligibility = "EXCLUDED" if "NOT_MET" in mandatory else "PROVISIONAL" if "UNKNOWN" in mandatory else "QUALIFIED"
            preference = any(r["classification"] == "PREFERRED" and r["requirement_status"] == "MET" for r in rows)
            owned = any("owned" in r["exact_evidence"].lower() or "led" in r["exact_evidence"].lower()
                        for r in rows if r["classification"] == "MANDATORY" and r["requirement_status"] == "MET")
            relevance = 0 if eligibility == "EXCLUDED" else 1 if eligibility == "PROVISIONAL" else 3 if preference and owned else 2
            distribution[bid][eligibility] += 1
            if relevance == 3:
                distribution[bid]["STRONG"] += 1
            for row in rows:
                if row["eligibility"] != eligibility:
                    changes["eligibility_rows"] += 1
                if row["graded_relevance"] != relevance:
                    changes["relevance_rows"] += 1
                row["eligibility"] = eligibility
                row["graded_relevance"] = relevance
        target = ROOT / f"evaluation/labels/ai_adjudicated/{split}.jsonl"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in output))
        stats[split] = {"rows": len(output), "pairs": len(groups), "valid_evidence_rows": len(output),
                        "valid_evidence_references": sum(len(row["evidence_references"]) for row in output),
                        "changes_from_imported_audit": dict(changes),
                        "distribution": {bid: dict(counts) for bid, counts in sorted(distribution.items())}}
    (ROOT / "evaluation/labels/ai_adjudicated/adjudication_summary.json").write_text(json.dumps(stats, indent=2) + "\n")
    print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    run()
