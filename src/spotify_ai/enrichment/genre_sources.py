"""Second genre sources (roadmap F-13, v2 ``P1-8``) with an explicit provenance label.

Spotify's artist endpoint is the *first* genre source, and its ceiling is
KI-011: 1,620 played artists whose Spotify ``genres`` array came back empty.  A
second, independent source answers the same question — "what genres is this
artist?" — and returns the answer with the label (``source``) that makes it
auditable.

Each source declares what the caller must obey instead of the caller guessing:

* ``min_interval_seconds`` — the service's published ceiling (MusicBrainz asks
  for at most one request per second).  The caller spaces its calls by this.
* ``requires_key`` / :meth:`BaseGenreSource.available` — MusicBrainz is key-less
  (a descriptive ``User-Agent`` is required by its terms, not a credential);
  Last.fm and Discogs need an API key/token.  A keyed source with no key is
  *unavailable*, and says so, rather than looking like a source that found
  nothing.
* ``status`` on every answer — ``found`` or ``empty``.  ``empty`` is a real,
  cacheable result: the source was asked and has nothing, so the artist is not
  re-asked inside the cache TTL.

The providers only fetch and parse.  Caching, spacing, persistence and the
provenance rows live in
:mod:`spotify_ai.services.genre_provenance_service`.
"""

import logging
import time
from dataclasses import dataclass, field
from typing import Any, ClassVar

import httpx

from spotify_ai.config.settings import Settings

logger = logging.getLogger(__name__)

#: A source's answer is much smaller than this, but a runaway payload must not
#: be parsed into memory.
MAX_GENRES_PER_ARTIST = 25


class GenreSourceError(RuntimeError):
    """An unexpected response from a second genre source."""


class GenreSourceUnavailable(GenreSourceError):
    """The source is configured but cannot run (missing key, unknown name)."""


@dataclass(frozen=True)
class GenreLookup:
    """One source's answer for one artist.

    ``status`` is ``"found"`` (at least one genre) or ``"empty"`` (the source
    was asked and has nothing).  Errors raise instead of returning a third
    status, so a failure can never be mistaken for "this artist has no genres".
    """

    source: str
    artist_key: str
    genres: tuple[str, ...] = ()
    status: str = "empty"
    raw: dict[str, Any] = field(default_factory=dict, compare=False, repr=False)

    @property
    def found(self) -> bool:
        return self.status == "found"


def normalize_artist_key(name: str) -> str:
    """Case- and whitespace-insensitive cache key for an artist name."""
    return " ".join((name or "").split()).casefold()


def _clean_genres(values: Any) -> tuple[str, ...]:
    """Lowercase, strip and deduplicate genre names, order preserved."""
    seen: dict[str, None] = {}
    for value in values or []:
        if not isinstance(value, str):
            continue
        name = " ".join(value.split())
        if not name:
            continue
        key = name.casefold()
        if key not in seen:
            seen[key] = None
        if len(seen) >= MAX_GENRES_PER_ARTIST:
            break
    return tuple(seen)


# ---------------------------------------------------------------------------
# Base
# ---------------------------------------------------------------------------


class BaseGenreSource:
    """What a second genre source must provide.

    Subclasses set :attr:`name`, :attr:`min_interval_seconds` and
    :attr:`requires_key`, and implement :meth:`_fetch`.
    """

    #: The provenance label written next to every genre this source produces.
    name: ClassVar[str] = "unknown"
    #: Minimum seconds between two calls.  The caller sleeps the difference.
    min_interval_seconds: ClassVar[float] = 1.0
    #: True when the source needs an API key/token to answer at all.
    requires_key: ClassVar[bool] = False
    #: One line for the CLI/status output.
    terms: ClassVar[str] = ""

    def __init__(
        self,
        settings: Settings | None = None,
        http_client: httpx.Client | None = None,
        sleeper: Any = None,
    ) -> None:
        self.settings = settings or Settings()
        self._http_client = http_client
        self._sleep = sleeper or time.sleep

    # -- availability ------------------------------------------------------

    def key(self) -> str:
        """The credential this source needs, or ``""`` when it needs none."""
        return ""

    def available(self) -> bool:
        """True when the source can answer: it needs no key, or it has one."""
        return not self.requires_key or bool(self.key())

    def require_available(self) -> None:
        """Refuse loudly instead of silently returning no genres."""
        if not self.available():
            raise GenreSourceUnavailable(
                f"{self.name} needs {self.key_setting_name()} to be set; unset it "
                f"means unavailable, not 'no genres'"
            )

    def key_setting_name(self) -> str:
        return "an API key"

    # -- HTTP --------------------------------------------------------------

    def headers(self) -> dict[str, str]:
        return {"Accept": "application/json", "User-Agent": "spotify-ai/1.0"}

    def client(self) -> httpx.Client:
        """Return a reusable client (lazy-created)."""
        if self._http_client is None or self._http_client.is_closed:
            self._http_client = httpx.Client(timeout=20.0)
        return self._http_client

    def close(self) -> None:
        if self._http_client is not None and not self._http_client.is_closed:
            self._http_client.close()

    @staticmethod
    def retry_after_seconds(response: httpx.Response, default: float = 2.0) -> float:
        """Seconds to wait before retrying a 429/503, capped at 30."""
        raw = response.headers.get("Retry-After", "")
        try:
            wait = float(raw) if raw else default
        except ValueError:
            wait = default
        return max(0.0, min(wait, 30.0))

    def _get_json(
        self,
        url: str,
        params: dict[str, Any],
        *,
        attempts: int = 2,
        error: str | None = None,
    ) -> dict[str, Any]:
        """GET *url*, honouring ``Retry-After`` on HTTP 429/503.

        The sleep goes through :attr:`_sleep` so rate-limit behaviour is
        observable in tests without waiting for real seconds.
        """
        response: httpx.Response | None = None
        for attempt in range(attempts):
            response = self.client().get(url, params=params, headers=self.headers())
            if response.status_code in (429, 503) and attempt + 1 < attempts:
                wait = self.retry_after_seconds(response)
                logger.warning(
                    "%s rate limited (%s) — sleeping %.1fs",
                    self.name,
                    response.status_code,
                    wait,
                )
                self._sleep(wait)
                continue
            break
        if response is None:  # pragma: no cover - attempts >= 1 always sets it
            raise GenreSourceError(f"{self.name}: no response for {url}")
        if response.status_code >= 400:
            raise GenreSourceError(
                f"{self.name} {response.status_code} on {url}: {error or response.text[:200]}"
            )
        return response.json()

    # -- the source hook ---------------------------------------------------

    def _fetch(self, artist_name: str) -> tuple[tuple[str, ...], dict[str, Any]]:
        """Return ``(genres, raw_payload)`` for *artist_name*."""
        raise NotImplementedError

    def lookup(self, artist_name: str) -> GenreLookup:
        """Ask the source for *artist_name*'s genres."""
        self.require_available()
        key = normalize_artist_key(artist_name)
        if not key:
            return GenreLookup(
                source=self.name, artist_key="", genres=(), status="empty"
            )
        genres, raw = self._fetch(artist_name)
        status = "found" if genres else "empty"
        return GenreLookup(
            source=self.name, artist_key=key, genres=genres, status=status, raw=raw
        )


# ---------------------------------------------------------------------------
# MusicBrainz — the key-less source
# ---------------------------------------------------------------------------


def best_artist_match(artists: Any, wanted: str) -> dict[str, Any] | None:
    """Pick the MusicBrainz artist that is actually *wanted*.

    An exact case-insensitive name match wins; otherwise the highest-scoring
    candidate at or above 90 — below that MusicBrainz is offering a tribute
    band, a namesake or a compilation, and a wrong genre is worse than none.
    """
    wanted_key = normalize_artist_key(wanted)
    if not wanted_key:
        return None
    exact: dict[str, Any] | None = None
    best: dict[str, Any] | None = None
    best_score = -1
    for candidate in artists or []:
        if not isinstance(candidate, dict) or not candidate.get("id"):
            continue
        try:
            score = int(candidate.get("score") or 0)
        except TypeError, ValueError:
            score = 0
        if normalize_artist_key(str(candidate.get("name", ""))) == wanted_key:
            if exact is None or score > int(exact.get("score") or 0):
                exact = candidate
        if score > best_score:
            best, best_score = candidate, score
    if exact is not None:
        return exact
    return best if best_score >= 90 else None


def merge_genres(payload: dict[str, Any]) -> tuple[str, ...]:
    """Merge MusicBrainz ``genres`` (curated) and ``tags`` (folksonomy).

    Curated genres come first, each list ordered by its own ``count``, because a
    curated genre is a better answer than a popular tag.
    """

    def _ordered(key: str) -> list[str]:
        items = payload.get(key) or []
        ordered = sorted(
            (item for item in items if isinstance(item, dict)),
            key=lambda item: item.get("count") or 0,
            reverse=True,
        )
        return [str(item.get("name", "")) for item in ordered]

    return _clean_genres(_ordered("genres") + _ordered("tags"))


class MusicBrainzGenreSource(BaseGenreSource):
    """MusicBrainz genres + tags — key-less, 1 request/second by its terms."""

    name = "musicbrainz"
    min_interval_seconds = 1.0
    requires_key = False
    terms = "key-less; ≤1 request/second, descriptive User-Agent required"

    BASE_URL = "https://musicbrainz.org/ws/2"

    def key_setting_name(self) -> str:
        return "a descriptive User-Agent"

    def headers(self) -> dict[str, str]:
        return {
            "Accept": "application/json",
            "User-Agent": self.settings.musicbrainz_user_agent,
        }

    def _fetch(self, artist_name: str) -> tuple[tuple[str, ...], dict[str, Any]]:
        search = self._get_json(
            f"{self.BASE_URL}/artist",
            {
                "query": f'artist:"{artist_name}"',
                "fmt": "json",
                "limit": 5,
            },
        )
        match = best_artist_match(search.get("artists"), artist_name)
        if match is None:
            return (), {"matched": False}
        mbid = str(match["id"])
        detail = self._get_json(
            f"{self.BASE_URL}/artist/{mbid}",
            {"inc": "genres+tags", "fmt": "json"},
        )
        return merge_genres(detail), {"matched": True, "mbid": mbid}


# ---------------------------------------------------------------------------
# Keyed sources — implemented, gated on a credential
# ---------------------------------------------------------------------------


class LastFmGenreSource(BaseGenreSource):
    """Last.fm ``artist.gettoptags`` — needs ``LASTFM_API_KEY``."""

    name = "lastfm"
    min_interval_seconds = 0.25
    requires_key = True
    terms = "needs LASTFM_API_KEY"

    API_URL = "https://ws.audioscrobbler.com/2.0/"

    def key(self) -> str:
        return self.settings.lastfm_api_key

    def key_setting_name(self) -> str:
        return "LASTFM_API_KEY"

    def _fetch(self, artist_name: str) -> tuple[tuple[str, ...], dict[str, Any]]:
        payload = self._get_json(
            self.API_URL,
            {
                "method": "artist.gettoptags",
                "artist": artist_name,
                "api_key": self.key(),
                "format": "json",
                "autocorrect": 1,
            },
        )
        tags = (payload.get("toptags") or {}).get("tag") or []
        ordered = sorted(
            (tag for tag in tags if isinstance(tag, dict)),
            key=lambda tag: tag.get("count") or 0,
            reverse=True,
        )
        return _clean_genres([str(tag.get("name", "")) for tag in ordered]), payload


class DiscogsGenreSource(BaseGenreSource):
    """Discogs artist search genres/styles — needs ``DISCOGS_TOKEN``."""

    name = "discogs"
    min_interval_seconds = 1.0
    requires_key = True
    terms = "needs DISCOGS_TOKEN"

    API_URL = "https://api.discogs.com/database/search"

    def key(self) -> str:
        return self.settings.discogs_token

    def key_setting_name(self) -> str:
        return "DISCOGS_TOKEN"

    def headers(self) -> dict[str, str]:
        return {
            "Accept": "application/json",
            "User-Agent": self.settings.musicbrainz_user_agent,
        }

    def _fetch(self, artist_name: str) -> tuple[tuple[str, ...], dict[str, Any]]:
        payload = self._get_json(
            self.API_URL,
            {
                "q": artist_name,
                "type": "artist",
                "token": self.key(),
                "per_page": 5,
            },
        )
        results = payload.get("results") or []
        if not results or not isinstance(results[0], dict):
            return (), payload
        top = results[0]
        values = list(top.get("genre") or []) + list(top.get("style") or [])
        return _clean_genres([str(value) for value in values]), payload


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

SOURCES: dict[str, type[BaseGenreSource]] = {
    MusicBrainzGenreSource.name: MusicBrainzGenreSource,
    LastFmGenreSource.name: LastFmGenreSource,
    DiscogsGenreSource.name: DiscogsGenreSource,
}

#: Setting values that mean "do not use a second source at all".
DISABLED_VALUES = frozenset({"", "off", "none", "disabled", "false", "0"})


def build_genre_source(
    name: str,
    settings: Settings | None = None,
    http_client: httpx.Client | None = None,
    sleeper: Any = None,
) -> BaseGenreSource:
    """Build the named source, or raise :class:`GenreSourceUnavailable`."""
    key = (name or "").strip().lower()
    if key in DISABLED_VALUES:
        raise GenreSourceUnavailable(
            "no second genre source is configured (SECOND_GENRE_SOURCE is "
            f"{name!r}); choose one of {sorted(SOURCES)}"
        )
    if key not in SOURCES:
        raise GenreSourceUnavailable(
            f"unknown second genre source {name!r}; known: {sorted(SOURCES)}"
        )
    return SOURCES[key](settings=settings, http_client=http_client, sleeper=sleeper)


def configured_source(
    settings: Settings | None = None,
    http_client: httpx.Client | None = None,
    sleeper: Any = None,
) -> BaseGenreSource | None:
    """The source named by ``SECOND_GENRE_SOURCE``, or None when it is off."""
    settings = settings or Settings()
    if (settings.second_genre_source or "").strip().lower() in DISABLED_VALUES:
        return None
    return build_genre_source(
        settings.second_genre_source,
        settings=settings,
        http_client=http_client,
        sleeper=sleeper,
    )
