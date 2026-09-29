"""Second genre sources: parsing, rate limits and the key-less/keyed split (F-13).

Offline by construction: every provider is driven through
``httpx.MockTransport``, so no test calls MusicBrainz, Last.fm or Discogs for
real.  The live half is a bounded drain run by the owner (see
``spotify-ai second-genres``).
"""

from typing import Any

import httpx
import pytest
from hypothesis import given, settings as hypothesis_settings
from hypothesis import strategies as st

from spotify_ai.config.settings import Settings
from spotify_ai.enrichment.genre_sources import (
    SOURCES,
    BaseGenreSource,
    DiscogsGenreSource,
    GenreSourceError,
    GenreSourceUnavailable,
    LastFmGenreSource,
    MusicBrainzGenreSource,
    best_artist_match,
    build_genre_source,
    configured_source,
    merge_genres,
    normalize_artist_key,
)

_SEARCH = {
    "artists": [
        {"id": "mbid-other", "name": "Radiohed", "score": 60},
        {"id": "mbid-radiohead", "name": "Radiohead", "score": 100},
    ]
}

_DETAIL = {
    "id": "mbid-radiohead",
    "genres": [
        {"name": "art rock", "count": 3},
        {"name": "alternative rock", "count": 9},
    ],
    "tags": [
        {"name": "shoegaze", "count": 1},
        {"name": "art rock", "count": 5},
    ],
}


def _client(handler: Any) -> httpx.Client:
    """An httpx client whose transport is *handler* — no socket is opened."""
    return httpx.Client(transport=httpx.MockTransport(handler))


def _two_step_client(
    calls: list[str], search: Any = None, detail: Any = None
) -> httpx.Client:
    """Serve the search then the detail payload, recording the URLs asked for."""

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if "/artist/" in request.url.path:
            return httpx.Response(200, json=detail if detail is not None else _DETAIL)
        return httpx.Response(200, json=search if search is not None else _SEARCH)

    return _client(handler)


def _settings(**overrides: Any) -> Settings:
    return Settings(**overrides)


class TestNormalisation:
    def test_key_is_case_and_whitespace_insensitive(self) -> None:
        assert normalize_artist_key("  Béla   Bartók ") == normalize_artist_key(
            "béla bartók"
        )

    @hypothesis_settings(max_examples=50)
    @given(st.text(max_size=60))
    def test_key_is_idempotent(self, name: str) -> None:
        once = normalize_artist_key(name)
        assert normalize_artist_key(once) == once

    def test_genre_cap_is_enforced(self) -> None:
        merged = merge_genres(
            {"genres": [{"name": f"genre-{i}", "count": 1} for i in range(40)]}
        )
        assert len(merged) == 25


class TestMusicBrainz:
    """The key-less source: genre parsing, matching and its published ceiling."""

    def test_is_keyless_and_declares_its_ceiling(self) -> None:
        source = MusicBrainzGenreSource(settings=_settings())
        assert source.requires_key is False
        assert source.available() is True
        assert source.min_interval_seconds == 1.0
        assert "1 request/second" in source.terms

    def test_lookup_merges_curated_genres_before_tags(self) -> None:
        calls: list[str] = []
        source = MusicBrainzGenreSource(
            settings=_settings(), http_client=_two_step_client(calls)
        )
        lookup = source.lookup("Radiohead")
        assert lookup.status == "found"
        assert lookup.found is True
        assert lookup.genres == ("alternative rock", "art rock", "shoegaze")
        assert lookup.artist_key == "radiohead"
        assert len(calls) == 2
        assert "/ws/2/artist?" in calls[0]
        assert "inc=genres" in calls[1] and "tags" in calls[1]

    def test_sends_its_descriptive_user_agent(self) -> None:
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.headers.get("User-Agent", ""))
            if "/artist/" in request.url.path:
                return httpx.Response(200, json=_DETAIL)
            return httpx.Response(200, json=_SEARCH)

        source = MusicBrainzGenreSource(
            settings=_settings(musicbrainz_user_agent="probe/2.0 ( test )"),
            http_client=_client(handler),
        )
        source.lookup("Radiohead")
        assert seen == ["probe/2.0 ( test )", "probe/2.0 ( test )"]

    def test_exact_name_wins_over_a_higher_ranked_namesake(self) -> None:
        search = {
            "artists": [
                {"id": "mbid-tribute", "name": "Radiohead Tribute", "score": 100},
                {"id": "mbid-real", "name": "radiohead", "score": 80},
            ]
        }
        assert best_artist_match(search["artists"], "Radiohead")["id"] == "mbid-real"

    def test_a_low_scoring_namesake_is_not_used(self) -> None:
        calls: list[str] = []
        search = {"artists": [{"id": "mbid-x", "name": "Somebody Else", "score": 40}]}
        source = MusicBrainzGenreSource(
            settings=_settings(), http_client=_two_step_client(calls, search=search)
        )
        lookup = source.lookup("Obscure Artist")
        assert lookup.status == "empty"
        assert lookup.found is False
        assert len(calls) == 1, "a rejected match must not spend the detail request"

    def test_no_candidate_is_an_empty_answer_not_an_error(self) -> None:
        calls: list[str] = []
        source = MusicBrainzGenreSource(
            settings=_settings(),
            http_client=_two_step_client(calls, search={"artists": []}),
        )
        assert source.lookup("Nobody Here") == source.lookup("Nobody Here")
        assert source.lookup("Nobody Here").status == "empty"

    def test_retry_after_is_honoured_then_the_call_retried(self) -> None:
        slept: list[float] = []
        calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(str(request.url))
            if len(calls) == 1:
                return httpx.Response(503, headers={"Retry-After": "4"})
            if "/artist/" in request.url.path:
                return httpx.Response(200, json=_DETAIL)
            return httpx.Response(200, json=_SEARCH)

        source = MusicBrainzGenreSource(
            settings=_settings(), http_client=_client(handler), sleeper=slept.append
        )
        lookup = source.lookup("Radiohead")
        assert lookup.found is True
        assert slept == [4.0]
        assert len(calls) == 3, "the rate-limited request is retried once, then detail"

    def test_retry_after_is_capped(self) -> None:
        slept: list[float] = []
        calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(str(request.url))
            if len(calls) == 1:
                return httpx.Response(429, headers={"Retry-After": "9999"})
            return httpx.Response(
                200, json=_DETAIL if "/artist/" in request.url.path else _SEARCH
            )

        source = MusicBrainzGenreSource(
            settings=_settings(), http_client=_client(handler), sleeper=slept.append
        )
        source.lookup("Radiohead")
        assert slept == [30.0]

    def test_a_second_rate_limit_raises_instead_of_looping(self) -> None:
        slept: list[float] = []

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503, headers={"Retry-After": "1"})

        source = MusicBrainzGenreSource(
            settings=_settings(), http_client=_client(handler), sleeper=slept.append
        )
        with pytest.raises(GenreSourceError, match="503"):
            source.lookup("Radiohead")
        assert slept == [1.0], "one retry, then give up rather than hammer the API"

    def test_a_4xx_names_the_status_and_the_url(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(400, text="bad query")

        source = MusicBrainzGenreSource(
            settings=_settings(), http_client=_client(handler)
        )
        with pytest.raises(GenreSourceError, match="400"):
            source.lookup("Radiohead")


class TestKeyedSources:
    """Last.fm and Discogs are implemented but gated on a credential."""

    def test_lastfm_without_a_key_refuses_instead_of_answering_empty(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
            raise AssertionError("an unavailable source must not call the network")

        source = LastFmGenreSource(
            settings=_settings(lastfm_api_key=""), http_client=_client(handler)
        )
        assert source.available() is False
        with pytest.raises(GenreSourceUnavailable, match="LASTFM_API_KEY"):
            source.lookup("Radiohead")

    def test_lastfm_parses_toptags_with_a_key(self) -> None:
        payload = {
            "toptags": {
                "tag": [
                    {"name": "rock", "count": "10"},
                    {"name": "electronic", "count": "90"},
                ]
            }
        }
        source = LastFmGenreSource(
            settings=_settings(lastfm_api_key="k"),
            http_client=_client(lambda request: httpx.Response(200, json=payload)),
        )
        assert source.available() is True
        lookup = source.lookup("Radiohead")
        assert lookup.genres == ("electronic", "rock")
        assert lookup.status == "found"

    def test_discogs_without_a_token_refuses(self) -> None:
        source = DiscogsGenreSource(settings=_settings(discogs_token=""))
        assert source.available() is False
        with pytest.raises(GenreSourceUnavailable, match="DISCOGS_TOKEN"):
            source.lookup("Radiohead")

    def test_discogs_merges_genre_and_style_with_a_token(self) -> None:
        payload = {"results": [{"genre": ["Electronic"], "style": ["House", "Techno"]}]}
        source = DiscogsGenreSource(
            settings=_settings(discogs_token="t"),
            http_client=_client(lambda request: httpx.Response(200, json=payload)),
        )
        lookup = source.lookup("Some Producer")
        assert lookup.genres == ("electronic", "house", "techno")
        assert lookup.source == "discogs"


class TestFactory:
    def test_every_source_has_a_distinct_provenance_label(self) -> None:
        labels = [cls.name for cls in SOURCES.values()]
        assert sorted(labels) == ["discogs", "lastfm", "musicbrainz"]
        assert all(
            isinstance(cls, type) and issubclass(cls, BaseGenreSource)
            for cls in SOURCES.values()
        )

    @pytest.mark.parametrize("value", ["off", "OFF", "none", "disabled", "", "0"])
    def test_disabled_values_build_no_source(self, value: str) -> None:
        assert configured_source(settings=_settings(second_genre_source=value)) is None
        with pytest.raises(GenreSourceUnavailable):
            build_genre_source(value)

    def test_an_unknown_name_is_refused(self) -> None:
        with pytest.raises(GenreSourceUnavailable, match="unknown second genre source"):
            build_genre_source("spotify")

    def test_musicbrainz_is_the_configured_source_when_named(self) -> None:
        source = configured_source(
            settings=_settings(second_genre_source="musicbrainz")
        )
        assert isinstance(source, MusicBrainzGenreSource)
        assert source.available() is True

    def test_default_settings_run_no_second_source(self) -> None:
        assert Settings().second_genre_source == "off"
        assert configured_source(settings=Settings()) is None
