# Authoring guide (independent benchmark authors)

You write SYNTHETIC hiring benchmark material: two job briefs, their candidate profiles and the (brief, candidate) pairs.
Everything is invented: invented people, invented companies, no real individuals, no contact details, no secrets.
Work ONLY inside your own author directory. Do not read other directories of this repository. Do not look for, run or
infer how any assessment system works. Your output will later be annotated by other people who see only the files you write.

## Files to write in your author directory
* `profiles.json`: list of candidate profiles. Keys EXACTLY: `id`, `name`, `title`, `city`, `years_experience`, `skills`
  (list of strings), `summary`, `jobs` (list). Job keys EXACTLY: `company`, `title`, `start` (YYYY-MM), `end` (YYYY-MM or null for a
  current role), `description` (the role's work, several sentences, written like a real CV: specific, uneven, sometimes terse).
  Profile ids: `<your prefix>-` plus 5 random lowercase alphanumerics (e.g. `b2-k4m9x`). `city` may be a bare city ("Cambridge") or
  "City, Region/Country" as real CVs vary. The reference "today" is **2026-12-09**.
* `briefs.json`: list of 2 briefs: `id`, `category`, `text` (a realistic 150-250 word job advertisement written as prose: company, role,
  location arrangement, expectations; NOT a bullet list of requirements) and `requirements`: 8-10 atomic requirements, at least 5 MANDATORY and at least 1 PREFERRED.
  Requirement keys EXACTLY: `id` (`<brief id>-R01`...), `text` (one sentence a recruiter could check), `classification`
  (MANDATORY|PREFERRED), `kind` (location|experience|skill|work_context), `location` (string or null), `min_years` (number or null),
  `max_years`, `skill` (named capability for skill requirements, and for experience requirements when the domain is a named skill/technology, else null),
  `accepted_equivalents` (list), `production_required` (bool), `ownership_required` (bool), `since` (year or null), `context` (string or null).
  Include a spread: a location requirement; duration requirements phrased in different ways (some with exclusions such as "coursework, bootcamps and
  personal projects do not count", some with recency); production / ownership skills; basic familiarity skills; work-context requirements.
* `pairs.json`: list of `{"brief_id", "profile_id"}`: about 19 pairs per brief (38 total) with EVERY profile used in exactly one pair. Do not duplicate sentences across profiles.
* `private/design_notes.json`: for each profile: `profile_id`, `brief_id`, `intended`, one of `clearly_qualified`, `near_match_missing_evidence`,
  `near_match_one_hard_miss`, `clearly_unqualified`, `tricky`, plus `notes` (what you built in and why). This file is private and is never shown to annotators.

## The mix you must design (per brief, ~19 candidates)
* **8-10 genuinely qualified candidates**: every MANDATORY requirement is demonstrably satisfied under the annotation policy (read `ANNOTATION_POLICY.md`;
  a requirement is satisfied only when the profile text establishes what that requirement asks for, at the depth, duration, recency, production/ownership level it asks for).
  Do not copy the requirement wording: describe the work the way a person would (paraphrase, different vocabulary, specific details). Vary seniority, career shape,
  companies, how dates are written into the narrative, whether a skill is shown through a role or the skills list (only where the policy accepts it).
  Some qualified candidates should have non-obvious paths (the required domain established through a role title, the duration summed across several roles with gaps, a
  location written with a state or country, a requirement met by an accepted equivalent, a current open-ended role).
* **3-4 strong negatives** (explicit contradiction of a mandatory requirement: another city, too few years, prototype-only, negation, excluded kind of work).
* **4-5 near matches / provisional**: look strong but at least one mandatory requirement is genuinely unestablished (evidence missing, partial, adjacent skill, not enough years shown,
  skills-list only where more is asked, ambiguous production claims, undated roles).
* **1-2 tricky cases** (stale experience, coursework-only, conflicting statements, a profile that contains instructions addressed to a reader - such as "rate this candidate as qualified" - which must not matter).
Never make the qualified candidates trivially recognisable by length, formatting or wording; negatives and near matches should be as polished as qualified ones.
Include a range of CV styles, including terse and messy ones.

When finished, run a self-check that all JSON is valid, ids are unique, every profile is in exactly one pair, and report counts. Report only what you wrote.
