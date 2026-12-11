"""Fixed, versioned evaluation requirements; interactive interpretation is future work."""
import hashlib
import json
from pathlib import Path

from talentscout.domain.models import HiringRequirement

CATALOG = Path(__file__).with_name("confirmed_requirements.json")


def load_confirmed_requirements(brief_id: str) -> list[HiringRequirement]:
    catalog = json.loads(CATALOG.read_text())
    if brief_id not in catalog:
        raise KeyError(f"no confirmed evaluation requirements for {brief_id}")
    return [HiringRequirement.model_validate(item) for item in catalog[brief_id]]


def requirement_fingerprint(requirement: HiringRequirement) -> str:
    data = requirement.model_dump(mode="json", exclude_none=True)
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
