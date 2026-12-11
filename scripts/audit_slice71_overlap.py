"""Slice 7.1 audit: quantify shared vocabulary between the assessment rules, the annotation/adjudication
scripts and the data generator, and how templated the dataset text is. Reads source text only; opens no labels."""
import ast
import json
import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = {"engine_rules": ["src/talentscout/assessment/rules.py", "src/talentscout/assessment/scoring.py",
                          "src/talentscout/assessment/evidence.py", "src/talentscout/assessment/requirements.py"],
         "annotation_scripts": ["scripts/draft_annotations.py", "scripts/adjudicate_ai_annotations.py"],
         "data_generator": ["scripts/generate_data.py"]}


def literals(paths):
    out = set()
    for rel in paths:
        for node in ast.walk(ast.parse((ROOT / rel).read_text())):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                v = node.value.strip().lower()
                if 4 <= len(v) <= 80 and not v.startswith(("talentscout", "src/", "scripts/")) and "\n" not in v:
                    out.add(v)
    return out


def tokens(strings):
    return {t for s in strings for t in re.findall(r"[a-z][a-z\-]{3,}", s)}


def main():
    lit = {k: literals(v) for k, v in FILES.items()}
    tok = {k: tokens(v) for k, v in lit.items()}
    jac = lambda a, b: len(a & b) / len(a | b)
    shared_lit = {"engine∩annotation": sorted(lit["engine_rules"] & lit["annotation_scripts"]),
                  "engine∩generator": sorted(lit["engine_rules"] & lit["data_generator"]),
                  "annotation∩generator": sorted(lit["annotation_scripts"] & lit["data_generator"])}
    profiles = json.loads((ROOT / "data/profiles.json").read_text())
    sentences = Counter()
    jobs = 0
    for p in profiles:
        for j in p.get("jobs") or []:
            for s in re.split(r"(?<=[.;])\s+", (j.get("description") or "").strip()):
                if s:
                    sentences[s] += 1
            jobs += 1
    engine_cues = {t for t in lit["engine_rules"] if " " in t or "-" in t}
    covered = sum(any(c in s.lower() for c in engine_cues) for s in sentences)
    report = {
        "literal_counts": {k: len(v) for k, v in lit.items()},
        "jaccard_of_literal_sets": {"engine~annotation": round(jac(lit["engine_rules"], lit["annotation_scripts"]), 3),
                                    "engine~generator": round(jac(lit["engine_rules"], lit["data_generator"]), 3),
                                    "annotation~generator": round(jac(lit["annotation_scripts"], lit["data_generator"]), 3)},
        "jaccard_of_word_tokens": {"engine~annotation": round(jac(tok["engine_rules"], tok["annotation_scripts"]), 3),
                                   "engine~generator": round(jac(tok["engine_rules"], tok["data_generator"]), 3)},
        "shared_literals": {k: v[:40] for k, v in shared_lit.items()}, "shared_literal_counts": {k: len(v) for k, v in shared_lit.items()},
        "dataset_text": {"profiles": len(profiles), "jobs": jobs, "distinct_description_sentences": len(sentences),
                         "sentences_occurring_more_than_once": sum(c > 1 for c in sentences.values()),
                         "share_of_job_sentences_that_are_repeats": round(
                             sum(c for c in sentences.values() if c > 1) / sum(sentences.values()), 3),
                         "distinct_sentences_containing_an_engine_cue_phrase": covered,
                         "share_of_distinct_sentences_with_engine_cue": round(covered / len(sentences), 3)},
        "imports": {"adjudicator_imports_engine_code": bool(re.search(r"talentscout\.assessment", (ROOT / "scripts/adjudicate_ai_annotations.py").read_text())),
                    "draft_annotations_imports_engine_code": bool(re.search(r"talentscout\.assessment", (ROOT / "scripts/draft_annotations.py").read_text())),
                    "engine_imports_annotation_scripts": bool(re.search(r"scripts\.", "".join((ROOT / f).read_text() for f in FILES["engine_rules"]))),
                    "evaluate_retrieval_imports_annotation_requirements": "from scripts.draft_annotations import REQUIREMENTS" in (ROOT / "scripts/evaluate_retrieval.py").read_text()}}
    out = ROOT / "outputs/slice71/overlap_audit.json"
    out.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({k: v for k, v in report.items() if k != "shared_literals"}, indent=1))
    print("sample shared engine∩generator:", report["shared_literals"]["engine∩generator"][:15])
    print("sample shared engine∩annotation:", report["shared_literals"]["engine∩annotation"][:15])


if __name__ == "__main__":
    main()
