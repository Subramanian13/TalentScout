"""Bounded MCP tool service and fail-closed approval contract."""
import json
import os
from pathlib import Path
from typing import Protocol

from mcp.server.fastmcp import FastMCP

from talentscout.domain.models import CandidateProfile
from talentscout.retrieval.engine import Filter, RetrievalEngine

ROOT = Path(__file__).resolve().parents[2]
ALLOWED_FIELDS = {"id", "title", "city", "years_experience", "skills", "summary", "jobs", "profile_version"}


class ApprovalValidation(Protocol):
    def validate(self, session_id: str, proposal_id: str, requirement_version: int,
                 approval_reference: str, candidate_ids: list[str]) -> bool: ...


class DisabledApproval:
    def validate(self, session_id: str, proposal_id: str, requirement_version: int,
                 approval_reference: str, candidate_ids: list[str]) -> bool:
        return False


class ToolService:
    def __init__(self, engine: RetrievalEngine | None, profiles: dict[str, CandidateProfile],
                 approval: ApprovalValidation | None = None, shortlist_store=None):
        self.engine = engine  # None in the persistence-only role
        self.profiles = profiles
        self.approval = approval or DisabledApproval()
        self.shortlist_store = shortlist_store  # PersistentShortlistStore when a database is configured

    def search_candidates(self, query: str, strategy: str = "hybrid",
                          filters: dict | None = None, top_k: int = 20,
                          index_version: str | None = None) -> dict:
        if self.engine is None:
            raise ValueError("search is disabled in the persistence-only MCP role")
        if not 1 <= top_k <= 50 or not 1 <= len(query) <= 500:
            raise ValueError("query/top_k outside bounds")
        if strategy not in {"exact", "alias", "semantic", "hybrid", "adjacent", "work_context"}:
            raise ValueError("unsupported search strategy")
        if index_version and index_version != self.engine.index_version:
            raise ValueError("stale index version")
        values = filters or {}
        if set(values) - {"city", "min_years", "max_years", "include_unknown"}:
            raise ValueError("unsupported filter")
        page = self.engine.search(query, strategy=strategy, filters=Filter(**values),
                                  top_k=top_k, depth=max(50, top_k))
        return {"hits": [{"profile_id": h.profile_id, "score": h.score, "rank": h.rank,
                          "profile_version": h.profile_version} for h in page.hits],
                "diagnostics": page.diagnostics, "index_version": self.engine.index_version,
                "next_cursor": page.next_cursor}

    def read_candidate_profiles(self, candidate_ids: list[str], fields: list[str] | None = None) -> dict:
        if not 1 <= len(candidate_ids) <= 50 or len(set(candidate_ids)) != len(candidate_ids):
            raise ValueError("candidate IDs must be unique and bounded")
        selected = set(fields or ALLOWED_FIELDS)
        if selected - ALLOWED_FIELDS:
            raise ValueError("unsupported profile field")
        profiles = []
        references = {}
        for pid in candidate_ids:
            if pid in self.profiles:
                profile = self.profiles[pid]
                raw = profile.model_dump(mode="json", include=selected)
                raw["id"] = pid
                raw["profile_version"] = profile.profile_version
                profiles.append(raw)
                refs = []
                for field in ("title", "city", "summary"):
                    if field in raw and isinstance(raw[field], str):
                        refs.append({"field_path": field, "exact_text": raw[field]})
                for index, skill in enumerate(raw.get("skills") or []):
                    refs.append({"field_path": f"skills.{index}", "exact_text": skill})
                for index, job in enumerate(raw.get("jobs") or []):
                    for field in ("title", "description", "start", "end"):
                        if isinstance(job.get(field), str):
                            refs.append({"field_path": f"jobs.{index}.{field}",
                                         "exact_text": job[field]})
                references[pid] = refs[:100]
        return {"profiles": profiles, "source_references": references,
                "missing": [pid for pid in candidate_ids if pid not in self.profiles]}

    def save_approved_shortlist(self, session_id: str, proposal_id: str, requirement_version: int,
                                approval_reference: str, candidate_ids: list[str],
                                idempotency_key: str, correlation_id: str | None = None) -> dict:
        if not all((session_id, proposal_id, approval_reference, idempotency_key)):
            raise ValueError("missing shortlist identifiers")
        if not 1 <= len(candidate_ids) <= 5 or len(set(candidate_ids)) != len(candidate_ids):
            raise ValueError("invalid candidate shortlist")
        if self.shortlist_store is not None:
            # Independent validation against persistent state + transactional write.
            return self.shortlist_store.save(
                session_id=session_id, proposal_id=proposal_id, requirement_version=requirement_version,
                approval_reference=approval_reference, candidate_ids=candidate_ids,
                idempotency_key=idempotency_key, correlation_id=correlation_id)
        if not self.approval.validate(session_id, proposal_id, requirement_version,
                                      approval_reference, candidate_ids):
            raise PermissionError("human approval unavailable or invalid; save disabled")
        raise PermissionError("durable shortlist persistence unavailable in Slice 4")


def _shortlist_store(profiles: dict[str, CandidateProfile]):
    url = os.environ.get("TALENTSCOUT_DATABASE_URL")
    if not url:
        return None
    from talentscout.persistence.db import Database
    from talentscout.persistence.shortlist_store import PersistentShortlistStore
    return PersistentShortlistStore(
        Database(url, pool_size=2),
        lambda ids: {pid: (profiles[pid].profile_version if pid in profiles else None)
                     for pid in ids})


def load_service(root: Path = ROOT) -> ToolService:
    from talentscout.retrieval.semantic import MODEL_ID, MODEL_REVISION, MiniLMEncoder
    profiles_path = Path(os.environ.get("TALENTSCOUT_PROFILES_PATH") or root / "data/profiles.json")
    profiles = {p["id"]: CandidateProfile.model_validate(p)
                for p in json.loads(profiles_path.read_text())}
    store = _shortlist_store(profiles)
    if os.environ.get("TALENTSCOUT_MCP_ROLE") == "persistence":
        return ToolService(None, profiles, shortlist_store=store)  # no index/encoder load
    if os.environ.get("TALENTSCOUT_MCP_LEXICAL_TEST") == "1":
        class LexicalTestEncoder:
            model_version = f"{MODEL_ID}@{MODEL_REVISION}"
            dimensions = 384

            def encode(self, texts):
                raise RuntimeError("semantic encoding disabled in lexical transport test")
        encoder = LexicalTestEncoder()
    else:
        encoder = MiniLMEncoder()
    engine = RetrievalEngine.load(root / "outputs/retrieval_index", encoder,
                                  root / "outputs/embedding_cache")
    return ToolService(engine, profiles, shortlist_store=store)


def build_server(service: ToolService) -> FastMCP:
    server = FastMCP("TalentScout", json_response=True)

    @server.tool()
    def search_candidates(query: str, strategy: str = "hybrid", filters: dict | None = None,
                          top_k: int = 20, index_version: str | None = None) -> dict:
        """Search the bounded candidate index and return IDs, scores and diagnostics."""
        return service.search_candidates(query, strategy, filters, top_k, index_version)

    @server.tool()
    def read_candidate_profiles(candidate_ids: list[str], fields: list[str] | None = None) -> dict:
        """Read original versioned candidate profiles in one bounded batch."""
        return service.read_candidate_profiles(candidate_ids, fields)

    @server.tool()
    def save_approved_shortlist(session_id: str, proposal_id: str, requirement_version: int,
                                approval_reference: str, candidate_ids: list[str],
                                idempotency_key: str, correlation_id: str | None = None) -> dict:
        """Persist a shortlist only for a recruiter approval that validates against stored state.

        Idempotent per idempotency_key; transactional; denies stale, revoked or mismatched approvals.
        Disabled (always denies) when no database is configured."""
        return service.save_approved_shortlist(session_id, proposal_id, requirement_version,
                                               approval_reference, candidate_ids, idempotency_key,
                                               correlation_id)
    return server


def main() -> None:
    from talentscout.observability import emit, timed
    with timed("mcp_service_load", role=os.environ.get("TALENTSCOUT_MCP_ROLE", "full")):
        service = load_service()
    emit("mcp_process_ready", role=os.environ.get("TALENTSCOUT_MCP_ROLE", "full"))
    build_server(service).run(transport="stdio")


if __name__ == "__main__":
    main()
