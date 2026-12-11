"""Slice 7.1 challenge benchmark tooling. INDEPENDENT of the assessment engine: imports nothing from
`talentscout`, reads no original labels, no predictions. Commands:

  validate-authoring   structural checks of the authored files (never judges quality or labels)
  build                assemble the annotation package + checksums (private design notes are NOT included)
  validate-annotations <jsonl>   completeness / exact-evidence check of a completed annotation file
"""
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AUTH = ROOT / "evaluation/challenge/authoring"
PKG = ROOT / "evaluation/challenge/annotation_package"
FORBIDDEN_KEYS = re.compile(r"expected|label|eligib|qualif|relevance|ground.?truth|answer", re.IGNORECASE)
PROFILE_KEYS = {"id", "name", "title", "city", "years_experience", "skills", "summary", "jobs"}
JOB_KEYS = {"company", "title", "start", "end", "description"}
REQ_KEYS = {"id", "text", "classification", "kind", "location", "min_years", "max_years", "skill",
            "accepted_equivalents", "production_required", "ownership_required", "since", "context"}
STATUSES = {"MET", "NOT_MET", "UNKNOWN"}
DATE = re.compile(r"^\d{4}-\d{2}$")


def load(name):
    return json.loads((AUTH / name).read_text())


def walk_keys(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from walk_keys(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from walk_keys(v)


def validate_authoring() -> list[str]:
    errors = []
    profiles, briefs, pairs = load("profiles.json"), load("briefs.json"), load("pairs.json")
    ids = [p["id"] for p in profiles]
    if len(profiles) != 50: errors.append(f"profiles: {len(profiles)} != 50")
    if len(set(ids)) != len(ids): errors.append("duplicate profile ids")
    for p in profiles:
        if not re.fullmatch(r"[A-Za-z0-9_-]{3,24}", p["id"]): errors.append(f"bad id {p['id']}")
        extra = set(p) - PROFILE_KEYS
        if extra: errors.append(f"{p['id']}: unexpected keys {extra}")
        for j in p.get("jobs") or []:
            if set(j) - JOB_KEYS: errors.append(f"{p['id']}: unexpected job keys {set(j) - JOB_KEYS}")
            for f in ("start", "end"):
                if j.get(f) is not None and not DATE.match(str(j[f])):
                    errors.append(f"{p['id']}: date format {j[f]!r}")
    if len(briefs) != 5: errors.append(f"briefs: {len(briefs)} != 5")
    req_ids = []
    for b in briefs:
        reqs = b["requirements"]
        if not 6 <= len(reqs) <= 9: errors.append(f"{b['id']}: {len(reqs)} requirements")
        if sum(r["classification"] == "MANDATORY" for r in reqs) < 3: errors.append(f"{b['id']}: <3 mandatory")
        if not any(r["classification"] == "PREFERRED" for r in reqs): errors.append(f"{b['id']}: no preferred")
        for r in reqs:
            req_ids.append(r["id"])
            if set(r) != REQ_KEYS: errors.append(f"{r['id']}: keys differ {set(r) ^ REQ_KEYS}")
            if r["kind"] not in {"location", "experience", "skill", "work_context"}: errors.append(f"{r['id']}: kind")
            if r["classification"] not in {"MANDATORY", "PREFERRED"}: errors.append(f"{r['id']}: classification")
    if len(set(req_ids)) != len(req_ids): errors.append("duplicate requirement ids")
    if not 50 <= len(pairs) <= 75: errors.append(f"pairs: {len(pairs)}")
    keys = [(p["brief_id"], p["profile_id"]) for p in pairs]
    if len(set(keys)) != len(keys): errors.append("duplicate pairs")
    bids = {b["id"] for b in briefs}
    for b, p in keys:
        if b not in bids or p not in ids: errors.append(f"unresolved pair {b},{p}")
    for b in briefs:
        n = sum(k[0] == b["id"] for k in keys)
        if not 10 <= n <= 15: errors.append(f"{b['id']}: {n} pairs")
    if set(ids) - {p for _, p in keys}: errors.append("profiles not used in any pair")
    for name, data in (("profiles", profiles), ("briefs", briefs), ("pairs", pairs)):
        bad = {k for k in walk_keys(data) if FORBIDDEN_KEYS.search(k)}
        if bad: errors.append(f"{name}: label-like keys {bad}")
    # Verbatim repeats are allowed ONLY between declared counterfactual partners (private design notes).
    partners = {frozenset((c["profile_a"], c["profile_b"])) for c in
                json.loads((AUTH / "private/design_notes.json").read_text())["counterfactual_pairs"]}
    owners: dict[str, set] = {}
    for p in profiles:
        for j in p.get("jobs") or []:
            for s in re.split(r"(?<=[.;])\s+", j.get("description") or ""):
                if len(s.strip()) > 30:
                    owners.setdefault(s.strip().lower(), set()).add(p["id"])
    bad = [k for k, v in owners.items() if len(v) > 1 and frozenset(v) not in partners]
    if bad: errors.append(f"{len(bad)} verbatim-repeated sentences outside counterfactual partners")
    return errors


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build():
    errors = validate_authoring()
    if errors:
        sys.exit("authoring validation failed:\n" + "\n".join(errors))
    PKG.mkdir(parents=True, exist_ok=True)
    for name in ("profiles.json", "briefs.json", "pairs.json"):
        (PKG / name).write_bytes((AUTH / name).read_bytes())
    (PKG / "evaluation_date.txt").write_text("2026-12-09\n")
    briefs = {b["id"]: b for b in load("briefs.json")}
    rows = []
    for pair in load("pairs.json"):
        for req in briefs[pair["brief_id"]]["requirements"]:
            rows.append({"brief_id": pair["brief_id"], "profile_id": pair["profile_id"], "requirement_id": req["id"],
                         "requirement_text": req["text"], "classification": req["classification"],
                         "status": "", "evidence": [], "rationale": "", "ambiguity": "", "ambiguity_note": "",
                         "annotator_id": "", "annotator_type": "", "annotated_at": ""})
    (PKG / "annotation_template.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    files = sorted(p.name for p in PKG.iterdir() if p.is_file() and p.name != "MANIFEST.json")
    hashes = {n: sha(PKG / n) for n in files}
    profiles, pairs = load("profiles.json"), load("pairs.json")
    manifest = {"package": "TalentScout independent challenge benchmark v1", "evaluation_date": "2026-12-09",
                "profiles": len(profiles), "briefs": len(briefs), "pairs": len(pairs),
                "requirement_rows": len(rows),
                "requirements_per_brief": {b: len(v["requirements"]) for b, v in briefs.items()},
                "pairs_per_brief": dict(Counter(p["brief_id"] for p in pairs)),
                "mandatory_rows": sum(r["classification"] == "MANDATORY" for r in rows),
                "files_sha256": hashes,
                "dataset_checksum_sha256": hashlib.sha256(
                    json.dumps(hashes, sort_keys=True).encode()).hexdigest(),
                "excluded_from_package": ["private design notes", "original profiles/briefs/labels/predictions",
                                          "assessment implementation", "adjudication scripts", "thresholds"],
                "label_status": "NO LABELS YET - package awaits independent annotation"}
    (PKG / "MANIFEST.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(json.dumps({k: v for k, v in manifest.items() if k != "files_sha256"}, indent=1))


def field_value(profile: dict, path: str):
    value = profile
    for part in path.split("."):
        value = value[int(part)] if isinstance(value, list) else value[part]
    return value


def validate_annotations(path: Path) -> list[str]:
    errors = []
    template = [json.loads(line) for line in (PKG / "annotation_template.jsonl").read_text().splitlines()]
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    profiles = {p["id"]: p for p in json.loads((PKG / "profiles.json").read_text())}
    if [(r["brief_id"], r["profile_id"], r["requirement_id"]) for r in rows] != \
            [(r["brief_id"], r["profile_id"], r["requirement_id"]) for r in template]:
        errors.append("rows do not match the template one-to-one in order")
    for r in rows:
        tag = (r.get("brief_id"), r.get("profile_id"), r.get("requirement_id"))
        if r.get("status") not in STATUSES: errors.append(f"{tag}: status")
        if r.get("ambiguity") not in {"none", "low", "high"}: errors.append(f"{tag}: ambiguity")
        if r.get("ambiguity") != "none" and not r.get("ambiguity_note"): errors.append(f"{tag}: ambiguity_note")
        if r.get("annotator_type") not in {"HUMAN", "INDEPENDENT_AI"} or not r.get("annotator_id"): errors.append(f"{tag}: annotator")
        if not r.get("rationale"): errors.append(f"{tag}: rationale")
        if r.get("status") in {"MET", "NOT_MET"} and not r.get("evidence") and r.get("requirement_id"):
            errors.append(f"{tag}: {r['status']} without evidence")
        for e in r.get("evidence", []):
            try:
                value = field_value(profiles[r["profile_id"]], e["field_path"])
            except (KeyError, IndexError, ValueError, TypeError):
                errors.append(f"{tag}: bad field_path {e.get('field_path')}"); continue
            text = str(value)
            if not e.get("exact_text") or e["exact_text"] not in text:
                errors.append(f"{tag}: evidence not verbatim in {e.get('field_path')}")
    return errors


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "validate-authoring":
        errs = validate_authoring()
        print("OK" if not errs else "\n".join(errs))
        sys.exit(1 if errs else 0)
    elif cmd == "build":
        build()
    elif cmd == "validate-annotations":
        errs = validate_annotations(Path(sys.argv[2]))
        print("OK" if not errs else "\n".join(errs[:60]) + f"\n... {len(errs)} problems")
        sys.exit(1 if errs else 0)
    else:
        sys.exit(__doc__)
