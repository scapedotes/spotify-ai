"""Tests for the CSV importer's bulk-insert helper.

The bug these guard: handing a list of parameter sets to ``Connection.execute``
makes SQLAlchemy emit *executemany* — one INSERT per row, one network round trip
per row.  Over the Cloud SQL Auth Proxy that turned a two-minute load into a
multi-hour one, so the helper must compile to a single multi-row VALUES
statement.
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.dialects import postgresql

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "import_extended_csv.py"

_spec = importlib.util.spec_from_file_location(
    "import_extended_csv_under_test", _SCRIPT
)
assert _spec and _spec.loader
importer: Any = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(importer)


def compile_sql(statement: Any) -> str:
    return str(statement.compile(dialect=postgresql.dialect()))


class TestInsertMissing:
    def test_single_insert_carries_every_row(self) -> None:
        rows = [
            {"spotify_uri": f"local:album:{i}", "name": f"Album {i}"} for i in range(3)
        ]
        statement = importer._insert_missing(importer.Album, rows, "spotify_uri")
        sql = compile_sql(statement)

        # One INSERT, three value tuples: "VALUES (..), (..), (..)".  SQLAlchemy
        # mangles per-row parameters with a _m<n> suffix in multi-row VALUES.
        assert sql.count("INSERT INTO albums") == 1
        assert sql.count("VALUES") == 1
        assert sql.count("), (") == 2
        assert len(re.findall(r"%\(spotify_uri_m\d+\)s", sql)) == 3
        assert len(re.findall(r"%\(name_m\d+\)s", sql)) == 3

    @pytest.mark.parametrize(
        ("model", "table"),
        [
            (importer.Artist, "artists"),
            (importer.Album, "albums"),
            (importer.Track, "tracks"),
        ],
    )
    def test_conflict_target_matches_the_unique_uri(
        self, model: Any, table: str
    ) -> None:
        rows = [{"spotify_uri": "local:x", "name": "X"}]
        sql = compile_sql(importer._insert_missing(model, rows, "spotify_uri"))

        assert f"INSERT INTO {table}" in sql
        assert "ON CONFLICT (spotify_uri) DO NOTHING" in sql

    def test_track_rows_keep_the_resolved_foreign_keys(self) -> None:
        """artist_id/album_id are resolved in Python, not by a per-row subquery."""
        rows = [
            {
                "spotify_uri": "spotify:track:1",
                "name": "One",
                "artist_id": 11,
                "album_id": 22,
            },
            {
                "spotify_uri": "spotify:track:2",
                "name": "Two",
                "artist_id": 11,
                "album_id": 22,
            },
        ]
        sql = compile_sql(importer._insert_missing(importer.Track, rows, "spotify_uri"))

        assert len(re.findall(r"%\(artist_id_m\d+\)s", sql)) == 2
        assert len(re.findall(r"%\(album_id_m\d+\)s", sql)) == 2
        assert "SELECT" not in sql

    def test_bounded_chunks(self) -> None:
        chunks = importer._chunks(list(range(1200)))
        assert [len(chunk) for chunk in chunks] == [500, 500, 200]
