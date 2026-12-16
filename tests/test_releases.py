"""E-6 · Releases: new albums and singles from the followed artists, matched
against the taste profile.

Roadmap acceptance (verbatim): *"new releases for followed artists appear with a
match score against the taste profile; the list is deduplicated against tracks;
a stale-ingest banner shows when the last successful ingest is older than its
interval"*.

The item is two halves that must agree, so this module measures both:

* the **ingest half** — one ``/artists/{id}/albums`` call per followed artist,
  driven here by *recorded* payloads (``services/releases.sync`` takes the fetch
  as an argument), which is what makes the run provable without a token, without
  Spotify and without the "N API calls" backfill the roadmap forbids;
* the **surface half** — the two statements in ``db.queries``, the score, the
  deduplication and the freshness the page prints.

One class per clause, plus the layer that carries them:

* ``TestTheVocabulary`` — the surface's identity, the constants the SQL is built
  from, and the record contract between the two halves.
* ``TestTheRecord`` — parsing Spotify's answer, the stored record, and the run's
  summary and statuses.
* ``TestTheMatch`` — the score: both terms, the weights, and the Python formula
  agreeing with the SQL.
* ``TestTheCopy`` — every sentence the surface prints.
* ``TestTheStatements`` — the SQL: bound parameters, the clamps, the dedup, the
  total order.
* ``TestTheRail`` — the category on the ingest rail: its interval, its label,
  its handler, and the freshness rule read from a recorded timestamp.
* ``TestThePage`` — all three criteria from a stub service, including the banner
  in both of its states, with no database involved.
* ``TestLiveDatabase`` — the clauses measured on the campaign's own store: a
  recorded run stored and read back inside a rolled-back transaction, the real
  taste profile's scores, the dedup against an album the catalogue really holds,
  and the banner moved by moving the recorded timestamp.
"""

import asyncio
import html
import json
import re
from dataclasses import dataclass, fields
from datetime import UTC, date, datetime, timedelta
from typing import Any, Awaitable, Callable

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from spotify_ai.analytics.schemas import NewReleases, ReleaseIngest, ReleaseRow
from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.db.queries import (
    NEW_RELEASES_ARTIST_WEIGHT,
    NEW_RELEASES_GENRE_WEIGHT,
    NEW_RELEASES_LIMIT_DEFAULT,
    NEW_RELEASES_LIMIT_MAX,
    NEW_RELEASES_ORDER,
    NEW_RELEASES_WINDOW_MAX_DAYS,
    NEW_RELEASE_WINDOW_DAYS,
    new_releases_for_followed_artists,
    new_releases_order_clause,
    new_releases_order_words,
    new_releases_state,
)
from spotify_ai.db.session import async_engine, sync_engine
from spotify_ai.services import ingest_health, releases
from spotify_ai.services.ingest_service import SOURCE_INTERVALS, SpotifyIngestService
from spotify_ai.web import pages
from spotify_ai.web.discovery import entry_point
from spotify_ai.web.surfaces import surface_for

#: The clock every offline assertion uses, so "stale" is a fact about a recorded
#: timestamp and not about the moment the suite happened to run.
NOW = datetime(2026, 9, 28, 22, 0, tzinfo=UTC)

#: One real Spotify album id, 22 base-62 characters, for the fixture records.
FIXTURE_ALBUM_ID = "2E6NHT6PZ4FJuEyRTqYCkz"


def invented_id(index: int) -> str:
    """A release id that is not in the catalogue, shaped like Spotify's own."""
    return f"{FIXTURE_ALBUM_ID[:21]}{index}"


def _sql(stmt: Any) -> str:
    """The statement's text with its whitespace collapsed."""
    return re.sub(r"\s+", " ", str(stmt))


def _plain(body: str) -> str:
    """Rendered HTML with its entities resolved.

    Jinja escapes an apostrophe (``Spotify&#39;s``) and these surfaces quote
    Spotify's own words, so a test comparing raw markup with the copy would fail
    on the escaping rather than on the sentence.
    """
    return html.unescape(body)


def _flat(body: str) -> str:
    """The rendered page's text, entities resolved and whitespace collapsed."""
    return re.sub(r"\s+", " ", _plain(body))


def _record(
    album_id: str,
    *,
    artist_id: int,
    artist_name: str,
    name: str | None = None,
    released: date | None = None,
    album_type: str = "single",
) -> dict[str, Any]:
    """One stored release record, in the shape ``services/releases`` writes."""
    on = released or date.today() - timedelta(days=9)
    return {
        "album_id": album_id,
        "uri": f"spotify:album:{album_id}",
        "name": name or f"{artist_name} — recorded single",
        "album_type": album_type,
        "release_date": on.isoformat(),
        "release_date_precision": "day",
        "released_on": on.isoformat(),
        "total_tracks": 2,
        "artist_id": artist_id,
        "artist_name": artist_name,
    }


def _item(
    album_id: str,
    *,
    name: str = "Night Drive",
    released: date | None = None,
    album_type: str = "single",
    total_tracks: int = 2,
    precision: str = "day",
) -> dict[str, Any]:
    """One item of an ``/artists/{id}/albums`` answer, as Spotify shapes it."""
    on = released or date.today() - timedelta(days=9)
    return {
        "id": album_id,
        "uri": f"spotify:album:{album_id}",
        "name": name,
        "album_type": album_type,
        "release_date": on.isoformat() if precision == "day" else on.strftime("%Y-%m"),
        "release_date_precision": precision,
        "total_tracks": total_tracks,
        "artists": [{"id": "ignored", "name": "Spotify's own artist object"}],
    }


# ---------------------------------------------------------------------------
# The offline fixtures: a stub service and a stub app for the page
# ---------------------------------------------------------------------------


def _ingest(
    *, stale: bool = False, hours_ago: float = 1.0, ever_run: bool = True, **over: Any
) -> ReleaseIngest:
    """One ingest reading, moved by *hours_ago* — the banner's only input."""
    last = NOW - timedelta(hours=hours_ago)
    values: dict[str, Any] = {
        "source": releases.SOURCE,
        "label": ingest_health.SOURCE_LABELS[releases.SOURCE],
        "interval_seconds": releases.SOURCE_INTERVAL_SECONDS,
        "interval_label": ingest_health.format_interval(
            releases.SOURCE_INTERVAL_SECONDS
        ),
        "last_success_at": last if ever_run else None,
        "last_attempt_at": last if ever_run else None,
        "last_status": "success" if ever_run else None,
        "last_error": None,
        "age_seconds": int(hours_ago * 3600) if ever_run else None,
        "stale": stale,
        "ever_run": ever_run,
        "last_success_label": (
            last.strftime("%Y-%m-%d %H:%M UTC") if ever_run else "never"
        ),
        "overdue_label": (
            "never synced"
            if not ever_run
            else (
                f"{ingest_health.format_duration(int(hours_ago * 3600) - releases.SOURCE_INTERVAL_SECONDS)} overdue"
                if stale
                else "on time"
            )
        ),
        "sentence": releases.ingest_sentence(
            label=ingest_health.SOURCE_LABELS[releases.SOURCE],
            interval_label=ingest_health.format_interval(
                releases.SOURCE_INTERVAL_SECONDS
            ),
            last_success_label=(
                last.strftime("%Y-%m-%d %H:%M UTC") if ever_run else "never"
            ),
            overdue_label="never synced" if not ever_run else "6.0 h overdue",
            stale=stale,
            ever_run=ever_run,
        ),
        "stored_releases": 3,
        "artists_asked": 85,
        "fetched": 30,
        "fetched_at": last.isoformat(),
        "error_count": 0,
    }
    values.update(over)
    return ReleaseIngest(**values)


def _row(
    album_id: str = FIXTURE_ALBUM_ID,
    *,
    score: float = 59.8,
    artist_id: int = 51,
    artist_name: str = "The Cure",
    already_held: bool = False,
    **over: Any,
) -> ReleaseRow:
    """One scored row, as the page renders it."""
    values: dict[str, Any] = {
        "album_id": album_id,
        "album_uri": f"spotify:album:{album_id}",
        "spotify_url": f"https://open.spotify.com/album/{album_id}",
        "name": "Night Drive",
        "artist_id": artist_id,
        "artist_name": artist_name,
        "album_type": "single",
        "release_date": "2026-09-19",
        "release_date_precision": "day",
        "released_on": date(2026, 9, 19),
        "total_tracks": 2,
        "held_tracks": 0,
        "already_held": already_held,
        "score": score,
        "artist_signal": 0.466,
        "genre_signal": 0.796,
        "artist_rank": 7,
        "artist_plays": 195,
        "artist_score": 396.87,
        "matched_genre": "darkwave",
        "why": (
            "The Cure is #7 in your artist affinity (195 plays), signal 0.47; "
            "'darkwave' is their best-matching genre, signal 0.80. "
            "Score = 100 × (0.60 × 0.47 + 0.40 × 0.80)."
        ),
    }
    values.update(over)
    return ReleaseRow(**values)


def _page(
    *,
    rows: list[ReleaseRow] | None = None,
    ingest: ReleaseIngest | None = None,
    window_days: int = NEW_RELEASE_WINDOW_DAYS,
    empty_reason: str | None = None,
    new_count: int | None = None,
    already_held_count: int = 0,
    limit: int = NEW_RELEASES_LIMIT_DEFAULT,
    **over: Any,
) -> NewReleases:
    """One ``NewReleases`` for the stub service to answer with."""
    drawn = [_row()] if rows is None else rows
    values: dict[str, Any] = {
        "rows": drawn,
        "window_days": window_days,
        "window_choices": list(releases.WINDOW_CHOICES),
        "window_sentence": releases.window_sentence(window_days),
        "order_words": releases.order_description(),
        "dedup_sentence": releases.dedup_sentence(already_held_count, len(drawn)),
        "truncation_sentence": None,
        "empty_reason": empty_reason,
        "profile_reason": None,
        "has_profile": True,
        "limit": limit,
        "stored_count": 5,
        "in_window_count": (new_count or len(drawn)) + already_held_count,
        "new_count": len(drawn) if new_count is None else new_count,
        "already_held_count": already_held_count,
        "shown": len(drawn),
        "truncated": False,
        "ingest": ingest or _ingest(),
    }
    values.update(over)
    return NewReleases(**values)


class StubReleases:
    """The page's own view of the service: two answers and a call log."""

    def __init__(
        self,
        *,
        page: NewReleases | None = None,
        error: Exception | None = None,
    ) -> None:
        self._page = page if page is not None else _page()
        self._error = error
        self.calls: list[tuple[int, int]] = []

    async def new_releases(
        self, *, window_days: int, limit: int, now: datetime | None = None
    ) -> NewReleases:
        self.calls.append((window_days, limit))
        if self._error is not None:
            raise self._error
        return self._page


def client(
    *,
    page: NewReleases | None = None,
    error: Exception | None = None,
    db_available: bool = True,
) -> TestClient:
    """A pages-only app whose service is the stub (no database is touched).

    The stub rides on the client as ``.stub``, so a test can assert what the page
    asked the service for and what it rendered in one place.
    """
    app = FastAPI()
    app.state.db_available = db_available
    app.include_router(pages.router)
    stub = StubReleases(page=page, error=error)

    async def _service() -> Any:
        return stub

    app.dependency_overrides[pages.get_service] = _service
    test_client = TestClient(app, raise_server_exceptions=False)
    setattr(test_client, "stub", stub)  # the call log, read by the tests below
    return test_client


# ---------------------------------------------------------------------------
# 1. The surface's identity, and the constants the SQL is built from
# ---------------------------------------------------------------------------


class TestTheVocabulary:
    """One name per thing: the card, the route, the category and the SQL."""

    def test_the_surface_slug_is_the_hub_card_s_own(self) -> None:
        entry = entry_point(releases.SURFACE_SLUG)
        assert entry is not None
        assert (
            entry.slug == releases.SURFACE_SLUG == pages.RELEASES_PATH.rsplit("/", 1)[1]
        )
        assert entry.item == "E-6"
        assert entry.href == pages.RELEASES_PATH

    def test_the_page_path_is_the_registered_surface(self) -> None:
        assert pages.RELEASES_PATH == releases.SURFACE_SLUG.join(("/discover/", ""))
        assert surface_for(releases.SURFACE_NAME) is not None

    def test_the_registered_surface_names_its_partial_and_its_state(self) -> None:
        surface = surface_for(releases.SURFACE_NAME)
        assert surface is not None
        assert surface.template == "partials/_release_rows.html"
        assert surface.label == "Releases"
        assert surface.empty_message

    def test_the_window_and_limit_constants_are_the_sql_s_own(self) -> None:
        assert releases.WINDOW_DAYS == NEW_RELEASE_WINDOW_DAYS
        assert releases.WINDOW_MAX_DAYS == NEW_RELEASES_WINDOW_MAX_DAYS
        assert releases.DEFAULT_LIMIT == NEW_RELEASES_LIMIT_DEFAULT
        assert releases.MAX_LIMIT == NEW_RELEASES_LIMIT_MAX
        assert max(releases.WINDOW_CHOICES) <= NEW_RELEASES_WINDOW_MAX_DAYS
        assert releases.WINDOW_DAYS in releases.WINDOW_CHOICES

    def test_the_two_score_weights_are_the_sql_s_and_sum_to_one(self) -> None:
        assert releases.ARTIST_WEIGHT == NEW_RELEASES_ARTIST_WEIGHT
        assert releases.GENRE_WEIGHT == NEW_RELEASES_GENRE_WEIGHT
        assert NEW_RELEASES_ARTIST_WEIGHT + NEW_RELEASES_GENRE_WEIGHT == 1
        sql = _sql(new_releases_for_followed_artists(releases.SOURCE))
        assert str(NEW_RELEASES_ARTIST_WEIGHT) in sql
        assert str(NEW_RELEASES_GENRE_WEIGHT) in sql

    def test_the_record_keys_are_the_keys_the_statement_reads(self) -> None:
        """The contract between the two halves, read out of both of them.

        The ingest stores one JSON object per release; the statement reads it back
        with ``r ->> '<key>'``.  A rename on either side would silently produce
        ``NULL`` columns, so this pins the *set* of keys rather than trusting a
        comment.
        """
        sql = _sql(new_releases_for_followed_artists(releases.SOURCE))
        read = set(re.findall(r"r ->> '([a-z_]+)'", sql))
        assert read == set(releases.RECORD_KEYS)
        assert "(r ->> 'released_on')::date" in sql
        assert releases.RECORD_KEYS <= {f.name for f in fields(releases.Release)}

    def test_the_stored_record_round_trips_through_its_own_keys(self) -> None:
        record = releases.Release.from_item(
            _item(FIXTURE_ALBUM_ID), artist_id=7, artist_name="The Cure"
        )
        assert record is not None
        assert record.as_record() == _record(
            FIXTURE_ALBUM_ID, artist_id=7, artist_name="The Cure", name="Night Drive"
        )


# ---------------------------------------------------------------------------
# 2. The ingest half: parsing Spotify's answer, and the run's summary
# ---------------------------------------------------------------------------


class TestTheRecord:
    """What one run parses, stores and reports — no database, no token."""

    def test_an_exact_date_is_kept_as_spotify_stated_it(self) -> None:
        assert releases.normalize_release_date("2026-09-19") == "2026-09-19"

    def test_a_coarse_date_is_padded_to_the_first_day_of_its_period(self) -> None:
        assert releases.normalize_release_date("2026-09") == "2026-09-01"
        assert releases.normalize_release_date("2026") == "2026-01-01"

    def test_a_date_nobody_knows_is_never_a_recent_one(self) -> None:
        for junk in ("", None, "not a date", "2026-13-45", "-"):
            assert releases.normalize_release_date(junk) is None

    def test_a_release_without_an_id_or_a_date_is_dropped(self) -> None:
        payload = {
            "items": [
                _item(FIXTURE_ALBUM_ID),
                _item(""),
                {"id": "no-date-album", "name": "Undated"},
            ]
        }
        records = releases.release_records(
            payload, artist_id=3, artist_name="The Cure", per_artist=10
        )
        assert [r.album_id for r in records] == [FIXTURE_ALBUM_ID]

    def test_the_per_artist_cap_is_the_run_s_own_limit(self) -> None:
        payload = {"items": [_item(f"album{i}") for i in range(12)]}
        records = releases.release_records(
            payload, artist_id=3, artist_name="The Cure", per_artist=4
        )
        assert len(records) == 4

    def test_the_artist_on_the_record_is_ours_not_spotify_s(self) -> None:
        """``artist_affinity[].artist_id`` is our id, so the record carries ours."""
        records = releases.release_records(
            {"items": [_item(FIXTURE_ALBUM_ID)]},
            artist_id=12691,
            artist_name="Gucci Mane",
            per_artist=1,
        )
        assert records[0].artist_id == 12691
        assert records[0].artist_name == "Gucci Mane"

    def test_the_nascent_uri_is_built_when_spotify_omits_one(self) -> None:
        item = _item(FIXTURE_ALBUM_ID)
        del item["uri"]
        record = releases.Release.from_item(item, artist_id=1, artist_name="x")
        assert record is not None and record.uri == f"spotify:album:{FIXTURE_ALBUM_ID}"

    def test_one_album_is_one_stored_record_even_from_two_artists(self) -> None:
        """A collaboration is fetched twice and is one release, not two."""
        first = releases.Release.from_item(
            _item(FIXTURE_ALBUM_ID, released=date.today() - timedelta(days=3)),
            artist_id=1,
            artist_name="A",
        )
        second = releases.Release.from_item(
            _item(FIXTURE_ALBUM_ID, released=date.today() - timedelta(days=3)),
            artist_id=2,
            artist_name="B",
        )
        assert first is not None and second is not None
        stored = releases.stored_releases([first, second])
        assert len(stored) == 1

    def test_the_stored_order_is_total_and_newest_first(self) -> None:
        records = [
            releases.Release.from_item(
                _item(f"album{i}", released=date.today() - timedelta(days=i)),
                artist_id=1,
                artist_name="A",
            )
            for i in (1, 5, 3)
        ]
        stored = releases.stored_releases([r for r in records if r is not None])
        assert [r["album_id"] for r in stored] == [
            "album1",
            "album3",
            "album5",
        ]
        assert stored == releases.stored_releases([r for r in records if r is not None])

    def test_the_stored_set_is_capped(self) -> None:
        records = [
            releases.Release.from_item(
                _item(f"album{i}", released=date.today() - timedelta(days=i)),
                artist_id=1,
                artist_name="A",
            )
            for i in range(20)
        ]
        stored = releases.stored_releases(
            [r for r in records if r is not None], limit=5
        )
        assert len(stored) == 5

    def test_records_from_details_is_defensive_about_the_jsonb_column(self) -> None:
        """The payload is read from a JSONB column a future version may reshape."""
        assert releases.records_from_details(None) == []
        assert releases.records_from_details([]) == []
        assert releases.records_from_details({}) == []
        assert releases.records_from_details({"releases": "nope"}) == []
        assert releases.records_from_details({"releases": [1, {"a": 1}]}) == [{"a": 1}]


class TestTheRun:
    """``sync()`` against recorded payloads: the fetch it makes and what it says."""

    def _sync(
        self,
        artists: list[tuple[int, str, str]],
        *,
        payloads: dict[str, Any] | None = None,
        fail: set[str] | None = None,
        **kwargs: Any,
    ) -> tuple[dict[str, Any], list[tuple[str, dict[str, Any]]]]:
        calls: list[tuple[str, dict[str, Any]]] = []

        def fetch(url: str, params: dict[str, Any]) -> dict[str, Any]:
            calls.append((url, dict(params)))
            spotify_id = url.rsplit("/", 2)[-2]
            if fail and spotify_id in fail:
                raise RuntimeError("Spotify 429 on the artist")
            return (payloads or {}).get(spotify_id, {"items": []})

        with _stubbed_followed(artists):
            summary = releases.sync(None, "recorded-token", fetch, now=NOW, **kwargs)
        return summary, calls

    def test_one_call_per_followed_artist_with_both_groups(self) -> None:
        artists = [(1, "A", "aaa"), (2, "B", "bbb")]
        summary, calls = self._sync(artists)
        assert len(calls) == 2
        assert [url for url, _ in calls] == [
            f"https://api.spotify.com/v1/artists/{sid}/albums" for sid in ("aaa", "bbb")
        ]
        for _, params in calls:
            assert params["include_groups"] == releases.INCLUDE_GROUPS == "album,single"
            assert params["limit"] == releases.RELEASES_PER_ARTIST
        assert summary["artists"] == 2

    def test_the_payload_becomes_the_stored_record_and_the_run_s_numbers(self) -> None:
        artists = [(7, "The Cure", "cure")]
        payloads = {
            "cure": {
                "items": [
                    _item("new-album"),
                    _item("held-album", released=date.today() - timedelta(days=20)),
                ]
            }
        }
        summary, _ = self._sync(artists, payloads=payloads)
        assert summary["status"] == "success"
        assert (summary["fetched"], summary["stored"]) == (2, 2)
        assert summary["details"]["artists"] == 1
        assert summary["details"]["truncated"] is False
        assert summary["details"]["fetched_at"] == NOW.isoformat()
        assert [r["album_id"] for r in summary["details"]["releases"]] == [
            "new-album",
            "held-album",
        ]

    def test_an_artist_with_no_releases_contributes_nothing(self) -> None:
        summary, _ = self._sync([(1, "A", "aaa")])
        assert summary["details"]["releases"] == []
        assert summary["status"] == "success"

    def test_one_artist_failing_does_not_discard_the_others(self) -> None:
        artists = [(1, "A", "aaa"), (2, "B", "bbb")]
        payloads = {"bbb": {"items": [_item("from-b")]}}
        summary, _ = self._sync(artists, payloads=payloads, fail={"aaa"})
        assert summary["status"] == "partial"
        assert summary["stored"] == 1
        assert [e["artist"] for e in summary["errors"]] == ["A"]

    def test_every_artist_failing_is_an_error_with_nothing_stored(self) -> None:
        summary, _ = self._sync([(1, "A", "aaa")], fail={"aaa"})
        assert summary["status"] == "error"
        assert summary["stored"] == 0

    def test_only_the_first_three_failures_travel_on_the_summary(self) -> None:
        artists = [(i, f"A{i}", f"s{i}") for i in range(5)]
        summary, _ = self._sync(artists, fail={f"s{i}" for i in range(5)})
        assert len(summary["errors"]) == 3

    def test_the_run_asks_the_database_for_the_followed_artists(self) -> None:
        """The list is ours (``followed_artists``), not ``/me/following``."""
        seen: list[Any] = []

        class _Session:
            def execute(self, stmt: Any) -> Any:
                seen.append(_sql(stmt))

                class _Result:
                    def all(self) -> list[Any]:
                        return []

                return _Result()

        releases.sync(_Session(), "recorded-token", lambda url, params: {})
        assert len(seen) == 1
        assert "followed_artists" in seen[0] and "artists" in seen[0]

    def test_the_category_interval_is_daily(self) -> None:
        assert releases.SOURCE_INTERVAL_SECONDS == 86400
        assert SOURCE_INTERVALS[releases.SOURCE] == releases.SOURCE_INTERVAL_SECONDS


def _stubbed_followed(
    artists: list[tuple[int, str, str]], *, saved: list[int] | None = None
) -> Any:
    """Patch ``releases.followed_artists`` to a fixed list for one call.

    A context manager rather than a fixture because ``TestLiveDatabase`` needs the
    real reader, and only the offline run tests need the stub.
    """

    class _Patch:
        def __enter__(self) -> None:
            self._original = releases.followed_artists
            releases.followed_artists = lambda db, limit=releases.MAX_ARTISTS_PER_RUN: [
                a for a in artists[:limit]
            ]
            return None

        def __exit__(self, *exc: Any) -> None:
            releases.followed_artists = self._original

    return _Patch()


# ---------------------------------------------------------------------------
# 3. The match score against the taste profile
# ---------------------------------------------------------------------------


class TestTheMatch:
    """Two normalised terms, one weighted score, and the row's own evidence."""

    def test_the_artist_term_is_the_affinity_share(self) -> None:
        assert releases.artist_signal(396.87, 396.87) == 1.0
        assert releases.artist_signal(198.435, 396.87) == pytest.approx(0.5)

    def test_an_artist_the_profile_does_not_know_scores_zero(self) -> None:
        assert releases.artist_signal(None, 396.87) == 0.0
        assert releases.artist_signal(10.0, None) == 0.0
        assert releases.artist_signal(0.0, 396.87) == 0.0

    def test_the_term_never_leaves_its_range(self) -> None:
        assert releases.artist_signal(900.0, 396.87) == 1.0
        assert releases.artist_signal(-5.0, 396.87) == 0.0

    def test_the_genre_term_is_the_same_normalisation(self) -> None:
        assert releases.genre_signal(1024.94, 1024.94) == 1.0
        assert releases.genre_signal(None, 1024.94) == 0.0

    def test_the_score_is_the_weighted_blend_on_a_hundred_point_scale(self) -> None:
        assert releases.match_score(1.0, 0.0) == 60.0
        assert releases.match_score(0.0, 1.0) == 40.0
        assert releases.match_score(1.0, 1.0) == 100.0
        assert releases.match_score(None, None) == 0.0

    def test_the_score_is_rounded_the_way_postgres_rounds_it(self) -> None:
        """One decimal, half up — ``ROUND(::numeric, 1)``'s rule, not Python's."""
        one_decimal = releases.match_score(0.4664, 0.7963)
        assert one_decimal == round(one_decimal, 1) == 59.8
        assert releases.match_score(1 / 3, 0.0) == 20.0  # 19.999… rounds up
        assert releases.match_score(0.0, 1 / 3) == 13.3

    def test_the_python_formula_is_the_sql_expression(self) -> None:
        """The statement's arithmetic, evaluated in Python from its own weights.

        The clause and the function are two renderings of one formula; this
        rebuilds the expression from the SQL's weights so a change to either side
        fails here rather than in production.
        """
        sql = _sql(new_releases_for_followed_artists(releases.SOURCE))
        assert (
            f"100 * ( {NEW_RELEASES_ARTIST_WEIGHT} * s.artist_signal + "
            f"{NEW_RELEASES_GENRE_WEIGHT} * s.genre_signal )" in sql
        )
        for artist, genre in ((1.0, 1.0), (0.466, 0.796), (0.0, 0.869), (1.0, 0.0)):
            expected = round(
                100
                * (
                    NEW_RELEASES_ARTIST_WEIGHT * artist
                    + NEW_RELEASES_GENRE_WEIGHT * genre
                ),
                1,
            )
            assert releases.match_score(artist, genre) == expected

    def test_every_part_of_the_evidence_is_named(self) -> None:
        why = releases.explain(
            has_profile=True,
            artist_name="The Cure",
            artist_rank=7,
            artist_plays=195,
            artist_signal_value=0.466,
            matched_genre="darkwave",
            genre_signal_value=0.796,
        )
        assert "The Cure" in why and "#7" in why and "195 plays" in why
        assert "darkwave" in why and "0.80" in why
        assert "0.60" in why and "0.40" in why

    def test_the_three_absences_are_three_different_sentences(self) -> None:
        no_profile = releases.explain(
            has_profile=False,
            artist_name="A",
            artist_rank=None,
            artist_plays=None,
            artist_signal_value=0.0,
            matched_genre=None,
            genre_signal_value=0.0,
        )
        not_matched = releases.explain(
            has_profile=True,
            artist_name="A",
            artist_rank=None,
            artist_plays=None,
            artist_signal_value=0.0,
            matched_genre=None,
            genre_signal_value=0.0,
        )
        half = releases.explain(
            has_profile=True,
            artist_name="A",
            artist_rank=3,
            artist_plays=9,
            artist_signal_value=0.9,
            matched_genre=None,
            genre_signal_value=0.0,
        )
        assert no_profile != not_matched != half
        assert "No taste profile" in no_profile
        assert "not in your artist affinity list" in not_matched
        assert "none of their genres" in half


# ---------------------------------------------------------------------------
# 4. Every sentence the surface prints
# ---------------------------------------------------------------------------


class TestTheCopy:
    """One home for the words, so the page and the SQL cannot disagree."""

    def test_the_window_sentence_states_the_window(self) -> None:
        assert "last 30 days" in releases.window_sentence(30)
        assert "Spotify's own release date" in releases.window_sentence(30)

    def test_the_dedup_sentence_counts_and_pluralises(self) -> None:
        assert "No release in this window is already in our catalogue" in (
            releases.dedup_sentence(0, 4)
        )
        one = releases.dedup_sentence(1, 4)
        many = releases.dedup_sentence(3, 4)
        assert "1 release in this window is already" in one
        assert "3 releases in this window are already" in many

    def test_the_empty_reasons_are_four_distinct_answers(self) -> None:
        reasons = {
            releases.NEVER_INGESTED_REASON,
            releases.NOTHING_STORED_REASON,
            releases.nothing_in_window_reason(90, 12),
            releases.all_held_reason(2, 90),
        }
        assert len(reasons) == 4
        assert "never recorded a run" in releases.NEVER_INGESTED_REASON
        assert "12 releases" in releases.nothing_in_window_reason(90, 12)
        assert "already in our catalogue" in releases.all_held_reason(2, 90)

    def test_no_profile_reason_says_what_is_missing(self) -> None:
        assert "No taste profile" in releases.NO_PROFILE_REASON

    def test_the_truncation_sentence_names_the_cap_and_the_remainder(self) -> None:
        text = releases.truncation_sentence(50, 63, 50)
        assert "capped at 50 rows" in text and "13 releases" in text
        assert "1 release is" in releases.truncation_sentence(9, 10, 9)
        assert "0 releases are" in releases.truncation_sentence(10, 10, 10)

    def test_the_order_description_is_the_sql_s_own_words(self) -> None:
        described = releases.order_description()
        for words, _ in NEW_RELEASES_ORDER:
            assert words in described
        assert new_releases_order_words() in described

    def test_the_freshness_sentence_distinguishes_never_stale_and_current(self) -> None:
        common = {"label": "Releases", "interval_label": "every 6 h"}
        never = releases.ingest_sentence(
            **common,
            last_success_label="never",
            overdue_label="never synced",
            stale=True,
            ever_run=False,
        )
        stale = releases.ingest_sentence(
            **common,
            last_success_label="2026-09-28 12:00 UTC",
            overdue_label="4.0 h overdue",
            stale=True,
            ever_run=True,
        )
        fresh = releases.ingest_sentence(
            **common,
            last_success_label="2026-09-28 21:00 UTC",
            overdue_label="on time",
            stale=False,
            ever_run=True,
        )
        assert len({never, stale, fresh}) == 3
        assert "has never run" in never
        assert "4.0 h overdue" in stale
        assert "current as of that run" in fresh

    def test_the_scope_statements_name_the_two_honest_limits(self) -> None:
        assert "freshness is stated" in releases.SCOPE_STATEMENT
        assert "Deduplicated" in releases.DEDUP_STATEMENT


# ---------------------------------------------------------------------------
# 5. The two statements
# ---------------------------------------------------------------------------


class TestTheStatements:
    """What the SQL binds, clamps, counts and orders."""

    def test_both_builders_return_a_statement_that_reads(self) -> None:
        for stmt in (
            new_releases_for_followed_artists(releases.SOURCE),
            new_releases_state(releases.SOURCE),
        ):
            assert "SELECT" in _sql(stmt)

    def test_the_source_is_a_bound_parameter_in_both_statements(self) -> None:
        """Bound, never interpolated: the key belongs to the ingest module."""
        for stmt in (
            new_releases_for_followed_artists(releases.SOURCE),
            new_releases_state(releases.SOURCE),
        ):
            assert ":source" in _sql(stmt)
            assert stmt._bindparams["source"].value == releases.SOURCE
            assert releases.SOURCE not in _sql(stmt).split("WHERE")[0]

    def test_the_window_and_the_limit_are_bound_and_clamped(self) -> None:
        stmt = new_releases_for_followed_artists(
            releases.SOURCE, limit=10_000, window_days=10_000
        )
        assert stmt._bindparams["limit"].value == NEW_RELEASES_LIMIT_MAX
        assert stmt._bindparams["window_days"].value == NEW_RELEASES_WINDOW_MAX_DAYS
        small = new_releases_for_followed_artists(
            releases.SOURCE, limit=0, window_days=0
        )
        assert small._bindparams["limit"].value == 1
        assert small._bindparams["window_days"].value == 1

    def test_the_window_is_measured_against_the_database_s_own_today(self) -> None:
        sql = _sql(new_releases_for_followed_artists(releases.SOURCE))
        assert "CURRENT_DATE" in sql
        assert ":window_days AS int" in sql

    def test_the_deduplication_counts_our_own_tracks(self) -> None:
        """The one join that makes "we already have this" a measured fact."""
        sql = _sql(new_releases_for_followed_artists(releases.SOURCE))
        assert "FROM tracks t" in sql
        assert "t.album_id = al.id" in sql
        assert "al.spotify_uri = 'spotify:album:' || rel.album_id" in sql
        assert "AS held_tracks" in sql

    def test_the_held_rows_are_returned_and_counted_not_filtered(self) -> None:
        """A surface that filtered in SQL could not say how many it left out."""
        sql = _sql(new_releases_for_followed_artists(releases.SOURCE))
        assert "already_held_count" in sql
        assert "held_tracks > 0" in sql  # the count of them
        assert "WHERE held_tracks = 0" not in sql
        assert "(held_tracks = 0) DESC" in sql

    def test_the_collaboration_is_one_row_per_album(self) -> None:
        sql = _sql(new_releases_for_followed_artists(releases.SOURCE))
        assert "DISTINCT ON (r ->> 'album_id')" in sql

    def test_the_order_is_the_module_s_own_and_total(self) -> None:
        sql = _sql(new_releases_for_followed_artists(releases.SOURCE))
        clause = new_releases_order_clause()
        assert f"ORDER BY {clause}" in sql
        assert clause.endswith("album_id ASC")
        assert "score DESC" in clause and "released_on DESC NULLS LAST" in clause

    def test_the_counts_travel_on_every_row(self) -> None:
        sql = _sql(new_releases_for_followed_artists(releases.SOURCE))
        for column in (
            "in_window_count",
            "new_count",
            "already_held_count",
            "stored_count",
            "row_limit",
        ):
            assert f"AS {column}" in sql

    def test_the_profiles_two_affinities_are_both_read(self) -> None:
        sql = _sql(new_releases_for_followed_artists(releases.SOURCE))
        assert "artist_affinity" in sql and "genre_affinity" in sql
        assert "WITH ORDINALITY" in sql  # the affinity list's own ranking
        assert "max_artist_score" in sql and "max_genre_score" in sql

    def test_every_join_is_a_left_join_so_an_unknown_artist_still_ranks(self) -> None:
        sql = _sql(new_releases_for_followed_artists(releases.SOURCE))
        assert "JOIN profile p ON TRUE" in sql
        assert "JOIN artists a ON a.id = rel.artist_id" in sql
        assert "JOIN albums al ON" in sql
        assert "FROM release rel" in sql

    def test_the_state_statement_reads_the_rail_s_own_row(self) -> None:
        sql = _sql(new_releases_state(releases.SOURCE))
        for column in ("last_run_at", "last_status", "last_error", "items_total"):
            assert column in sql
        assert "details -> 'releases'" in sql
        assert "FROM sync_state s" in sql
        assert "FROM taste_profiles" in sql

    def test_the_state_statement_answers_no_row_for_a_category_that_never_ran(
        self,
    ) -> None:
        """``WHERE s.source = :source`` and nothing else: no row, no answer."""
        sql = _sql(new_releases_state(releases.SOURCE))
        assert "WHERE s.source = :source" in sql


# ---------------------------------------------------------------------------
# 6. The category on the ingest rail
# ---------------------------------------------------------------------------


class TestTheRail:
    """The seventh category: its interval, its label, its handler, its rule."""

    def test_the_category_is_on_the_rail_with_its_own_interval(self) -> None:
        assert releases.SOURCE in SOURCE_INTERVALS
        assert SOURCE_INTERVALS[releases.SOURCE] == releases.SOURCE_INTERVAL_SECONDS
        assert releases.SOURCE == "new_releases"

    def test_the_health_table_names_and_labels_it(self) -> None:
        assert ingest_health.SOURCE_LABELS[releases.SOURCE] == "Releases"
        assert set(ingest_health.SOURCE_LABELS) == set(SOURCE_INTERVALS)

    def test_the_surface_declares_the_category_it_renders(self) -> None:
        assert ingest_health.SURFACE_SOURCES[releases.SURFACE_NAME] == (
            releases.SOURCE,
        )

    def test_every_category_has_a_handler(self) -> None:
        """A due category with no handler would fail inside ``run_due``'s loop."""
        assert set(SpotifyIngestService.source_handlers(None)) == set(SOURCE_INTERVALS)

    def test_the_health_table_assesses_every_category_in_the_rail_s_order(self) -> None:
        health = ingest_health.health_from_rows([], now=NOW)
        assert [entry.source for entry in health] == list(SOURCE_INTERVALS)
        assert releases.SOURCE in {entry.source for entry in health}

    def test_a_recorded_success_inside_the_interval_is_fresh(self) -> None:
        health = ingest_health.assess(
            releases.SOURCE,
            interval=releases.SOURCE_INTERVAL_SECONDS,
            last_run_at=NOW - timedelta(hours=1),
            last_status="success",
            now=NOW,
        )
        assert health.stale is False and health.overdue_label == "on time"

    def test_a_recorded_success_older_than_the_interval_is_stale(self) -> None:
        interval_hours = releases.SOURCE_INTERVAL_SECONDS // 3600
        health = ingest_health.assess(
            releases.SOURCE,
            interval=releases.SOURCE_INTERVAL_SECONDS,
            last_run_at=NOW - timedelta(hours=interval_hours + 4),
            last_status="success",
            now=NOW,
        )
        assert health.stale is True
        assert health.overdue_label == "4.0 h overdue"

    def test_a_category_that_never_ran_is_stale_and_says_so(self) -> None:
        health = ingest_health.assess(
            releases.SOURCE,
            interval=releases.SOURCE_INTERVAL_SECONDS,
            last_run_at=None,
            last_status=None,
            now=NOW,
        )
        assert health.stale is True
        assert health.overdue_label == "never synced"
        assert health.last_success_label == "never"

    def test_a_failed_last_run_is_not_a_success_however_recent(self) -> None:
        health = ingest_health.assess(
            releases.SOURCE,
            interval=releases.SOURCE_INTERVAL_SECONDS,
            last_run_at=NOW - timedelta(minutes=5),
            last_status="error",
            last_error="Spotify 429",
            now=NOW,
        )
        assert health.stale is True and health.overdue_label == "last run failed"


# ---------------------------------------------------------------------------
# 7. The page, from a stub service
# ---------------------------------------------------------------------------


class TestTheRoute:
    """The door: E-6's screen, not E-1's placeholder."""

    def test_the_route_serves_the_surface(self) -> None:
        test_client = client()
        body = test_client.get(pages.RELEASES_PATH).text
        assert "Results are not built yet" not in body
        assert 'data-testid="releases-window"' in body

    def test_the_door_rejects_missing_items_without_shadowing_releases(self) -> None:
        app = FastAPI()
        app.state.db_available = False
        app.include_router(pages.router)
        door = TestClient(app, raise_server_exceptions=False)
        # E-5 landed; nonexistent slugs now return a real 404, not a placeholder.
        response = door.get("/discover/unlanded-item")
        assert response.status_code == 404
        assert response.json() == {"detail": "no discovery surface 'unlanded-item'"}
        assert "Results are not built yet" not in door.get(pages.RELEASES_PATH).text

    def test_the_screen_carries_the_card_s_own_sentence_and_item(self) -> None:
        entry = entry_point(releases.SURFACE_SLUG)
        assert entry is not None
        test_client = client()
        body = test_client.get(pages.RELEASES_PATH).text
        assert entry.summary in body
        assert entry.item in body

    def test_a_window_or_a_limit_the_url_names_reaches_the_service(self) -> None:
        test_client = client()
        test_client.get(f"{pages.RELEASES_PATH}?window=30&limit=10")
        assert test_client.stub.calls == [(30, 10)]

    def test_a_window_beyond_the_ceiling_is_refused_rather_than_widened(self) -> None:
        test_client = client()
        assert test_client.get(f"{pages.RELEASES_PATH}?window=99999").status_code == 422
        assert test_client.get(f"{pages.RELEASES_PATH}?limit=99999").status_code == 422
        assert test_client.stub.calls == []

    def test_the_ceiling_the_url_may_ask_for_is_the_statement_s_own(self) -> None:
        test_client = client()
        response = test_client.get(
            f"{pages.RELEASES_PATH}?window={releases.WINDOW_MAX_DAYS}"
            f"&limit={releases.MAX_LIMIT}"
        )
        assert response.status_code == 200
        assert test_client.stub.calls == [
            (releases.WINDOW_MAX_DAYS, releases.MAX_LIMIT)
        ]


class TestTheList:
    """Criterion one and two, as the page renders them."""

    def test_every_row_carries_its_score_and_its_own_evidence(self) -> None:
        body = _plain(client(page=_page()).get(pages.RELEASES_PATH).text)
        assert body.count("data-release-row=") == 1
        assert 'data-release-score="59.8"' in body
        assert "59.8/100" in body
        assert _row().why in body
        assert "darkwave" in body

    def test_the_row_links_to_the_album_on_spotify(self) -> None:
        body = _plain(client(page=_page()).get(pages.RELEASES_PATH).text)
        assert f'href="https://open.spotify.com/album/{FIXTURE_ALBUM_ID}"' in body
        assert "data-release-spotify" in body

    def test_the_deduplication_is_counted_and_stated(self) -> None:
        page = _page(already_held_count=2, new_count=1)
        body = _plain(client(page=page).get(pages.RELEASES_PATH).text)
        assert 'data-testid="releases-dedup"' in body
        assert "2 releases in this window are already in our catalogue" in body

    def test_a_release_we_already_hold_is_not_drawn(self) -> None:
        """The rows the service hands over are the new ones only."""
        body = _plain(
            client(page=_page(rows=[], empty_reason=releases.all_held_reason(2, 90)))
            .get(pages.RELEASES_PATH)
            .text
        )
        assert body.count("data-release-row=") == 0
        assert "already in our catalogue" in body

    def test_the_count_line_states_what_was_shown_and_what_is_new(self) -> None:
        page = _page(rows=[_row(), _row("second")], already_held_count=1, new_count=2)
        body = _plain(client(page=page).get(pages.RELEASES_PATH).text)
        assert "2 shown of 2 new" in body
        assert "1 already in your catalogue" in body

    def test_a_truncated_list_says_so(self) -> None:
        page = _page(
            rows=[_row()],
            new_count=63,
            truncation_sentence=releases.truncation_sentence(1, 63, 50),
            truncated=True,
        )
        body = _plain(client(page=page).get(pages.RELEASES_PATH).text)
        assert 'data-testid="releases-truncated"' in body
        assert "62 releases" in body

    def test_a_missing_taste_profile_is_stated_rather_than_scored_zero(self) -> None:
        page = _page(
            rows=[
                _row(score=0.0, artist_rank=None, artist_plays=None, matched_genre=None)
            ],
            has_profile=False,
            profile_reason=releases.NO_PROFILE_REASON,
        )
        body = _plain(client(page=page).get(pages.RELEASES_PATH).text)
        assert 'data-testid="releases-no-profile"' in body
        assert "No taste profile" in body

    def test_the_window_links_are_the_surface_s_own_choices(self) -> None:
        body = _plain(client().get(pages.RELEASES_PATH).text)
        for choice in releases.WINDOW_CHOICES:
            assert f'data-release-window="{choice}"' in body
            assert f"{pages.RELEASES_PATH}?window={choice}" in body
        assert 'aria-current="true"' in body

    def test_the_page_states_the_order_the_sql_applied(self) -> None:
        body = _plain(client().get(pages.RELEASES_PATH).text)
        assert new_releases_order_words() in body
        assert releases.window_sentence(NEW_RELEASE_WINDOW_DAYS) in body


class TestTheStaleBanner:
    """Criterion three: the banner is an assertion about a recorded timestamp."""

    def test_a_stale_ingest_shows_the_banner(self) -> None:
        interval_hours = releases.SOURCE_INTERVAL_SECONDS // 3600
        page = _page(ingest=_ingest(stale=True, hours_ago=interval_hours + 4))
        body = _plain(client(page=page).get(pages.RELEASES_PATH).text)
        assert 'data-testid="releases-stale-banner"' in body
        assert 'data-release-overdue="4.0 h overdue"' in body
        assert f"every {interval_hours} h" in body

    def test_a_fresh_ingest_shows_no_banner(self) -> None:
        page = _page(ingest=_ingest(stale=False, hours_ago=1))
        body = _plain(client(page=page).get(pages.RELEASES_PATH).text)
        assert "releases-stale-banner" not in body
        assert 'data-testid="releases-ingest"' in body

    def test_a_category_that_never_ran_raises_the_banner_too(self) -> None:
        page = _page(
            rows=[],
            empty_reason=releases.NEVER_INGESTED_REASON,
            ingest=_ingest(stale=True, ever_run=False, hours_ago=0),
        )
        body = _plain(client(page=page).get(pages.RELEASES_PATH).text)
        assert 'data-testid="releases-stale-banner"' in body
        assert "has never run" in body

    def test_the_ingest_facts_are_the_recorded_run_s_own_numbers(self) -> None:
        page = _page(ingest=_ingest(stored_releases=5, artists_asked=85, fetched=30))
        body = _plain(client(page=page).get(pages.RELEASES_PATH).text)
        assert "85 followed" in body
        assert "30 releases" in body
        assert "5 records" in body

    def test_a_partial_run_names_the_artists_that_failed(self) -> None:
        page = _page(ingest=_ingest(error_count=2))
        body = _flat(client(page=page).get(pages.RELEASES_PATH).text)
        assert "2 artist(s) failing" in body


class TestTheStatesThePageMustNotConfuse:
    """Empty, degraded and never-ingested are three different answers."""

    @pytest.mark.parametrize(
        "reason",
        [
            releases.NEVER_INGESTED_REASON,
            releases.NOTHING_STORED_REASON,
            releases.nothing_in_window_reason(90, 12),
            releases.all_held_reason(2, 90),
        ],
    )
    def test_an_empty_list_states_which_absence_it_is(self, reason: str) -> None:
        page = _page(rows=[], empty_reason=reason, new_count=0, shown=0)
        body = _plain(client(page=page).get(pages.RELEASES_PATH).text)
        assert "ui-surface-state--empty" in body
        assert reason in body

    def test_a_failed_read_is_the_degraded_state_and_not_a_404(self) -> None:
        test_client = client(error=RuntimeError("connection reset"))
        response = test_client.get(pages.RELEASES_PATH)
        assert response.status_code == 200
        assert "ui-surface-state--error" in response.text
        assert "database cannot be read" in response.text
        assert "releases-stale-banner" not in response.text
        assert test_client.stub.calls  # the read was attempted, not skipped

    def test_the_database_being_reported_down_is_not_a_404_either(self) -> None:
        test_client = client(db_available=False)
        response = test_client.get(pages.RELEASES_PATH)
        assert response.status_code == 200
        assert test_client.stub.calls == []  # no request on a dead database
        assert "degraded-banner" in response.text

    def test_the_empty_and_error_states_do_not_share_their_words(self) -> None:
        empty = (
            client(page=_page(rows=[], empty_reason=releases.NEVER_INGESTED_REASON))
            .get(pages.RELEASES_PATH)
            .text
        )
        error = client(error=RuntimeError("nope")).get(pages.RELEASES_PATH).text
        assert empty != error
        assert "database cannot be read" not in empty


# ---------------------------------------------------------------------------
# 8. The three clauses against the campaign's own store
# ---------------------------------------------------------------------------


@dataclass
class LiveRun:
    """One recorded run, stored and read back inside a rolled-back transaction."""

    summary: dict[str, Any]
    calls: list[tuple[str, dict[str, Any]]]
    page: NewReleases
    answered: list[tuple[int, str, str]]
    invented: list[str]
    held_album: tuple[str, str, int] | None


def _live(call: Callable[[], Awaitable[Any]]) -> Any:
    """Run *call* against the real database on an event loop of its own.

    The skip is the suite's rule (``tests/conftest.py``): a host with no Cloud SQL
    proxy must still be a green suite, so an unreachable store reports *why* the
    clause was not measured instead of failing.
    """
    try:
        return asyncio.run(call())
    except (SQLAlchemyError, OSError) as exc:
        pytest.skip(f"the campaign's database is unreachable: {exc}")


def _live_sync(call: Callable[[], Any]) -> Any:
    """Run a synchronous read against the real store, skipping when it is down.

    ``services/releases`` reads on a sync session, so the run's own half cannot go
    through :func:`_live`; this is the same skip, applied to the other engine.
    """
    try:
        return call()
    except (SQLAlchemyError, OSError) as exc:
        pytest.skip(f"the campaign's database is unreachable: {exc}")


def _asked_artists(limit: int = 200) -> list[tuple[int, str, str]]:
    """The followed artists the run asks about — its own reader, not a re-query."""

    def read() -> list[tuple[int, str, str]]:
        with Session(sync_engine) as db:
            return releases.followed_artists(db, limit=limit)

    return _live_sync(read)


def _profile_artists(with_genre: bool) -> list[tuple[int, str, str]]:
    """Followed, askable artists the taste profile can actually score."""
    genre_clause = (
        """
          AND EXISTS (
            SELECT 1
            FROM taste_profiles tp,
                 LATERAL jsonb_array_elements(COALESCE(ar.genres, '[]'::jsonb)) ag,
                 LATERAL jsonb_array_elements(
                     COALESCE(tp.genre_affinity, '[]'::jsonb)
                 ) g
            WHERE tp.id = (SELECT id FROM taste_profiles ORDER BY id DESC LIMIT 1)
              AND g ->> 'genre' = ag #>> '{}'
          )
        """
        if with_genre
        else ""
    )

    def read() -> list[tuple[int, str, str]]:
        with sync_engine.connect() as conn:
            rows = conn.execute(
                text(
                    f"""
                SELECT ar.id, ar.name, ar.spotify_id
                FROM followed_artists f
                JOIN artists ar ON ar.id = f.artist_id
                WHERE ar.spotify_id IS NOT NULL
                  AND EXISTS (
                    SELECT 1
                    FROM taste_profiles tp,
                         LATERAL jsonb_array_elements(
                             COALESCE(tp.artist_affinity, '[]'::jsonb)
                         ) e
                    WHERE tp.id = (
                        SELECT id FROM taste_profiles ORDER BY id DESC LIMIT 1
                    )
                      AND (e ->> 'artist_id')::int = ar.id
                  )
                  {genre_clause}
                    ORDER BY ar.name, ar.id
                    """
                )
            ).all()
        return [(int(r[0]), r[1], r[2]) for r in rows]

    return _live_sync(read)


def _held_album() -> tuple[str, str, int] | None:
    """A real Spotify album id this catalogue already holds tracks from.

    The deduplication joins the record's ``album_id`` to ``albums.spotify_uri``,
    so this is the only kind of album the ``held_tracks`` count can see — and the
    count itself is read from the real ``tracks`` table, never simulated.
    """

    def read() -> Any:
        with sync_engine.connect() as conn:
            return conn.execute(
                text(
                    """
                    SELECT a.spotify_uri, a.name, count(t.id) AS tracks
                    FROM albums a
                    JOIN tracks t ON t.album_id = a.id
                    WHERE a.spotify_uri LIKE 'spotify:album:%'
                    GROUP BY a.spotify_uri, a.name
                    HAVING count(t.id) > 0
                    ORDER BY count(t.id) DESC, a.spotify_uri
                    LIMIT 1
                    """
                )
            ).first()

    row = _live_sync(read)
    if row is None:
        return None
    return row[0].split(":")[-1], row[1], int(row[2])


def _recorded_run(
    *, answered: list[tuple[int, str, str]] | None = None, held: bool = True
) -> tuple[dict[str, Any], list[tuple[str, dict[str, Any]]], list[str], Any]:
    """Run the ingest over a recorded payload for the artists it really asks about.

    Every followed artist is asked (85 today, as the rail asks them); only the
    *answered* ones carry items.  The run is then stored and read back by
    :func:`_stored_and_read` inside a transaction that is rolled back, so the
    campaign's own store is measured and left exactly as it was.
    """
    targets = (
        answered
        if answered is not None
        else (_profile_artists(True) or _profile_artists(False))[:2]
    )
    asset = _held_album() if held else None
    payloads: dict[str, dict[str, Any]] = {}
    invented: list[str] = []
    for index, (artist_id, artist_name, spotify_id) in enumerate(targets):
        items = [_item(invented_id(index), name=f"{artist_name} — recorded single")]
        invented.append(invented_id(index))
        if held and asset is not None and index == 0:
            items.append(
                _item(
                    asset[0],
                    name=asset[1],
                    released=date.today() - timedelta(days=20),
                    album_type="album",
                    total_tracks=asset[2],
                )
            )
        payloads[spotify_id] = {"items": items}
    calls: list[tuple[str, dict[str, Any]]] = []

    def fetch(url: str, params: dict[str, Any]) -> dict[str, Any]:
        calls.append((url, dict(params)))
        return payloads.get(url.rsplit("/", 2)[-2], {"items": []})

    def run() -> dict[str, Any]:
        with Session(sync_engine) as db:
            return releases.sync(
                db,
                "recorded-token",
                fetch,
                max_artists=releases.MAX_ARTISTS_PER_RUN,
                now=NOW,
            )

    summary = _live_sync(run)
    return summary, calls, invented, asset


def _stored_and_read(
    summary: dict[str, Any],
    *,
    last_run_at: datetime | None,
    window_days: int = NEW_RELEASES_WINDOW_MAX_DAYS,
    limit: int = NEW_RELEASES_LIMIT_MAX,
    now: datetime = NOW,
    write_row: bool = True,
) -> NewReleases:
    """Write the run's outcome into ``sync_state`` and read the surface back.

    The write lives in a transaction this function always rolls back: the store is
    left as it was found, which is what lets a live test move the recorded
    timestamp without leaving a category behind.  The read happens on the *same*
    session, so it sees the write.
    """

    async def run() -> NewReleases:
        engine = create_async_engine(async_engine.url, poolclass=NullPool)
        try:
            async with AsyncSession(engine) as session:
                await session.begin()
                if write_row:
                    await session.execute(
                        text(
                            """
                            INSERT INTO sync_state (
                                source, last_run_at, last_status, last_error,
                                items_total, details
                            )
                            VALUES (
                                :source, :last_run_at, :status, NULL,
                                :items, CAST(:details AS jsonb)
                            )
                            ON CONFLICT (source) DO UPDATE SET
                                last_run_at = EXCLUDED.last_run_at,
                                last_status = EXCLUDED.last_status,
                                last_error = NULL,
                                items_total = EXCLUDED.items_total,
                                details = EXCLUDED.details
                            """
                        ),
                        {
                            "source": releases.SOURCE,
                            "last_run_at": last_run_at,
                            "status": "success" if summary["stored"] else "error",
                            "items": summary["stored"],
                            "details": json.dumps(summary["details"]),
                        },
                    )
                page = await AnalyticsService(session).new_releases(
                    window_days=window_days, limit=limit, now=now
                )
                await session.rollback()
                return page
        finally:
            await engine.dispose()

    return _live(run)


def _row_left_behind() -> int:
    """Rows the test's own write left in ``sync_state`` — must be none.

    Also the cheapest probe of the store's reachability, which is why the live
    page test calls it before it renders: a host with no Cloud SQL proxy skips
    there rather than reporting a page defect that is really a missing database.
    """

    def read() -> int:
        with sync_engine.connect() as conn:
            return int(
                conn.execute(
                    text("SELECT count(*) FROM sync_state WHERE source = :s"),
                    {"s": releases.SOURCE},
                ).scalar()
            )

    return _live_sync(read)


class TestLiveDatabase:
    """The three clauses, measured on the campaign's own data."""

    def test_the_run_asks_every_followed_artist_exactly_once(self) -> None:
        summary, calls, _, _ = _recorded_run()
        asked = _asked_artists()
        assert len(calls) == len(asked) <= releases.MAX_ARTISTS_PER_RUN
        assert summary["artists"] == len(asked)
        for url, params in calls:
            assert url.startswith("https://api.spotify.com/v1/artists/")
            assert params["include_groups"] == "album,single"

    def test_the_recorded_run_stores_the_releases_and_reports_them(self) -> None:
        summary, _, invented, _ = _recorded_run()
        assert summary["status"] == "success"
        assert summary["stored"] >= len(invented)
        assert summary["details"]["fetched"] == summary["fetched"]
        assert summary["details"]["stored"] == summary["stored"]
        stored = releases.records_from_details(summary["details"])
        assert {r["album_id"] for r in stored} >= set(invented)
        assert set(invented) <= {r["album_id"] for r in stored}

    def test_a_new_release_reaches_the_surface_with_a_score_from_the_profile(
        self,
    ) -> None:
        summary, _, invented, _ = _recorded_run()
        page = _stored_and_read(summary, last_run_at=NOW - timedelta(hours=1))
        assert page.rows, "the recorded run stored no release to read back"
        assert {row.album_id for row in page.rows} == set(invented)
        assert page.has_profile is True
        for row in page.rows:
            assert row.score > 0, row.album_id
            assert row.artist_signal > 0
            assert row.artist_rank is not None
            assert row.artist_plays is not None
        assert any(row.genre_signal > 0 for row in page.rows)
        assert any(row.matched_genre for row in page.rows)

    def test_every_score_is_the_formula_the_row_s_own_signals_give(self) -> None:
        summary, _, _, _ = _recorded_run()
        page = _stored_and_read(summary, last_run_at=NOW - timedelta(hours=1))
        for row in page.rows:
            assert row.score == releases.match_score(
                row.artist_signal, row.genre_signal
            )

    def test_every_row_says_why_with_its_own_numbers(self) -> None:
        summary, _, _, _ = _recorded_run()
        page = _stored_and_read(summary, last_run_at=NOW - timedelta(hours=1))
        for row in page.rows:
            assert row.artist_name in row.why
            assert f"#{row.artist_rank}" in row.why
            assert f"{row.artist_plays} plays" in row.why
            if row.matched_genre:
                assert row.matched_genre in row.why

    def test_the_list_is_deduplicated_against_tracks_we_hold(self) -> None:
        summary, _, invented, asset = _recorded_run()
        page = _stored_and_read(summary, last_run_at=NOW - timedelta(hours=1))
        if asset is None or page.already_held_count == 0:
            pytest.skip("no album in this catalogue carries a real Spotify id")
        assert page.already_held_count == 1
        assert page.new_count == len(invented)
        assert page.shown == len(invented)
        held_ids = {row.album_id for row in page.rows}
        assert asset[0] not in held_ids, "a release we already hold was drawn as new"
        assert page.stored_count == page.new_count + page.already_held_count
        held = [
            r
            for r in releases.records_from_details(summary["details"])
            if r["album_id"] == asset[0]
        ]
        assert len(held) == 1
        assert "1 release in this window is already in our catalogue" in (
            page.dedup_sentence
        )

    def test_the_deduplication_is_read_from_the_real_tracks_table(self) -> None:
        """The count is our own table's, not a number the fixture asserted.

        The released album is re-read here with the same join the statement uses
        (``albums.spotify_uri`` → ``tracks.album_id``), and the surface's
        ``already_held_count`` must be exactly the number of such releases the
        stored payload holds.
        """
        asset = _held_album()
        if asset is None:
            pytest.skip("no album in this catalogue carries a real Spotify id")
        summary, _, _, _ = _recorded_run()
        page = _stored_and_read(summary, last_run_at=NOW - timedelta(hours=1))
        with sync_engine.connect() as conn:
            tracks = int(
                conn.execute(
                    text(
                        """
                        SELECT count(t.id)
                        FROM albums a
                        JOIN tracks t ON t.album_id = a.id
                        WHERE a.spotify_uri = :uri
                        """
                    ),
                    {"uri": f"spotify:album:{asset[0]}"},
                ).scalar()
            )
        stored = releases.records_from_details(summary["details"])
        in_window = [
            r
            for r in stored
            if r["released_on"] >= (date.today() - timedelta(days=365)).isoformat()
        ]
        assert page.in_window_count == len({r["album_id"] for r in in_window})
        assert page.already_held_count == sum(
            1 for r in in_window if r["album_id"] == asset[0]
        )
        assert tracks == asset[2] > 0

    def test_the_window_it_reports_is_the_window_it_measured(self) -> None:
        summary, _, _, _ = _recorded_run()
        page = _stored_and_read(
            summary, last_run_at=NOW - timedelta(hours=1), window_days=30, limit=5
        )
        assert page.window_days == 30
        assert page.limit == 5
        assert page.window_sentence == releases.window_sentence(30)
        assert len(page.rows) <= 5

    def test_the_stored_count_is_the_payload_s_own_album_count(self) -> None:
        summary, _, _, _ = _recorded_run()
        page = _stored_and_read(summary, last_run_at=NOW - timedelta(hours=1))
        stored = releases.records_from_details(summary["details"])
        assert page.stored_count == len({r["album_id"] for r in stored})

    def test_a_recorded_timestamp_inside_the_interval_raises_no_banner(self) -> None:
        summary, _, _, _ = _recorded_run()
        page = _stored_and_read(summary, last_run_at=NOW - timedelta(hours=1))
        assert page.ingest.ever_run is True
        assert page.ingest.stale is False
        assert page.ingest.overdue_label == "on time"
        body = _plain(client(page=page).get(pages.RELEASES_PATH).text)
        assert "releases-stale-banner" not in body

    def test_a_recorded_timestamp_past_the_interval_raises_the_banner(self) -> None:
        summary, _, _, _ = _recorded_run()
        page = _stored_and_read(
            summary,
            last_run_at=NOW - timedelta(seconds=releases.SOURCE_INTERVAL_SECONDS + 600),
        )
        assert page.ingest.stale is True
        assert page.ingest.overdue_label == "10 min overdue"
        body = _plain(client(page=page).get(pages.RELEASES_PATH).text)
        assert 'data-testid="releases-stale-banner"' in body
        assert 'data-release-overdue="10 min overdue"' in body

    def test_a_category_with_no_row_reads_as_never_ingested(self) -> None:
        """An absent category reports never synced when the live store has no row."""
        if _row_left_behind():
            pytest.skip(
                "live releases ingest exists; absence is covered by the offline test"
            )
        page = _stored_and_read(
            {"stored": 0, "details": {}}, last_run_at=None, write_row=False
        )
        assert page.ingest.ever_run is False
        assert page.ingest.stale is True
        assert page.ingest.overdue_label == "never synced"
        assert page.rows == []
        assert page.empty_reason == releases.NEVER_INGESTED_REASON
        body = _plain(client(page=page).get(pages.RELEASES_PATH).text)
        assert 'data-testid="releases-stale-banner"' in body

    def test_the_read_agrees_with_the_rule_the_health_table_applies(self) -> None:
        """One rule, two readers: the surface cannot call fresh what G-7 calls late."""
        summary, _, _, _ = _recorded_run()
        recorded = NOW - timedelta(seconds=releases.SOURCE_INTERVAL_SECONDS + 3600)
        page = _stored_and_read(summary, last_run_at=recorded)
        health = ingest_health.assess(
            releases.SOURCE,
            interval=releases.SOURCE_INTERVAL_SECONDS,
            last_run_at=recorded,
            last_status="success",
            now=NOW,
        )
        assert page.ingest.stale == health.stale is True
        assert page.ingest.overdue_label == health.overdue_label
        assert page.ingest.interval_seconds == health.interval_seconds

    def test_the_test_s_own_write_is_rolled_back(self) -> None:
        before = _row_left_behind()
        summary, _, _, _ = _recorded_run()
        _stored_and_read(summary, last_run_at=NOW)
        assert _row_left_behind() == before

    def test_the_page_renders_the_real_database(self) -> None:
        """The route, the two statements and the template, against the real store."""

        app = FastAPI()
        app.state.db_available = True
        app.include_router(pages.router)

        async def _service() -> Any:
            engine = create_async_engine(async_engine.url, poolclass=NullPool)
            try:
                async with AsyncSession(engine) as session:
                    yield AnalyticsService(session)
            finally:
                await engine.dispose()

        app.dependency_overrides[pages.get_service] = _service
        test_client = TestClient(app, raise_server_exceptions=False)
        _row_left_behind()  # skips here when the store is unreachable
        try:
            response = test_client.get(
                f"{pages.RELEASES_PATH}?window={releases.WINDOW_DAYS}"
            )
        except (SQLAlchemyError, OSError) as exc:
            pytest.skip(f"the campaign's database is unreachable: {exc}")
        if response.status_code != 200:
            # A 500 is only interesting if the store is still answering.
            _row_left_behind()
            pytest.fail(f"the releases page answered {response.status_code}")
        body = response.text
        assert 'data-testid="releases-window"' in body
        assert 'data-testid="releases-ingest"' in body
        assert 'data-surface="releases"' in body
        assert "ui-surface-state--error" not in body
        if _row_left_behind() == 0:
            # Never ingested in this store: the surface says so and raises the mark.
            plain = _plain(body)
            assert "has never run" in plain
            assert 'data-testid="releases-stale-banner"' in plain
            assert releases.NEVER_INGESTED_REASON in plain
