"""Version-aware local assessment cache with atomic writes."""
import hashlib
import json
import os
from pathlib import Path
from threading import RLock

from talentscout.assessment.requirements import requirement_fingerprint
from talentscout.domain.models import CandidateProfile, HiringRequirement

ALGORITHM_VERSION = "assessment-v4"
PROMPT_VERSION = "candidate-evidence-v3"


class AssessmentCache:
    def __init__(self, directory: Path):
        self.directory = directory
        self.directory.mkdir(parents=True, exist_ok=True)
        self.lock = RLock()
        self.hits = 0
        self.misses = 0

    def key(self, profile: CandidateProfile, requirements: list[HiringRequirement],
            *, model_id: str, assessment_date: str) -> str:
        relevant = profile.model_dump(exclude={"name"}, mode="json")
        profile_hash = hashlib.sha256(json.dumps(relevant, sort_keys=True).encode()).hexdigest()
        payload = {"profile_id": profile.id, "profile_version": profile.profile_version,
                   "profile_hash": profile_hash,
                   "requirements": [requirement_fingerprint(req) for req in requirements],
                   "requirement_versions": [req.version for req in requirements],
                   "algorithm": ALGORITHM_VERSION, "prompt": PROMPT_VERSION,
                   "model_id": model_id, "assessment_date": assessment_date}
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()

    def get(self, key: str) -> dict | None:
        with self.lock:
            path = self.directory / f"{key}.json"
            if not path.exists():
                self.misses += 1
                return None
            data = json.loads(path.read_text())
            if data.get("complete") is not True:
                self.misses += 1
                return None
            self.hits += 1
            return data["value"]

    def set(self, key: str, value: dict, *, complete: bool) -> None:
        if not complete:
            return
        with self.lock:
            temporary = self.directory / f".{key}.tmp"
            temporary.write_text(json.dumps({"complete": True, "value": value}, sort_keys=True))
            os.replace(temporary, self.directory / f"{key}.json")
