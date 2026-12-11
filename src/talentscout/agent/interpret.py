"""Structured brief interpretation with strict validation and conservative fallback."""
import re

from pydantic import BaseModel, ConfigDict, Field, model_validator

from talentscout.domain.models import Classification, HiringRequirement


class Interpretation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requirements: list[HiringRequirement] = Field(min_length=1, max_length=20)
    clarification_questions: list[str] = Field(default_factory=list, max_length=3)
    validation_adjustments: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_ids(self):
        if len({r.id for r in self.requirements}) != len(self.requirements):
            raise ValueError("duplicate requirement IDs")
        return self


TECH = ("Kafka", "Spark", "Airflow", "Python", "Java", "Kubernetes", "Apache Iceberg",
        "RabbitMQ", "AWS", "Azure", "Kotlin", "Elasticsearch", "OpenSearch")
CONTEXTS = (
    ("scalable distributed systems", "scalable distributed systems"),
    ("product engineering", "product engineering"),
    ("AI-powered products", "AI-powered product delivery"),
    ("work closely with customers", "direct customer collaboration"),
    ("data quality", "data quality ownership"),
    ("incident response", "incident response ownership"),
    ("hands-on platform", "hands-on platform work"),
    ("multi-tenant streaming platform", "personally owned production multi-tenant streaming platform"),
    ("on-call ownership", "on-call ownership"),
    ("customer-facing product", "customer-facing product"),
    ("event-stream processing", "production event-stream processing"),
    ("distributed service ownership", "distributed service ownership"),
    ("JVM development", "JVM development"),
    ("production message broker", "production message broker"),
)


def fallback_interpret(brief: str) -> Interpretation:
    """Broad parser for unavailable/invalid LLM output; unresolved details stay unresolved."""
    text = brief.strip()
    if not text:
        raise ValueError("empty hiring brief")
    requirements = []
    questions = []
    def add(label, classification, *, kind="context", **kwargs):
        requirements.append(HiringRequirement(id=f"REQ-{len(requirements)+1:02}", text=label,
                                              classification=classification, kind=kind, **kwargs))
    city = re.search(r"\b(Bengaluru|Mumbai|Delhi|Hyderabad|Pune|Chennai)\b", text, re.IGNORECASE)
    if city:
        add(city.group(0) + " location", Classification.MANDATORY, kind="location",
            location=city.group(0))
    years_range = re.search(r"(\d+)\s*[–-]\s*(\d+)\s*years", text, re.IGNORECASE)
    years_min = re.search(r"(\d+)\s*\+\s*years", text, re.IGNORECASE)
    if years_range:
        add(years_range.group(0), Classification.MANDATORY, kind="experience",
            min_years=int(years_range.group(1)), max_years=int(years_range.group(2)))
    elif years_min:
        add(years_min.group(0), Classification.MANDATORY, kind="experience",
            min_years=int(years_min.group(1)))
    elif "experienced" in text.lower() or "senior" in text.lower():
        questions.append("What minimum years of experience, if any, are mandatory?")
    for term in TECH:
        match = re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", text, re.IGNORECASE)
        if not match:
            continue
        sentence_start = max(text.rfind(".", 0, match.start()), text.rfind(";", 0, match.start())) + 1
        ends = [at for at in (text.find(".", match.end()), text.find(";", match.end())) if at >= 0]
        sentence = text[sentence_start:min(ends) if ends else None]
        preferred = ("preferred" in sentence.lower() or "nice to have" in sentence.lower())
        mandatory = not preferred and ("must" in sentence.lower() or "strong" in sentence.lower()
                                       or "using" in sentence.lower() or "production" in sentence.lower())
        classification = (Classification.PREFERRED if preferred else
                          Classification.MANDATORY if mandatory else Classification.UNKNOWN)
        add(term + (" production experience" if "production" in sentence.lower() else " experience"),
            classification, kind="skill", required_skill=term,
            production_required=mandatory and "production" in sentence.lower())
    for phrase, context in CONTEXTS:
        match = re.search(re.escape(phrase), text, re.IGNORECASE)
        if not match:
            continue
        sentence_start = max(text.rfind(".", 0, match.start()), text.rfind(";", 0, match.start())) + 1
        ends = [at for at in (text.find(".", match.end()), text.find(";", match.end())) if at >= 0]
        sentence = text[sentence_start:min(ends) if ends else None]
        preferred = "preferred" in sentence.lower()
        explicit = any(marker in sentence.lower() for marker in ("must", "strong", "demonstrated", "requires"))
        classification = (Classification.PREFERRED if preferred else
                          Classification.MANDATORY if explicit or ("with production" in sentence.lower())
                          else Classification.UNKNOWN)
        add(phrase, classification, kind="context", work_context=context,
            production_required="production" in phrase.lower())
    if not requirements:
        add(text[:200], Classification.UNKNOWN, kind="context", work_context=text[:100])
        questions.append("Which capabilities are mandatory for this role?")
    if "equivalent" in text.lower() or "alternative" in text.lower():
        questions.append("Which alternative technologies are explicitly acceptable for mandatory skills?")
    if any(r.classification == Classification.UNKNOWN for r in requirements):
        questions.append("Which listed skills are mandatory versus preferred?")
    return Interpretation(requirements=requirements, clarification_questions=questions[:3])


def validate_interpretation(result: Interpretation, brief: str) -> Interpretation:
    """Reject invented exact wording and unsupported mandatory constraints."""
    original = brief.casefold()
    for req in result.requirements:
        if req.kind not in {"skill", "context", "location", "experience"}:
            req.kind = "context"
            req.classification = Classification.INFERRED_CAPABILITY
            result.validation_adjustments.append(f"{req.id}: unsupported kind made inferred context")
        if req.classification == Classification.INFERRED_CAPABILITY and "preferred" in req.text.casefold():
            req.classification = Classification.PREFERRED
            result.validation_adjustments.append(f"{req.id}: explicit preference restored")
        if req.kind == "skill" and "scalable distributed systems" in req.text.casefold():
            req.kind = "context"
            req.required_skill = None
            req.work_context = "scalable distributed systems"
            result.validation_adjustments.append(f"{req.id}: distributed-systems capability changed to context")
        if req.kind == "skill" and not req.required_skill:
            req.kind = "context"
            req.work_context = ("scalable distributed systems" if "scalable distributed systems" in req.text.casefold()
                                else req.text)
            result.validation_adjustments.append(f"{req.id}: unnamed skill changed to context")
        if req.kind == "context" and not req.work_context:
            if "product engineering" in req.text.casefold():
                req.work_context = "product engineering"
            elif "scalable distributed systems" in req.text.casefold():
                req.work_context = "scalable distributed systems"
        if (req.kind == "context" and req.classification == Classification.UNKNOWN
                and req.text.casefold().startswith("senior ")
                and re.search(r"\d+\s*(?:[–-]\s*\d+|\+)\s*years", brief)):
            req.classification = Classification.INFERRED_CAPABILITY
            result.validation_adjustments.append(f"{req.id}: generic seniority treated as inferred")
        if (req.kind == "experience" and req.min_years is not None and req.max_years is not None
                and any(ord(char) < 32 for char in req.text)):
            source = re.search(rf"{int(req.min_years)}\s*[–-]\s*{int(req.max_years)}\s*years", brief, re.IGNORECASE)
            if source:
                req.text = source.group(0)
                result.validation_adjustments.append(f"{req.id}: experience wording restored from brief")
        if req.kind == "experience" and req.min_years is None and req.max_years is None:
            if req.classification in {Classification.MANDATORY, Classification.PREFERRED}:
                req.kind = "context"
                req.work_context = ("scalable distributed systems" if "scalable distributed systems" in req.text.casefold()
                                    else "product engineering" if "product engineering" in req.text.casefold()
                                    else req.text)
                result.validation_adjustments.append(f"{req.id}: undated capability changed to context")
            else:
                req.classification = Classification.INFERRED_CAPABILITY
        if req.classification == Classification.MANDATORY:
            if req.kind == "location" and req.location and req.location.casefold() not in original:
                req.classification = Classification.UNKNOWN
                result.validation_adjustments.append(f"{req.id}: unsupported mandatory location downgraded")
            if req.kind == "skill" and req.required_skill and req.required_skill.casefold() not in original:
                supported = next((term for term in TECH if term.casefold() in req.text.casefold()
                                  and term.casefold() in original), None)
                if supported:
                    req.required_skill = supported
                    result.validation_adjustments.append(f"{req.id}: skill name grounded to brief")
                else:
                    req.classification = Classification.INFERRED_CAPABILITY
                    result.validation_adjustments.append(f"{req.id}: unsupported mandatory skill downgraded")
            if req.kind == "experience" and req.min_years is not None and str(int(req.min_years)) not in original:
                req.classification = Classification.UNKNOWN
                result.validation_adjustments.append(f"{req.id}: unsupported mandatory years downgraded")
    if not any(req.classification == Classification.UNKNOWN for req in result.requirements):
        result.clarification_questions = []
    return result


def normalize_interpretation_payload(payload: dict) -> dict:
    """Accept harmless key variants while preserving validated requirement meaning."""
    normalized = dict(payload)
    requirements = []
    for raw in payload.get("requirements", []):
        row = dict(raw)
        if "text" not in row and "original_wording" in row:
            row["text"] = row.pop("original_wording")
        if isinstance(row.get("classification"), str):
            row["classification"] = row["classification"].upper()
        attributes = row.pop("attributes", {})
        if isinstance(attributes, dict):
            for key, value in attributes.items():
                if key in {"required_skill", "min_years", "max_years", "location", "work_context",
                           "required_depth", "production_required", "accepted_aliases",
                           "accepted_alternatives"} and key not in row:
                    row[key] = value
        requirements.append(row)
    normalized["requirements"] = requirements
    normalized["clarification_questions"] = [
        question.get("question", "") if isinstance(question, dict) else question
        for question in payload.get("clarification_questions", [])
    ]
    return normalized


INTERPRET_SYSTEM = (
    "Return exactly one JSON object with keys requirements and clarification_questions. "
    "requirements is an array of objects. Every object MUST contain id, text, classification, kind. "
    "Use id REQ-01 etc. text is a SHORT VERBATIM SUBSTRING from the hiring brief. "
    "classification must be one of MANDATORY, PREFERRED, INFERRED_CAPABILITY, UNKNOWN. "
    "kind must be one of skill, context, location, experience. "
    "Optional attributes are required_skill (string), min_years (number), max_years (number), "
    "location (string), work_context (string), required_depth (string), production_required (boolean), "
    "accepted_aliases (string array), accepted_alternatives (string array). "
    "Do not use an attributes wrapper, original_wording key, or question objects. "
    "clarification_questions must be an array of at most three STRINGS. "
    "Do not invent mandatory constraints. Do not ask about clearly specified location or years. "
    "Avoid separating generic seniority into a mandatory requirement. No chain of thought.")
