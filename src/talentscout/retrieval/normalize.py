"""Job-relevant normalization with source paths and no hidden metadata."""
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date

from talentscout.domain.models import CandidateProfile, employment_date_flags

NORMALIZER_VERSION = "2"

TOKEN = re.compile(r"(?i)(?:c\+\+|c#|\.net|node\.js|[a-z0-9]+(?:[.+#-][a-z0-9]+)*)")
ALIASES = {
    "postgres": "postgresql", "postgresql": "postgresql",
    "k8s": "kubernetes", "kubernetes": "kubernetes",
    "aws": "aws", "amazon web services": "aws",
    "js": "javascript", "javascript": "javascript",
    "nodejs": "node.js", "node.js": "node.js",
}


def tokens(text: str, *, expand_aliases: bool = True) -> list[str]:
    text = text.lower().replace("amazon web services", "aws")
    values = TOKEN.findall(text)
    return [ALIASES.get(value, value) if expand_aliases else value for value in values]


def content_hash(profile: CandidateProfile) -> str:
    relevant = profile.model_dump(include={"id", "title", "city", "years_experience", "skills", "jobs", "profile_version"})
    return hashlib.sha256(json.dumps(relevant, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


@dataclass(frozen=True)
class SearchDocument:
    profile_id: str
    profile_version: int
    content_hash: str
    lexical_text: str
    chunks: tuple[tuple[str, str], ...]
    city: str | None
    years_experience: float | None
    date_flags: tuple[str, ...]


def normalize(profile: CandidateProfile, *, as_of: date = date(2026, 12, 9)) -> SearchDocument:
    fields = []
    chunks = []
    if profile.title:
        fields.extend([profile.title] * 3)
        chunks.append(("title", profile.title))
    if profile.skills:
        # Claims help discover candidates, but are not proof of eligibility.
        fields.extend(profile.skills)
        chunks.append(("skills", "Technical skills claimed: " + ", ".join(profile.skills)))
    flags = []
    for i, job in enumerate(profile.jobs or []):
        if job.title:
            fields.extend([job.title] * 2)
        if job.description:
            fields.extend([job.description] * 2)
            chunks.append((f"jobs.{i}.description", job.description))
        if job.start or job.end:
            chunks.append((f"jobs.{i}.dates", f"{job.start or 'unknown'} to {job.end or 'present'}"))
        flags.extend(employment_date_flags(job, as_of))
    stated = re.search(r"\b(\d+) years\b", profile.summary or "", re.IGNORECASE)
    if stated and profile.years_experience is not None and int(stated.group(1)) != profile.years_experience:
        flags.append("tenure_conflict")
    # Name, summary, arbitrary extra fields, generation metadata and evaluation labels never score.
    return SearchDocument(profile.id, profile.profile_version, content_hash(profile),
                          " ".join(fields), tuple(chunks), profile.city,
                          profile.years_experience, tuple(sorted(set(flags))))
