"""A small HTTP helper for the directory APIs: timeouts, TLS always verified, retries on 429/5xx
honouring ``Retry-After``, and errors that never carry tokens."""

from __future__ import annotations

import email.utils
import logging
import random
import time
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import urlsplit

import httpx

from .. import __version__
from ..errors import SourceError

__all__ = ["DEFAULT_TIMEOUT", "SourceHttp", "new_http_client"]

logger = logging.getLogger("empowsec_directory_sync")

DEFAULT_TIMEOUT = httpx.Timeout(30.0, connect=10.0)
USER_AGENT = f"empowsec-directory-sync/{__version__}"
_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})


def new_http_client() -> httpx.Client:
    """An ``httpx.Client`` with verification on, no redirects and the tool's timeouts."""
    return httpx.Client(timeout=DEFAULT_TIMEOUT, follow_redirects=False, headers={"User-Agent": USER_AGENT})


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after")
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        parsed = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return max(0.0, parsed.timestamp() - time.time())


def _describe(response: httpx.Response) -> str:
    """The error text of a Graph, Google or OAuth error body, without echoing the request."""
    try:
        body = response.json()
    except ValueError:
        return response.reason_phrase or "error"
    if isinstance(body, Mapping):
        error = body.get("error")
        if isinstance(error, Mapping):
            parts = [str(error.get(key)) for key in ("code", "status", "message") if error.get(key)]
            return ": ".join(parts) or response.reason_phrase
        if isinstance(error, str):
            description = body.get("error_description")
            return f"{error}: {description}" if description else error
    return response.reason_phrase or "error"


class SourceHttp:
    """Sends requests for one directory API and retries the ones that may be retried."""

    def __init__(
        self,
        client: httpx.Client,
        *,
        service: str,
        max_retries: int = 6,
        max_retry_wait: float = 120.0,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self._client = client
        self._service = service
        self._max_retries = max_retries
        self._max_retry_wait = max_retry_wait
        self._sleep = sleep

    def _wait(self, seconds: float) -> None:
        (self._sleep or time.sleep)(seconds)

    def _delay(self, attempt: int, response: httpx.Response | None) -> float | None:
        if attempt >= self._max_retries:
            return None
        if response is not None:
            wait = _retry_after(response)
            if wait is not None:
                return wait if wait <= self._max_retry_wait else None
        backoff = min(30.0, 1.0 * (2**attempt))
        return min(self._max_retry_wait, backoff * (1 - 0.25 * random.random()))  # noqa: S311 - jitter only

    def request(
        self,
        method: str,
        url: str,
        *,
        what: str,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, Any] | None = None,
        data: Mapping[str, str] | None = None,
        json: Any = None,
        allowed_hosts: frozenset[str] | None = None,
        reauthenticate: Callable[[], Mapping[str, str]] | None = None,
    ) -> httpx.Response:
        """Send the request, retrying 429/5xx and connection failures; raise :class:`SourceError`
        for anything else that is not 2xx. ``what`` names the call in errors.

        ``reauthenticate`` returns fresh headers after a 401 (an expired token); it is called once.
        """
        host = urlsplit(url).hostname or ""
        if allowed_hosts is not None and host not in allowed_hosts:
            raise SourceError(f"{self._service}: refusing to follow a link to an unexpected host ({host})")
        attempt = 0
        reauthenticated = False
        while True:
            try:
                response = self._client.request(method, url, headers=headers, params=params, data=data, json=json)
            except httpx.TransportError as exc:
                delay = self._delay(attempt, None)
                if delay is None:
                    raise SourceError(f"{self._service}: {what} failed: {type(exc).__name__}") from exc
                logger.info("%s: %s failed (%s), retrying in %.1fs", self._service, what, type(exc).__name__, delay)
                self._wait(delay)
                attempt += 1
                continue
            if response.is_success:
                return response
            if response.status_code == 401 and reauthenticate is not None and not reauthenticated:
                reauthenticated = True
                headers = reauthenticate()
                continue
            if response.status_code in _RETRY_STATUSES:
                delay = self._delay(attempt, response)
                if delay is not None:
                    logger.info(
                        "%s: %s answered HTTP %d, retrying in %.1fs", self._service, what, response.status_code, delay
                    )
                    self._wait(delay)
                    attempt += 1
                    continue
            raise SourceError(f"{self._service}: {what} failed with HTTP {response.status_code}: {_describe(response)}")

    def json(self, method: str, url: str, *, what: str, **kwargs: Any) -> dict[str, Any]:
        response = self.request(method, url, what=what, **kwargs)
        try:
            body = response.json()
        except ValueError as exc:
            raise SourceError(f"{self._service}: {what} did not return JSON") from exc
        if not isinstance(body, dict):
            raise SourceError(f"{self._service}: {what} returned an unexpected answer")
        return body
