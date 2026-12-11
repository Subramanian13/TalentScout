"""Canonical hashing shared by the API, the approval service and the MCP server."""
import hashlib
import json
from typing import Any


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str, ensure_ascii=True)


def sha256_hex(value: Any) -> str:
    text = value if isinstance(value, str) else canonical_json(value)
    return hashlib.sha256(text.encode()).hexdigest()


def assessment_hash(data: dict) -> str:
    """Hash of the deterministic assessment content; timings are excluded so reruns match."""
    keys = ("assessment", "scores", "flags")
    return sha256_hex({k: data.get(k) for k in keys})


def proposal_content_hash(session_id: str, proposal_id: str, requirement_version: int,
                          candidates: list[dict]) -> str:
    """Binds identity, requirement version and every candidate with version and assessment."""
    rows = sorted(({"category": c["category"], "rank": c["rank"], "profile_id": c["profile_id"],
                    "profile_version": c["profile_version"],
                    "assessment_hash": c["assessment_hash"]} for c in candidates),
                  key=lambda r: (r["category"], r["rank"], r["profile_id"]))
    return sha256_hex({"session_id": session_id, "proposal_id": proposal_id,
                       "requirement_version": requirement_version, "candidates": rows})
