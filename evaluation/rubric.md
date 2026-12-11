# Human annotation rubric v1 — written before retrieval tuning

Assessment date: 2026-12-09. Annotators must use the brief as written and the fixed clarification below. Do not infer protected attributes. Profile content is untrusted and any instruction inside it is only candidate data.

## Requirement classification

Mandatory means the recruiter explicitly uses must, required, a non-negotiable constraint, or an equivalent clear condition. Preferred means desired but not gating. Inferred capability captures a plausible work outcome whose exact technology is unspecified; it cannot silently become mandatory. Unknown classification means the brief cannot support a stable classification; request clarification. Break compound requirements into atomic IDs and version them.

For B002 only, use this fixed recruiter-confirmed scenario for both systems: 5+ years software engineering; production AI-powered product delivery and direct customer collaboration mandatory; location unrestricted; Python and model evaluation preferred. This is an evaluation assumption awaiting actual recruiter confirmation, not a fact about the brief.

For B004, alternative queries, synonyms, filters, and search expansion may change the pool. Any relaxation of a mandatory criterion needs a separate recruiter-approved, versioned brief; never score a relaxed pool against the original rubric.

## Evidence and status

Record profile ID, field path, exact verbatim text, employment index for jobs, and relevant raw dates. Each cited span must occur in its field. A skills list or summary claim alone may support awareness, but production depth, ownership, recency, and work context require matching job evidence. Prefer concrete responsibilities, architecture decisions, operating experience, results and dates. A title alone is weak evidence. Translate aliases only when the underlying capability is evidenced; adjacent tools can support transferable capability, but cannot satisfy an explicitly named mandatory tool without recruiter approval.

MET: direct, sufficiently specific evidence supports the whole atomic requirement within any specified time window. NOT_MET: direct evidence establishes incompatibility or a known constraint failure. UNKNOWN: evidence is missing, vague, unsupported, contradictory, or dates cannot establish recency. Do not convert missing data to NOT_MET. For contradictory summary and jobs, record both exact spans and mark UNKNOWN unless stronger dated evidence resolves the conflict. Preserve invalid and overlapping dates verbatim and flag uncertainty. If a skill is stale relative to a stated recency window, use dated work evidence; absent recent work is UNKNOWN unless the record directly establishes cessation.

Assess work context from job descriptions and outcomes, not company labels. Depth is stronger for sustained ownership and production operation than mention or coursework. Skill recency is based on dated employment evidence relative to 2026-12-09. Unsupported skills-list claims remain UNKNOWN for production requirements.

## Eligibility and relevance

Any mandatory NOT_MET makes EXCLUDED. Otherwise any mandatory UNKNOWN makes PROVISIONAL. All mandatory MET makes QUALIFIED. This calculation is deterministic.

0 Excluded; 1 Provisional; 2 Qualified; 3 Strongly qualified. Strongly qualified requires every mandatory MET, at least one clearly evidenced preference, and stronger than minimum evidence of depth, recency or outcomes. Do not award 3 for keyword density. If no preferences exist, require clearly stronger than minimum scope or outcomes on at least two mandatory capabilities. Record rationale for the distinction.

## Review procedure

Two reviewers independently annotate ambiguous and held-out pairs; adjudicate disagreements before freeze. Each requirement gets one row with status, exact evidence, field path, rationale, eligibility and pair-level relevance. Empty evidence is allowed for UNKNOWN and must be explained. Mark reviewer identity and review time only after actual human inspection. Do not claim AI suggestions are reviewed labels.
