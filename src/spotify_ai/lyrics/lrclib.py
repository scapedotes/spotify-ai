"""LRCLIB — the key-less lyrics provider behind the lyrics pane (F-4).

LRCLIB's own documentation states the two things this module exists to obey:

* **Identify the client.**  "We require you to identify your client in
  requests.  Set the ``User-Agent`` header with your application's name,
  version, and a link to its homepage or project page" — so every request this
  client sends carries :data:`DEFAULT_USER_AGENT` (overridable per
  install through ``settings.lyrics_user_agent``).  Without it a single-owner
  app can be throttled into uselessness, which is why the header is set on the
  *request* rather than on a client the caller may have built.
* **Honour ``Retry-After``.**  "When you exceed the rate limit, the server
  responds with ``429 Too Many Requests`` and a ``Retry-After`` header
  specifying how many seconds to wait.  Your client **must** honor this
  header."  A 429 whose wait is inside ``lyrics_max_retry_after_seconds`` is
  waited out *exactly* and the request is retried once; a longer wait is not
  slept through — the answer becomes ``rate_limited`` with the wait recorded,
  so the pane can state it instead of blocking a page.

Two more requirements are implemented rather than documented away: requests are
issued sequentially (one HTTP call at a time, never a batch), and consecutive
calls are spaced by ``lyrics_min_interval_seconds`` — the top of the 200-500 ms
range the provider asks for.

The provider is asked for the *exact signature* (``/api/get``) when the album
name and duration are known, because LRCLIB matches a signature within ±2
seconds; otherwise, and whenever a signature is unknown to LRCLIB, the
name search (``/api/search``) answers instead.  Nothing here caches: what
came back is a :class:`LyricPayload`, and
:mod:`spotify_ai.db.lyrics_cache` is what stores it.
"""

import asyncio
import logging
import re
import time
from dataclasses import dataclass, replace
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from spotify_ai.config.settings import Settings

logger = logging.getLogger(__name__)

#: The provenance label written next to every lyric this client produces.
PROVIDER_NAME = "lrclib"

DEFAULT_BASE_URL = "https://lrclib.net"

#: App name, version and a project link, in the shape LRCLIB's docs ask for.
DEFAULT_USER_AGENT = (
    "spotify-ai-analytics/1.0 (+https://github.com/hoffe/spotify-ai-analytics)"
)

#: The four answers a lookup can produce.  ``found`` and ``not_found`` are the
#: provider answering; ``rate_limited`` and ``error`` are it (or the network)
#: refusing.  The three are kept apart on purpose: "LRCLIB has no lyric for this
#: track" is a fact worth caching under the provider's name, and it is not the
#: same fact as "we were not allowed to ask".
STATUS_FOUND = "found"
STATUS_NOT_FOUND = "not_found"
STATUS_RATE_LIMITED = "rate_limited"
STATUS_ERROR = "error"
STATUSES: tuple[str, ...] = (
    STATUS_FOUND,
    STATUS_NOT_FOUND,
    STATUS_RATE_LIMITED,
    STATUS_ERROR,
)

#: Which endpoint answered.  ``exact`` is a signature match (``/api/get``),
#: ``search`` is the name fallback (``/api/search``) — D-8's provenance idea
#: applied to a lyric: how we got it is part of the record.
MATCH_EXACT = "exact"
MATCH_SEARCH = "search"

#: A response is much smaller than this; the cap is here so a runaway body
#: cannot be walked line by line.
MAX_LYRIC_CHARS = 200_000


@dataclass(frozen=True, slots=True)
class LrclibLookup:
    """What we know about a track when we ask LRCLIB for its lyric.

    ``album_name`` and ``duration_seconds`` are what turn the lookup into an
    *exact signature*; a track whose album or length is unknown is asked for by
    name only, which is LRCLIB's own fallback rather than a guess of ours.
    """

    track_name: str
    artist_name: str
    album_name: str | None = None
    duration_seconds: int | None = None

    @property
    def has_signature(self) -> bool:
        """Whether album *and* duration are known — LRCLIB needs both."""
        return bool(self.album_name) and self.duration_seconds is not None


@dataclass(frozen=True, slots=True)
class LyricPayload:
    """One lookup's answer, provider-named and ready to be cached.

    ``waited_seconds`` is how long this answer made us wait for a
    ``Retry-After``, and ``retry_after_seconds`` is what the provider asked for
    (recorded even when it exceeded the cap and was *not* waited out).
    """

    status: str
    provider: str = PROVIDER_NAME
    provider_id: str | None = None
    match_kind: str = MATCH_EXACT
    instrumental: bool = False
    plain_lyrics: str | None = None
    synced_lyrics: str | None = None
    retry_after_seconds: int | None = None
    waited_seconds: float = 0.0
    detail: str | None = None

    @property
    def found(self) -> bool:
        return self.status == STATUS_FOUND

    @property
    def has_synced(self) -> bool:
        return bool(self.synced_lyrics)


@dataclass(frozen=True, slots=True)
class _Answer:
    """One HTTP answer, before it is interpreted as a lyric payload."""

    kind: str  # "ok" | "not_found" | "rate_limited" | "error"
    payload: Any = None
    retry_after_seconds: int | None = None
    waited_seconds: float = 0.0
    detail: str | None = None


_RETRY_AFTER_SECONDS_RE = re.compile(r"^\s*\d+\s*$")


def parse_retry_after(value: str | None, *, now: float | None = None) -> int | None:
    """Return the ``Retry-After`` header as whole seconds, or ``None``.

    Both shapes the header may take are understood — a number of seconds and an
    HTTP-date — because the provider's documentation says "seconds" and HTTP
    says either.  A date in the past is 0 seconds, not a negative wait.  An
    absent or unparseable header is ``None``, which the caller treats as "no
    stated wait" rather than as "no rate limit".
    """
    if value is None:
        return None
    raw = value.strip()
    if not raw:
        return None
    if _RETRY_AFTER_SECONDS_RE.match(raw):
        return int(raw)
    try:
        moment = parsedate_to_datetime(raw)
    except TypeError, ValueError:
        return None
    if moment is None:
        return None
    reference = time.time() if now is None else now
    return max(0, int(moment.timestamp() - reference))


def _clean_text(value: Any) -> str | None:
    """A lyric field as a trimmed string, or ``None`` when it is empty."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    return text[:MAX_LYRIC_CHARS]


def _record_from_json(record: dict[str, Any], *, match_kind: str) -> LyricPayload:
    """Interpret one LRCLIB lyric record (``/api/get`` and ``/api/search``)."""
    provider_id = record.get("id")
    return LyricPayload(
        status=STATUS_FOUND,
        provider_id=str(provider_id) if provider_id is not None else None,
        match_kind=match_kind,
        instrumental=bool(record.get("instrumental")),
        plain_lyrics=_clean_text(record.get("plainLyrics")),
        synced_lyrics=_clean_text(record.get("syncedLyrics")),
    )


def _same_name(left: Any, right: str) -> bool:
    """Case- and whitespace-insensitive name equality."""
    if not isinstance(left, str) or not right:
        return False
    return " ".join(left.split()).casefold() == " ".join(right.split()).casefold()


class LrclibClient:
    """The provider client: one :meth:`fetch` per track, sequentially.

    ``http_client`` and ``sleeper`` are injectable so tests assert the request
    shape (the ``User-Agent``) and the ``Retry-After`` wait without a socket or
    a real second passing.
    """

    #: One line for the CLI/status output; F-4's own provenance label.
    name = PROVIDER_NAME

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        http_client: httpx.AsyncClient | None = None,
        sleeper: Any = None,
        base_url: str | None = None,
        user_agent: str | None = None,
        max_retry_after_seconds: int | None = None,
        min_interval_seconds: float | None = None,
        timeout: float | None = None,
    ) -> None:
        self.settings = settings or Settings()
        self._http_client = http_client
        self._sleep = sleeper or asyncio.sleep
        self._base_url = (base_url or self.settings.lyrics_provider_base_url).rstrip(
            "/"
        )
        self._user_agent = (
            user_agent or self.settings.lyrics_user_agent or DEFAULT_USER_AGENT
        )
        self._max_retry_after_seconds = (
            self.settings.lyrics_max_retry_after_seconds
            if max_retry_after_seconds is None
            else max_retry_after_seconds
        )
        self._min_interval_seconds = (
            self.settings.lyrics_min_interval_seconds
            if min_interval_seconds is None
            else min_interval_seconds
        )
        self._timeout = (
            self.settings.lyrics_request_timeout_seconds if timeout is None else timeout
        )
        self._requests_sent = 0
        self._waited_for_retry_after = False

    # ── The provider's terms, as a property a test can read ───────────────

    @property
    def user_agent(self) -> str:
        """The ``User-Agent`` every request carries — required, not optional."""
        return self._user_agent

    def headers(self) -> dict[str, str]:
        """The headers of every request this client sends."""
        return {"Accept": "application/json", "User-Agent": self.user_agent}

    async def _client(self) -> httpx.AsyncClient:
        """Return a reusable ``httpx.AsyncClient``."""
        if self._http_client is None or self._http_client.is_closed:
            self._http_client = httpx.AsyncClient(timeout=httpx.Timeout(self._timeout))
        return self._http_client

    async def aclose(self) -> None:
        """Close the client this instance owns, if it owns one."""
        if self._http_client is not None and not self._http_client.is_closed:
            await self._http_client.aclose()

    # ── Public API ────────────────────────────────────────────────────────

    async def fetch(self, lookup: LrclibLookup) -> LyricPayload:
        """Ask LRCLIB for one track's lyric and classify the answer.

        Never raises for a provider outcome: a 404, a 429 and a network error
        are all payload statuses, because the pane states each one in its own
        words.  A signature LRCLIB does not know falls through to the name
        search — the exact endpoint answers 404 for a track it has never seen,
        which is a narrower fact than "no lyric exists".
        """
        if lookup.has_signature:
            answer = await self._request(
                "/api/get",
                {
                    "artist_name": lookup.artist_name,
                    "track_name": lookup.track_name,
                    "album_name": lookup.album_name,
                    "duration": int(lookup.duration_seconds or 0),
                },
            )
            payload = self._interpret(answer, match_kind=MATCH_EXACT)
            if payload.status != STATUS_NOT_FOUND:
                return payload
        return await self._search(lookup)

    async def _search(self, lookup: LrclibLookup) -> LyricPayload:
        """The name fallback: ``/api/search``, best match first."""
        answer = await self._request(
            "/api/search",
            {"track_name": lookup.track_name, "artist_name": lookup.artist_name},
        )
        if answer.kind != "ok":
            return self._interpret(answer, match_kind=MATCH_SEARCH)
        records = answer.payload if isinstance(answer.payload, list) else []
        candidates = [r for r in records if isinstance(r, dict)]
        best = self._best_candidate(candidates, lookup)
        if best is None:
            return LyricPayload(
                status=STATUS_NOT_FOUND,
                match_kind=MATCH_SEARCH,
                detail=f"{len(candidates)} search result(s), none usable",
            )
        payload = _record_from_json(best, match_kind=MATCH_SEARCH)
        return replace(
            payload,
            retry_after_seconds=answer.retry_after_seconds,
            waited_seconds=answer.waited_seconds,
        )

    @staticmethod
    def _best_candidate(
        candidates: list[dict[str, Any]], lookup: LrclibLookup
    ) -> dict[str, Any] | None:
        """The first result whose artist *and* title match, else the first.

        LRCLIB's search matches keywords anywhere in title, artist or album, so
        a cover version can come back before the original.  An exact
        artist+title pair wins; only if nothing matches both does the first
        result with words in it do — and a record with no lyric text of any
        kind is never chosen (it is an instrumental or an empty row, and
        "search returned nothing usable" is the honest answer there).
        """
        usable = [
            r
            for r in candidates
            if _clean_text(r.get("plainLyrics")) or _clean_text(r.get("syncedLyrics"))
        ]  # noqa: E501
        for record in usable:
            if _same_name(record.get("artistName"), lookup.artist_name) and _same_name(
                record.get("trackName"), lookup.track_name
            ):
                return record
        return usable[0] if usable else None

    def _interpret(self, answer: _Answer, *, match_kind: str) -> LyricPayload:
        """Turn one HTTP answer into a payload with the provider's status."""
        if answer.kind == "ok" and isinstance(answer.payload, dict):
            payload = _record_from_json(answer.payload, match_kind=match_kind)
            return replace(
                payload,
                retry_after_seconds=answer.retry_after_seconds,
                waited_seconds=answer.waited_seconds,
            )
        if answer.kind == "not_found":
            return LyricPayload(
                status=STATUS_NOT_FOUND,
                match_kind=match_kind,
                waited_seconds=answer.waited_seconds,
                detail=answer.detail,
            )
        if answer.kind == "rate_limited":
            return LyricPayload(
                status=STATUS_RATE_LIMITED,
                match_kind=match_kind,
                retry_after_seconds=answer.retry_after_seconds,
                waited_seconds=answer.waited_seconds,
                detail=answer.detail,
            )
        return LyricPayload(
            status=STATUS_ERROR,
            match_kind=match_kind,
            waited_seconds=answer.waited_seconds,
            detail=answer.detail,
        )

    # ── HTTP ──────────────────────────────────────────────────────────────

    async def _pace(self) -> None:
        """Space consecutive calls by the provider's requested delay.

        Sequential, one at a time — the client is never called concurrently —
        and a call that followed a ``Retry-After`` wait already waited longer
        than the interval, so it does not wait again.
        """
        if self._requests_sent and not self._waited_for_retry_after:
            await self._sleep(self._min_interval_seconds)
        self._waited_for_retry_after = False

    async def _request(self, path: str, params: dict[str, Any]) -> _Answer:
        """GET *path* once, honouring a 429's ``Retry-After`` up to the cap.

        The retry budget is one: the provider's terms ask for the wait to be
        honoured, not for a retry loop.  A ``Retry-After`` beyond
        ``lyrics_max_retry_after_seconds`` is *not* waited out — a route
        serving the pane must not hold a request for minutes to satisfy the
        provider — and the wait is recorded so the pane can state it.
        """
        url = f"{self._base_url}{path}"
        waited = 0.0
        attempts = 0
        first_wait: int | None = None
        while True:
            await self._pace()
            self._requests_sent += 1
            try:
                client = await self._client()
                response = await client.get(url, params=params, headers=self.headers())
            except httpx.HTTPError as exc:
                logger.info("LRCLIB request failed: %s", exc)
                return _Answer(
                    kind="error", waited_seconds=waited, detail=f"{type(exc).__name__}"
                )

            if response.status_code == 429:
                retry_after = parse_retry_after(response.headers.get("Retry-After"))
                if (
                    attempts == 0
                    and retry_after is not None
                    and retry_after <= self._max_retry_after_seconds
                ):
                    logger.warning(
                        "LRCLIB rate-limited us; waiting %ss as it asked", retry_after
                    )
                    await self._sleep(float(retry_after))
                    waited += float(retry_after)
                    first_wait = retry_after
                    attempts += 1
                    self._waited_for_retry_after = True
                    continue
                detail = (
                    f"429 with Retry-After: {retry_after}s"
                    if retry_after is not None
                    else "429 without a Retry-After header"
                )
                if (
                    retry_after is not None
                    and retry_after > self._max_retry_after_seconds
                ):
                    detail = (
                        f"429 with Retry-After: {retry_after}s, beyond the "
                        f"{self._max_retry_after_seconds}s this client waits"
                    )
                return _Answer(
                    kind="rate_limited",
                    retry_after_seconds=retry_after,
                    waited_seconds=waited,
                    detail=detail,
                )

            if response.status_code == 404:
                return _Answer(
                    kind="not_found",
                    waited_seconds=waited,
                    detail="HTTP 404 from LRCLIB",
                )
            if response.status_code >= 400:
                return _Answer(
                    kind="error",
                    waited_seconds=waited,
                    detail=f"HTTP {response.status_code}",
                )
            try:
                payload = response.json()
            except ValueError:
                return _Answer(
                    kind="error",
                    waited_seconds=waited,
                    detail="response was not JSON",
                )
            return _Answer(
                kind="ok",
                payload=payload,
                retry_after_seconds=first_wait,
                waited_seconds=waited,
            )
