"""Unit tests for the continuous Spotify ingest subsystem.

Everything here runs offline: the Spotify client is faked and the ORM queries
are compiled rather than executed.  The regression these tests exist for is the
genre selector — it once counted rows in ``tracks`` (the size of the local
library) while claiming to rank by play volume, which silently skipped 1,498
artists the account actually listens to.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy.dialects import postgresql

from spotify_ai.services.ingest_service import (
    SOURCE_INTERVALS,
    SpotifyIngestService,
)


def compiled(stmt: Any) -> str:
    """Render *stmt* as the SQL Postgres would receive."""
    return str(stmt.compile(dialect=postgresql.dialect()))


class FakeResponse:
    def __init__(self, payload: dict[str, Any], status_code: int = 200, headers=None):
        self._payload = payload
        self.status_code = status_code
        self.headers = headers or {}
        self.text = str(payload)

    def json(self) -> dict[str, Any]:
        return self._payload


class FakeClient:
    """Records the URLs it was asked for and replays canned responses."""

    def __init__(self, responses: list[FakeResponse]):
        self._responses = list(responses)
        self.calls: list[tuple[str, dict[str, Any] | None]] = []

    def get(self, url: str, headers=None, params=None) -> FakeResponse:
        self.calls.append((url, params))
        if not self._responses:
            raise AssertionError(f"unexpected extra GET {url}")
        return self._responses.pop(0)


class TestGenreSelectionQuery:
    """The pending-artist selector must rank by real plays."""

    def test_counts_plays_from_listening_history(self):
        sql = compiled(SpotifyIngestService._genre_pending_statement(5))
        assert "listening_history" in sql, "play counts must come from plays"
        assert "count(listening_history.id)" in sql
        assert "JOIN listening_history" in sql

    def test_does_not_count_library_rows(self):
        """`count(*)` over tracks is the bug this guards against."""
        sql = compiled(SpotifyIngestService._play_counts_subquery(5))
        assert "count(*)" not in sql

    def test_threshold_and_pending_filter(self):
        sql = compiled(SpotifyIngestService._genre_pending_statement(5))
        assert "HAVING count(listening_history.id) >= " in sql
        assert "genre_synced_at IS NULL" in sql

    def test_orders_by_play_volume_desc(self):
        sql = compiled(SpotifyIngestService._genre_pending_statement(5))
        assert "plays DESC" in sql

    def test_min_plays_is_a_bound_parameter(self):
        stmt = SpotifyIngestService._genre_pending_statement(25)
        assert 25 in stmt.compile(dialect=postgresql.dialect()).params.values()

    def test_limit_only_when_max_artists_given(self):
        assert "LIMIT" not in compiled(
            SpotifyIngestService._genre_pending_statement(5, 0)
        )
        assert "LIMIT" in compiled(
            SpotifyIngestService._genre_pending_statement(5, 120)
        )


class TestSourceIntervals:
    def test_interval_table_is_the_documented_one(self):
        assert SOURCE_INTERVALS == {
            "recently_played": 900,
            "liked_songs": 1800,
            "playlists": 21600,
            "followed_artists": 21600,
            "top_items": 86400,
            "artist_genres": 21600,
            # E-6's release rail, whose key and interval are the releases
            # module's own constants (``releases.SOURCE_INTERVAL_SECONDS``).
            "new_releases": 86400,
        }

    def test_every_category_names_a_run(self):
        """A due source with no handler would fail on every tick, silently."""
        assert set(SpotifyIngestService.source_handlers(None)) == set(SOURCE_INTERVALS)

    def test_shortest_interval_is_the_recently_played_poll(self):
        assert min(SOURCE_INTERVALS.values()) == 900


class TestNoTokenPaths:
    """A missing token must never reach the network."""

    @pytest.fixture(autouse=True)
    def _no_token(self, monkeypatch):
        monkeypatch.setattr(
            SpotifyIngestService, "token", classmethod(lambda cls, db: None)
        )

    @pytest.fixture(autouse=True)
    def _no_http(self, monkeypatch):
        import spotify_ai.services.ingest_service as mod

        def boom(*args, **kwargs):  # pragma: no cover - only fires on regression
            raise AssertionError("HTTP must not be attempted without a token")

        monkeypatch.setattr(mod.httpx, "Client", boom)

    @pytest.mark.parametrize(
        "call",
        [
            lambda db: SpotifyIngestService.sync_liked_songs(db, limit=5),
            lambda db: SpotifyIngestService.sync_playlists(db),
            lambda db: SpotifyIngestService.sync_followed_artists(db),
            lambda db: SpotifyIngestService.sync_top_items(db),
            lambda db: SpotifyIngestService.sync_artist_genres(db, max_artists=5),
            lambda db: SpotifyIngestService.sync_recently_played(db, limit=5),
        ],
    )
    def test_returns_no_token_without_raising(self, call):
        assert call(None) == {"status": "no_token"}

    def test_sync_playlists_isolates_individual_playlist_track_failure(
        self, monkeypatch
    ):
        from unittest.mock import MagicMock
        from contextlib import nullcontext

        monkeypatch.setattr(
            "spotify_ai.services.ingest_service.httpx.Client",
            lambda *args, **kwargs: nullcontext(MagicMock()),
        )
        monkeypatch.setattr(SpotifyIngestService, "token", lambda db: "fake-token")
        playlists = [
            {"id": "pl-1", "uri": "spotify:playlist:pl-1", "name": "Bad Playlist"},
            {"id": "pl-2", "uri": "spotify:playlist:pl-2", "name": "Good Playlist"},
        ]
        monkeypatch.setattr(
            SpotifyIngestService, "_paged", lambda *args, **kwargs: playlists
        )

        def mock_get(client, url, token, params=None):
            if "pl-1/tracks" in url:
                raise RuntimeError("502 Server Error on pl-1")
            return {"items": [], "next": None}

        monkeypatch.setattr(SpotifyIngestService, "_get", mock_get)

        db = MagicMock()
        db.execute.return_value.scalar_one_or_none.return_value = None
        db.execute.return_value.scalars.return_value = []
        db.get.return_value = None

        result = SpotifyIngestService.sync_playlists(db)
        assert result["status"] == "success"
        assert result["playlists"] == 2


class TestGet:
    def test_headers_shape(self):
        headers = SpotifyIngestService._headers("tok")
        assert headers["Authorization"] == "Bearer tok"
        assert headers["Accept"] == "application/json"

    def test_retries_once_after_429(self, monkeypatch):
        slept: list[float] = []
        monkeypatch.setattr(
            "spotify_ai.services.ingest_service.time.sleep", slept.append
        )
        client: Any = FakeClient(
            [
                FakeResponse({}, status_code=429, headers={"Retry-After": "3"}),
                FakeResponse({"ok": True}),
            ]
        )
        assert SpotifyIngestService._get(client, "https://x/y", "tok") == {"ok": True}
        assert slept == [3.0]
        assert len(client.calls) == 2

    def test_retry_after_is_capped(self, monkeypatch):
        slept: list[float] = []
        monkeypatch.setattr(
            "spotify_ai.services.ingest_service.time.sleep", slept.append
        )
        client: Any = FakeClient(
            [
                FakeResponse({}, status_code=429, headers={"Retry-After": "600"}),
                FakeResponse({"ok": True}),
            ]
        )
        with pytest.raises(RuntimeError) as excinfo:
            SpotifyIngestService._get(client, "https://x/y", "tok")
        assert "30s cap" in str(excinfo.value)
        assert slept == []
        assert len(client.calls) == 1

    def test_quota_exceeded_aborts_immediately_and_trips_breaker(self, monkeypatch):
        from spotify_ai.services.spotify_rate_limit import (
            SpotifyQuotaExceeded,
            is_quota_blocked,
            reset_rate_limit_state,
            spotify_call_stats,
        )

        reset_rate_limit_state()
        slept: list[float] = []
        monkeypatch.setattr(
            "spotify_ai.services.ingest_service.time.sleep", slept.append
        )
        client: Any = FakeClient(
            [
                FakeResponse(
                    {"error": {"status": 429, "reason": "QUOTA_EXCEEDED"}},
                    status_code=429,
                    headers={"Retry-After": "86400"},
                ),
                FakeResponse({"ok": True}),
            ]
        )
        try:
            with pytest.raises(SpotifyQuotaExceeded):
                SpotifyIngestService._get(
                    client, "https://api.spotify.com/v1/me/playlists", "tok"
                )
            assert len(client.calls) == 1
            assert slept == []
            assert is_quota_blocked() > 0
            stats = spotify_call_stats()
            assert stats["total"] == 1
            assert "/me/playlists" in stats["by_endpoint"]
            # While blocked, no further HTTP request is made at all.
            with pytest.raises(SpotifyQuotaExceeded):
                SpotifyIngestService._get(
                    client, "https://api.spotify.com/v1/me/tracks", "tok"
                )
            assert len(client.calls) == 1
        finally:
            reset_rate_limit_state()

    def test_due_sources_skips_everything_while_quota_blocked(self, monkeypatch):
        from unittest.mock import MagicMock

        from spotify_ai.services.spotify_rate_limit import (
            mark_quota_blocked,
            reset_rate_limit_state,
        )

        reset_rate_limit_state()
        mark_quota_blocked(3600)
        try:
            db = MagicMock()
            assert SpotifyIngestService.due_sources(db) == []
        finally:
            reset_rate_limit_state()

    def test_snapshot_match_skips_db_membership_query(self, monkeypatch):
        from unittest.mock import MagicMock

        from spotify_ai.services.ingest_service import SOURCE_INTERVALS

        assert SOURCE_INTERVALS["playlists"] >= 3600
        db = MagicMock()
        state = MagicMock()
        state.details = {"playlist_snapshots": {"pl-1": "snap-1"}}
        row = MagicMock(id=7, name="Mix", track_count=2)
        db.get.return_value = state
        db.execute.return_value.scalar_one_or_none.return_value = row
        db.execute.return_value.scalars.return_value = []
        monkeypatch.setattr(
            SpotifyIngestService,
            "_state",
            classmethod(lambda cls, db, source: state),
        )
        monkeypatch.setattr(
            SpotifyIngestService,
            "token",
            classmethod(lambda cls, db: "tok"),
        )
        playlist = {
            "id": "pl-1",
            "uri": "spotify:playlist:pl-1",
            "name": "Mix",
            "snapshot_id": "snap-1",
            "tracks": {"total": 2},
        }
        monkeypatch.setattr(
            SpotifyIngestService,
            "_paged",
            classmethod(lambda cls, *args, **kwargs: [playlist]),
        )
        monkeypatch.setattr(
            SpotifyIngestService,
            "_finish_state",
            classmethod(lambda cls, *args, **kwargs: None),
        )
        monkeypatch.setattr(
            SpotifyIngestService,
            "_learning_run",
            classmethod(lambda cls, *args, **kwargs: None),
        )
        db.commit = MagicMock()
        result = SpotifyIngestService.sync_playlists(db)
        assert result["skipped_unchanged"] == 1
        # No PlaylistTrack.position query was executed for the unchanged
        # playlist: snapshot_id matched before any membership read.
        executed = [
            str(call.args[0]) for call in db.execute.call_args_list if call.args
        ]
        assert not any("playlist_tracks" in sql for sql in executed)

    def test_quota_exceeded_raises_immediately_without_retry(self):
        from spotify_ai.services.spotify_rate_limit import (
            is_quota_blocked,
            reset_rate_limit_state,
        )

        reset_rate_limit_state()
        try:
            client: Any = FakeClient(
                [
                    FakeResponse(
                        {"error": {"status": 429, "reason": "QUOTA_EXCEEDED"}},
                        status_code=429,
                        headers={"Retry-After": "7200"},
                    ),
                    FakeResponse({"never": "reached"}),
                ]
            )
            with pytest.raises(RuntimeError) as excinfo:
                SpotifyIngestService._get(client, "https://x/y", "tok")
            assert "QUOTA_EXCEEDED" in str(excinfo.value)
            assert "retry_after=" in str(excinfo.value)
            assert len(client.calls) == 1, "quota errors must never be retried"
            assert is_quota_blocked() > 0
        finally:
            reset_rate_limit_state()

    def test_retries_on_502_and_transport_error(self, monkeypatch):
        import httpx

        slept: list[float] = []
        monkeypatch.setattr(
            "spotify_ai.services.ingest_service.time.sleep", slept.append
        )

        class ErrorClient:
            def __init__(self):
                self.calls = 0

            def get(self, url, headers=None, params=None):
                self.calls += 1
                if self.calls == 1:
                    raise httpx.ReadError("SSL EOF error")
                if self.calls == 2:
                    return FakeResponse({"error": "Bad Gateway"}, status_code=502)
                return FakeResponse({"ok": True})

        client = ErrorClient()
        result = SpotifyIngestService._get(client, "https://x/y", "tok")
        assert result == {"ok": True}
        assert client.calls == 3
        assert len(slept) == 2

    def test_error_status_raises_with_context(self):
        client: Any = FakeClient([FakeResponse({"error": "nope"}, status_code=403)])
        with pytest.raises(RuntimeError) as excinfo:
            SpotifyIngestService._get(client, "https://x/y", "tok")
        assert "403" in str(excinfo.value)
        assert "https://x/y" in str(excinfo.value)

    def test_paging_follows_next_and_stops_at_max_items(self):
        client: Any = FakeClient(
            [
                FakeResponse({"items": [1, 2], "next": "https://x/p2"}),
                FakeResponse({"items": [3, 4], "next": "https://x/p3"}),
            ]
        )
        items = SpotifyIngestService._paged(
            client, "https://x/p1", "tok", None, max_items=3
        )
        assert items == [1, 2, 3]
        assert len(client.calls) == 2

    def test_paging_stops_when_next_is_null(self):
        client: Any = FakeClient([FakeResponse({"items": [1], "next": None})])
        assert SpotifyIngestService._paged(client, "https://x/p1", "tok", None) == [1]


class TestDueSelection:
    """`run_due` decides from `sync_state.last_run_at` alone."""

    def _due(self, source: str, last_run_at: datetime | None, now: datetime) -> bool:
        interval = SOURCE_INTERVALS[source]
        if last_run_at is None:
            return True
        return (now - last_run_at) >= timedelta(seconds=interval)

    def test_missing_row_is_due(self):
        now = datetime.now(UTC)
        assert self._due("liked_songs", None, now) is True

    def test_inside_interval_is_not_due(self):
        now = datetime.now(UTC)
        assert self._due("liked_songs", now - timedelta(seconds=60), now) is False

    def test_outside_interval_is_due(self):
        now = datetime.now(UTC)
        assert self._due("liked_songs", now - timedelta(seconds=1801), now) is True

    def test_top_items_waits_a_day(self):
        now = datetime.now(UTC)
        assert self._due("top_items", now - timedelta(hours=23), now) is False
        assert self._due("top_items", now - timedelta(hours=25), now) is True

    def test_due_sources_respects_120s_grace_buffer(self):
        from unittest.mock import MagicMock
        from spotify_ai.db.models import SyncState

        now = datetime.now(UTC)
        # liked_songs interval is 1800s; with 120s grace buffer threshold is 1680s
        row_just_due = SyncState(
            source="liked_songs",
            last_run_at=now - timedelta(seconds=1685),
            last_status="success",
        )
        db = MagicMock()
        db.get.side_effect = lambda model, src: (
            row_just_due if src == "liked_songs" else None
        )

        due = SpotifyIngestService.due_sources(db, now=now)
        assert "liked_songs" in due

        row_not_due = SyncState(
            source="liked_songs",
            last_run_at=now - timedelta(seconds=1600),
            last_status="success",
        )
        db.get.side_effect = lambda model, src: (
            row_not_due if src == "liked_songs" else None
        )
        due = SpotifyIngestService.due_sources(db, now=now)
        assert "liked_songs" not in due

    def test_due_sources_failed_run_retries_after_5_minutes(self):
        from unittest.mock import MagicMock
        from spotify_ai.db.models import SyncState

        now = datetime.now(UTC)
        # playlists interval is 21600s (6h), but on error retry window is 300s (5m)
        row_error_due = SyncState(
            source="playlists",
            last_run_at=now - timedelta(seconds=310),
            last_status="error",
        )
        db = MagicMock()
        db.get.side_effect = lambda model, src: (
            row_error_due if src == "playlists" else None
        )

        due = SpotifyIngestService.due_sources(db, now=now)
        assert "playlists" in due

        row_error_not_yet = SyncState(
            source="playlists",
            last_run_at=now - timedelta(seconds=200),
            last_status="error",
        )
        db.get.side_effect = lambda model, src: (
            row_error_not_yet if src == "playlists" else None
        )
        due = SpotifyIngestService.due_sources(db, now=now)
        assert "playlists" not in due

    def test_rate_limited_failure_waits_full_interval_not_5_minutes(self):
        from unittest.mock import MagicMock
        from spotify_ai.db.models import SyncState

        now = datetime.now(UTC)
        row = SyncState(
            source="playlists",
            last_run_at=now - timedelta(seconds=600),
            last_status="error",
            details={"root_cause": "rate_limited"},
        )
        db = MagicMock()
        db.get.side_effect = lambda model, src: row if src == "playlists" else None
        assert "playlists" not in SpotifyIngestService.due_sources(db, now=now)

    def test_per_source_quota_block_skips_only_blocked_source(self, monkeypatch):
        from unittest.mock import MagicMock
        from spotify_ai.db.models import SyncState

        now = datetime.now(UTC)
        blocked = SyncState(
            source="playlists",
            last_run_at=now,
            last_status="error",
            last_error="quota",
            details={
                "quota_blocked_until": (now + timedelta(hours=1)).isoformat(),
                "reason": "quota",
                "root_cause": "quota_exceeded",
            },
        )
        db = MagicMock()
        db.get.side_effect = lambda model, src: blocked if src == "playlists" else None
        monkeypatch.setattr(
            SpotifyIngestService, "source_handlers", classmethod(lambda cls, db: {})
        )
        due = SpotifyIngestService.due_sources(db, now=now)
        assert "playlists" not in due
        assert "recently_played" in due
        outcome = SpotifyIngestService.run_due(db, now=now, force=True)
        assert "playlists" not in outcome["ran"]
        assert "recently_played" in outcome["ran"]


class TestPlaylistSyncBudget:
    def test_track_page_budget_stops_the_run_partial_and_keeps_snapshots(
        self, monkeypatch
    ):
        from contextlib import nullcontext
        from unittest.mock import MagicMock

        import spotify_ai.services.ingest_service as ingest_mod

        monkeypatch.setattr(ingest_mod, "PLAYLIST_TRACK_PAGE_BUDGET", 2)
        monkeypatch.setattr(
            ingest_mod.httpx,
            "Client",
            lambda *args, **kwargs: nullcontext(MagicMock()),
        )
        monkeypatch.setattr(
            SpotifyIngestService, "token", classmethod(lambda cls, db: "tok")
        )
        monkeypatch.setattr(
            SpotifyIngestService,
            "_paged",
            lambda *args, **kwargs: [
                {
                    "id": "pl-big",
                    "uri": "spotify:playlist:pl-big",
                    "name": "Big",
                    "snapshot_id": "snap-big",
                    "tracks": {"total": 3},
                },
                {
                    "id": "pl-next",
                    "uri": "spotify:playlist:pl-next",
                    "name": "Next",
                    "snapshot_id": "snap-next",
                    "tracks": {"total": 1},
                },
            ],
        )
        pages = []

        def fake_get(client, url, token, params=None):
            pages.append(params["offset"])
            if params["offset"] == 0:
                return {
                    "items": [{"track": {"uri": "spotify:track:a"}}],
                    "next": "page-2",
                }
            if params["offset"] == 1:
                return {
                    "items": [{"track": {"uri": "spotify:track:b"}}],
                    "next": "page-3",
                }
            return {
                "items": [{"track": {"uri": "spotify:track:c"}}],
                "next": None,
            }

        monkeypatch.setattr(SpotifyIngestService, "_get", staticmethod(fake_get))
        monkeypatch.setattr(
            SpotifyIngestService,
            "_resolve_track",
            classmethod(lambda cls, db, track: None),
        )
        captured: dict = {}
        original_finish = SpotifyIngestService._finish_state

        def spy_finish(row, status, **kwargs):
            captured.update(kwargs.get("details") or {})
            return original_finish(row, status, **kwargs)

        monkeypatch.setattr(
            SpotifyIngestService, "_finish_state", staticmethod(spy_finish)
        )
        db = MagicMock()
        db.get.return_value = None
        db.execute.return_value.scalars.return_value = []
        db.execute.return_value.scalar_one_or_none.return_value = None

        result = SpotifyIngestService.sync_playlists(db)

        assert result["status"] == "partial"
        assert result["budget_exhausted"] is True
        assert result["track_pages_fetched"] == 3
        assert result["playlists"] == 1
        assert len(pages) == 3
        # The finished playlist kept its snapshot; the next run must not refetch it.
        assert captured["playlist_snapshots"]["pl-big"] == "snap-big"
        assert "pl-next" not in captured["playlist_snapshots"]
