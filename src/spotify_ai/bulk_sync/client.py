"""D-7's default write client: Spotify's library and following endpoints.

The executor only needs :class:`~spotify_ai.bulk_sync.engine.BulkWriteClient` —
one ``send`` method — which is what lets the tests run the whole engine against a
recording fake and never touch the owner's account.  This module is the *real*
implementation of that method, and it is deliberately thin: it maps a
:class:`~spotify_ai.bulk_sync.engine.WriteCall` onto an HTTP request and maps
Spotify's answers back onto the two exceptions the executor's backoff understands
(429 → :class:`~spotify_ai.bulk_sync.engine.RateLimited` with the header's own
``Retry-After``; 5xx and transport errors → a retryable
:class:`~spotify_ai.bulk_sync.engine.WriteFailed`; any other 4xx → a
non-retryable one, because retrying a 403 cannot help).

Nothing here is exercised against the live account by this campaign: A-11's
measurement says the owner's token carries none of the write scopes, so the page
hides the control and the executor refuses the write.  The request *shapes* are
proven against ``httpx.MockTransport`` in ``tests/test_bulk_sync.py``.
"""

import logging
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from spotify_ai.bulk_sync.engine import RateLimited, WriteCall, WriteFailed

logger = logging.getLogger(__name__)

#: Spotify's Web API root — the same host every other read in this repository uses.
API_BASE = "https://api.spotify.com/v1"

#: A write that has not answered in this long is treated as a transport failure
#: and retried, rather than holding the request open indefinitely.
REQUEST_TIMEOUT_SECONDS = 15.0

#: The longest a ``Retry-After`` header is believed.  A server asking for longer
#: than this is capped by the executor's own :data:`MAX_DELAY_SECONDS` anyway.
_MAX_RETRY_AFTER_SECONDS = 60.0


def _retry_after(response: httpx.Response) -> float | None:
    """The ``Retry-After`` header in seconds, whether it is a number or a date."""
    raw = response.headers.get("Retry-After")
    if not raw:
        return None
    candidate = raw.strip()
    try:
        return max(0.0, min(float(candidate), _MAX_RETRY_AFTER_SECONDS))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(candidate)
    except TypeError, ValueError:
        return None
    seconds = (when - datetime.now(UTC)).total_seconds()
    return max(0.0, min(seconds, _MAX_RETRY_AFTER_SECONDS))


def _detail(response: httpx.Response) -> str:
    """Spotify's own error message, when it sent one — never the whole body."""
    try:
        payload: Any = response.json()
    except ValueError:
        return response.text[:200] if response.text else ""
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict) and isinstance(error.get("message"), str):
            return error["message"]
        if isinstance(error, str):
            return error
    return ""


class SpotifyBulkWriteClient:
    """The real client: one HTTP request per :class:`WriteCall`."""

    def __init__(
        self,
        access_token: str,
        *,
        base_url: str = API_BASE,
        timeout: float = REQUEST_TIMEOUT_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._token = access_token
        self._base = base_url.rstrip("/")
        self._timeout = timeout
        self._transport = transport

    async def send(self, call: WriteCall) -> None:
        """Perform *call*, translating Spotify's answer into the executor's errors."""
        url = f"{self._base}{call.path}"
        headers = {"Authorization": f"Bearer {self._token}"}
        params = dict(call.params) or None
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout, transport=self._transport
            ) as http:
                response = await http.request(
                    call.method,
                    url,
                    params=params,
                    json=call.json,
                    headers=headers,
                )
        except httpx.HTTPError as exc:
            raise WriteFailed(
                f"{call.method} {call.path} did not complete: {exc}", retryable=True
            ) from exc

        if response.status_code == 429:
            raise RateLimited(
                f"rate limited on {call.path}", retry_after=_retry_after(response)
            )
        if response.status_code >= 500:
            raise WriteFailed(
                f"{call.method} {call.path} -> {response.status_code}", retryable=True
            )
        if response.status_code >= 400:
            detail = _detail(response)
            raise WriteFailed(
                f"{call.method} {call.path} -> {response.status_code}"
                + (f": {detail}" if detail else ""),
                retryable=False,
            )


def build_client(
    access_token: str | None, **kwargs: Any
) -> SpotifyBulkWriteClient | None:
    """A client for *access_token*, or ``None`` when there is no token to use."""
    if not access_token or not access_token.strip():
        return None
    return SpotifyBulkWriteClient(access_token, **kwargs)
