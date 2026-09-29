"""F-4 · the enrichment pass, now that its lyrics come from LRCLIB.

This file used to describe a Genius search plus a page scrape (and a
``lyrics.ovh`` fallback).  It describes the replacement, and the things about it
that must not regress:

* the lyric comes from **LRCLIB**, over the client that carries the required
  ``User-Agent`` and honours ``Retry-After`` — stated here too, because the
  enrichment pass is the *other* caller of that client and a header dropped for
  a batch run would be dropped for every track in it;
* the sentiment half is unchanged: the LLM scores the lyric, and an
  unparseable answer still falls through to the VADER → TextBlob → neutral
  chain rather than losing the lyric;
* a lyric fetched here is written to the pane's cache when the caller has a
  session, so the pane never repeats a call the pipeline already made.

Everything is a ``httpx.MockTransport``: no socket, no live provider, no real
``Retry-After`` wait (the sleeper records the seconds instead of sleeping them).
"""

from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from spotify_ai.enrichment import lyrics_service as lyrics_service_module
from spotify_ai.enrichment.lyrics_service import LyricsService
from spotify_ai.lyrics.lrclib import DEFAULT_USER_AGENT, LrclibClient

SEARCH_RECORD = {
    "id": 3396226,
    "trackName": "Bohemian Rhapsody",
    "artistName": "Queen",
    "albumName": "A Night at the Opera",
    "duration": 354,
    "instrumental": False,
    "plainLyrics": "Is this the real life?\nIs this just fantasy?\n",
    "syncedLyrics": "[00:12.00] Is this the real life?\n",
}


class Recorder:
    """A sleeper that records its waits instead of performing them."""

    def __init__(self) -> None:
        self.waits: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.waits.append(seconds)


def _transport(handler) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


def _found(request: httpx.Request) -> httpx.Response:
    """LRCLIB answers a name search with a list of records."""
    return httpx.Response(200, json=[SEARCH_RECORD])


def _service(handler, *, sleeper: Recorder | None = None, llm: MagicMock | None = None):
    """A LyricsService over one MockTransport with an injected offline LLM."""
    client = LrclibClient(
        http_client=httpx.AsyncClient(transport=_transport(handler)),
        sleeper=sleeper or Recorder(),
        max_retry_after_seconds=60,
    )
    model = llm or _mock_llm("-0.42")
    return LyricsService(llm=model, client=client), model


def _mock_llm(answer: str) -> MagicMock:
    llm = MagicMock()
    llm.invoke = AsyncMock(return_value=answer)
    return llm


class TestEnrichTrack:
    """The lyric is fetched, scored, and — when asked — cached."""

    @pytest.mark.anyio
    async def test_a_found_lyric_is_scored_and_returned(self) -> None:
        service, llm = _service(_found)

        score, lyrics = await service.enrich_track(
            track_id=1, track_name="Bohemian Rhapsody", artist_name="Queen"
        )

        assert score == -0.42
        assert lyrics is not None and "Is this the real life" in lyrics
        llm.invoke.assert_awaited_once()

    @pytest.mark.anyio
    async def test_the_request_carries_the_required_user_agent(self) -> None:
        """The batch caller must identify itself exactly as the pane does."""
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return _found(request)

        service, _ = _service(handler)
        await service.enrich_track(1, "Bohemian Rhapsody", "Queen")

        assert [r.headers.get("user-agent") for r in seen] == [DEFAULT_USER_AGENT]
        assert str(seen[0].url).startswith("https://lrclib.net/api/search")

    @pytest.mark.anyio
    async def test_an_album_and_a_duration_make_it_an_exact_lookup(self) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            if request.url.path == "/api/get":
                return httpx.Response(200, json=SEARCH_RECORD)
            return httpx.Response(200, json=[SEARCH_RECORD])

        service, _ = _service(handler)
        await service.enrich_track(
            1,
            "Bohemian Rhapsody",
            "Queen",
            album_name="A Night at the Opera",
            duration_seconds=354,
        )

        url = httpx.URL(str(seen[0].url))
        assert url.path == "/api/get"
        assert url.params["album_name"] == "A Night at the Opera"
        assert url.params["duration"] == "354"

    @pytest.mark.anyio
    async def test_no_lyric_returns_none_and_never_spends_an_llm_call(self) -> None:
        service, llm = _service(
            lambda request: httpx.Response(200, json=[]),
        )

        score, lyrics = await service.enrich_track(2, "Unknown Track", "Unknown")

        assert score is None and lyrics is None
        llm.invoke.assert_not_called()

    @pytest.mark.anyio
    async def test_a_429_with_a_wait_inside_the_cap_is_honoured_and_retried(
        self,
    ) -> None:
        calls = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            if calls["n"] == 1:
                return httpx.Response(429, headers={"Retry-After": "3"})
            return _found(request)

        sleeper = Recorder()
        service, _ = _service(handler, sleeper=sleeper)

        score, lyrics = await service.enrich_track(3, "Bohemian Rhapsody", "Queen")

        assert sleeper.waits == [3.0]
        assert calls["n"] == 2
        assert score == -0.42 and lyrics

    @pytest.mark.anyio
    async def test_a_429_beyond_the_cap_yields_no_lyric_without_blocking(self) -> None:
        sleeper = Recorder()
        service, llm = _service(
            lambda request: httpx.Response(429, headers={"Retry-After": "3600"}),
            sleeper=sleeper,
        )

        score, lyrics = await service.enrich_track(4, "Bohemian Rhapsody", "Queen")

        assert (score, lyrics) == (None, None)
        assert sleeper.waits == [], "an hour is not slept through for a batch row"
        llm.invoke.assert_not_called()

    @pytest.mark.anyio
    async def test_a_network_error_is_not_reported_as_a_missing_lyric(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("no route to host")

        service, llm = _service(handler)
        score, lyrics = await service.enrich_track(5, "Bohemian Rhapsody", "Queen")

        assert (score, lyrics) == (None, None)
        llm.invoke.assert_not_called()


class TestSentiment:
    """The scoring half, unchanged: LLM first, NLP fallback second."""

    @pytest.mark.anyio
    async def test_an_unparseable_llm_answer_falls_back_and_keeps_the_lyric(
        self,
    ) -> None:
        service, _ = _service(_found, llm=_mock_llm("no idea, honestly"))

        score, lyrics = await service.enrich_track(6, "Bohemian Rhapsody", "Queen")

        assert score is not None and -1.0 <= score <= 1.0
        assert lyrics is not None

    @pytest.mark.anyio
    async def test_a_failing_llm_call_falls_back_instead_of_losing_the_lyric(
        self,
    ) -> None:
        llm = MagicMock()
        llm.invoke = AsyncMock(side_effect=RuntimeError("proxy down"))
        service, _ = _service(_found, llm=llm)

        score, lyrics = await service.enrich_track(7, "Bohemian Rhapsody", "Queen")

        assert score is not None and -1.0 <= score <= 1.0
        assert lyrics is not None

    @pytest.mark.anyio
    async def test_a_synced_only_lyric_is_scored_without_its_timestamps(self) -> None:
        """``[00:12.00]`` is not a word: it must not reach the prompt."""
        record = dict(SEARCH_RECORD, plainLyrics="", syncedLyrics="[00:12.00] Words\n")
        service, llm = _service(lambda request: httpx.Response(200, json=[record]))

        score, lyrics = await service.enrich_track(8, "Bohemian Rhapsody", "Queen")

        assert lyrics == "Words"
        assert "[00:" not in lyrics
        prompt = llm.invoke.await_args.kwargs["messages"][0]["content"]
        assert prompt.endswith("Words")
        assert score == -0.42


class TestTheCacheWrite:
    """A fetch the pipeline made is a fetch the pane will not make again."""

    @pytest.mark.anyio
    async def test_the_answer_is_cached_with_its_provider_when_a_session_is_given(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        write = AsyncMock()
        monkeypatch.setattr(lyrics_service_module.lyrics_cache, "write_lyrics", write)
        service, _ = _service(_found)
        session = MagicMock()

        await service.enrich_track(9, "Bohemian Rhapsody", "Queen", session=session)

        assert write.await_count == 1
        args = write.await_args.args
        assert args[0] is session
        assert args[1] == 9
        payload = args[2]
        assert payload.provider == "lrclib"
        assert payload.status == "found"
        assert payload.plain_lyrics

    @pytest.mark.anyio
    async def test_a_provider_refusal_is_cached_too(self, monkeypatch) -> None:
        """The cache records what happened, not only what was found."""
        write = AsyncMock()
        monkeypatch.setattr(lyrics_service_module.lyrics_cache, "write_lyrics", write)
        service, _ = _service(
            lambda request: httpx.Response(429, headers={"Retry-After": "3600"})
        )

        await service.enrich_track(
            10, "Bohemian Rhapsody", "Queen", session=MagicMock()
        )

        assert write.await_count == 1
        assert write.await_args.args[2].status == "rate_limited"

    @pytest.mark.anyio
    async def test_no_session_means_no_cache_write_and_no_fake_one(
        self, monkeypatch
    ) -> None:
        write = AsyncMock()
        monkeypatch.setattr(lyrics_service_module.lyrics_cache, "write_lyrics", write)
        service, _ = _service(_found)

        score, lyrics = await service.enrich_track(11, "Bohemian Rhapsody", "Queen")

        assert score == -0.42 and lyrics
        write.assert_not_awaited()
