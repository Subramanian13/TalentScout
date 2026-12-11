"""OpenAI-compatible provider: retries, rate limits, auth, size bounds, cancellation, accounting."""
import asyncio
import json
import random

import httpx
import pytest
from pydantic import SecretStr

from talentscout.application.resilience import ResourceUnavailable
from talentscout.application.resources import ModelLimiter
from talentscout.config import Settings
from talentscout.domain.ports import PermanentPortError
from talentscout.infrastructure.models.openai_compatible import (
    ModelAuthError,
    ModelResponseError,
    OpenAICompatibleProvider,
    ProviderUnavailable,
)

KEY = "sk-test-0123456789abcdefSECRET"
OK = {"choices": [{"message": {"content": '{"status":"ok"}'}}],
      "usage": {"prompt_tokens": 12, "completion_tokens": 5}}


def make(handler, **kwargs):
    settings = Settings(llm_base_url="https://example.test/v1", llm_model="test-model",
                        llm_api_key=SecretStr(KEY), llm_timeout_seconds=5,
                        llm_input_usd_per_million=1, llm_output_usd_per_million=2)
    client = httpx.AsyncClient(base_url="https://example.test/v1/", transport=httpx.MockTransport(handler))
    return OpenAICompatibleProvider(settings, client=client, rng=random.Random(1), **kwargs), client


async def call(provider, **kw):
    return await provider.complete_json([{"role": "user", "content": "hi"}], max_output_tokens=50, **kw)


def run(coro):
    return asyncio.run(coro)


def test_transient_errors_are_retried_then_succeed_with_reported_usage():
    seen = []

    def handler(request):
        seen.append(1)
        return httpx.Response(503) if len(seen) < 3 else httpx.Response(200, json=OK)
    provider, client = make(handler, max_retries=2)

    async def go():
        payload, usage = await call(provider)
        await client.aclose()
        return payload, usage
    payload, usage = run(go())
    assert payload == {"status": "ok"} and usage.attempts == 3
    assert usage.input_tokens == 12 and usage.output_tokens == 5  # provider-reported, not estimated
    assert provider.http_requests == 3


def test_retry_budget_is_bounded_and_reports_provider_unavailable():
    provider, client = make(lambda r: httpx.Response(502), max_retries=2)

    async def go():
        with pytest.raises(ProviderUnavailable) as err:
            await call(provider)
        await client.aclose()
        return err.value
    err = run(go())
    assert provider.http_requests == 3 and err.failure_code == "PROVIDER_UNAVAILABLE"


def test_rate_limit_honours_bounded_retry_after():
    seen = []

    def handler(request):
        seen.append(1)
        return (httpx.Response(429, headers={"retry-after": "3600"}) if len(seen) == 1
                else httpx.Response(200, json=OK))
    provider, client = make(handler, max_retries=1, max_retry_after_seconds=0.2)

    async def go():
        started = asyncio.get_running_loop().time()
        await call(provider, timeout=5)
        await client.aclose()
        return asyncio.get_running_loop().time() - started
    elapsed = run(go())
    assert len(seen) == 2 and elapsed < 2  # a hostile Retry-After cannot stall the call


def test_auth_failure_is_permanent_not_retried_and_never_leaks_the_key():
    provider, client = make(lambda r: httpx.Response(401, json={"error": {"message": f"bad {KEY}"}}),
                            max_retries=3)

    async def go():
        with pytest.raises(ModelAuthError) as err:
            await call(provider)
        await client.aclose()
        return err.value
    err = run(go())
    assert provider.http_requests == 1  # no retry on a permanent error
    assert isinstance(err, PermanentPortError) and err.failure_code == "PROVIDER_AUTH_FAILED"
    assert KEY not in str(err) and KEY not in repr(provider.settings)


def test_malformed_model_responses_are_rejected():
    bodies = [httpx.Response(200, json={"choices": [{"message": {"content": "not json"}}]}),
              httpx.Response(200, json={"choices": [{"message": {"content": "[1,2]"}}]}),
              httpx.Response(200, json={"choices": []}),
              httpx.Response(200, content=b"<html>gateway</html>")]
    async def go(provider, client):
        with pytest.raises(ModelResponseError):
            await call(provider)
        await client.aclose()
    for response in bodies:
        provider, client = make(lambda r, resp=response: resp)
        run(go(provider, client))


def test_oversized_response_and_request_are_bounded():
    big = httpx.Response(200, content=b"x" * 5000)
    provider, client = make(lambda r: big, max_response_bytes=1000)

    async def go():
        with pytest.raises(ModelResponseError, match="maximum size"):
            await call(provider)
        with pytest.raises(ValueError, match="prompt size"):
            await provider.complete_json([{"role": "user", "content": "y" * 500_000}], max_output_tokens=50)
        await client.aclose()
    run(go())


def test_request_timeout_is_enforced_and_cancellation_releases_resources():
    async def slow(request):
        await asyncio.sleep(30)
        return httpx.Response(200, json=OK)
    limiter = ModelLimiter(1)
    provider, client = make(slow, limiter=limiter, max_retries=0)

    async def go():
        task = asyncio.create_task(call(provider, timeout=30))
        await asyncio.sleep(0.2)
        assert limiter.snapshot()["in_flight"] == 1
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert limiter.snapshot()["in_flight"] == 0  # cancellation freed the global slot
        await client.aclose()
    run(go())


def test_global_limiter_caps_concurrent_requests_and_rejects_when_saturated():
    active = {"now": 0, "peak": 0}

    async def handler(request):
        active["now"] += 1
        active["peak"] = max(active["peak"], active["now"])
        await asyncio.sleep(0.05)
        active["now"] -= 1
        return httpx.Response(200, json=OK)
    limiter = ModelLimiter(2)
    provider, client = make(handler, limiter=limiter)

    async def go():
        await asyncio.gather(*(call(provider) for _ in range(8)))
        await client.aclose()
    run(go())
    assert active["peak"] <= 2 and limiter.snapshot()["peak_in_flight"] <= 2

    async def saturated():
        async with limiter.slot(1), limiter.slot(1):
            p, c = make(lambda r: httpx.Response(200, json=OK), limiter=ModelLimiter(1))
            p.limiter = limiter
            # waits at most 5s in production; here shorten via a tiny limiter timeout path
            with pytest.raises(ResourceUnavailable):
                async with limiter.slot(0.05):
                    pass
            await c.aclose()
    run(saturated())


def test_shared_client_is_not_closed_by_a_job_scoped_provider():
    provider, client = make(lambda r: httpx.Response(200, json=OK))

    async def go():
        await call(provider)
        await provider.close()           # job ends: must NOT close the pooled client
        await call(provider)             # still usable by the next job on the same worker
        await client.aclose()
    run(go())
    assert provider.http_requests == 2


def test_reported_usage_is_separate_from_estimates_when_usage_missing():
    provider, client = make(lambda r: httpx.Response(
        200, json={"choices": [{"message": {"content": json.dumps({"a": 1})}}]}))

    async def go():
        _, usage = await call(provider)
        await client.aclose()
        return usage
    usage = run(go())
    assert usage.input_tokens is None and usage.output_tokens is None  # unknown stays unknown
    assert provider.usage_missing_responses == 1
