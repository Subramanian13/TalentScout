"""Exact field-backed evidence and conservative employment chronology."""
import re
from dataclasses import dataclass
from datetime import date

from talentscout.domain.models import CandidateProfile, EvidenceReference, validate_evidence

AS_OF = date(2026, 12, 9)


@dataclass(frozen=True)
class EvidenceSegment:
    reference: EvidenceReference
    source_type: str
    reliability: float
    job_index: int | None = None

    @property
    def text(self) -> str:
        return self.reference.exact_text


@dataclass(frozen=True)
class Chronology:
    total_months: int
    intervals: tuple[tuple[date, date, int], ...]
    flags: tuple[str, ...]


def parse_month(raw: str | None) -> date | None:
    if raw is None:
        return None
    try:
        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", raw):
            return None
        return date.fromisoformat(raw + "-01")
    except ValueError:
        return None


def chronology(profile: CandidateProfile, *, as_of: date = AS_OF) -> Chronology:
    intervals = []
    flags = set()
    months = set()
    for index, job in enumerate(profile.jobs or []):
        start = parse_month(job.start)
        end = parse_month(job.end) if job.end is not None else as_of
        if job.start and not start:
            flags.add("INVALID_START")
        if job.end and not parse_month(job.end):
            flags.add("INVALID_END")
        if not start or not end:
            continue
        if start > as_of or end > as_of:
            flags.add("FUTURE_DATE")
            continue
        if end < start:
            flags.add("END_BEFORE_START")
            continue
        intervals.append((start, end, index))
        year, month = start.year, start.month
        while (year, month) <= (end.year, end.month):
            if (year, month) in months:
                flags.add("OVERLAPPING_EMPLOYMENT")
            months.add((year, month))
            month += 1
            if month == 13:
                year, month = year + 1, 1
    stated = re.search(r"\b(\d+) years\b", profile.summary or "", re.IGNORECASE)
    if stated and profile.years_experience is not None and int(stated.group(1)) != profile.years_experience:
        flags.add("CONTRADICTORY_TENURE")
    return Chronology(len(months), tuple(intervals), tuple(sorted(flags)))


def _reference(profile: CandidateProfile, path: str, text: str, *, start: int | None = None,
               end: int | None = None, job_index: int | None = None) -> EvidenceReference:
    job = (profile.jobs or [])[job_index] if job_index is not None else None
    return EvidenceReference(profile_id=profile.id, profile_version=profile.profile_version,
                             field_path=path, exact_text=text, char_start=start, char_end=end,
                             employment_record_index=job_index,
                             start=job.start if job else None, end=job.end if job else None)


def _text_segments(profile: CandidateProfile, path: str, text: str, source_type: str,
                   reliability: float, job_index: int | None = None) -> list[EvidenceSegment]:
    segments = []
    for match in re.finditer(r"[^.!?;]+[.!?;]?", text):
        left = match.start() + (len(match.group()) - len(match.group().lstrip()))
        right = match.end() - (len(match.group()) - len(match.group().rstrip()))
        if right <= left:
            continue
        for chunk_start in range(left, right, 750):
            chunk_end = min(right, chunk_start + 800)
            exact = text[chunk_start:chunk_end]
            segments.append(EvidenceSegment(_reference(profile, path, exact, start=chunk_start,
                                                        end=chunk_end, job_index=job_index),
                                            source_type, reliability, job_index))
            if chunk_end == right:
                break
    return segments


def extract(profile: CandidateProfile, *, max_segments: int = 256) -> tuple[list[EvidenceSegment], Chronology]:
    segments = []
    if profile.title:
        segments.append(EvidenceSegment(_reference(profile, "title", profile.title, start=0,
                                                    end=len(profile.title)), "title", .45))
    if profile.summary:
        segments.extend(_text_segments(profile, "summary", profile.summary, "summary", .25))
    for index, skill in enumerate(profile.skills or []):
        segments.append(EvidenceSegment(_reference(profile, f"skills.{index}", skill,
                                                    start=0, end=len(skill)), "skill_claim", .25))
    if profile.city:
        segments.append(EvidenceSegment(_reference(profile, "city", profile.city, start=0,
                                                    end=len(profile.city)), "location", 1.0))
    if profile.years_experience is not None:
        value = str(profile.years_experience)
        segments.append(EvidenceSegment(_reference(profile, "years_experience", value), "reported_tenure", .6))
    for index, job in enumerate(profile.jobs or []):
        if job.title:
            segments.append(EvidenceSegment(_reference(profile, f"jobs.{index}.title", job.title,
                                                        start=0, end=len(job.title), job_index=index),
                                            "job_title", .55, index))
        if job.description:
            segments.extend(_text_segments(profile, f"jobs.{index}.description", job.description,
                                           "employment", 1.0, index))
        for field in ("start", "end"):
            value = getattr(job, field)
            if value:
                segments.append(EvidenceSegment(_reference(profile, f"jobs.{index}.{field}", value,
                                                            start=0, end=len(value), job_index=index),
                                                "employment_date", .8, index))
    if len(segments) > max_segments:
        raise ValueError("profile has too many evidence segments; assessment must be narrowed")
    return segments, chronology(profile)


def validate_segment(profile: CandidateProfile, segment: EvidenceSegment) -> bool:
    ref = segment.reference
    if ref.field_path == "years_experience":
        return ref.profile_id == profile.id and ref.profile_version == profile.profile_version and ref.exact_text == str(profile.years_experience)
    return validate_evidence(profile, ref)
