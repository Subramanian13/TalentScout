import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, here)
import w05, w06
out = os.path.dirname(here)
mods = [w05, w06]
profiles, pairs, notes = [], [], []
for m in mods:
    for intended, n, p in m.E:
        profiles.append(p)
        pairs.append(dict(brief_id=m.BRIEF["id"], profile_id=p["id"]))
        notes.append(dict(profile_id=p["id"], brief_id=m.BRIEF["id"], intended=intended, notes=n))
def dump(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2, ensure_ascii=False)
dump(os.path.join(out, "profiles.json"), profiles)
dump(os.path.join(out, "briefs.json"), [m.BRIEF for m in mods])
dump(os.path.join(out, "pairs.json"), pairs)
dump(os.path.join(here, "design_notes.json"), notes)

# self-check
ids = [p["id"] for p in profiles]
assert len(ids) == len(set(ids)), "dup ids"
assert sorted(ids) == sorted(x["profile_id"] for x in pairs)
pk = {"id","name","title","city","years_experience","skills","summary","jobs"}
jk = {"company","title","start","end","description"}
for p in profiles:
    assert set(p) == pk and all(set(j) == jk for j in p["jobs"]), p["id"]
for m in mods:
    wc = len(m.BRIEF["text"].split())
    reqs = m.BRIEF["requirements"]
    print(m.BRIEF["id"], "profiles", len(m.E), "words", wc, "reqs", len(reqs),
          "mandatory", sum(r["classification"] == "MANDATORY" for r in reqs))
    from collections import Counter
    print(Counter(i for i, _, _ in m.E))
print("total", len(profiles))
