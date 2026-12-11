"""Terminal review of one assessment at a time; never auto-promotes drafts."""
import argparse
import json
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

from talentscout.domain.models import CandidateProfile, EvidenceReference, validate_evidence

ROOT = Path(__file__).resolve().parents[1]


def load_jsonl(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()] if path.exists() else []


def save_jsonl(path, rows):
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows))


def eligibility(rows):
    mandatory = [r["requirement_status"] for r in rows if r["classification"] == "MANDATORY"]
    return "EXCLUDED" if "NOT_MET" in mandatory else "PROVISIONAL" if "UNKNOWN" in mandatory else "QUALIFIED"


def validate_span(profile, row):
    evidence, path = row["exact_evidence"], row["evidence_field_path"]
    if not evidence and not path:
        return True
    if path == "years_experience":
        return evidence == str(profile.get("years_experience"))
    if not evidence or not path:
        return False
    ref = EvidenceReference(profile_id=profile["id"], field_path=path, exact_text=evidence,
                            employment_record_index=int(path.split(".")[1]) if path.startswith("jobs.") else None)
    return validate_evidence(CandidateProfile.model_validate(profile), ref)


def review(split, reviewer):
    if not reviewer.strip():
        raise ValueError("A reviewer ID is required")
    drafts = load_jsonl(ROOT / f"evaluation/annotation/{split}_draft.jsonl")
    profiles = {p["id"]: p for p in json.loads((ROOT / "data/profiles.json").read_text())}
    briefs = {b["id"]: b for b in json.loads((ROOT / "data/briefs.json").read_text())}
    progress_path = ROOT / f"evaluation/annotation/{split}_review_progress.jsonl"
    progress = load_jsonl(progress_path)
    completed = {(r["brief_id"], r["profile_id"]) for r in progress}
    pairs = defaultdict(list)
    for row in drafts:
        pairs[(row["brief_id"], row["profile_id"])].append(row)
    for (bid, pid), pair_drafts in pairs.items():
        if (bid, pid) in completed:
            continue
        profile = profiles[pid]
        print("\n", "=" * 72, f"\nPAIR {bid}/{pid} ({split})")
        print("BRIEF:", briefs[bid]["text"])
        print("PROFILE:", json.dumps(profile, indent=2, ensure_ascii=False))
        print("Draft eligibility:", pair_drafts[0]["eligibility"],
              "draft relevance:", pair_drafts[0]["graded_relevance"])
        reviewed = []
        for classification in ("MANDATORY", "PREFERRED"):
            print(f"\n{classification} REQUIREMENTS")
            for draft in (r for r in pair_drafts if r["classification"] == classification):
                print("\n", draft["requirement_id"], draft["requirement_description"])
                print("Draft:", draft["requirement_status"],
                      "evidence:", draft["exact_evidence"],
                      "path:", draft["evidence_field_path"])
                print("Rationale:", draft["assessment_rationale"], "Flags:", draft["flags"])
                choice = input("Inspect and [a]pprove, [c]orrect, or [q]uit: ").strip().lower()
                if choice == "q":
                    return
                if choice not in {"a", "c"}:
                    print("No review recorded; stopping")
                    return
                row = draft.copy()
                if choice == "c":
                    row["requirement_status"] = input("Status MET/NOT_MET/UNKNOWN: ").strip().upper()
                    if row["requirement_status"] not in {"MET", "NOT_MET", "UNKNOWN"}:
                        print("Invalid status; stopping")
                        return
                    row["exact_evidence"] = input("Exact source text (blank if none): ")
                    row["evidence_field_path"] = input("Source path (blank if none): ")
                    row["assessment_rationale"] = input("Rationale: ").strip()
                    row["flags"] = [v.strip() for v in input("Flags, comma-separated: ").split(",") if v.strip()]
                if not row["assessment_rationale"].strip() or not validate_span(profile, row):
                    print("Rationale or exact evidence invalid; pair not saved")
                    return
                reviewed.append(row)
        answer = eligibility(reviewed)
        print(f"\nComputed eligibility: {answer}")
        grade = input("Human pair relevance 0/1/2/3: ").strip()
        if grade not in {"0", "1", "2", "3"}:
            print("Invalid relevance; pair not saved")
            return
        relevance = int(grade)
        if (answer == "EXCLUDED" and relevance != 0) or (answer == "PROVISIONAL" and relevance != 1) or (answer == "QUALIFIED" and relevance not in {2, 3}):
            print("Relevance inconsistent with eligibility; pair not saved")
            return
        if input("Type CONFIRM after inspecting the complete pair: ").strip() != "CONFIRM":
            print("Pair not saved")
            return
        stamp = datetime.now(UTC).isoformat()
        for row in reviewed:
            row.update(eligibility=answer, graded_relevance=relevance,
                       annotation_provenance="HUMAN_REVIEWED", review_status="REVIEWED",
                       reviewer_id=reviewer, reviewed_at=stamp)
        progress.extend(reviewed)
        save_jsonl(progress_path, progress)
        completed.add((bid, pid))
        print(f"Saved {len(completed)}/{len(pairs)} confirmed pairs in {split}")


def export():
    all_rows = []
    for split in ("development", "held_out"):
        draft = load_jsonl(ROOT / f"evaluation/annotation/{split}_draft.jsonl")
        reviewed = load_jsonl(ROOT / f"evaluation/annotation/{split}_review_progress.jsonl")
        draft_keys = {(r["brief_id"], r["profile_id"], r["requirement_id"]) for r in draft}
        review_keys = [(r["brief_id"], r["profile_id"], r["requirement_id"]) for r in reviewed]
        if len(reviewed) != len(draft) or len(set(review_keys)) != len(review_keys) or set(review_keys) != draft_keys:
            raise ValueError(f"{split}: every assessment must be confirmed exactly once")
        if any(r.get("review_status") != "REVIEWED" or r.get("annotation_provenance") != "HUMAN_REVIEWED" or not r.get("reviewer_id") or not r.get("reviewed_at") for r in reviewed):
            raise ValueError(f"{split}: review provenance incomplete")
        pairs = defaultdict(list)
        for row in reviewed:
            pairs[(row["brief_id"], row["profile_id"])].append(row)
        for pair_rows in pairs.values():
            answer = eligibility(pair_rows)
            if any(r["eligibility"] != answer or r["graded_relevance"] != pair_rows[0]["graded_relevance"] for r in pair_rows):
                raise ValueError("Pair-level judgment is inconsistent")
        all_rows.extend(reviewed)
    save_jsonl(ROOT / "evaluation/labels/reviewed.jsonl", all_rows)
    print(f"Exported {len(all_rows)} human-confirmed assessment rows")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["review", "export"])
    parser.add_argument("--split", choices=["development", "held_out"])
    parser.add_argument("--reviewer")
    args = parser.parse_args()
    if args.command == "review":
        if not args.split or not args.reviewer:
            parser.error("review requires --split and --reviewer")
        review(args.split, args.reviewer)
    else:
        export()
