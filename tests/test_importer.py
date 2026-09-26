"""Tests for streaming history import utilities."""

from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from spotify_ai.db.importer import (
    ImportResult,
    _detect_format,
    _parse_ts,
    import_streaming_history,
)


class TestParseTimestamp:
    """Verify _parse_ts handles various timestamp formats."""

    def test_iso_with_z(self) -> None:
        result = _parse_ts("2026-03-15T08:30:00Z")
        assert result == datetime(2026, 3, 15, 8, 30, tzinfo=UTC)

    def test_iso_with_offset(self) -> None:
        result = _parse_ts("2026-03-15T08:30:00+00:00")
        assert result == datetime(2026, 3, 15, 8, 30, tzinfo=UTC)

    def test_iso_with_microseconds(self) -> None:
        result = _parse_ts("2026-03-15T08:30:00.123456Z")
        assert result == datetime(2026, 3, 15, 8, 30, 0, 123456, tzinfo=UTC)

    def test_date_only(self) -> None:
        result = _parse_ts("2026-03-15")
        assert result == datetime(2026, 3, 15, tzinfo=UTC)

    def test_date_time_no_tz(self) -> None:
        result = _parse_ts("2026-03-15 08:30")
        assert result == datetime(2026, 3, 15, 8, 30, tzinfo=UTC)

    def test_date_time_with_seconds_no_tz(self) -> None:
        result = _parse_ts("2026-03-15 08:30:00")
        assert result == datetime(2026, 3, 15, 8, 30, tzinfo=UTC)

    def test_iso_no_tz(self) -> None:
        result = _parse_ts("2026-03-15T08:30:00")
        assert result == datetime(2026, 3, 15, 8, 30, tzinfo=UTC)

    def test_iso_with_t_no_tz(self) -> None:
        result = _parse_ts("2026-03-15T08:30")
        assert result == datetime(2026, 3, 15, 8, 30, tzinfo=UTC)

    def test_invalid_format_raises(self) -> None:
        with pytest.raises(ValueError, match="Could not parse timestamp"):
            _parse_ts("not a timestamp")

    def test_empty_string_raises(self) -> None:
        with pytest.raises(ValueError, match="Could not parse timestamp"):
            _parse_ts("")

    def test_whitespace_is_stripped(self) -> None:
        result = _parse_ts("  2026-03-15  ")
        assert result == datetime(2026, 3, 15, tzinfo=UTC)


class TestDetectFormat:
    """Verify _detect_format identifies record format."""

    def test_streaming_history_format(self) -> None:
        records = [
            {
                "endTime": "2026-03-15",
                "artistName": "A",
                "trackName": "T",
                "msPlayed": 100,
            }
        ]
        assert _detect_format(records) == "streaming_history"

    def test_endsong_format(self) -> None:
        records = [{"ts": "2026-03-15T08:30:00Z", "ms_played": 100}]
        assert _detect_format(records) == "endsong"

    def test_empty_list_returns_unknown(self) -> None:
        assert _detect_format([]) == "unknown"

    def test_unknown_format(self) -> None:
        records = [{"foo": "bar"}]
        assert _detect_format(records) == "unknown"


class TestImportResult:
    """Verify ImportResult dataclass."""

    def test_default_values(self) -> None:
        result = ImportResult()
        assert result.tracks_imported == 0
        assert result.tracks_skipped == 0
        assert result.errors == []

    def test_custom_values(self) -> None:
        result = ImportResult(tracks_imported=10, tracks_skipped=2, errors=["err1"])
        assert result.tracks_imported == 10
        assert result.tracks_skipped == 2
        assert result.errors == ["err1"]


class TestImportStreamingHistory:
    """Verify import_streaming_history function."""

    def test_file_not_found(self) -> None:
        session = MagicMock()
        result = import_streaming_history("/nonexistent/file.json", session)
        assert result.tracks_imported == 0
        assert len(result.errors) == 1
        assert "File not found" in result.errors[0]

    def test_not_a_json_array(self, tmp_path: Path) -> None:
        file_path = tmp_path / "bad.json"
        file_path.write_text('{"not": "array"}')
        session = MagicMock()
        result = import_streaming_history(str(file_path), session)
        assert result.tracks_imported == 0
        assert len(result.errors) == 1
        assert "JSON array" in result.errors[0]

    def test_empty_array(self, tmp_path: Path) -> None:
        file_path = tmp_path / "empty.json"
        file_path.write_text("[]")
        session = MagicMock()
        result = import_streaming_history(str(file_path), session)
        # Empty array: detect returns "unknown" since no records to check
        assert result.tracks_imported == 0
        assert len(result.errors) == 1

    def test_skips_rows_without_metadata(self, tmp_path: Path) -> None:
        file_path = tmp_path / "podcasts.json"
        file_path.write_text("""
        [{"ts": "2026-03-15T08:30:00Z", "ms_played": 0}]
        """)
        session = MagicMock()
        result = import_streaming_history(str(file_path), session)
        assert result.tracks_imported == 0
        assert result.tracks_skipped == 1  # No artist_name or track_name

    def test_streaming_history_format_success(self, tmp_path: Path) -> None:
        file_path = tmp_path / "history.json"
        file_path.write_text("""
        [
            {"endTime": "2026-03-15", "artistName": "The Weeknd",
             "trackName": "Blinding Lights", "msPlayed": 200000}
        ]
        """)
        session = MagicMock()
        # Mock the artist lookup
        mock_artist = MagicMock()
        mock_artist.id = 1
        session.execute.return_value.scalar_one_or_none.return_value = None
        from spotify_ai.db.models import Artist

        session.add.return_value = None

        with patch("spotify_ai.db.importer.Artist", Artist):
            with patch(
                "spotify_ai.db.importer._resolve_or_create_artist",
                return_value=mock_artist,
            ):
                with patch(
                    "spotify_ai.db.importer._resolve_or_create_track",
                    return_value=MagicMock(id=1),
                ):
                    with patch(
                        "spotify_ai.db.importer._record_exists", return_value=False
                    ):
                        result = import_streaming_history(str(file_path), session)
                        assert result.tracks_imported == 1
                        assert result.tracks_skipped == 0

    def test_skips_duplicate_records(self, tmp_path: Path) -> None:
        file_path = tmp_path / "dupes.json"
        file_path.write_text("""
        [
            {"endTime": "2026-03-15", "artistName": "The Weeknd",
             "trackName": "Blinding Lights", "msPlayed": 200000}
        ]
        """)
        session = MagicMock()
        mock_artist = MagicMock()
        mock_artist.id = 1

        with patch(
            "spotify_ai.db.importer._resolve_or_create_artist", return_value=mock_artist
        ):
            with patch(
                "spotify_ai.db.importer._resolve_or_create_track",
                return_value=MagicMock(id=1),
            ):
                with patch("spotify_ai.db.importer._record_exists", return_value=True):
                    result = import_streaming_history(str(file_path), session)
                    assert result.tracks_imported == 0
                    assert result.tracks_skipped == 1
