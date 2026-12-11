"""Default agent factory: real LangGraph agent + stdio MCP search/read client.

``mode='deterministic'`` uses the deterministic planner/parser (no LLM call). ``mode='live'`` adds
the configured OpenAI-compatible provider; it is only reachable when LLM_* settings are present.
"""
import logging
import threading
from contextlib import asynccontextmanager

from talentscout.application.settings import ROOT, AppSettings

log = logging.getLogger("talentscout.agent_factory")
_encoder = None
_encoder_lock = threading.Lock()


class _LockedEncoder:
    """One shared MiniLM per process; encode() is serialized (the model is not re-entrant-safe)."""

    def __init__(self, inner):
        self._inner = inner
        self._lock = threading.Lock()
        self.model_version = inner.model_version
        self.dimensions = inner.dimensions

    def encode(self, texts):
        with self._lock:
            return self._inner.encode(texts)


def shared_encoder():
    global _encoder
    with _encoder_lock:
        if _encoder is None:
            from talentscout.retrieval.semantic import MiniLMEncoder
            _encoder = _LockedEncoder(MiniLMEncoder())
        return _encoder


def live_settings():
    from talentscout.config import Settings
    settings = Settings(_env_file=ROOT / ".env")
    if (not settings.llm_api_key.get_secret_value() or settings.llm_model == "unset"
            or "example.invalid" in settings.llm_base_url):
        return None
    return settings


def live_available() -> bool:
    return live_settings() is not None


SEARCH_TOOLS = {"search_candidates", "read_candidate_profiles"}


def search_client_factory(app_settings: AppSettings):
    """Least privilege: no save tool and no database URL for the agent-facing MCP subprocess."""
    from talentscout.agent.mcp_client import MCPToolClient

    def make():
        return MCPToolClient(ROOT, timeout_seconds=app_settings.mcp_timeout_seconds,
                             allowed_tools=set(SEARCH_TOOLS), drop_env=("TALENTSCOUT_DATABASE_URL",))
    return make


class DefaultAgentFactory:
    """Real LangGraph agent + stdio MCP search/read client.

    ``__call__(job)`` is the Slice 5 per-job lifecycle (one MCP process, one assessment engine and one
    HTTP client per job); it is kept for ``reuse_resources=False`` and as the benchmark baseline.
    ``for_slot(slot)`` returns the pooled lifecycle that reuses the worker slot's long-lived resources.
    """

    def __init__(self, app_settings: AppSettings):
        self.app_settings = app_settings
        self._manager = None

    # ---- resource manager (pooled mode)
    def build_resources(self):
        from talentscout.application.resources import ResourceManager
        if self._manager is None:
            self._manager = ResourceManager(
                self.app_settings, search_client_factory(self.app_settings),
                make_assessment=self._make_assessment, provider_settings=live_settings)
        return self._manager

    def _make_assessment(self, slot):
        from concurrent.futures import ThreadPoolExecutor

        from talentscout.application.resources import SharedAssessment
        from talentscout.assessment.cache import AssessmentCache
        from talentscout.assessment.scoring import CapabilityScorer
        from talentscout.retrieval.semantic import EmbeddingCache
        encoder = shared_encoder()  # one MiniLM per process; loaded during warm-up, not on first job
        embed_cache = EmbeddingCache(self.app_settings.embedding_cache_dir, encoder)
        return SharedAssessment(
            embed_cache=embed_cache, scorer=CapabilityScorer(encoder, embed_cache),
            cache=AssessmentCache(self.app_settings.assessment_cache_dir),
            executor=ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"assess-{slot.index}"))

    # ---- per-job lifecycle (Slice 5 behaviour)
    @asynccontextmanager
    async def __call__(self, job):
        from talentscout.agent.graph import RecruitingAgent
        from talentscout.agent.mcp_client import MCPToolClient
        provider = None
        if job.mode == "live":
            from talentscout.infrastructure.models.openai_compatible import OpenAICompatibleProvider
            provider = OpenAICompatibleProvider(live_settings())
        async with MCPToolClient(ROOT, timeout_seconds=self.app_settings.mcp_timeout_seconds,
                                 allowed_tools=set(SEARCH_TOOLS),
                                 drop_env=("TALENTSCOUT_DATABASE_URL",)) as client:
            agent = RecruitingAgent(client, ROOT, model=provider, encoder=shared_encoder(),
                                    strict_live=job.mode == "live",
                                    embedding_cache_dir=self.app_settings.embedding_cache_dir,
                                    assessment_cache_dir=self.app_settings.assessment_cache_dir,
                                    assessment_engine=self.app_settings.assessment_engine,
                                    qualification_verification=self.app_settings.qualification_verification)
            try:
                yield agent
            finally:
                agent.close()
                if provider:
                    await provider.close()

    # ---- pooled lifecycle
    def for_slot(self, slot):
        @asynccontextmanager
        async def pooled(job):
            import time

            from talentscout.agent.graph import RecruitingAgent
            from talentscout.application.resources import ScopedToolClient
            deadline = time.monotonic() + job.deadline_seconds
            client = ScopedToolClient(slot.mcp, SEARCH_TOOLS, deadline)
            provider = None
            if job.mode == "live":
                from talentscout.infrastructure.models.openai_compatible import (
                    OpenAICompatibleProvider,
                )
                provider = OpenAICompatibleProvider(
                    live_settings(), client=await slot.get_http_client(),
                    limiter=slot.manager.limiter)
            agent = RecruitingAgent(client, ROOT, model=provider, encoder=shared_encoder(),
                                    strict_live=job.mode == "live",
                                    assessment_shared=slot.assessment,
                                    assessment_engine=self.app_settings.assessment_engine,
                                    qualification_verification=self.app_settings.qualification_verification)
            slot.jobs_run += 1
            try:
                yield agent
            finally:
                agent.close()  # per-job engine wrapper only; shared pieces stay with the slot
        return pooled


def make_default_factory(app_settings: AppSettings):
    return DefaultAgentFactory(app_settings)


class PersistenceGateway:
    """One long-lived persistence-role MCP process for approved-shortlist saves.

    Saves are rare and serialised through one private loop. A transport failure replaces the process
    and retries the *same* idempotency key; the MCP server validates the approval against the database
    on every call, so a retry can neither duplicate a shortlist nor bypass approval validation.
    """

    def __init__(self, app_settings: AppSettings):
        import asyncio
        import threading

        from talentscout.application.resources import ManagedMCP
        self.settings = app_settings
        self.loop = asyncio.new_event_loop()
        started = threading.Event()

        def run():
            asyncio.set_event_loop(self.loop)
            self.loop.call_soon(started.set)
            self.loop.run_forever()
        self._thread = threading.Thread(target=run, daemon=True, name="persistence-gateway")
        self._thread.start()
        started.wait(5)
        self.mcp = ManagedMCP("persistence", make_save_client_factory(app_settings),
                              start_timeout=app_settings.resource_start_timeout_seconds)

    def warm(self) -> bool:
        import asyncio
        try:
            asyncio.run_coroutine_threadsafe(self.mcp.start(), self.loop).result(
                self.settings.resource_start_timeout_seconds + 10)
            return True
        except Exception:  # noqa: BLE001 - the first save will retry the start
            return False

    def save(self, args: dict) -> dict:
        import asyncio
        import time
        deadline = time.monotonic() + self.settings.mcp_timeout_seconds + 5
        future = asyncio.run_coroutine_threadsafe(
            self.mcp.call("save_approved_shortlist", args, deadline=deadline), self.loop)
        return future.result(self.settings.mcp_timeout_seconds + 15)

    def health(self) -> dict:
        return self.mcp.status()

    def close(self) -> None:
        import asyncio
        try:
            asyncio.run_coroutine_threadsafe(self.mcp.stop(), self.loop).result(15)
        except Exception:  # noqa: BLE001
            log.warning("persistence gateway did not stop cleanly")
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join(timeout=5)


def make_save_client_factory(app_settings: AppSettings):
    from talentscout.agent.mcp_client import MCPToolClient

    def factory():
        return MCPToolClient(
            ROOT, timeout_seconds=app_settings.mcp_timeout_seconds, role="persistence",
            allowed_tools={"save_approved_shortlist"},
            extra_env={"TALENTSCOUT_DATABASE_URL": app_settings.database_url,
                       "TALENTSCOUT_PROFILES_PATH": str(app_settings.profiles_path)})
    return factory
