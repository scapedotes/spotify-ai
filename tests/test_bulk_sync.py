"""D-7 · bulk like / follow sync: the six syncing tools, preview-first.

Roadmap acceptance (verbatim): *"The preview states the exact number of items
affected before anything happens; the operation is chunked to Spotify's rate
limits with backoff; every batch writes an audit row; a dry-run mode performs no
writes and is what tests use"*.

The item is the phase's **High**-risk one, so this module is organised around the
triad rather than around the six operations:

* **the preview and its exact count** — :class:`TestTheCount`,
  :class:`TestLikeAll`, :class:`TestUnlikeAll`, :class:`TestFollowAll`,
  :class:`TestUnfollowAll`, :class:`TestRemoveLiked`, :class:`TestRemoveUnliked`.
  The count is asserted to *be* the item list, and the two numbers the roadmap
  means (items, membership rows) are asserted separately so a sample can never
  read as a total.
* **chunking and backoff** — :class:`TestChunking` pins the request shapes and
  the ceiling, :class:`TestBackoff` pins the retry policy against injected
  failures and an injected ``sleep``, so nothing waits and nothing is sent.
* **one audit row per batch** — :class:`TestAudit` records batches through an
  in-memory sink, and :class:`TestThePage` proves the same through the route with
  a fake client and a fake session.
* **the dry run performs no writes** — :class:`TestDryRun` hands the executor a
  client and a sink that *raise if touched* and asserts they are not, and every
  other execution test passes ``dry_run=False`` with fakes.  No test in this
  module can reach the owner's Spotify account: there is no token here, the
  client is always a recording fake, and the only real HTTP client is exercised
  against ``httpx.MockTransport`` in :class:`TestTheRealClient`.

:class:`TestLiveDatabase` re-derives every count from raw SQL against the
campaign's real playlists — read-only, and skipped when the proxy is not there.
"""

import asyncio
import inspect
import re
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from spotify_ai.bulk_sync import client as bulk_client
from spotify_ai.bulk_sync import engine, ops, preview, schemas, scope
from spotify_ai.bulk_sync.ops import (
    BATCH_SIZE,
    MAX_SYNC_ROWS,
    OP_CAPABILITY,
    OP_OWNER,
    OP_TARGET,
    OP_TEXT,
    SYNC_OPS,
    TARGET_FOLLOWS,
    TARGET_LIBRARY,
    TARGET_PLAYLIST,
    SyncRow,
    plan,
    plan_all,
    spotify_artist_id,
    spotify_playlist_id,
)
from spotify_ai.db.session import get_db
from spotify_ai.services import spotify_scopes
from spotify_ai.web import pages

WEB_DIR = Path(__file__).resolve().parents[1] / "src" / "spotify_ai" / "web"
SYNC_TEMPLATE = WEB_DIR / "templates" / "sync.html"
PLAYLIST_TEMPLATE = WEB_DIR / "templates" / "playlist.html"


# ---------------------------------------------------------------------------
# Fixtures and helpers — hermetic unless a test is marked ``live``
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _leave_the_telemetry_counters_as_found() -> Any:
    """Hand the process-wide telemetry back as it was found.

    :class:`TestLiveDatabase` runs reads that take most of a second each, and
    ``AnalyticsService._fetch_all`` records every query in ``global_telemetry`` —
    so ``db.slow_queries_count`` would rise above the zero baseline
    ``tests/test_analytics_service.py`` asserts on.  The same fixture, for the
    same reason, as ``tests/test_playlist_studio.py``.
    """
    from spotify_ai.analytics.telemetry import global_telemetry

    slow_before = global_telemetry.db.slow_queries_count
    events_before = len(global_telemetry.recent_events)
    yield
    global_telemetry.db.slow_queries_count = slow_before
    del global_telemetry.recent_events[events_before:]


#: Distinguishes "derive the URI from the id" from "this row genuinely has none".
_DERIVED: Any = object()


def row(
    playlist_track_id: int,
    *,
    position: int | None = None,
    track_id: int | None = 1,
    title: str = "Song",
    artist_id: int | None = 1,
    artist_name: str = "Artist",
    track_uri: Any = _DERIVED,
    artist_uri: Any = _DERIVED,
    artist_spotify_id: str | None = None,
    liked: bool = False,
    followed: bool = False,
) -> SyncRow:
    """One membership row, with the URIs derived from the ids unless given."""
    return SyncRow(
        playlist_track_id=playlist_track_id,
        position=playlist_track_id if position is None else position,
        track_id=track_id,
        title=title,
        artist_id=artist_id,
        artist_name=artist_name,
        track_uri=(
            (f"spotify:track:{track_id}" if track_id is not None else None)
            if track_uri is _DERIVED
            else track_uri
        ),
        artist_uri=(
            (f"spotify:artist:{artist_id}" if artist_id is not None else None)
            if artist_uri is _DERIVED
            else artist_uri
        ),
        artist_spotify_id=artist_spotify_id,
        liked=liked,
        followed=followed,
    )


def fixture_rows() -> tuple[SyncRow, ...]:
    """Five rows that exercise every branch, twice over.

    ``North`` is liked and its artist followed; ``Same`` is the *same catalogue
    track twice* and is neither; ``Local`` carries KI-027's synthetic URIs on both
    its track and its artist; ``Gone`` has no track identity at all.
    """
    return (
        row(
            1,
            position=0,
            track_id=111,
            title="North",
            artist_id=1,
            artist_name="Bo",
            liked=True,
            followed=True,
        ),
        row(2, position=1, track_id=222, title="Same", artist_id=1, artist_name="Bo"),
        row(3, position=2, track_id=222, title="Same", artist_id=1, artist_name="Bo"),
        row(
            4,
            position=3,
            track_id=333,
            title="Local",
            artist_id=2,
            artist_name="Cee",
            track_uri="local:track:333",
            artist_uri="local:artist:2",
        ),
        row(
            5,
            position=4,
            track_id=444,
            title="Gone",
            artist_id=None,
            artist_name="(unknown)",
            track_uri=None,
            artist_uri=None,
            liked=True,
        ),
    )


def make_plan(
    op: str, rows: tuple[SyncRow, ...] | None = None, **overrides: Any
) -> Any:
    """One operation's plan over *rows*, with the playlist identity filled in."""
    rows = fixture_rows() if rows is None else rows
    kwargs: dict[str, Any] = {
        "playlist_id": 7,
        "playlist_name": "Fixture",
        "playlist_spotify_id": "PLAYLIST",
        "rows_total": len(rows),
    }
    kwargs.update(overrides)
    return plan(op, rows, **kwargs)


def many_rows(count: int, *, liked: bool = False) -> tuple[SyncRow, ...]:
    """*count* distinct tracks in one playlist — enough to need several batches."""
    return tuple(
        row(
            index + 1,
            position=index,
            track_id=1000 + index,
            title=f"S{index}",
            liked=liked,
        )
        for index in range(count)
    )


class RecordingClient:
    """A :class:`~spotify_ai.bulk_sync.engine.BulkWriteClient` that records.

    ``failures_by_attempt`` maps a **1-based attempt number** to the exception to
    raise at that attempt — so ``{1: RateLimited(...)}`` fails the first attempt
    and lets the retry through.  The counter is over attempts, not over calls,
    which is what makes a retry observable.
    """

    def __init__(self, failures_by_attempt: dict[int, Exception] | None = None) -> None:
        self.calls: list[engine.WriteCall] = []
        self.attempts = 0
        self._failures = dict(failures_by_attempt or {})

    async def send(self, call: engine.WriteCall) -> None:
        self.attempts += 1
        self.calls.append(call)
        failure = self._failures.get(self.attempts)
        if failure is not None:
            raise failure


class RecordingAudit:
    """An in-memory :class:`~spotify_ai.bulk_sync.engine.AuditSink`."""

    def __init__(self, fail_on: set[int] | None = None) -> None:
        self.rows: list[engine.BatchAudit] = []
        self._fail_on = fail_on or set()

    async def record(self, audit_row: engine.BatchAudit) -> None:
        self.rows.append(audit_row)
        if audit_row.index in self._fail_on:
            raise RuntimeError("audit store is down")


class Sleeps:
    """A recording ``sleep`` so backoff is proved without waiting."""

    def __init__(self) -> None:
        self.seconds: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.seconds.append(seconds)


def run_execute(coro: Any) -> Any:
    """Run one ``execute`` on a fresh loop — these are hermetic, not ``live``."""
    return asyncio.run(coro)


def scope_report(*scopes: str) -> Any:
    """A real A-11 report for a measured token carrying exactly *scopes*."""
    return spotify_scopes.build_report(
        " ".join(scopes), source=spotify_scopes.BROKER_SOURCE
    )


# ---------------------------------------------------------------------------
# The vocabulary
# ---------------------------------------------------------------------------


class TestTheVocabulary:
    """The six operations, and nothing re-scoped."""

    def test_the_six_are_img7_s_own_and_in_its_order(self) -> None:
        assert SYNC_OPS == (
            "like_all",
            "unlike_all",
            "remove_liked",
            "remove_unliked",
            "follow_all",
            "unfollow_all",
        )

    def test_every_operation_states_its_sentence_target_and_capability(self) -> None:
        for op in SYNC_OPS:
            assert OP_TEXT[op].strip()
            assert OP_TARGET[op] in {TARGET_LIBRARY, TARGET_PLAYLIST, TARGET_FOLLOWS}
            assert OP_CAPABILITY[op] in spotify_scopes.CAPABILITY_BY_KEY
            assert OP_OWNER[OP_TARGET[op]] in {"D-7", "D-9"}

    def test_the_capabilities_are_a11_s_and_pinned_to_this_item(self) -> None:
        """D-7's own write surfaces are the two A-11 pins to D-7."""
        library = spotify_scopes.CAPABILITY_BY_KEY["library_write"]
        follows = spotify_scopes.CAPABILITY_BY_KEY["follow_write"]
        assert library.roadmap == ("D-7",)
        assert follows.roadmap == ("D-7",)
        assert library.scopes == ("user-library-modify",)
        assert follows.scopes == ("user-follow-modify",)

    def test_the_playlist_target_is_d9_s_and_says_so(self) -> None:
        """A playlist edit is D-9's write-back, and the plan's own note says it."""
        assert OP_OWNER[TARGET_PLAYLIST] == "D-9"
        playlist_ops = [op for op in SYNC_OPS if OP_TARGET[op] == TARGET_PLAYLIST]
        assert playlist_ops == ["remove_liked", "remove_unliked"]
        for op in playlist_ops:
            notes = " ".join(make_plan(op).notes)
            assert "D-9" in notes

    def test_an_unknown_operation_is_refused_not_defaulted(self) -> None:
        with pytest.raises(ValueError):
            plan(
                "like_everything",
                fixture_rows(),
                playlist_id=1,
                playlist_name="P",
                playlist_spotify_id="x",
                rows_total=5,
            )

    def test_the_batch_size_is_spotify_s_documented_ceiling(self) -> None:
        assert BATCH_SIZE == {
            TARGET_LIBRARY: 50,
            TARGET_FOLLOWS: 50,
            TARGET_PLAYLIST: 100,
        }


# ---------------------------------------------------------------------------
# The count — the roadmap's first acceptance clause
# ---------------------------------------------------------------------------


class TestTheCount:
    """``count`` is the item list, and the two numbers are stated separately."""

    def test_the_count_is_the_item_list_not_a_separate_integer(self) -> None:
        for op in SYNC_OPS:
            built = make_plan(op)
            assert built.count == len(built.items)

    def test_the_two_numbers_are_items_and_membership_rows(self) -> None:
        """A duplicated track is *one* item covering *two* rows."""
        unlike = make_plan("unlike_all")
        assert [item.key for item in unlike.items] == ["111"]
        assert unlike.count == 1
        assert unlike.rows_affected == 1

        remove_unliked = make_plan("remove_unliked")
        assert [item.key for item in remove_unliked.items] == ["222"]
        assert remove_unliked.count == 1
        assert remove_unliked.rows_affected == 2

    def test_a_row_without_an_identity_is_reported_never_dropped(self) -> None:
        for op in ("like_all", "unlike_all", "remove_liked", "remove_unliked"):
            built = make_plan(op)
            assert {skipped.playlist_track_id for skipped in built.skipped} == {4, 5}
            assert all(skipped.reason for skipped in built.skipped)
        for op in ("follow_all", "unfollow_all"):
            built = make_plan(op)
            assert {skipped.playlist_track_id for skipped in built.skipped} == {4, 5}

    def test_every_count_is_traceable_to_the_rows_it_came_from(self) -> None:
        for op in SYNC_OPS:
            built = make_plan(op)
            for item in built.items:
                assert item.rows
                assert item.occurrences == len(item.rows)
                assert len(item.positions) == len(item.rows)

    def test_the_plan_is_pure_for_the_same_rows(self) -> None:
        first = make_plan("like_all")
        second = make_plan("like_all")
        assert first == second

    def test_the_plan_reports_the_playlist_length_it_was_read_against(self) -> None:
        built = make_plan("like_all", rows_total=99)
        assert built.rows_read == 5
        assert built.rows_total == 99
        assert built.exact is True

    def test_a_truncated_read_makes_the_count_a_floor(self) -> None:
        built = make_plan("like_all", truncated=True)
        assert built.exact is False
        assert any("floor" in note for note in built.notes)

    def test_plan_all_returns_all_six_in_order(self) -> None:
        plans = plan_all(
            fixture_rows(),
            playlist_id=7,
            playlist_name="F",
            playlist_spotify_id="x",
            rows_total=5,
        )
        assert tuple(built.op for built in plans) == SYNC_OPS


# ---------------------------------------------------------------------------
# The six operations
# ---------------------------------------------------------------------------


class TestLikeAll:
    """``like_all`` — the delta between the playlist and the library."""

    def test_only_the_unliked_tracks_are_affected(self) -> None:
        built = make_plan("like_all")
        assert [item.key for item in built.items] == ["222"]
        assert built.already == 1  # ``North`` is already liked

    def test_the_item_carries_the_uri_spotify_accepts(self) -> None:
        item = make_plan("like_all").items[0]
        assert item.kind == "track"
        assert item.request_value == "spotify:track:222"
        assert item.label == "Same"
        assert item.detail == "Bo"

    def test_a_fully_liked_playlist_plans_nothing(self) -> None:
        rows = (row(1, track_id=1, liked=True), row(2, track_id=2, liked=True))
        built = make_plan("like_all", rows)
        assert built.count == 0
        assert built.already == 2
        assert built.batches == 0


class TestUnlikeAll:
    """``unlike_all`` — the other half of the library delta."""

    def test_only_the_liked_tracks_are_affected(self) -> None:
        built = make_plan("unlike_all")
        assert [item.key for item in built.items] == ["111"]
        assert built.already == 1

    def test_a_duplicated_liked_track_is_one_item(self) -> None:
        rows = (row(1, track_id=9, liked=True), row(2, track_id=9, liked=True))
        built = make_plan("unlike_all", rows)
        assert built.count == 1
        assert built.rows_affected == 2
        assert built.items[0].positions == (1, 2)


class TestFollowAll:
    """``follow_all`` — the delta between the playlist's artists and the follows."""

    def test_only_the_unfollowed_artists_are_affected(self) -> None:
        built = make_plan("follow_all")
        assert [item.key for item in built.items] == []
        assert built.already == 1

    def test_an_unfollowed_artist_with_an_id_is_planned(self) -> None:
        rows = (row(1, track_id=1, artist_id=5, artist_name="New"),)
        built = make_plan("follow_all", rows)
        assert [item.key for item in built.items] == ["5"]
        assert built.items[0].kind == "artist"
        assert built.items[0].request_value == "5"
        assert "credited on 1 song" in built.items[0].detail

    def test_the_resolved_spotify_id_wins_over_a_synthetic_uri(self) -> None:
        rows = (
            row(
                1,
                track_id=1,
                artist_id=5,
                artist_name="New",
                artist_uri="local:artist:5",
                artist_spotify_id="realartist",
            ),
        )
        built = make_plan("follow_all", rows)
        assert [item.key for item in built.items] == ["realartist"]

    def test_two_artist_rows_sharing_one_spotify_id_are_one_item(self) -> None:
        """A follow call takes an artist *id*: the same id twice is one change.

        The catalogue really does hold ``artists`` rows that share a
        ``spotify_id`` (121 groups, measured 2026-09-29), so grouping by the row
        id would overcount an operation that would send the same id twice.
        """
        rows = (
            row(
                1, track_id=1, artist_id=5, artist_name="New", artist_spotify_id="same"
            ),
            row(
                2,
                track_id=2,
                artist_id=6,
                artist_name="New (dup)",
                artist_spotify_id="same",
            ),
        )
        built = make_plan("follow_all", rows)
        assert [item.key for item in built.items] == ["same"]
        assert built.count == 1
        assert built.rows_affected == 2


class TestUnfollowAll:
    """``unfollow_all`` — the other half of the follows delta."""

    def test_only_the_followed_artists_are_affected(self) -> None:
        built = make_plan("unfollow_all")
        assert [item.key for item in built.items] == ["1"]
        assert built.already == 0

    def test_a_local_artist_is_skipped_with_its_reason(self) -> None:
        built = make_plan("unfollow_all")
        assert any("local:" in skipped.reason for skipped in built.skipped)


class TestRemoveLiked:
    """``remove_liked`` — the playlist loses the rows that are in Liked Songs."""

    def test_only_the_liked_tracks_are_dropped(self) -> None:
        built = make_plan("remove_liked")
        assert [item.key for item in built.items] == ["111"]
        assert built.already == 2  # the two ``Same`` rows stay

    def test_the_item_names_the_positions_it_would_drop(self) -> None:
        rows = (
            row(1, position=3, track_id=9, liked=True),
            row(2, position=8, track_id=9, liked=True),
        )
        built = make_plan("remove_liked", rows)
        assert built.items[0].positions == (3, 8)
        assert built.rows_affected == 2


class TestRemoveUnliked:
    """``remove_unliked`` — the playlist loses the rows that are not liked."""

    def test_only_the_unliked_tracks_are_dropped(self) -> None:
        built = make_plan("remove_unliked")
        assert [item.key for item in built.items] == ["222"]
        assert built.already == 1

    def test_a_playlist_with_no_spotify_id_cannot_plan_a_playlist_edit(self) -> None:
        """A synthetic ``local:`` playlist has no request path, so nothing is planned."""
        built = make_plan("remove_unliked", playlist_spotify_id=None)
        assert built.count == 0
        assert built.skipped
        assert all("no Spotify id" in skipped.reason for skipped in built.skipped)


# ---------------------------------------------------------------------------
# Identity
# ---------------------------------------------------------------------------


class TestIdentity:
    """The one place a row's URI becomes the id Spotify accepts."""

    @pytest.mark.parametrize(
        ("uri", "spotify_id", "expected"),
        [
            ("spotify:artist:abc", None, "abc"),
            ("https://open.spotify.com/artist/abc?si=1", None, "abc"),
            ("local:artist:abc", None, None),
            ("local:artist:abc", "real", "real"),
            (None, None, None),
            ("", None, None),
        ],
    )
    def test_artist_identity(
        self, uri: str | None, spotify_id: str | None, expected: str | None
    ) -> None:
        assert spotify_artist_id(uri, spotify_id) == expected

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("spotify:playlist:xyz", "xyz"),
            ("https://open.spotify.com/playlist/xyz?si=1", "xyz"),
            ("local:playlist:1", None),
            (None, None),
        ],
    )
    def test_playlist_identity(self, value: str | None, expected: str | None) -> None:
        assert spotify_playlist_id(value) == expected

    def test_a_track_uri_becomes_the_id_through_the_shared_parser(self) -> None:
        from spotify_ai.analytics.service import spotify_track_id

        assert spotify_track_id("spotify:track:abc") == "abc"
        assert spotify_track_id("local:track:abc") is None


# ---------------------------------------------------------------------------
# Chunking — the second acceptance clause, first half
# ---------------------------------------------------------------------------


class TestChunking:
    """The requests, their shapes, and the ceiling they never exceed."""

    def test_no_batch_exceeds_the_target_s_ceiling(self) -> None:
        built = make_plan("like_all", many_rows(120))
        chunks = built.chunks()
        assert [len(chunk) for chunk in chunks] == [50, 50, 20]
        assert built.batches == 3

    def test_the_batches_are_exactly_the_items_in_order(self) -> None:
        built = make_plan("like_all", many_rows(120))
        flattened = [item for chunk in built.chunks() for item in chunk]
        assert flattened == list(built.items)

    def test_a_playlist_removal_chunks_at_one_hundred(self) -> None:
        rows = tuple(
            row(index + 1, track_id=1000 + index, liked=True) for index in range(205)
        )
        built = make_plan("remove_liked", rows)
        assert [len(chunk) for chunk in built.chunks()] == [100, 100, 5]

    def test_library_calls_are_a_put_and_a_delete_with_the_uris_in_the_query(
        self,
    ) -> None:
        like = engine.write_call_for(
            make_plan("like_all"), make_plan("like_all").items, 0
        )
        assert like.method == "PUT"
        assert like.path == "/me/library"
        assert dict(like.params) == {"uris": "spotify:track:222"}
        assert like.json is None

        unlike = engine.write_call_for(
            make_plan("unlike_all"), make_plan("unlike_all").items, 0
        )
        assert unlike.method == "DELETE"
        assert unlike.path == "/me/library"
        assert dict(unlike.params) == {"uris": "spotify:track:111"}

    def test_follow_calls_carry_artist_uris_in_the_query(self) -> None:
        built = make_plan("unfollow_all")
        call = engine.write_call_for(built, built.items, 0)
        assert call.method == "DELETE"
        assert call.path == "/me/library"
        assert dict(call.params) == {"uris": "spotify:artist:1"}
        assert call.json is None

    def test_a_playlist_removal_carries_the_uris_as_items(self) -> None:
        built = make_plan("remove_liked")
        call = engine.write_call_for(built, built.items, 0)
        assert call.method == "DELETE"
        assert call.path == "/playlists/PLAYLIST/items"
        assert call.json == {"items": [{"uri": "spotify:track:111"}]}

    def test_calls_for_is_the_whole_plan_in_order(self) -> None:
        built = make_plan("like_all", many_rows(120))
        calls = engine.calls_for(built)
        assert [call.items for call in calls] == [50, 50, 20]
        assert all(call.method == "PUT" for call in calls)

    def test_calls_for_a_playlist_without_a_spotify_id_is_empty(self) -> None:
        built = make_plan("remove_liked", playlist_spotify_id=None)
        assert engine.calls_for(built) == ()


# ---------------------------------------------------------------------------
# The dry run — the fourth acceptance clause
# ---------------------------------------------------------------------------


class TestDryRun:
    """A dry run performs no writes — and is the default."""

    def test_dry_run_is_the_default(self) -> None:
        client = RecordingClient()
        audit = RecordingAudit()
        run = run_execute(engine.execute(make_plan("like_all"), client, audit=audit))
        assert run.dry_run is True
        assert run.status == "dry_run"

    def test_dry_run_touches_neither_the_client_nor_the_audit(self) -> None:
        class Exploding:
            async def send(self, call: engine.WriteCall) -> None:
                raise AssertionError("a dry run must not send anything")

        class ExplodingAudit:
            async def record(self, audit_row: engine.BatchAudit) -> None:
                raise AssertionError("a dry run must not write an audit row")

        run = run_execute(
            engine.execute(
                make_plan("like_all"), Exploding(), dry_run=True, audit=ExplodingAudit()
            )
        )
        assert run.applied == 0
        assert run.batches == ()
        assert run.status == "dry_run"

    def test_dry_run_returns_the_requests_a_real_run_would_send(self) -> None:
        run = run_execute(engine.execute(make_plan("like_all", many_rows(120)), None))
        assert [call.items for call in run.calls] == [50, 50, 20]
        assert all(call.method == "PUT" for call in run.calls)

    def test_a_dry_run_is_allowed_while_the_capability_is_missing(self) -> None:
        """A dry run sends nothing, so A-11's refusal does not apply to it."""
        report = scope_report("")  # measured, nothing granted
        run = run_execute(
            engine.execute(make_plan("like_all"), None, dry_run=True, report=report)
        )
        assert run.status == "dry_run"


# ---------------------------------------------------------------------------
# Backoff — the second acceptance clause, second half
# ---------------------------------------------------------------------------


class TestBackoff:
    """Retries, the delay policy, and what is not retried."""

    def test_a_rate_limit_is_retried_and_its_retry_after_is_honoured(self) -> None:
        built = make_plan("like_all")
        client = RecordingClient(
            failures_by_attempt={
                1: engine.RateLimited("429", retry_after=0.25),
                2: engine.RateLimited("429"),
            }
        )
        sleeps = Sleeps()
        run = run_execute(
            engine.execute(
                built, client, dry_run=False, audit=RecordingAudit(), sleep=sleeps
            )
        )
        assert run.status == "ok"
        assert run.applied == 1
        assert len(client.calls) == 3
        assert sleeps.seconds == [0.25, 2.0]
        assert run.batches[0].attempts == 3

    def test_a_transient_failure_is_retried_with_exponential_backoff(self) -> None:
        built = make_plan("like_all")
        client = RecordingClient(
            failures_by_attempt={
                1: engine.WriteFailed("503", retryable=True),
                2: engine.WriteFailed("503", retryable=True),
            }
        )
        sleeps = Sleeps()
        run = run_execute(
            engine.execute(
                built, client, dry_run=False, audit=RecordingAudit(), sleep=sleeps
            )
        )
        assert run.status == "ok"
        assert sleeps.seconds == [1.0, 2.0]

    def test_a_permanent_failure_is_not_retried(self) -> None:
        built = make_plan("like_all")
        client = RecordingClient(
            failures_by_attempt={1: engine.WriteFailed("403", retryable=False)}
        )
        sleeps = Sleeps()
        run = run_execute(
            engine.execute(
                built, client, dry_run=False, audit=RecordingAudit(), sleep=sleeps
            )
        )
        assert len(client.calls) == 1
        assert sleeps.seconds == []
        assert run.status == "error"
        assert run.batches[0].error == "403"

    def test_a_batch_is_given_up_on_after_max_attempts(self) -> None:
        built = make_plan("like_all")
        client = RecordingClient(
            failures_by_attempt={
                1: engine.WriteFailed("503", retryable=True),
                2: engine.WriteFailed("503", retryable=True),
                3: engine.WriteFailed("503", retryable=True),
            }
        )
        sleeps = Sleeps()
        run = run_execute(
            engine.execute(
                built,
                client,
                dry_run=False,
                audit=RecordingAudit(),
                sleep=sleeps,
                max_attempts=3,
            )
        )
        assert len(client.calls) == 3
        assert sleeps.seconds == [1.0, 2.0]
        assert run.status == "error"

    def test_one_bad_batch_does_not_stop_the_next(self) -> None:
        built = make_plan("like_all", many_rows(120))
        client = RecordingClient(
            failures_by_attempt={1: engine.WriteFailed("403", retryable=False)}
        )
        run = run_execute(
            engine.execute(
                built, client, dry_run=False, audit=RecordingAudit(), sleep=Sleeps()
            )
        )
        assert len(client.calls) == 3
        assert run.applied == 70
        assert run.status == "partial"
        assert [batch.status for batch in run.batches] == ["error", "ok", "ok"]

    def test_the_delay_is_capped(self) -> None:
        built = make_plan("like_all")
        client = RecordingClient(
            failures_by_attempt={
                1: engine.RateLimited("429", retry_after=9999.0),
                2: engine.RateLimited("429"),
            }
        )
        sleeps = Sleeps()
        run_execute(
            engine.execute(
                built, client, dry_run=False, audit=RecordingAudit(), sleep=sleeps
            )
        )
        assert sleeps.seconds[0] == engine.MAX_DELAY_SECONDS


# ---------------------------------------------------------------------------
# The audit — the third acceptance clause
# ---------------------------------------------------------------------------


class TestAudit:
    """Every batch writes one row, success or failure."""

    def test_one_audit_row_per_batch(self) -> None:
        built = make_plan("like_all", many_rows(120))
        audit = RecordingAudit()
        run = run_execute(
            engine.execute(
                built, RecordingClient(), dry_run=False, audit=audit, sleep=Sleeps()
            )
        )
        assert len(audit.rows) == 3
        assert [row.items for row in audit.rows] == [50, 50, 20]
        assert [row.index for row in audit.rows] == [0, 1, 2]
        assert all(row.total_batches == 3 for row in audit.rows)
        assert all(row.status == "ok" for row in audit.rows)
        assert run.status == "ok"

    def test_a_failed_batch_still_writes_its_audit_row(self) -> None:
        built = make_plan("like_all")
        client = RecordingClient(
            failures_by_attempt={1: engine.WriteFailed("403", retryable=False)}
        )
        audit = RecordingAudit()
        run = run_execute(
            engine.execute(built, client, dry_run=False, audit=audit, sleep=Sleeps())
        )
        assert len(audit.rows) == 1
        assert audit.rows[0].status == "error"
        assert audit.rows[0].error == "403"
        assert run.batches[0].audited is True

    def test_an_audit_row_names_the_items_it_covers(self) -> None:
        built = make_plan("like_all")
        audit = RecordingAudit()
        run_execute(
            engine.execute(
                built, RecordingClient(), dry_run=False, audit=audit, sleep=Sleeps()
            )
        )
        assert audit.rows[0].keys == ("222",)
        assert audit.rows[0].details()["op"] == "like_all"
        assert audit.rows[0].details()["playlist_id"] == 7

    def test_a_failed_audit_is_reported_rather_than_swallowed(self) -> None:
        built = make_plan("like_all")
        audit = RecordingAudit(fail_on={0})
        run = run_execute(
            engine.execute(
                built, RecordingClient(), dry_run=False, audit=audit, sleep=Sleeps()
            )
        )
        assert run.batches[0].audited is False
        assert run.status == "partial"
        assert run.reason and "audit row" in run.reason

    def test_the_default_sink_writes_one_learning_runs_row_per_batch(self) -> None:
        """The repository's own audit trail, and the mapping into it."""
        from spotify_ai.db.models import LearningRun

        class FakeSession:
            def __init__(self) -> None:
                self.added: list[Any] = []
                self.commits = 0

            def add(self, obj: Any) -> None:
                self.added.append(obj)

            async def commit(self) -> None:
                self.commits += 1

        session = FakeSession()
        sink = engine.LearningRunSink(session)
        built = make_plan("like_all", many_rows(120))
        run = run_execute(
            engine.execute(
                built, RecordingClient(), dry_run=False, audit=sink, sleep=Sleeps()
            )
        )
        assert run.status == "ok"
        assert session.commits == 3
        assert len(session.added) == 3
        assert all(isinstance(obj, LearningRun) for obj in session.added)
        assert [obj.kind for obj in session.added] == ["bulk_sync.like_all"] * 3
        assert [obj.items_processed for obj in session.added] == [50, 50, 20]
        assert session.added[0].details["total_batches"] == 3


# ---------------------------------------------------------------------------
# Refusals — the write path's gates
# ---------------------------------------------------------------------------


class TestRefusals:
    """The four reasons a non-dry run sends nothing."""

    def test_a_measurably_missing_capability_refuses_the_write(self) -> None:
        report = scope_report("")  # measured; nothing granted
        run = run_execute(
            engine.execute(
                make_plan("like_all"), RecordingClient(), dry_run=False, report=report
            )
        )
        assert run.status == "refused"
        assert run.reason and "user-library-modify" in run.reason

    def test_an_unmeasured_token_does_not_refuse_a_write(self) -> None:
        """A-11: absence of measurement must not break a write that would work."""
        report = spotify_scopes.build_report(None)
        client = RecordingClient()
        run = run_execute(
            engine.execute(
                make_plan("like_all"),
                client,
                dry_run=False,
                audit=RecordingAudit(),
                report=report,
                sleep=Sleeps(),
            )
        )
        assert run.status == "ok"
        assert len(client.calls) == 1

    def test_a_truncated_plan_is_refused(self) -> None:
        run = run_execute(
            engine.execute(
                make_plan("like_all", truncated=True), RecordingClient(), dry_run=False
            )
        )
        assert run.status == "refused"
        assert run.reason and "floor" in run.reason

    def test_a_plan_with_nothing_to_do_sends_nothing(self) -> None:
        rows = (row(1, track_id=1, liked=True),)
        client = RecordingClient()
        run = run_execute(
            engine.execute(
                make_plan("like_all", rows),
                client,
                dry_run=False,
                audit=RecordingAudit(),
            )
        )
        assert run.status == "ok"
        assert client.calls == []
        assert run.reason and "nothing to do" in run.reason

    def test_a_missing_client_refuses_rather_than_pretending(self) -> None:
        run = run_execute(engine.execute(make_plan("like_all"), None, dry_run=False))
        assert run.status == "refused"
        assert run.reason


# ---------------------------------------------------------------------------
# The scope view — A-11's two rules, kept apart
# ---------------------------------------------------------------------------


class TestTheScopeView:
    """``hidden`` and ``refuses`` are different questions."""

    def test_a_granted_capability_is_usable(self) -> None:
        report = scope_report("user-library-modify")
        view = scope.capability_view(report.as_dict(), "library_write")
        assert view.state == scope.STATE_GRANTED
        assert view.granted is True
        assert view.hidden is False
        assert view.refuses is False

    def test_a_measured_missing_capability_hides_and_refuses(self) -> None:
        report = scope_report("")
        view = scope.capability_view(report.as_dict(), "library_write")
        assert view.state == scope.STATE_HIDDEN
        assert view.measured is True
        assert view.hidden is True
        assert view.refuses is True
        assert view.reason

    def test_an_unmeasured_token_hides_but_does_not_refuse(self) -> None:
        report = spotify_scopes.build_report(None)
        view = scope.capability_view(report.as_dict(), "library_write")
        assert view.state == scope.STATE_NOT_MEASURED
        assert view.measured is False
        assert view.hidden is True
        assert view.refuses is False

    def test_an_absent_report_is_not_measured_not_missing(self) -> None:
        view = scope.capability_view(None, "library_write")
        assert view.state == scope.STATE_NOT_MEASURED
        assert view.refuses is False

    def test_a_report_object_is_read_the_same_way_as_its_dictionary(self) -> None:
        report = scope_report("user-follow-modify")
        from_object = scope.capability_view(report, "follow_write")
        from_dict = scope.capability_view(report.as_dict(), "follow_write")
        assert from_object == from_dict
        assert from_object.granted is True

    def test_an_unreadable_report_hides_rather_than_raises(self) -> None:
        class Broken:
            def capability(self, key: str) -> Any:
                raise RuntimeError("boom")

        view = scope.capability_view(Broken(), "library_write")
        assert view.state == scope.STATE_NOT_MEASURED
        assert view.granted is False


# ---------------------------------------------------------------------------
# The real client — its shapes, against httpx.MockTransport
# ---------------------------------------------------------------------------


class TestTheRealClient:
    """The default client, exercised over a mock transport: no account involved."""

    def _client(self, handler: Any) -> Any:
        return bulk_client.SpotifyBulkWriteClient(
            "token-not-used", transport=httpx.MockTransport(handler)
        )

    def test_a_put_carries_the_bearer_token_and_the_json_body(self) -> None:
        seen: dict[str, Any] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["method"] = request.method
            seen["url"] = str(request.url)
            seen["auth"] = request.headers.get("Authorization")
            seen["body"] = request.content.decode()
            return httpx.Response(200)

        built = make_plan("like_all")
        call = engine.write_call_for(built, built.items, 0)
        asyncio.run(self._client(handler).send(call))
        assert seen["method"] == "PUT"
        assert (
            seen["url"]
            == "https://api.spotify.com/v1/me/library?uris=spotify%3Atrack%3A222"
        )
        assert seen["auth"] == "Bearer token-not-used"
        assert seen["body"] == ""

    def test_a_429_becomes_a_rate_limit_with_its_retry_after(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(429, headers={"Retry-After": "3"})

        built = make_plan("like_all")
        call = engine.write_call_for(built, built.items, 0)
        with pytest.raises(engine.RateLimited) as caught:
            asyncio.run(self._client(handler).send(call))
        assert caught.value.retry_after == 3.0

    def test_a_500_is_retryable_and_a_403_is_not(self) -> None:
        built = make_plan("like_all")
        call = engine.write_call_for(built, built.items, 0)

        def five_hundred(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503)

        with pytest.raises(engine.WriteFailed) as server:
            asyncio.run(self._client(five_hundred).send(call))
        assert server.value.retryable is True

        def forbidden(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                403, json={"error": {"message": "Insufficient scope"}}
            )

        with pytest.raises(engine.WriteFailed) as client_error:
            asyncio.run(self._client(forbidden).send(call))
        assert client_error.value.retryable is False
        assert "Insufficient scope" in str(client_error.value)

    def test_a_transport_error_is_retryable(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("no route to host")

        built = make_plan("like_all")
        call = engine.write_call_for(built, built.items, 0)
        with pytest.raises(engine.WriteFailed) as caught:
            asyncio.run(self._client(handler).send(call))
        assert caught.value.retryable is True

    def test_build_client_refuses_an_empty_token(self) -> None:
        assert bulk_client.build_client(None) is None
        assert bulk_client.build_client("  ") is None
        assert bulk_client.build_client("t") is not None


# ---------------------------------------------------------------------------
# The preview payload
# ---------------------------------------------------------------------------


class TestThePreviewPayload:
    """The wire shape: counts plus a sample, never a sample as a total."""

    def _read(self, rows: tuple[SyncRow, ...]) -> Any:
        return preview.PlaylistSyncRead(
            playlist_id=7,
            name="Fixture",
            spotify_id="PLAYLIST",
            rows=rows,
            rows_total=len(rows),
            truncated=False,
        )

    def test_the_preview_carries_all_six_operations(self) -> None:
        built = preview.build_preview(self._read(fixture_rows()), scope_report(""))
        assert built.status == schemas.STATUS_OK
        assert [entry.op for entry in built.ops] == list(SYNC_OPS)
        assert built.op("like_all") is not None
        assert built.op("nope") is None

    def test_the_sample_is_capped_and_says_so(self) -> None:
        built = preview.build_preview(self._read(many_rows(120)), scope_report(""))
        entry = built.op("like_all")
        assert entry.count == 120
        assert len(entry.items) == ops.SAMPLE_LIMIT_DEFAULT
        assert entry.items_truncated is True
        assert entry.sample_label == f"the first {ops.SAMPLE_LIMIT_DEFAULT} of 120"

    def test_a_complete_list_says_all(self) -> None:
        entry = preview.build_preview(self._read(fixture_rows()), scope_report("")).op(
            "like_all"
        )
        assert entry.items_truncated is False
        assert entry.sample_label == f"all {entry.count}"

    def test_the_capability_state_rides_on_every_operation(self) -> None:
        built = preview.build_preview(
            self._read(fixture_rows()), scope_report("user-library-modify")
        )
        assert built.op("like_all").capability_state == scope.STATE_GRANTED
        assert built.op("like_all").executable is True
        assert built.op("follow_all").capability_state == scope.STATE_HIDDEN
        assert built.op("follow_all").executable is False
        assert built.op("remove_liked").capability_state == scope.STATE_HIDDEN

    def test_a_truncated_read_is_flagged_on_the_preview_and_every_operation(
        self,
    ) -> None:
        read = preview.PlaylistSyncRead(
            playlist_id=7,
            name="Huge",
            spotify_id="P",
            rows=many_rows(3),
            rows_total=MAX_SYNC_ROWS + 1,
            truncated=True,
        )
        built = preview.build_preview(read, scope_report(""))
        assert built.exact is False
        assert built.notes
        assert all(entry.exact is False for entry in built.ops)

    def test_the_run_view_reads_back_every_batch(self) -> None:
        built = make_plan("like_all", many_rows(120))
        run = run_execute(
            engine.execute(
                built,
                RecordingClient(
                    failures_by_attempt={1: engine.WriteFailed("403", retryable=False)}
                ),
                dry_run=False,
                audit=RecordingAudit(),
                sleep=Sleeps(),
            )
        )
        view = preview.run_view(run)
        assert view.status == "partial"
        assert view.applied == 70
        assert [batch.status for batch in view.batches] == ["error", "ok", "ok"]
        assert view.audited_batches == 3
        assert view.batches[0].error == "403"

    def test_a_missing_playlist_preview_says_missing(self) -> None:
        built = preview.missing_preview(999)
        assert built.status == schemas.STATUS_MISSING_PLAYLIST
        assert built.ops == ()


# ---------------------------------------------------------------------------
# The surface
# ---------------------------------------------------------------------------


class _FakeSession:
    """A session that never touches a database, for the route tests."""

    def __init__(self) -> None:
        self.added: list[Any] = []
        self.commits = 0

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    async def commit(self) -> None:
        self.commits += 1

    async def rollback(self) -> None:
        return None


def _read_fixture(playlist_id: int = 7) -> Any:
    return preview.PlaylistSyncRead(
        playlist_id=playlist_id,
        name="Fixture",
        spotify_id="PLAYLIST",
        rows=fixture_rows(),
        rows_total=5,
        truncated=False,
    )


def page_client(
    *,
    report: Any = None,
    db_available: bool = True,
    session: Any = None,
) -> TestClient:
    """The pages router on a minimal app, with the database faked out."""
    app = FastAPI()
    app.state.db_available = db_available
    if report is not None:
        app.state.spotify_scope_report = report
    app.include_router(pages.router)
    app.dependency_overrides[get_db] = lambda: session or _FakeSession()
    # ``follow_redirects=False``: the run route's whole answer *is* its Location,
    # and following it would hide the code the page is supposed to report.
    return TestClient(app, raise_server_exceptions=False, follow_redirects=False)


def _patch_read(monkeypatch: pytest.MonkeyPatch, *, read: Any = _DERIVED) -> None:
    """Patch the POST path's read (the GET goes through ``preview_for``)."""

    async def fake_read(db: Any, playlist_id: int, **kwargs: Any) -> Any:
        return _read_fixture(playlist_id) if read is _DERIVED else read

    monkeypatch.setattr(pages.bulk_preview, "read_playlist", fake_read)


def _patch_preview_for(
    monkeypatch: pytest.MonkeyPatch,
    *,
    read: Any = _DERIVED,
    error: Exception | None = None,
) -> None:
    """Patch the GET path's read-and-plan, keeping the real assembly in place."""

    async def fake_preview_for(db: Any, playlist_id: int, report: Any = None) -> Any:
        if error is not None:
            raise error
        chosen = _read_fixture(playlist_id) if read is _DERIVED else read
        if chosen is None:
            return preview.missing_preview(playlist_id)
        return preview.build_preview(chosen, report)

    monkeypatch.setattr(pages.bulk_preview, "preview_for", fake_preview_for)


class TestThePage:
    """The route, the counts it renders, and the run it gates."""

    def test_the_sync_block_is_a_page_with_its_own_route(self) -> None:
        route = next(
            route
            for route in pages.router.routes
            if getattr(route, "path", None) == "/playlist/{playlist_id}/sync"
        )
        assert "GET" in route.methods
        assert route.include_in_schema is False
        # Three segments deep, so the single-segment page sweeps (B-2's tab bar,
        # B-4's offline shell) keep naming exactly the pages they named before.
        assert len([part for part in route.path.strip("/").split("/") if part]) == 3

    def test_the_run_route_is_a_post_and_is_not_in_the_schema(self) -> None:
        route = next(
            route
            for route in pages.router.routes
            if getattr(route, "path", None) == "/playlist/{playlist_id}/sync/run"
        )
        assert "POST" in route.methods
        assert route.include_in_schema is False

    def test_the_route_renders_the_template_that_ships(self) -> None:
        assert SYNC_TEMPLATE.is_file()
        assert "sync.html" in inspect.getsource(pages.page_playlist_sync)
        assert SYNC_TEMPLATE.read_text(encoding="utf-8").startswith(
            '{% extends "base.html" %}'
        )

    def test_the_template_carries_no_behaviour_of_its_own(self) -> None:
        template = SYNC_TEMPLATE.read_text(encoding="utf-8")
        assert "<script" not in template
        assert "onclick" not in template
        assert "hx-" not in template

    def test_every_operation_renders_its_exact_count(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _patch_preview_for(monkeypatch)
        body = page_client(report=scope_report("")).get("/playlist/7/sync").text
        assert len(re.findall(r'data-testid="sync-op"', body)) == 6
        for op in SYNC_OPS:
            assert f'data-op="{op}"' in body
            assert f'data-testid="sync-count-{op}"' in body
        assert re.search(r'data-testid="sync-count-like_all">1<', body)
        assert re.search(r'data-testid="sync-count-unlike_all">1<', body)
        assert re.search(r'data-testid="sync-count-follow_all">0<', body)
        assert re.search(r'data-testid="sync-count-unfollow_all">1<', body)
        assert re.search(r'data-testid="sync-count-remove_liked">1<', body)
        assert re.search(r'data-testid="sync-count-remove_unliked">1<', body)

    def test_a_hidden_capability_is_stated_with_a11_s_reason(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _patch_preview_for(monkeypatch)
        body = page_client(report=scope_report("")).get("/playlist/7/sync").text
        assert 'data-testid="sync-hidden-like_all"' in body
        assert 'data-state="hidden"' in body
        assert "user-library-modify" in body

    def test_the_write_control_is_offered_only_when_the_capability_is_granted(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _patch_preview_for(monkeypatch)
        hidden = page_client(report=scope_report("")).get("/playlist/7/sync").text
        assert 'data-testid="sync-run-like_all"' not in hidden
        assert 'data-testid="sync-dry-like_all"' in hidden

        granted = (
            page_client(report=scope_report("user-library-modify").as_dict())
            .get("/playlist/7/sync")
            .text
        )
        assert 'data-testid="sync-run-like_all"' in granted
        assert "Apply 1 change(s)" in granted

    def test_an_absent_report_hides_the_write_and_says_not_measured(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _patch_preview_for(monkeypatch)
        body = page_client(report=None).get("/playlist/7/sync").text
        assert 'data-testid="sync-run-like_all"' not in body
        assert 'data-state="not_measured"' in body

    def test_a_missing_playlist_is_a_404(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _patch_preview_for(monkeypatch, read=None)
        response = page_client(report=scope_report("")).get("/playlist/999/sync")
        assert response.status_code == 404
        assert "999" in response.text

    def test_a_failed_read_is_a_banner_not_a_404(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _patch_preview_for(monkeypatch, error=RuntimeError("boom"))
        response = page_client(report=scope_report("")).get("/playlist/7/sync")
        assert response.status_code == 200
        assert 'class="degraded-banner"' in response.text
        assert 'data-testid="sync-ops"' not in response.text

    def test_a_database_the_probe_knows_is_down_renders_the_banner_without_asking(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[int] = []

        async def fake_preview_for(
            db: Any, playlist_id: int, report: Any = None
        ) -> Any:
            calls.append(playlist_id)
            return preview.build_preview(_read_fixture(playlist_id), report)

        monkeypatch.setattr(pages.bulk_preview, "preview_for", fake_preview_for)
        response = page_client(report=scope_report(""), db_available=False).get(
            "/playlist/7/sync"
        )
        assert response.status_code == 200
        assert 'class="degraded-banner"' in response.text
        assert calls == []

    def test_the_playlist_page_carries_the_link_to_the_sync_tools(self) -> None:
        source_html = PLAYLIST_TEMPLATE.read_text(encoding="utf-8")
        assert 'data-testid="playlist-sync-link"' in source_html
        assert 'href="/playlist/{{ playlist.id }}/sync"' in source_html


class TestTheRunRoute:
    """The POST: dry-run by default, and the four gates."""

    def test_an_unknown_operation_is_refused(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _patch_read(monkeypatch)
        response = page_client(report=scope_report("")).post(
            "/playlist/7/sync/run", data={"op": "like_everything"}
        )
        assert response.status_code == 303
        assert "result=unknown-operation" in response.headers["location"]

    def test_a_dry_run_is_the_default_and_sends_nothing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _patch_read(monkeypatch)
        sent: list[Any] = []

        class Exploding:
            async def send(self, call: engine.WriteCall) -> None:
                sent.append(call)
                raise AssertionError("the default run must not send anything")

        async def fake_client(request: Any) -> Any:
            return Exploding()

        monkeypatch.setattr(pages, "_sync_write_client", fake_client)
        response = page_client(report=scope_report("user-library-modify")).post(
            "/playlist/7/sync/run", data={"op": "like_all"}
        )
        assert response.status_code == 200
        assert sent == []
        assert 'data-status="dry_run"' in response.text
        assert "Dry run" in response.text
        assert "PUT /me/library" in response.text

    def test_a_write_without_the_stated_count_is_refused(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _patch_read(monkeypatch)
        response = page_client(report=scope_report("user-library-modify")).post(
            "/playlist/7/sync/run",
            data={"op": "like_all", "dry_run": "0", "confirm": "99"},
        )
        assert response.status_code == 303
        assert "result=count-mismatch" in response.headers["location"]

    def test_a_write_is_refused_while_the_capability_is_measurably_missing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _patch_read(monkeypatch)
        built: list[Any] = []

        async def fake_client(request: Any) -> Any:
            built.append(request)
            return RecordingClient()

        monkeypatch.setattr(pages, "_sync_write_client", fake_client)
        response = page_client(report=scope_report("")).post(
            "/playlist/7/sync/run",
            data={"op": "like_all", "dry_run": "0", "confirm": "1"},
        )
        assert response.status_code == 303
        assert "result=refused" in response.headers["location"]
        assert built == [], "no client may be built for a refused write"

    def test_a_write_audits_every_batch_and_sends_it_through_the_client(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The triad end to end — with a fake client and a fake session."""
        session = _FakeSession()
        _patch_read(monkeypatch)
        client = RecordingClient()

        async def fake_client(request: Any) -> Any:
            return client

        monkeypatch.setattr(pages, "_sync_write_client", fake_client)
        response = page_client(
            report=scope_report("user-library-modify"), session=session
        ).post(
            "/playlist/7/sync/run",
            data={"op": "like_all", "dry_run": "0", "confirm": "1"},
        )
        assert response.status_code == 303
        assert "result=ok" in response.headers["location"]
        assert len(client.calls) == 1
        assert client.calls[0].path == "/me/library"
        assert session.commits == 1
        assert [obj.kind for obj in session.added] == ["bulk_sync.like_all"]

    def test_a_missing_playlist_on_the_run_route_is_reported(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _patch_read(monkeypatch, read=None)
        response = page_client(report=scope_report("")).post(
            "/playlist/999/sync/run", data={"op": "like_all"}
        )
        assert response.status_code == 303
        assert "result=missing-playlist" in response.headers["location"]

    def test_a_write_on_a_playlist_edit_never_builds_a_client_without_the_scope(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _patch_read(monkeypatch)
        built: list[Any] = []

        async def fake_client(request: Any) -> Any:
            built.append(request)
            return RecordingClient()

        monkeypatch.setattr(pages, "_sync_write_client", fake_client)
        response = page_client(report=scope_report("")).post(
            "/playlist/7/sync/run",
            data={"op": "remove_liked", "dry_run": "0", "confirm": "1"},
        )
        assert response.status_code == 303
        assert "result=refused" in response.headers["location"]
        assert built == []


# ---------------------------------------------------------------------------
# The live database — every count re-derived from raw SQL
# ---------------------------------------------------------------------------


def _run_live(coro: Any) -> Any:
    """Run one read-only check against the campaign's database, or skip."""

    async def run() -> Any:
        from spotify_ai.db.session import async_engine

        engine_ = create_async_engine(async_engine.url, poolclass=NullPool)
        try:
            async with AsyncSession(engine_) as session:
                return await coro(session)
        finally:
            await engine_.dispose()

    try:
        return asyncio.run(run())
    except (SQLAlchemyError, OSError) as exc:
        pytest.skip(f"the campaign's database is unreachable: {exc}")


async def _a_real_playlist(session: Any) -> int:
    """A real playlist with a Spotify id, liked and unliked rows, and a sane length.

    The Spotify id matters: a playlist the import could only identify with a
    synthetic ``local:`` one (KI-027) has no request path, so the two playlist
    operations cannot be planned for it at all.  948 of the 1,739 imported
    playlists carry a real ``spotify:playlist:`` id (measured 2026-09-29), so the
    fixture is the common case rather than a lucky one.
    """
    found = (
        await session.execute(
            text(
                """
                SELECT pt.playlist_id
                FROM playlist_tracks pt
                JOIN user_playlists p ON p.id = pt.playlist_id
                LEFT JOIN saved_tracks st ON st.track_id = pt.track_id
                WHERE p.spotify_id LIKE 'spotify:playlist:%'
                GROUP BY pt.playlist_id
                HAVING count(*) BETWEEN 20 AND 500
                   AND count(*) FILTER (WHERE st.track_id IS NOT NULL) > 0
                   AND count(*) FILTER (WHERE st.track_id IS NULL) > 0
                ORDER BY count(*) DESC
                LIMIT 1
                """
            )
        )
    ).first()
    if found is None:
        pytest.skip("no real playlist in this library mixes liked and unliked rows")
    return int(found[0])


async def _raw_facts(session: Any, playlist_id: int) -> dict[str, int]:
    """The six counts, derived from raw SQL rather than from the code under test.

    The artist half counts **distinct Spotify identities**, not distinct
    ``artists.id`` rows: a follow call takes a Spotify artist id, and the
    catalogue holds 121 groups of ``artists`` rows that share one (measured
    2026-09-29, 19,651 artists), so grouping by the row id would overcount an
    operation that sends the same id twice.  The identity rule is therefore
    restated here in SQL, deliberately — it is the thing the two are supposed to
    agree about.
    """
    row_ = (
        (
            await session.execute(
                text(
                    """
                SELECT
                    (SELECT count(*) FROM playlist_tracks WHERE playlist_id = :pid) AS rows_total,
                    count(DISTINCT pt.track_id) FILTER (
                        WHERE t.spotify_uri LIKE 'spotify:track:%'
                          AND st.track_id IS NOT NULL
                    ) AS liked_tracks,
                    count(DISTINCT pt.track_id) FILTER (
                        WHERE t.spotify_uri LIKE 'spotify:track:%'
                          AND st.track_id IS NULL
                    ) AS unliked_tracks,
                    count(DISTINCT COALESCE(
                        NULLIF(a.spotify_id, ''),
                        CASE WHEN a.spotify_uri LIKE 'spotify:artist:%'
                             THEN substring(a.spotify_uri from 16) END
                    )) FILTER (
                        WHERE (a.spotify_id IS NOT NULL OR a.spotify_uri LIKE 'spotify:artist:%')
                          AND fa.artist_id IS NOT NULL
                    ) AS followed_artists,
                    count(DISTINCT COALESCE(
                        NULLIF(a.spotify_id, ''),
                        CASE WHEN a.spotify_uri LIKE 'spotify:artist:%'
                             THEN substring(a.spotify_uri from 16) END
                    )) FILTER (
                        WHERE (a.spotify_id IS NOT NULL OR a.spotify_uri LIKE 'spotify:artist:%')
                          AND fa.artist_id IS NULL
                    ) AS unfollowed_artists
                FROM playlist_tracks pt
                LEFT JOIN tracks t ON t.id = pt.track_id
                LEFT JOIN artists a ON a.id = t.artist_id
                LEFT JOIN saved_tracks st ON st.track_id = pt.track_id
                LEFT JOIN followed_artists fa ON fa.artist_id = t.artist_id
                WHERE pt.playlist_id = :pid
                """
                ).bindparams(pid=playlist_id)
            )
        )
        .mappings()
        .first()
    )
    assert row_ is not None
    return {key: int(value) for key, value in dict(row_).items()}


@pytest.mark.live
class TestLiveDatabase:
    """D-7's counts measured against the campaign's real playlists.

    Every expected number comes from raw SQL, never from the code under test: the
    two are supposed to agree, and this is the reason to believe it.  Read-only —
    the client is never built and nothing is written.
    """

    def test_every_count_matches_raw_sql(self) -> None:
        async def check(session: Any) -> dict[str, Any]:
            playlist_id = await _a_real_playlist(session)
            read = await preview.read_playlist(session, playlist_id)
            assert read is not None
            built = preview.build_preview(read)
            return {
                "playlist_id": playlist_id,
                "preview": built,
                "facts": await _raw_facts(session, playlist_id),
                "read": read,
            }

        data = _run_live(check)
        built = data["preview"]
        facts = data["facts"]

        assert built.status == schemas.STATUS_OK
        assert built.exact is True
        assert built.rows_read == facts["rows_total"]
        assert built.rows_total == facts["rows_total"]

        assert built.op("like_all").count == facts["unliked_tracks"]
        assert built.op("unlike_all").count == facts["liked_tracks"]
        assert built.op("remove_liked").count == facts["liked_tracks"]
        assert built.op("remove_unliked").count == facts["unliked_tracks"]
        assert built.op("follow_all").count == facts["unfollowed_artists"]
        assert built.op("unfollow_all").count == facts["followed_artists"]

    def test_the_sample_never_stands_in_for_the_count(self) -> None:
        async def check(session: Any) -> Any:
            playlist_id = await _a_real_playlist(session)
            read = await preview.read_playlist(session, playlist_id)
            assert read is not None
            return preview.build_preview(read)

        built = _run_live(check)
        for entry in built.ops:
            assert len(entry.items) <= ops.SAMPLE_LIMIT_DEFAULT
            assert entry.items_truncated == (entry.count > ops.SAMPLE_LIMIT_DEFAULT)

    def test_a_real_playlist_is_read_whole_and_never_truncated(self) -> None:
        async def check(session: Any) -> Any:
            playlist_id = await _a_real_playlist(session)
            return await preview.read_playlist(session, playlist_id)

        read = _run_live(check)
        assert read is not None
        assert read.truncated is False
        assert len(read.rows) == read.rows_total
