"""HTTP client with retries, exponential backoff and Retry-After support.

Government APIs rate-limit (429) and wobble (502/503/504). Every adapter goes
through `RetryingClient.request`, so the retry policy lives in one place and is
unit-tested once (tests/test_units.py).
"""

from __future__ import annotations

import math
import random
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime

import httpx

RETRY_STATUS = {429, 500, 502, 503, 504}
USER_AGENT = "OpsGraph/0.1 (portfolio data-integration demo)"


class SourceUnavailable(RuntimeError):
    """Raised after the retry budget is spent."""


_SECRET_PARAM = re.compile(r"((?:api_key|api_token|token|key|password)=)[^&\s'\"]+", re.IGNORECASE)


def redact(text: str) -> str:
    """Hide credentials in URLs before an error message is logged or stored (it is shown in the UI)."""
    return _SECRET_PARAM.sub(r"\1***", text)


def _retry_after_seconds(resp: httpx.Response) -> float | None:
    value = resp.headers.get("Retry-After")
    if not value:
        return None
    try:
        seconds = float(value)
        return max(0.0, seconds) if math.isfinite(seconds) else None
    except ValueError:
        try:  # HTTP-date form
            return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
        except (TypeError, ValueError):
            return None


@dataclass
class RetryingClient:
    max_retries: int = 5
    base_delay: float = 1.0  # first backoff, seconds
    max_delay: float = 60.0
    timeout: float = 90.0
    sleep: Callable[[float], None] = time.sleep  # injectable so tests don't actually wait
    retries_used: int = 0  # surfaced in ops.pipeline_run.http_retries
    _client: httpx.Client = field(default=None, repr=False)  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self._client is None:
            self._client = httpx.Client(timeout=self.timeout, follow_redirects=True, headers={"User-Agent": USER_AGENT})

    def close(self) -> None:
        self._client.close()

    def backoff(self, attempt: int, resp: httpx.Response | None) -> float:
        """Server's Retry-After wins; otherwise exponential backoff with full jitter."""
        if resp is not None:
            ra = _retry_after_seconds(resp)
            if ra is not None:
                return min(ra, self.max_delay)
        return random.uniform(0, min(self.max_delay, self.base_delay * (2**attempt)))  # noqa: S311 - jitter, not crypto

    def request(self, method: str, url: str, **kwargs) -> httpx.Response:
        last_error: str = ""
        for attempt in range(self.max_retries + 1):
            resp = None
            try:
                resp = self._client.request(method, url, **kwargs)
                if resp.status_code not in RETRY_STATUS:
                    return resp
                last_error = f"HTTP {resp.status_code}"
            except (httpx.TransportError, httpx.TimeoutException) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
            if attempt == self.max_retries:
                break
            self.retries_used += 1
            self.sleep(self.backoff(attempt, resp))
        raise SourceUnavailable(f"{method} {url} failed after {self.max_retries} retries ({last_error})")

    def get(self, url: str, **kw) -> httpx.Response:
        return self.request("GET", url, **kw)

    def post(self, url: str, **kw) -> httpx.Response:
        return self.request("POST", url, **kw)
