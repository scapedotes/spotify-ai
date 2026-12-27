"""Track E · Releases Retry-After cooldown & missing-data backfill CLI tests.

Verifies:
1. ``releases.sync()`` aborts immediately on ``SpotifyQuotaExceeded`` or an
   explicit ``Retry-After`` error instead of burning requests on remaining
   followed artists, and returns ``retry_after_seconds``.
2. ``SpotifyIngestService.sync_new_releases()`` stores ``retry_after_until`` and
   a classified ``root_cause`` (never ``unknown``) in ``sync_state.details``,
   and skips subsequent runs while cooling down.
3. ``SpotifyIngestService.due_sources()`` skips any source whose
   ``retry_after_until`` timestamp is in the future, and resumes once expired.
4. ``scripts/backfill_missing_data.py`` supports ``--dry-run`` (default),
   ``--apply``, ``--json``, and all six backfill/hygiene steps cleanly with
   mocked async sessions.
"""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from scripts import backfill_missing_data as backfill_cli
from spotify_ai.db.models import SyncState
from spotify_ai.services import releases
from spotify_ai.services.ingest_service import (
    ROOT_CAUSE_QUOTA_EXCEEDED,
    ROOT_CAUSE_RATE_LIMITED,
    SpotifyIngestService,
)
from spotify_ai.services.spotify_rate_limit import SpotifyQuotaExceeded


class _FakeSyncSession:
    """Minimal in-memory SQLAlchemy Session double for SyncState + LearningRun."""

    def __init__(self, rows: dict[str, SyncState] | None = None) -> None:
        self.rows: dict[str, SyncState] = dict(rows or {})
        self.added: list[Any] = []
        self.committed = 0

    def get(self, model: type[Any], key: str) -> Any:
        if model is SyncState:
            return self.rows.get(key)
        return None

    def add(self, obj: Any) -> None:
        self.added.append(obj)
        if isinstance(obj, SyncState):
            self.rows[obj.source] = obj

    def flush(self) -> None:
        pass

    def commit(self) -> None:
        self.committed += 1


class TestReleasesRetryAfterCooldown:
    """Verify releases.sync and ingest_service honor Retry-After and set root_cause."""

    def test_releases_sync_aborts_immediately_on_explicit_retry_after(self) -> None:
        artists = [
            (1, "Artist One", "a1"),
            (2, "Artist Two", "a2"),
            (3, "Artist Three", "a3"),
        ]
        called: list[str] = []

        def fetch(url: str, params: dict[str, Any]) -> dict[str, Any]:
            called.append(url)
            raise RuntimeError("Spotify 429 on /artists/a1/albums: Retry-After 1800s")

        with patch.object(releases, "followed_artists", return_value=artists):
            summary = releases.sync(MagicMock(), "tok", fetch)

        assert len(called) == 1
        assert summary["status"] == "error"
        assert summary["retry_after_seconds"] == 1800
        assert len(summary["errors"]) == 1

    def test_releases_sync_aborts_immediately_on_quota_exceeded(self) -> None:
        artists = [(1, "Artist One", "a1"), (2, "Artist Two", "a2")]
        called: list[str] = []

        def fetch(url: str, params: dict[str, Any]) -> dict[str, Any]:
            called.append(url)
            raise SpotifyQuotaExceeded("Spotify 429 QUOTA_EXCEEDED (retry_after=7200)")

        with patch.object(releases, "followed_artists", return_value=artists):
            summary = releases.sync(MagicMock(), "tok", fetch)

        assert len(called) == 1
        assert summary["status"] == "error"
        assert summary["retry_after_seconds"] == 7200

    def test_sync_new_releases_persists_retry_after_until_and_root_cause(self) -> None:
        db = _FakeSyncSession()
        failed_summary = {
            "status": "error",
            "artists": 3,
            "fetched": 0,
            "stored": 0,
            "errors": [
                {
                    "artist": "Artist One",
                    "error": "Spotify 429 on /artists/a1/albums: Retry-After 900s",
                }
            ],
            "retry_after_seconds": 900,
            "details": {
                "releases": [],
                "artists": 3,
                "fetched": 0,
                "stored": 0,
                "truncated": False,
                "errors": [
                    {
                        "artist": "Artist One",
                        "error": "Spotify 429 on /artists/a1/albums: Retry-After 900s",
                    }
                ],
                "fetched_at": datetime.now(UTC).isoformat(),
            },
        }

        with (
            patch(
                "spotify_ai.services.ingest_service.is_quota_blocked", return_value=0.0
            ),
            patch.object(SpotifyIngestService, "token", return_value="tok"),
            patch.object(releases, "sync", return_value=failed_summary),
        ):
            SpotifyIngestService.sync_new_releases(db)

        row = db.rows[releases.SOURCE]
        assert row.last_status == "error"
        assert isinstance(row.details, dict)
        assert row.details["root_cause"] == ROOT_CAUSE_RATE_LIMITED
        assert "retry_after_until" in row.details
        retry_until = datetime.fromisoformat(row.details["retry_after_until"])
        assert retry_until > datetime.now(UTC) + timedelta(seconds=800)

    def test_sync_new_releases_classifies_quota_exceeded_errors(self) -> None:
        db = _FakeSyncSession()
        quota_summary = {
            "status": "error",
            "artists": 2,
            "fetched": 0,
            "stored": 0,
            "errors": [
                {
                    "artist": "Artist One",
                    "error": "Spotify 429 QUOTA_EXCEEDED (retry_after=3600)",
                }
            ],
            "retry_after_seconds": 3600,
            "details": {"releases": [], "artists": 2, "fetched": 0, "stored": 0},
        }

        with (
            patch(
                "spotify_ai.services.ingest_service.is_quota_blocked", return_value=0.0
            ),
            patch.object(SpotifyIngestService, "token", return_value="tok"),
            patch.object(releases, "sync", return_value=quota_summary),
        ):
            SpotifyIngestService.sync_new_releases(db)

        row = db.rows[releases.SOURCE]
        assert row.last_status == "quota_exceeded"
        assert row.details["root_cause"] == ROOT_CAUSE_QUOTA_EXCEEDED
        assert "quota_blocked_until" in row.details
        assert "retry_after_until" in row.details

    def test_sync_new_releases_skips_when_retry_after_cooldown_active(self) -> None:
        future_iso = (datetime.now(UTC) + timedelta(minutes=30)).isoformat()
        existing = SyncState(
            source=releases.SOURCE,
            last_status="error",
            details={
                "retry_after_until": future_iso,
                "root_cause": ROOT_CAUSE_RATE_LIMITED,
            },
        )
        db = _FakeSyncSession({releases.SOURCE: existing})

        with (
            patch(
                "spotify_ai.services.ingest_service.is_quota_blocked", return_value=0.0
            ),
            patch.object(SpotifyIngestService, "token") as mock_token,
            patch.object(releases, "sync") as mock_sync,
        ):
            result = SpotifyIngestService.sync_new_releases(db)

        assert result["status"] == "rate_limited"
        assert result["retry_after_until"] == future_iso
        mock_token.assert_not_called()
        mock_sync.assert_not_called()

    def test_due_sources_skips_source_during_retry_after_until(self) -> None:
        now = datetime(2026, 12, 26, 18, 0, tzinfo=UTC)
        cooling_row = SyncState(
            source=releases.SOURCE,
            last_run_at=now - timedelta(hours=2),
            last_status="error",
            details={
                "retry_after_until": (now + timedelta(minutes=20)).isoformat(),
                "root_cause": ROOT_CAUSE_RATE_LIMITED,
            },
        )
        db = _FakeSyncSession({releases.SOURCE: cooling_row})

        with patch(
            "spotify_ai.services.ingest_service.is_quota_blocked", return_value=0.0
        ):
            due_while_cooling = SpotifyIngestService.due_sources(db, now=now)
            due_after_expiry = SpotifyIngestService.due_sources(
                db, now=now + timedelta(hours=24)
            )

        assert releases.SOURCE not in due_while_cooling
        assert releases.SOURCE in due_after_expiry


class TestBackfillMissingDataCli:
    """Unit tests for scripts/backfill_missing_data.py using mocked AsyncSessions."""

    def test_cli_parser_and_step_resolution(self) -> None:
        parser = backfill_cli.build_parser()
        args_default = parser.parse_args([])
        assert backfill_cli.resolve_steps(args_default) == list(backfill_cli.ALL_STEPS)

        args_subset = parser.parse_args(["--playlist-durations", "--purge-fixtures"])
        assert backfill_cli.resolve_steps(args_subset) == [
            "playlist_durations",
            "purge_fixtures",
        ]

    def test_dry_run_never_commits_or_executes_mutations(self) -> None:
        session = AsyncMock()
        scalar_result = MagicMock()
        scalar_result.scalar.return_value = 12
        rows_result = MagicMock()
        rows_result.all.return_value = [(101, "Windowlicker", "Aphex Twin", 42)]

        async def _execute(stmt: Any, params: Any = None) -> Any:
            sql = str(stmt)
            assert not sql.lstrip().upper().startswith(("UPDATE", "DELETE"))
            if "ORDER BY play_count DESC" in sql:
                return rows_result
            return scalar_result

        session.execute.side_effect = _execute

        results = asyncio.run(
            backfill_cli.run_backfill(
                session,
                steps=backfill_cli.ALL_STEPS,
                dry_run=True,
                limit=25,
            )
        )
        assert len(results) == len(backfill_cli.ALL_STEPS)
        assert all(r.dry_run is True for r in results)
        assert all(r.updated_count == 0 for r in results)
        assert session.commit.await_count == 0
        vibe = next(r for r in results if r.step == "vibe_vectors")
        assert vibe.details is not None
        assert vibe.details["top_candidates"][0]["track_name"] == "Windowlicker"

    def test_apply_executes_sql_backfills_and_commits(self) -> None:
        session = AsyncMock()
        count_res = MagicMock()
        count_res.scalar.return_value = 7
        update_res = SimpleNamespace(rowcount=7)

        async def _execute(stmt: Any, params: Any = None) -> Any:
            sql = str(stmt).lstrip().upper()
            if sql.startswith(("UPDATE", "DELETE")):
                return update_res
            return count_res

        session.execute.side_effect = _execute

        results = asyncio.run(
            backfill_cli.run_backfill(
                session,
                steps=(
                    "playlist_durations",
                    "skip_ratios",
                    "merge_artist_genres",
                    "purge_fixtures",
                ),
                dry_run=False,
            )
        )
        assert [r.updated_count for r in results] == [7, 7, 7, 7]
        assert session.commit.await_count == 4

    def test_memory_vectors_apply_embeds_missing_rows(self) -> None:
        session = AsyncMock()
        count_res = MagicMock()
        count_res.scalar.return_value = 2
        select_res = MagicMock()
        select_res.all.return_value = [
            (1, "I love ambient techno"),
            (2, "Prefer vinyl"),
        ]
        update_res = SimpleNamespace(rowcount=1)

        call_idx = {"n": 0}

        async def _execute(stmt: Any, params: Any = None) -> Any:
            call_idx["n"] += 1
            sql = str(stmt).lstrip().upper()
            if sql.startswith("UPDATE"):
                return update_res
            if "CONVERSATION_MEMORY.MEMORY_TEXT" in sql or "MEMORY_TEXT" in sql:
                return select_res
            return count_res

        session.execute.side_effect = _execute
        embedder = MagicMock()
        embedder.embed_text = AsyncMock(return_value=[0.1, 0.2, 0.3])

        res = asyncio.run(
            backfill_cli.backfill_memory_vectors(
                session, dry_run=False, limit=10, embedder=embedder
            )
        )
        assert res.candidate_count == 2
        assert res.updated_count == 2
        assert res.details is not None
        assert res.details["failed"] == 0
        assert embedder.embed_text.await_count == 2
        assert session.commit.await_count == 1

    def test_format_report_outputs_valid_json_and_table(self) -> None:
        sample = [
            backfill_cli.BackfillStepResult(
                step="playlist_durations",
                dry_run=True,
                candidate_count=58,
                updated_count=0,
            )
        ]
        parsed = json.loads(backfill_cli.format_report(sample, as_json=True))
        assert parsed[0]["step"] == "playlist_durations"
        assert parsed[0]["candidate_count"] == 58

        table = backfill_cli.format_report(sample, as_json=False)
        assert "playlist_durations" in table
        assert "dry-run" in table
