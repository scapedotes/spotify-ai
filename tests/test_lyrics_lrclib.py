"""F-4 · the LRCLIB client: the provider's terms, asserted.

Two clauses of the roadmap's acceptance are asserted here, and they are the
reason this module exists rather than a bare ``httpx.get``:

* **"requests carry the required ``User-Agent``"** — every request the client
  sends is inspected inside the ``MockTransport``: the exact lookup, the name
  search, and the retry after a 429.  The header names the app, a version and a
  project link, which is the shape LRCLIB's docs ask for.
* **"a 429 with ``Retry-After`` is honoured"** — the client waits exactly the
  header's seconds before retrying, using the injected sleeper (no real second
  passes), and a ``Retry-After`` beyond the cap is *not* slept through: it is
  recorded on the answer so the pane can state it.

No socket is opened and the live provider is never touched: every test builds an
``httpx.MockTransport``, so what is asserted is the request we construct and the
answer we interpret — plus :data:`spotify_ai.lyrics.lrclib.STATUSES` staying in
step with the check constraint the cache's model declares.

The last class is the *other* half of F-4's acceptance — "the Genius path is
removed or explicitly retired in the same commit" — checked against the source
tree, because a retirement that is only in prose is not a retirement.
"""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from spotify_ai.db import models
from spotify_ai.lyrics import lrclib
from spotify_ai.lyrics.lrclib import (
    MATCH_EXACT,
    MATCH_SEARCH,
    STATUS_ERROR,
    STATUS_FOUND,
    STATUS_NOT_FOUND,
    STATUS_RATE_LIMITED,
    LrclibClient,
    LrclibLookup,
    parse_retry_after,
)

SRC = Path(__file__).resolve().parent.parent / "src" / "spotify_ai"

TRACK = {"id": 3396226, "trackName": "I Want to Live", "artistName": "Borislav Slavov"}
FULL_RECORD: dict[str, Any] = {
    **TRACK,
    "albumName": "Baldur's Gate 3",
    "duration": 233,
    "instrumental": False,
    "plainLyrics": "I feel your breath upon my neck\n",
    "syncedLyrics": "[00:17.12] I feel your breath upon my neck\n",
}

SIGNATURE = LrclibLookup(
    track_name="I Want to Live",
    artist_name="Borislav Slavov",
    album_name="Baldur's Gate 3",
    duration_seconds=233,
)


class Recorder:
    """A sleeper that records its waits instead of performing them."""

    def __init__(self) -> None:
        self.waits: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.waits.append(seconds)


class Requests:
    """A MockTransport that records every request it answers."""

    def __init__(self, handler: Any) -> None:
        self.seen: list[httpx.Request] = []
        self._handler = handler

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        return self._handler(request)

    @property
    def user_agents(self) -> list[str]:
        return [r.headers.get("user-agent", "") for r in self.seen]

    @property
    def urls(self) -> list[str]:
        return [str(r.url) for r in self.seen]


def _client(
    transport: Requests,
    *,
    sleeper: Recorder | None = None,
    max_retry_after: int = 60,
    min_interval: float = 0.5,
) -> LrclibClient:
    """A client over one MockTransport, with an injected sleeper."""
    return LrclibClient(
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(transport)),
        sleeper=sleeper or Recorder(),
        max_retry_after_seconds=max_retry_after,
        min_interval_seconds=min_interval,
    )


def _ok(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/api/get":
        return httpx.Response(200, json=FULL_RECORD)
    return httpx.Response(200, json=[FULL_RECORD])


# ---------------------------------------------------------------------------
# The User-Agent — the clause "requests carry the required User-Agent"
# ---------------------------------------------------------------------------


class TestTheUserAgent:
    """LRCLIB's docs: name, version and a project link, on every request."""

    @pytest.mark.anyio
    async def test_the_exact_lookup_carries_it(self) -> None:
        transport = Requests(_ok)
        payload = await _client(transport).fetch(SIGNATURE)

        assert payload.status == STATUS_FOUND
        assert transport.urls and transport.urls[0].startswith(
            "https://lrclib.net/api/get"
        )
        assert transport.user_agents == [lrclib.DEFAULT_USER_AGENT]
        agent = transport.user_agents[0]
        assert agent.startswith("spotify-ai-analytics/"), agent
        assert "(" in agent and "+http" in agent, agent

    @pytest.mark.anyio
    async def test_the_name_search_carries_it_too(self) -> None:
        transport = Requests(_ok)
        await _client(transport).fetch(
            LrclibLookup(track_name="I Want to Live", artist_name="Borislav Slavov")
        )

        assert transport.urls[0].startswith("https://lrclib.net/api/search")
        assert all(
            agent == lrclib.DEFAULT_USER_AGENT for agent in transport.user_agents
        )

    @pytest.mark.anyio
    async def test_the_retry_after_a_429_carries_it_as_well(self) -> None:
        calls = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            if calls["n"] == 1:
                return httpx.Response(429, headers={"Retry-After": "2"})
            return _ok(request)

        transport = Requests(handler)
        payload = await _client(transport).fetch(SIGNATURE)

        assert calls["n"] == 2
        assert transport.user_agents == [lrclib.DEFAULT_USER_AGENT] * 2
        assert payload.status == STATUS_FOUND

    def test_an_empty_setting_falls_back_to_the_documented_identity(self) -> None:
        """A blank ``LYRICS_USER_AGENT`` must not mean "no header"."""
        from spotify_ai.config.settings import Settings

        client = LrclibClient(settings=Settings(lyrics_user_agent=""))
        assert client.user_agent == lrclib.DEFAULT_USER_AGENT
        assert client.headers()["User-Agent"] == lrclib.DEFAULT_USER_AGENT


# ---------------------------------------------------------------------------
# Retry-After — the clause "a 429 with Retry-After is honoured"
# ---------------------------------------------------------------------------


class TestRetryAfter:
    """The header is waited out exactly, or recorded and not slept through."""

    @pytest.mark.anyio
    async def test_a_429_is_waited_out_for_the_stated_seconds_and_retried_once(
        self,
    ) -> None:
        calls = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            if calls["n"] == 1:
                return httpx.Response(429, headers={"Retry-After": "2"})
            return _ok(request)

        sleeper = Recorder()
        transport = Requests(handler)
        payload = await _client(transport, sleeper=sleeper).fetch(SIGNATURE)

        assert sleeper.waits == [2.0], "the client must wait exactly Retry-After"
        assert calls["n"] == 2, "one retry, not a retry loop"
        assert payload.status == STATUS_FOUND
        assert payload.waited_seconds == 2.0
        assert payload.retry_after_seconds == 2, "the 429 is kept on the record"

    @pytest.mark.anyio
    async def test_a_second_429_ends_the_lookup_as_rate_limited(self) -> None:
        """One retry is the budget: the provider is not hammered."""
        transport = Requests(
            lambda request: httpx.Response(429, headers={"Retry-After": "1"})
        )
        sleeper = Recorder()
        payload = await _client(transport, sleeper=sleeper).fetch(SIGNATURE)

        assert len(transport.seen) == 2
        assert sleeper.waits == [1.0]
        assert payload.status == STATUS_RATE_LIMITED
        assert payload.retry_after_seconds == 1

    @pytest.mark.anyio
    async def test_a_retry_after_beyond_the_cap_is_recorded_not_slept_through(
        self,
    ) -> None:
        transport = Requests(
            lambda request: httpx.Response(429, headers={"Retry-After": "3600"})
        )
        sleeper = Recorder()
        payload = await _client(transport, sleeper=sleeper, max_retry_after=60).fetch(
            SIGNATURE
        )

        assert sleeper.waits == [], "an hour-long wait is not a request's to make"
        assert len(transport.seen) == 1
        assert payload.status == STATUS_RATE_LIMITED
        assert payload.retry_after_seconds == 3600
        assert "beyond the 60s" in (payload.detail or "")

    @pytest.mark.anyio
    async def test_a_429_without_the_header_is_rate_limited_without_a_wait(
        self,
    ) -> None:
        transport = Requests(lambda request: httpx.Response(429))
        sleeper = Recorder()
        payload = await _client(transport, sleeper=sleeper).fetch(SIGNATURE)

        assert sleeper.waits == []
        assert len(transport.seen) == 1
        assert payload.status == STATUS_RATE_LIMITED
        assert payload.retry_after_seconds is None
        assert "without a Retry-After" in (payload.detail or "")


class TestParseRetryAfter:
    """Both shapes HTTP allows, and the two ways it can be absent."""

    def test_a_number_of_seconds(self) -> None:
        assert parse_retry_after("120") == 120
        assert parse_retry_after(" 7 ") == 7

    def test_an_http_date(self) -> None:
        import time

        now = time.time()
        stamp = time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime(now + 90))
        # The parse is second-precise and the reference clock drifts by the call,
        # so the assertion allows the second the two readings straddle.
        assert 88 <= (parse_retry_after(stamp, now=now) or 0) <= 90

    def test_a_date_in_the_past_is_zero_not_negative(self) -> None:
        import time

        now = time.time()
        stamp = time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime(now - 600))
        assert parse_retry_after(stamp, now=now) == 0

    def test_absent_and_unparseable_are_none(self) -> None:
        assert parse_retry_after(None) is None
        assert parse_retry_after("") is None
        assert parse_retry_after("soon") is None


# ---------------------------------------------------------------------------
# Selecting the endpoint, and interpreting what comes back
# ---------------------------------------------------------------------------


class TestTheLookup:
    """Which endpoint is asked, and what each answer becomes."""

    def test_the_exact_signature_needs_the_album_and_the_duration(self) -> None:
        assert SIGNATURE.has_signature
        assert not LrclibLookup("t", "a").has_signature
        assert not LrclibLookup("t", "a", album_name="x").has_signature
        assert not LrclibLookup("t", "a", duration_seconds=10).has_signature

    @pytest.mark.anyio
    async def test_a_known_track_is_asked_for_by_its_signature(self) -> None:
        transport = Requests(_ok)
        payload = await _client(transport).fetch(SIGNATURE)

        url = httpx.URL(transport.urls[0])
        assert url.path == "/api/get"
        assert url.params["artist_name"] == "Borislav Slavov"
        assert url.params["track_name"] == "I Want to Live"
        assert url.params["album_name"] == "Baldur's Gate 3"
        assert url.params["duration"] == "233"
        assert payload.match_kind == MATCH_EXACT
        assert payload.provider_id == "3396226"
        assert payload.plain_lyrics and payload.synced_lyrics

    @pytest.mark.anyio
    async def test_a_track_without_a_signature_is_searched_by_name(self) -> None:
        transport = Requests(_ok)
        payload = await _client(transport).fetch(
            LrclibLookup(track_name="I Want to Live", artist_name="Borislav Slavov")
        )

        url = httpx.URL(transport.urls[0])
        assert url.path == "/api/search"
        assert url.params["track_name"] == "I Want to Live"
        assert url.params["artist_name"] == "Borislav Slavov"
        assert payload.match_kind == MATCH_SEARCH
        assert payload.status == STATUS_FOUND

    @pytest.mark.anyio
    async def test_an_unknown_signature_falls_through_to_the_name_search(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/get":
                return httpx.Response(404, json={"code": 404})
            return httpx.Response(200, json=[FULL_RECORD])

        transport = Requests(handler)
        payload = await _client(transport).fetch(SIGNATURE)

        assert [httpx.URL(u).path for u in transport.urls] == [
            "/api/get",
            "/api/search",
        ]
        assert payload.status == STATUS_FOUND
        assert payload.match_kind == MATCH_SEARCH

    @pytest.mark.anyio
    async def test_a_signature_whose_search_finds_nothing_is_not_found(self) -> None:
        transport = Requests(
            lambda request: httpx.Response(
                404 if request.url.path == "/api/get" else 200,
                json={"code": 404} if request.url.path == "/api/get" else [],
            )
        )
        payload = await _client(transport).fetch(SIGNATURE)

        assert payload.status == STATUS_NOT_FOUND
        assert payload.match_kind == MATCH_SEARCH

    @pytest.mark.anyio
    async def test_the_search_prefers_the_result_whose_artist_and_title_match(
        self,
    ) -> None:
        """A cover can come back first; it is not the lyric of this track."""
        cover = {
            "id": 1,
            "trackName": "I Want to Live",
            "artistName": "Some Cover Band",
            "plainLyrics": "not the one",
        }
        transport = Requests(
            lambda request: httpx.Response(200, json=[cover, FULL_RECORD])
        )
        payload = await _client(transport).fetch(
            LrclibLookup(track_name="I Want to Live", artist_name="Borislav Slavov")
        )

        assert payload.provider_id == "3396226"
        assert "I feel your breath" in (payload.plain_lyrics or "")

    @pytest.mark.anyio
    async def test_a_search_with_no_words_in_any_result_is_not_found(self) -> None:
        empty = {"id": 2, "trackName": "I Want to Live", "artistName": "X"}
        transport = Requests(lambda request: httpx.Response(200, json=[empty]))
        payload = await _client(transport).fetch(
            LrclibLookup(track_name="I Want to Live", artist_name="Borislav Slavov")
        )

        assert payload.status == STATUS_NOT_FOUND
        assert "none usable" in (payload.detail or "")

    @pytest.mark.anyio
    async def test_a_network_error_is_an_error_and_never_a_not_found(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("no route to host")

        payload = await _client(Requests(handler)).fetch(SIGNATURE)

        assert payload.status == STATUS_ERROR
        assert payload.status != STATUS_NOT_FOUND
        assert "ConnectError" in (payload.detail or "")

    @pytest.mark.anyio
    async def test_a_server_error_is_an_error(self) -> None:
        payload = await _client(
            Requests(lambda request: httpx.Response(500, text="boom"))
        ).fetch(SIGNATURE)

        assert payload.status == STATUS_ERROR
        assert payload.detail == "HTTP 500"

    @pytest.mark.anyio
    async def test_a_non_json_body_is_an_error(self) -> None:
        payload = await _client(
            Requests(lambda request: httpx.Response(200, text="<html>hi</html>"))
        ).fetch(SIGNATURE)

        assert payload.status == STATUS_ERROR
        assert payload.detail == "response was not JSON"

    @pytest.mark.anyio
    async def test_consecutive_calls_are_spaced_by_the_interval(self) -> None:
        """Sequential and spaced — the provider asks for both."""
        sleeper = Recorder()
        transport = Requests(_ok)
        await _client(transport, sleeper=sleeper).fetch(SIGNATURE)

        assert sleeper.waits == [], "one request needs no spacing"

        sleeper2 = Recorder()
        transport2 = Requests(
            lambda request: httpx.Response(
                404 if request.url.path == "/api/get" else 200,
                json={"code": 404} if request.url.path == "/api/get" else [FULL_RECORD],
            )
        )
        await _client(transport2, sleeper=sleeper2).fetch(SIGNATURE)
        assert sleeper2.waits == [0.5], "the second request waits the interval"

    @pytest.mark.anyio
    async def test_the_base_url_is_taken_from_the_settings(self) -> None:
        from spotify_ai.config.settings import Settings

        transport = Requests(_ok)
        client = LrclibClient(
            settings=Settings(lyrics_provider_base_url="https://mirror.invalid/"),
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(transport)),
            sleeper=Recorder(),
        )
        await client.fetch(SIGNATURE)
        assert transport.urls[0].startswith("https://mirror.invalid/api/get")


# ---------------------------------------------------------------------------
# The vocabulary is shared with the cache's own model
# ---------------------------------------------------------------------------


class TestTheSharedVocabulary:
    def test_the_statuses_match_the_cache_check_constraint(self) -> None:
        assert lrclib.STATUSES == models.LYRICS_STATUSES
        assert set(lrclib.STATUSES) == {
            STATUS_FOUND,
            STATUS_NOT_FOUND,
            STATUS_RATE_LIMITED,
            STATUS_ERROR,
        }

    def test_the_match_kinds_match_the_cache_check_constraint(self) -> None:
        assert (MATCH_EXACT, MATCH_SEARCH) == models.LYRICS_MATCH_KINDS

    def test_the_provider_name_is_what_the_cache_stores(self) -> None:
        assert lrclib.PROVIDER_NAME == "lrclib"
        assert len(lrclib.PROVIDER_NAME) <= 32  # the column's width


# ---------------------------------------------------------------------------
# The Genius path, retired — F-4's last acceptance clause
# ---------------------------------------------------------------------------


def _sources() -> list[Path]:
    return sorted(path for path in SRC.rglob("*.py") if path.is_file())


def _code_only(path: Path) -> str:
    """A module's code with docstrings and comments removed.

    The retirement is a *code* fact — "this module can no longer search Genius
    or scrape its HTML" — so the check reads the executable tree, not the prose
    that records what was removed.  ``ast.unparse`` drops comments and the
    docstrings are stripped first, so a comment saying "the Genius scraper was
    retired by F-4" neither passes nor fails this.
    """
    import ast

    tree = ast.parse(path.read_text(encoding="utf-8"))
    holders = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    for node in ast.walk(tree):
        if not isinstance(node, holders):
            continue
        body = node.body
        if (
            body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            node.body = body[1:]
    return ast.unparse(tree).lower()


class TestTheGeniusPathIsGone:
    """Removed, not merely unmentioned: nothing in ``src`` can reach it."""

    def test_no_module_can_name_genius_any_more(self) -> None:
        offenders = [
            str(path.relative_to(SRC.parent))
            for path in _sources()
            if "genius" in _code_only(path)
        ]
        assert offenders == [], f"the Genius path still exists in: {offenders}"

    def test_no_module_scrapes_a_lyrics_container(self) -> None:
        """The regex KI-* recorded as fragile is gone with the scraper."""
        offenders = [
            str(path.relative_to(SRC.parent))
            for path in _sources()
            if "data-lyrics-container" in _code_only(path)
        ]
        assert offenders == [], offenders

    def test_the_retirement_is_recorded_where_a_reader_will_look(self) -> None:
        """Removal alone would leave the next reader thinking a key is needed."""
        settings = (SRC / "config" / "settings.py").read_text(encoding="utf-8")
        assert "GENIUS_API_KEY" in settings, "the retirement note is missing"
        assert "F-4" in settings

    def test_the_genius_api_key_setting_is_gone(self) -> None:
        from spotify_ai.config.settings import Settings

        assert not hasattr(Settings(), "genius_api_key")

    def test_the_lyrics_provider_key_is_the_key_less_one(self) -> None:
        from spotify_ai.config.settings import Settings

        settings = Settings()
        assert settings.lyrics_provider_base_url == "https://lrclib.net"
        assert settings.lyrics_max_retry_after_seconds > 0
        assert settings.lyrics_min_interval_seconds >= 0.2

    def test_no_lyrics_api_key_is_documented_any_more(self) -> None:
        """``CLAUDE.md`` is the file a future reader trusts for the constraint."""
        claude = SRC.parent.parent / "CLAUDE.md"
        text = claude.read_text(encoding="utf-8")
        assert "GENIUS_API_KEY" not in text
        assert "lyrics.ovh" not in text.lower()

    def test_the_enrichment_service_uses_the_key_less_client(self) -> None:
        source = (SRC / "enrichment" / "lyrics_service.py").read_text(encoding="utf-8")
        assert "LrclibClient" in source
        assert "api.lyrics.ovh" not in source
        # The service is constructed with LRCLIB's client, which needs no key:
        # there is no credential parameter anywhere in its signature.
        import inspect

        from spotify_ai.enrichment.lyrics_service import LyricsService

        parameters = set(inspect.signature(LyricsService.__init__).parameters)
        assert not {name for name in parameters if "key" in name or "token" in name}


def test_the_acceptance_json_shapes_are_what_lrclib_sends() -> None:
    """A guard on the fixtures above: the fields are LRCLIB's own names."""
    body = json.loads(json.dumps(FULL_RECORD))
    assert set(body) >= {
        "id",
        "trackName",
        "artistName",
        "albumName",
        "duration",
        "instrumental",
        "plainLyrics",
        "syncedLyrics",
    }
