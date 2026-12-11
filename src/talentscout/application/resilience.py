"""Retry classification, bounded exponential backoff with jitter, and deadline-aware retry.

Rules (see docs/resources.md):
* Only errors classified *retryable* are retried; everything else is permanent and surfaces at once.
* Attempts are bounded (``max_attempts``) and the cumulative wait never passes the caller deadline.
* Backoff is "full jitter": ``uniform(0, min(cap, base * 2**attempt))`` so recovering replicas do not
  retry in lock-step.
"""
from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from talentscout.domain.ports import PermanentPortError, RetryablePortError


class ResourceUnavailable(RetryablePortError):
    """A shared resource (MCP process, provider, index) is down; replacement was attempted."""


class ResourceFailed(PermanentPortError):
    """A resource failed in a way retrying cannot fix (bad configuration, rejected request)."""


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 3
    base_seconds: float = 0.25
    cap_seconds: float = 4.0

    def delay(self, attempt: int, rng: random.Random | None = None) -> float:
        """Delay before retry number ``attempt`` (1-based), full jitter, never negative."""
        ceiling = min(self.cap_seconds, self.base_seconds * (2 ** (attempt - 1)))
        return (rng or random).uniform(0.0, ceiling)


def is_retryable(exc: BaseException) -> bool:
    return isinstance(exc, RetryablePortError)


async def retry_async(operation: Callable[[int], Awaitable], *, policy: RetryPolicy,
                      deadline: float | None = None,
                      retryable: Callable[[BaseException], bool] = is_retryable,
                      on_retry: Callable[[int, BaseException, float], Awaitable | None] | None = None,
                      sleep: Callable[[float], Awaitable] = asyncio.sleep,
                      rng: random.Random | None = None):
    """Run ``operation(attempt)``; retry retryable failures within attempts and ``deadline``.

    ``deadline`` is an absolute ``time.monotonic()`` value. Raises the last error when exhausted.
    """
    attempt = 0
    while True:
        attempt += 1
        try:
            return await operation(attempt)
        except asyncio.CancelledError:
            raise
        except BaseException as exc:
            if not retryable(exc) or attempt >= policy.max_attempts:
                raise
            delay = policy.delay(attempt, rng)
            if deadline is not None and time.monotonic() + delay >= deadline:
                raise
            if on_retry is not None:
                result = on_retry(attempt, exc, delay)
                if result is not None:
                    await result
            await sleep(delay)
