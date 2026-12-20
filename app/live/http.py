"""Polite HTTP fetching with retries and exponential backoff.

Retries timeouts, connection errors, 429 and 5xx responses; honours Retry-After (capped).
Other 4xx responses fail at once: retrying a 404 never helps. The client is injectable so
tests can use httpx.MockTransport and never touch the network.
"""

from __future__ import annotations

import random
import time
from dataclasses import dataclass

import httpx

USER_AGENT = "funded-startups-jobs-rag/0.1 (research prototype; public feeds and job-board APIs only)"
RETRYABLE = {429, 500, 502, 503, 504}


@dataclass
class FetchResult:
    url: str
    ok: bool
    attempts: int
    status: int | None = None
    body: str | None = None
    content_type: str | None = None
    error: str | None = None


def make_client(transport: httpx.BaseTransport | None = None, timeout: float = 20.0) -> httpx.Client:
    return httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=timeout, follow_redirects=True,
                        transport=transport)


def fetch(client: httpx.Client, url: str, params: dict | None = None, attempts: int = 3,
          backoff: float = 1.0, max_wait: float = 30.0, sleep=time.sleep) -> FetchResult:
    last_status = None
    last_error = None
    for attempt in range(1, attempts + 1):
        try:
            response = client.get(url, params=params)
            last_status = response.status_code
            if response.status_code < 400:
                return FetchResult(str(response.url), True, attempt, response.status_code, response.text,
                                   response.headers.get("content-type"))
            last_error = f"HTTP {response.status_code}"
            if response.status_code not in RETRYABLE:
                break
            wait = _retry_after(response) or backoff * 2 ** (attempt - 1)
        except httpx.HTTPError as e:  # timeouts, DNS, connection resets
            last_error = f"{type(e).__name__}: {e}"
            wait = backoff * 2 ** (attempt - 1)
        if attempt < attempts:
            sleep(min(max_wait, wait) + random.uniform(0, backoff / 4))
    return FetchResult(url, False, attempt, last_status, error=last_error)


def _retry_after(response: httpx.Response) -> float | None:
    seconds = response.headers.get("retry-after")
    try:
        return float(seconds) if seconds else None
    except ValueError:
        return None
