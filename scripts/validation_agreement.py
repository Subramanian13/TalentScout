"""Slice 7.3: inter-annotator agreement BEFORE any disagreement is resolved, and preparation of blind adjudication work.

Reads the per-brief primary and second annotation files (outside the repository, in the scratch workspace), computes raw
agreement, Cohen's kappa over statuses, eligibility agreement, and disagreement categories; writes aggregate statistics
(no row-level labels) to outputs/slice73/annotation_agreement.json; and writes one adjudication workspace per brief with the two
annotations in randomised order as 'Annotator X/Y' (provenance hidden). It never touches the assessment engine."""
import json
import os
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORK = Path(sys.argv[1]) if len(sys.argv) > 1 else None
PK = ROOT / f"evaluation/{os.environ.get('TALENTSCOUT_VALSET', 'validation')}/annotation_package"


OUTDIR = ROOT / ("outputs/slice73" if "validation2" not in str(PK) else "outputs/slice74/validation2")


def load(path):
    return [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]


def eligibility(rows_for_pair, cls):
    st = [r["status"] for r in rows_for_pair if cls[(r["brief_id"], r["requirement_id"])] == "MANDATORY"]
    return "EXCLUDED" if "NOT_MET" in st else "PROVISIONAL" if "UNKNOWN" in st else "QUALIFIED"


def kappa(pairs, labels=("MET", "NOT_MET", "UNKNOWN")):
    n = len(pairs)
    po = sum(a == b for a, b in pairs) / n
    ca, cb = Counter(a for a, _ in pairs), Counter(b for _, b in pairs)
    pe = sum(ca[x] * cb[x] for x in labels) / (n * n)
    return None if pe == 1 else round((po - pe) / (1 - pe), 4)


def main() -> None:
    briefs = {b["id"]: b for b in json.loads((PK / "briefs.json").read_text())}
    cls = {(bid, r["id"]): r["classification"] for bid, b in briefs.items() for r in b["requirements"]}
    kind = {(bid, r["id"]): r["kind"] for bid, b in briefs.items() for r in b["requirements"]}
    rng = random.Random("adjudication-order-v1")
    pairs, per_brief, cat, by_kind = [], {}, Counter(), defaultdict(lambda: [0, 0])
    elig_pairs, disagreements = [], []
    amb = Counter()
    for bid in sorted(briefs):
        prim = {(r["profile_id"], r["requirement_id"]): r for r in load(WORK / bid / "primary/annotations.jsonl")}
        sec = load(WORK / bid / "second/annotations.jsonl")
        local = []
        by_profile = defaultdict(lambda: ([], []))
        for s in sec:
            p = prim[(s["profile_id"], s["requirement_id"])]
            local.append((p["status"], s["status"]))
            by_profile[s["profile_id"]][0].append(p)
            by_profile[s["profile_id"]][1].append(s)
            k = kind[(bid, s["requirement_id"])]
            by_kind[k][0] += 1
            by_kind[k][1] += p["status"] == s["status"]
            if p["status"] != s["status"]:
                cat[f"{p['status']}->{s['status']}"] += 1
                cat["any"] += 1
                amb[(p["ambiguity"], s["ambiguity"])] += 1
                disagreements.append((bid, p, s))
        pairs += local
        e = [(eligibility(a, cls), eligibility(b, cls)) for a, b in by_profile.values()]
        elig_pairs += e
        per_brief[bid] = {"rows": len(local), "raw_agreement": round(sum(a == b for a, b in local) / len(local), 4),
                          "kappa": kappa(local), "pairs": len(e), "eligibility_agreement": round(sum(a == b for a, b in e) / len(e), 4)}
    unordered = Counter(" vs ".join(sorted(k.split("->"))) for k in cat if k != "any" for _ in range(cat[k]))
    out = {"annotator_independence": "INDEPENDENT_AI annotators (separate fresh agent contexts); isolation by instruction, not a sandbox",
           "second_annotated_rows": len(pairs), "total_rows": sum(len(load(WORK / b / "primary/annotations.jsonl")) for b in briefs),
           "raw_agreement": round(sum(a == b for a, b in pairs) / len(pairs), 4), "cohens_kappa_status": kappa(pairs),
           "disagreements": cat["any"], "disagreement_categories_unordered": dict(unordered),
           "disagreement_categories_primary_to_second": {k: v for k, v in cat.items() if k != "any"},
           "disagreement_by_requirement_kind": {k: {"rows": v[0], "agreement": round(v[1] / v[0], 4)} for k, v in by_kind.items()},
           "ambiguity_on_disagreements_primary_second": {f"{a}/{b}": n for (a, b), n in amb.items()},
           "label_distribution_primary_on_second_rows": dict(Counter(a for a, _ in pairs)),
           "eligibility_pairs": len(elig_pairs), "eligibility_agreement": round(sum(a == b for a, b in elig_pairs) / len(elig_pairs), 4),
           "eligibility_kappa": kappa(elig_pairs, ("QUALIFIED", "PROVISIONAL", "EXCLUDED")), "per_brief": per_brief}
    OUTDIR.mkdir(parents=True, exist_ok=True)
    (OUTDIR / "annotation_agreement.json").write_text(json.dumps(out, indent=2) + "\n")
    print(json.dumps({k: v for k, v in out.items() if k != "per_brief"}, indent=1))
    # blind adjudication workspaces
    profiles = {p["id"]: p for p in json.loads((PK / "profiles.json").read_text())}
    for bid in sorted(briefs):
        d = WORK / bid / "adjudication"
        d.mkdir(exist_ok=True)
        items = []
        for b, p, s in disagreements:
            if b != bid:
                continue
            pair = [p, s]
            rng.shuffle(pair)
            items.append({"profile_id": p["profile_id"], "requirement_id": p["requirement_id"],
                          "requirement_text": p["requirement_text"], "classification": p["classification"],
                          "annotation_X": {k: pair[0][k] for k in ("status", "evidence", "rationale", "ambiguity", "ambiguity_note")},
                          "annotation_Y": {k: pair[1][k] for k in ("status", "evidence", "rationale", "ambiguity", "ambiguity_note")},
                          "final_status": "", "final_evidence": [], "final_rationale": "", "final_ambiguity": "",
                          "final_ambiguity_note": "", "adjudication_basis": ""})
        (d / "disagreements.json").write_text(json.dumps(items, indent=1))
        (d / "profiles.json").write_text(json.dumps([profiles[i] for i in sorted({x["profile_id"] for x in items})], indent=1))
        (d / "brief.json").write_text(json.dumps(briefs[bid], indent=1))
        for n in ("rubric.md", "annotation_schema.json", "evaluation_date.txt"):
            (d / n).write_text((PK / n).read_text())
        print(bid, "adjudication items:", len(items))


if __name__ == "__main__":
    main()
