"""Storage and vendor independent Slice 1 contracts."""
from datetime import date, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Record(BaseModel):
    model_config = ConfigDict(extra="allow")


class Employment(Record):
    company: str | None = None
    title: str | None = None
    start: str | None = None
    end: str | None = None
    description: str | None = None
    date_flags: list[str] = Field(default_factory=list)


class CandidateProfile(Record):
    id: str = Field(min_length=1)
    name: str | None = None
    title: str | None = None
    city: str | None = None
    years_experience: float | None = None
    skills: list[str] | None = None
    summary: str | None = None
    jobs: list[Employment] | None = None
    profile_version: int = 1


class Classification(StrEnum):
    MANDATORY = "MANDATORY"
    PREFERRED = "PREFERRED"
    INFERRED_CAPABILITY = "INFERRED_CAPABILITY"
    UNKNOWN = "UNKNOWN"


class RequirementStatus(StrEnum):
    MET = "MET"
    NOT_MET = "NOT_MET"
    UNKNOWN = "UNKNOWN"


class Eligibility(StrEnum):
    QUALIFIED = "QUALIFIED"
    PROVISIONAL = "PROVISIONAL"
    EXCLUDED = "EXCLUDED"


class HiringRequirement(Record):
    id: str
    text: str
    classification: Classification
    version: int = 1
    kind: str = "capability"
    required_skill: str | None = None
    accepted_aliases: list[str] = Field(default_factory=list)
    accepted_alternatives: list[str] = Field(default_factory=list)
    min_years: float | None = None
    max_years: float | None = None
    required_depth: str | None = None
    recency_after: date | None = None
    production_required: bool = False
    location: str | None = None
    work_context: str | None = None
    # V2 (Slice 7.2) optional attributes. None by default so V1 serialisation (prompts, cache keys,
    # fingerprints use exclude_none) is byte-identical to the frozen V1 behaviour.
    ownership_required: bool | None = None
    exclusions: list[str] | None = None
    evidence_expectation: str | None = None  # "claim" | "demonstrated" | None (derive from depth fields)


class HiringBrief(Record):
    id: str
    text: str
    requirements: list[HiringRequirement] = Field(default_factory=list)
    version: int = 1


class EvidenceReference(Record):
    profile_id: str
    field_path: str
    exact_text: str
    profile_version: int | None = None
    char_start: int | None = None
    char_end: int | None = None
    employment_record_index: int | None = None
    start: str | None = None
    end: str | None = None


class RequirementAssessment(Record):
    requirement_id: str
    classification: Classification
    status: RequirementStatus
    evidence: list[EvidenceReference] = Field(default_factory=list)
    rationale: str = ""


class CandidateAssessment(Record):
    profile_id: str
    assessments: list[RequirementAssessment]
    eligibility: Eligibility | None = None

    @model_validator(mode="after")
    def derive_eligibility(self):
        mandatory = [a.status for a in self.assessments if a.classification == Classification.MANDATORY]
        expected = (Eligibility.EXCLUDED if RequirementStatus.NOT_MET in mandatory else
                    Eligibility.PROVISIONAL if RequirementStatus.UNKNOWN in mandatory else
                    Eligibility.QUALIFIED)
        if self.eligibility is not None and self.eligibility != expected:
            raise ValueError("eligibility conflicts with mandatory assessments")
        self.eligibility = expected
        return self


class SearchStrategy(Record):
    mode: str = "hybrid"
    depth: int = Field(ge=1, le=1000, default=100)
    query: str
    filters: dict[str, Any] = Field(default_factory=dict)
    top_k: int = Field(ge=1, le=1000)
    cursor: str | None = None
    index_version: str | None = None
    deadline: datetime | None = None
    cancellation_token: str | None = None


class SearchResult(Record):
    profile_id: str
    score: float
    source: str
    index_version: str
    profile_version: int


class ExecutionBudget(Record):
    max_candidates: int = Field(gt=0)
    max_search_pages: int = Field(gt=0, default=10)
    max_assessments: int = Field(gt=0, default=100)
    max_model_calls: int = Field(ge=0)
    max_input_tokens: int = Field(ge=0, default=0)
    max_output_tokens: int = Field(ge=0, default=0)
    max_parallel_searches: int = Field(gt=0, le=32, default=4)
    max_parallel_assessments: int = Field(gt=0, le=32, default=4)
    max_profiles_in_memory: int = Field(gt=0, le=1000, default=100)
    deadline: datetime | None = None


class AgentSession(Record):
    id: str
    brief_id: str
    brief_version: int
    state: str
    version: int = 1
    idempotency_key: str
    budget: ExecutionBudget
    cursor: str | None = None


class ApprovalRecord(Record):
    id: str
    session_id: str
    session_version: int
    brief_version: int
    requirement_versions: dict[str, int]
    profile_versions: dict[str, int]
    approver_id: str
    approved_at: datetime


class Shortlist(Record):
    id: str
    session_id: str
    profile_ids: list[str]
    approval_id: str
    version: int = 1


class TraceEvent(Record):
    id: str
    session_id: str
    type: str
    timestamp: datetime
    payload: dict[str, Any] = Field(default_factory=dict)
    sequence: int


def validate_evidence(profile: CandidateProfile, evidence: EvidenceReference) -> bool:
    """Exact text must appear in the cited scalar field; missing values never match."""
    if profile.id != evidence.profile_id:
        return False
    parts = evidence.field_path.split(".")
    value: Any = profile.model_dump()
    try:
        for part in parts:
            value = value[int(part)] if isinstance(value, list) else value[part]
    except (KeyError, IndexError, ValueError, TypeError):
        return False
    if (evidence.employment_record_index is not None
            and (len(parts) < 3 or parts[0] != "jobs"
                 or parts[1] != str(evidence.employment_record_index))):
        return False
    if evidence.profile_version is not None and evidence.profile_version != profile.profile_version:
        return False
    if evidence.char_start is not None or evidence.char_end is not None:
        if evidence.char_start is None or evidence.char_end is None:
            return False
        if not (0 <= evidence.char_start < evidence.char_end <= len(value)):
            return False
        return value[evidence.char_start:evidence.char_end] == evidence.exact_text
    return isinstance(value, str) and bool(evidence.exact_text) and evidence.exact_text in value


def employment_date_flags(job: Employment, as_of: date) -> list[str]:
    """Flag malformed and contradictory dates while preserving raw strings."""
    flags = []
    parsed = {}
    for field in ("start", "end"):
        raw = getattr(job, field)
        if raw is None:
            continue
        try:
            parsed[field] = date.fromisoformat(raw + "-01")
        except ValueError:
            flags.append(f"invalid_{field}")
    if "start" in parsed and "end" in parsed and parsed["end"] < parsed["start"]:
        flags.append("end_before_start")
    if "start" in parsed and parsed["start"] > as_of:
        flags.append("future_start")
    return flags
