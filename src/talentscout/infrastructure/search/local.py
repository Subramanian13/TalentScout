"""Async domain port adapter for the local retrieval engine."""
import asyncio
from datetime import UTC, datetime

from talentscout.domain.models import CandidateProfile, SearchResult, SearchStrategy
from talentscout.domain.ports import PermanentPortError, VersionConflict
from talentscout.retrieval.engine import Filter, OverloadedError, RetrievalEngine, StaleIndexError


class LocalSearchProvider:
    def __init__(self, engine: RetrievalEngine):
        self.engine = engine

    async def search(self, strategy: SearchStrategy) -> tuple[list[SearchResult], str | None]:
        if strategy.index_version and strategy.index_version != self.engine.index_version:
            raise VersionConflict("requested index version is stale")
        filters = Filter(**strategy.filters)
        timeout = (strategy.deadline.astimezone(UTC) - datetime.now(UTC)).total_seconds() if strategy.deadline else 5.0
        if timeout <= 0:
            raise PermanentPortError("search deadline expired")
        page = await self.engine.search_async(strategy.query, strategy=strategy.mode,
                                              top_k=strategy.top_k, depth=strategy.depth,
                                              filters=filters, cursor=strategy.cursor, timeout=timeout)
        return ([SearchResult(profile_id=hit.profile_id, score=hit.score, source=hit.strategy,
                              index_version=hit.index_version, profile_version=hit.profile_version,
                              rank=hit.rank, lexical_score=hit.lexical_score,
                              semantic_score=hit.semantic_score) for hit in page.hits], page.next_cursor)

    async def _write(self, operation, *args) -> None:
        try:
            await asyncio.wait_for(self.engine.semaphore.acquire(), timeout=0.1)
        except TimeoutError as exc:
            raise OverloadedError("index writer capacity exhausted") from exc
        loop = asyncio.get_running_loop()
        future = loop.run_in_executor(self.engine.executor, lambda: operation(*args))
        try:
            await asyncio.shield(future)
        finally:
            if future.done():
                self.engine.semaphore.release()
            else:
                future.add_done_callback(lambda _: self.engine.semaphore.release())

    async def update_profile(self, profile: CandidateProfile, index_version: str) -> None:
        if index_version != self.engine.index_version:
            raise VersionConflict("index changed before profile update")
        await self._write(self.engine.upsert, profile)

    async def delete_profile(self, profile_id: str, profile_version: int,
                             index_version: str) -> None:
        if index_version != self.engine.index_version:
            raise VersionConflict("index changed before profile deletion")
        current = self.engine.docs.get(profile_id)
        if current and current.profile_version != profile_version:
            raise VersionConflict("profile version changed before deletion")
        await self._write(self.engine.delete, profile_id)

    async def freshness(self) -> tuple[str, datetime]:
        if not self.engine.created_at:
            raise StaleIndexError("index has no publication timestamp")
        return self.engine.index_version, datetime.fromisoformat(self.engine.created_at)
