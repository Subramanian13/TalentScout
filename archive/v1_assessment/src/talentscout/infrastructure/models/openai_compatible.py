"""Async OpenAI-compatible JSON provider with bounded retries and accounting."""
import asyncio
import json
import random
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Literal, Protocol

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from talentscout.config import Settings
from talentscout.domain.ports import PermanentPortError, RetryablePortError


class ModelOverloaded(RetryablePortError):
    pass


class ProviderUnavailable(RetryablePortError):
    """Transient provider failure that outlasted the bounded retry budget."""
    failure_code = "PROVIDER_UNAVAILABLE"


class ModelAuthError(PermanentPortError):
    """Credentials missing, invalid or not authorised. Never retried; never echoes the key."""
    failure_code = "PROVIDER_AUTH_FAILED"


class ModelResponseError(PermanentPortError):
    pass


class Citation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field_path: str
    exact_text: str


class ModelAssessment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requirement_id: str
    status: Literal["MET", "NOT_MET", "UNKNOWN"]
    evidence: list[Citation] = Field(default_factory=list, max_length=8)
    rationale: str = Field(max_length=1000)


class ModelAssessmentBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    assessments: list[ModelAssessment] = Field(max_length=20)


@dataclass(frozen=True)
class ModelUsage:
    input_tokens: int | None
    output_tokens: int | None
    estimated_cost_usd: float | None
    elapsed_ms: float
    attempts: int


@dataclass(frozen=True)
class ModelReply:
    batch: ModelAssessmentBatch
    usage: ModelUsage


class AssessmentModel(Protocol):
    model_id: str

    async def assess_json(self, messages: list[dict[str, str]], *, max_output_tokens: int,
                          timeout: float) -> ModelReply: ...


class OpenAICompatibleProvider:
    def __init__(self, settings: Settings, *, client: httpx.AsyncClient | None = None,
                 max_retries: int = 2, queue_timeout: float = 0.2, limiter=None,
                 max_response_bytes: int = 1_000_000, max_request_chars: int = 120_000,
                 max_retry_after_seconds: float = 10.0, rng: random.Random | None = None):
        """``client`` (a shared, pooled ``httpx.AsyncClient``) and ``limiter`` (the process-wide
        ``ModelLimiter``) are supplied by the worker's resource slot; without them the provider
        behaves as in Slice 5 (private client, private semaphore)."""
        if not settings.llm_api_key.get_secret_value() or settings.llm_model == "unset" or "example.invalid" in settings.llm_base_url:
            raise ValueError("LLM_BASE_URL, LLM_MODEL and LLM_API_KEY must be configured")
        self.settings = settings
        self.model_id = settings.llm_model
        self.client = client or httpx.AsyncClient(base_url=settings.llm_base_url.rstrip("/") + "/",
                                                  timeout=settings.llm_timeout_seconds,
                                                  headers={"Authorization": "Bearer " + settings.llm_api_key.get_secret_value()})
        self.owns_client = client is None
        self.semaphore = asyncio.Semaphore(settings.llm_max_concurrent)
        self.limiter = limiter
        self.max_response_bytes = max_response_bytes
        self.max_request_chars = max_request_chars
        self.max_retry_after_seconds = max_retry_after_seconds
        self.rng = rng or random.Random()
        self.max_retries = max_retries
        self.queue_timeout = queue_timeout
        self.http_requests = 0
        self.reported_input_tokens = 0
        self.reported_output_tokens = 0
        self.usage_missing_responses = 0
        self.estimated_cost_usd = 0.0
        self.request_stats: list[dict[str, Any]] = []

    async def close(self) -> None:
        if self.owns_client:
            await self.client.aclose()

    async def assess_json(self, messages: list[dict[str, str]], *, max_output_tokens: int = 1000,
                          timeout: float | None = None) -> ModelReply:
        payload, usage = await self.complete_json(messages, max_output_tokens=max_output_tokens,
                                                  timeout=timeout)
        try:
            return ModelReply(ModelAssessmentBatch.model_validate(payload), usage)
        except ValidationError as exc:
            raise ModelResponseError("malformed assessment schema") from exc

    async def complete_json(self, messages: list[dict[str, str]], *, max_output_tokens: int = 1000,
                            timeout: float | None = None) -> tuple[dict[str, Any], ModelUsage]:
        if not 1 <= max_output_tokens <= 8192:
            raise ValueError("max_output_tokens must be 1..8192")
        if sum(len(str(m.get("content", ""))) for m in messages) > self.max_request_chars:
            raise ValueError("model request exceeds the maximum prompt size")
        timeout = min(timeout or self.settings.llm_timeout_seconds, self.settings.llm_timeout_seconds)
        started = time.perf_counter()
        async with self._admission():
            return await self._attempts(messages, max_output_tokens, timeout, started)

    @asynccontextmanager
    async def _admission(self):
        """Global (process-wide, when a limiter is supplied) or per-provider concurrency gate."""
        if self.limiter is not None:
            async with self.limiter.slot(timeout=max(self.queue_timeout, 5.0)):
                yield
            return
        try:
            await asyncio.wait_for(self.semaphore.acquire(), timeout=self.queue_timeout)
        except TimeoutError as exc:
            raise ModelOverloaded("model concurrency limit reached") from exc
        try:
            yield
        finally:
            self.semaphore.release()

    async def _attempts(self, messages, max_output_tokens, timeout, started):
        attempts = 0
        while attempts <= self.max_retries:
            attempts += 1
            remaining = timeout - (time.perf_counter() - started)
            if remaining <= 0:
                raise ProviderUnavailable("model deadline exceeded")
            retry_after = None
            try:
                request_started = time.perf_counter()
                payload = {"model": self.model_id, "messages": messages,
                           "response_format": {"type": "json_object"}}
                if self.model_id.startswith("gpt-5"):
                    payload["max_completion_tokens"] = max_output_tokens
                    payload["reasoning_effort"] = "minimal"
                else:
                    payload["max_tokens"] = max_output_tokens
                    payload["temperature"] = 0
                self.http_requests += 1
                status, headers, body = await self._post(payload, remaining)
                try:
                    data: dict[str, Any] = json.loads(body) if body else {}
                except json.JSONDecodeError:
                    data = {}
                usage = data.get("usage") if isinstance(data, dict) else None
                usage = usage if isinstance(usage, dict) else {}
                input_tokens = usage.get("prompt_tokens")
                output_tokens = usage.get("completion_tokens")
                if input_tokens is None or output_tokens is None:
                    self.usage_missing_responses += 1
                self.reported_input_tokens += input_tokens or 0
                self.reported_output_tokens += output_tokens or 0
                cost = None
                if (input_tokens is not None and output_tokens is not None and
                        self.settings.llm_input_usd_per_million is not None and
                        self.settings.llm_output_usd_per_million is not None):
                    cost = (input_tokens * self.settings.llm_input_usd_per_million +
                            output_tokens * self.settings.llm_output_usd_per_million) / 1_000_000
                    self.estimated_cost_usd += cost
                self.request_stats.append({"http_status": status, "input_tokens": input_tokens,
                                           "output_tokens": output_tokens, "estimated_cost_usd": cost,
                                           "latency_ms": (time.perf_counter() - request_started) * 1000})
                if status in {401, 403}:
                    raise ModelAuthError(f"model provider rejected the credentials (HTTP {status})")
                if status == 429:
                    retry_after = _retry_after_seconds(headers)
                    raise ModelOverloaded("model provider rate limit (HTTP 429)")
                if status in {408, 500, 502, 503, 504}:
                    raise RetryablePortError(f"transient model HTTP {status}")
                if status >= 400:
                    raise PermanentPortError(f"model HTTP {status}")
                content = data["choices"][0]["message"]["content"]
                if not isinstance(content, str):
                    raise ModelResponseError("model content is not a JSON string")
                decoded = json.loads(content)
                if not isinstance(decoded, dict):
                    raise ModelResponseError("model JSON root must be an object")
                return decoded, ModelUsage(input_tokens, output_tokens, cost,
                                           (time.perf_counter() - started) * 1000, attempts)
            except (httpx.TimeoutException, httpx.TransportError, RetryablePortError) as exc:
                if attempts > self.max_retries:
                    raise ProviderUnavailable("model provider unavailable after bounded retries") from exc
                # Full-jitter exponential backoff; a provider Retry-After is honoured but capped
                # so a hostile or broken header cannot stall the execution past its deadline.
                ceiling = min(0.25 * 2 ** (attempts - 1), max(0, remaining / 4))
                delay = self.rng.uniform(0, ceiling)
                if retry_after is not None:
                    delay = max(delay, min(retry_after, self.max_retry_after_seconds, remaining / 2))
                await asyncio.sleep(delay)
            except (KeyError, IndexError, TypeError, json.JSONDecodeError, ValidationError) as exc:
                raise ModelResponseError("malformed structured model response") from exc
        raise ProviderUnavailable("model retry budget exhausted")

    async def _post(self, payload: dict, timeout: float) -> tuple[int, httpx.Headers, bytes]:
        """POST with a hard cap on response size (streamed; the body is never fully buffered first)."""
        async with self.client.stream(
                "POST", "chat/completions", json=payload, timeout=timeout,
                headers={"Authorization": "Bearer " + self.settings.llm_api_key.get_secret_value()}) as response:
            declared = response.headers.get("content-length")
            if declared and declared.isdigit() and int(declared) > self.max_response_bytes:
                raise ModelResponseError("model response exceeds the maximum size")
            chunks, size = [], 0
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > self.max_response_bytes:
                    raise ModelResponseError("model response exceeds the maximum size")
                chunks.append(chunk)
            return response.status_code, response.headers, b"".join(chunks)


def _retry_after_seconds(headers) -> float | None:
    value = headers.get("retry-after")
    try:
        return max(0.0, float(value)) if value is not None else None
    except ValueError:
        return None


class FakeModelProvider:
    """Deterministic fixture; never use its output as a live-model quality result."""
    def __init__(self, replies: list[ModelAssessmentBatch | Exception], model_id: str = "fake-model"):
        self.model_id = model_id
        self.replies = list(replies)
        self.calls = 0

    async def assess_json(self, messages: list[dict[str, str]], *, max_output_tokens: int = 1000,
                          timeout: float = 30.0) -> ModelReply:
        self.calls += 1
        if not self.replies:
            raise ModelResponseError("no fake response queued")
        item = self.replies.pop(0)
        if isinstance(item, Exception):
            raise item
        return ModelReply(item, ModelUsage(None, None, None, 0.0, 1))
