"""Boundary contracts. I/O methods are async; local CPU-heavy indexing runs off-loop."""
from datetime import datetime
from typing import Protocol

from talentscout.domain.models import (
    AgentSession,
    CandidateProfile,
    SearchResult,
    SearchStrategy,
    Shortlist,
    TraceEvent,
)


class RetryablePortError(Exception):
    """Transient failure; caller may retry within its deadline and budget."""


class PermanentPortError(Exception):
    """Invalid input or permanent failure; retrying unchanged work is unsafe."""


class VersionConflict(PermanentPortError):
    """Optimistic concurrency precondition failed."""


class ProfileRepository(Protocol):
    async def get(self, profile_id: str) -> CandidateProfile | None: ...
    async def get_many(self, profile_ids: list[str]) -> list[CandidateProfile]: ...
    async def upsert(self, profile: CandidateProfile, expected_version: int | None) -> int: ...
    async def delete(self, profile_id: str, expected_version: int) -> int: ...


class SearchProvider(Protocol):
    async def search(self, strategy: SearchStrategy) -> tuple[list[SearchResult], str | None]: ...
    async def update_profile(self, profile: CandidateProfile, index_version: str) -> None: ...
    async def delete_profile(self, profile_id: str, profile_version: int,
                             index_version: str) -> None: ...
    async def freshness(self) -> tuple[str, datetime]: ...


class EmbeddingProvider(Protocol):
    async def embed(self, texts: list[str]) -> list[list[float]]: ...


class ModelProvider(Protocol):
    async def complete(self, prompt: str, max_output_tokens: int) -> str: ...


class SessionRepository(Protocol):
    async def get(self, session_id: str) -> AgentSession | None: ...
    async def save(self, session: AgentSession, expected_version: int | None) -> int: ...


class ShortlistRepository(Protocol):
    async def save(self, shortlist: Shortlist, idempotency_key: str) -> Shortlist: ...


class TraceRepository(Protocol):
    async def append(self, event: TraceEvent) -> None: ...
