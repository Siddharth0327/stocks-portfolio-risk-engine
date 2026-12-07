"""Retry policy shared by every source call (technical design section 10)."""
from __future__ import annotations

import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar

from ..domain.errors import RateLimited, SourceError

T = TypeVar("T")


@dataclass
class RetryPolicy:
    retries: int = 3
    base_delay: float = 2.0
    max_delay: float = 60.0
    jitter: float = 0.25
    time_limit: float = 1800.0


def call_with_retries(fn: Callable[[], T], policy: RetryPolicy,
                      sleep: Callable[[float], None] = time.sleep,
                      rand: Callable[[], float] = random.random,
                      clock: Callable[[], float] = time.monotonic,
                      on_retry: Callable[[int, SourceError, float], None] | None = None) -> T:
    """Retry retryable SourceErrors with increasing delay plus jitter.

    * Transient / NotYetAvailable: up to `retries` retries, exponential delay.
    * RateLimited: wait the source's `retry_after` when given, within the time limit.
    * AuthRequired / SchemaChanged / PermanentSource: raised immediately, unchanged.
    """
    start = clock()
    attempt = 0
    while True:
        try:
            return fn()
        except SourceError as err:
            if not err.retryable:
                raise
            attempt += 1
            if attempt > policy.retries:
                raise
            if isinstance(err, RateLimited) and err.retry_after is not None:
                delay = err.retry_after
            else:
                delay = min(policy.max_delay, policy.base_delay * 2 ** (attempt - 1))
            delay *= 1 + policy.jitter * rand()
            if clock() - start + delay > policy.time_limit:
                raise
            if on_retry:
                on_retry(attempt, err, delay)
            sleep(delay)
