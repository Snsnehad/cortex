"""Retry timing shared by the HTTP clients of external model APIs (embeddings, LLM).

Exponential backoff with full jitter, never shorter than what the server's numeric
``Retry-After`` asks, and never longer than a cap.
"""

import random

import httpx

# Worth retrying: request timeout, conflict, rate limit, server errors and overload.
RETRYABLE_STATUS = frozenset({408, 409, 429, 500, 502, 503, 504})
BACKOFF_BASE_SECONDS = 0.5


def backoff_delay(
    attempt: int, response: httpx.Response | None, *, max_wait: float, rng: random.Random
) -> float:
    """Seconds to wait before retry number ``attempt + 1`` (``attempt`` counts from 0)."""
    delay = rng.uniform(0, min(max_wait, BACKOFF_BASE_SECONDS * 2**attempt))
    asked = retry_after(response)
    if asked is not None:
        delay = max(delay, min(asked, max_wait))
    return delay


def retry_after(response: httpx.Response | None) -> float | None:
    """Seconds from a numeric Retry-After header (HTTP dates are rare here: ignored).

    A negative or NaN value needs no special case: callers take
    ``max(backoff, min(value, cap))``, which such a value can never win."""
    if response is None:
        return None
    value = response.headers.get("Retry-After")
    if value is None:
        return None
    try:
        return float(value)
    except ValueError:
        return None
