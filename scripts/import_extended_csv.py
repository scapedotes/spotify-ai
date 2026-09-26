#!/usr/bin/env python3
"""Import a Spotify *Extended Streaming History* CSV into the analytics database.

The account export ships the extended history either as per-year
``Streaming_History_Audio_*.json`` files (that is what
``import_listening_history.py`` reads from the ZIP) or as one flattened
``extended_spotify_history.csv`` with the same fields.  This script streams the
CSV variant: it resolves artist/album/track rows, then inserts listening
history in batches, skipping duplicates by ``(ts, track_id, ms_played)``.

Idempotent: re-running it inserts nothing new.

Usage::

    uv run python scripts/import_extended_csv.py --csv /path/extended_spotify_history.csv
    uv run python scripts/import_extended_csv.py --csv <file> --limit 3000   # pilot

The unique index ``uq_listening_history_play`` is created on first run so the
import can be retried safely.
"""

import argparse
import csv
import hashlib
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from sqlalchemy import Table, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from spotify_ai.db.matviews import refresh_matviews
from spotify_ai.db.models import Album, Artist, ListeningHistory, Track
from spotify_ai.db.session import sync_engine

BATCH_SIZE = 500
DATA_SOURCE = "spotify_extended_streaming"

CSV_COLUMNS = (
    "ts",
    "platform",
    "ms_played",
    "conn_country",
    "master_metadata_track_name",
    "master_metadata_album_artist_name",
    "master_metadata_album_album_name",
    "spotify_track_uri",
    "reason_start",
    "reason_end",
    "shuffle",
    "skipped",
    "offline",
    "incognito_mode",
)


def _norm(value: str | None) -> str:
    """Return a stripped string; ``None`` becomes an empty string."""
    return (value or "").strip()


def _as_bool(value: str | None) -> bool:
    """Interpret the CSV's ``True``/``False`` strings as booleans."""
    return _norm(value).lower() in {"true", "1", "yes"}


def _parse_ts(value: str) -> datetime:
    """Parse the CSV timestamp (``2010-05-03 09:14:32+00:00``)."""
    return datetime.fromisoformat(_norm(value))


def _artist_uri(name: str) -> str:
    """Deterministic local artist URI; the export carries no artist URIs."""
    raw = _norm(name).lower()
    if not raw:
        return "local:artist:__unknown__"
    return f"local:artist:{hashlib.sha256(raw.encode()).hexdigest()[:16]}"


def _album_uri(artist_name: str, album_name: str) -> str:
    """Deterministic local album URI derived from artist + album name."""
    album = _norm(album_name)
    if not album:
        return "local:album:__unknown__"
    raw = f"{_norm(artist_name).lower()}::{album.lower()}"
    return f"local:album:{hashlib.sha256(raw.encode()).hexdigest()[:16]}"


def read_rows(
    csv_path: Path, limit: int | None = None
) -> tuple[list[dict[str, Any]], dict, dict, dict]:
    """Stream the CSV and return (rows, track_info, artist_map, album_map)."""
    if not csv_path.exists():
        print(f"ERROR: {csv_path} not found", file=sys.stderr)
        sys.exit(1)

    rows: list[dict[str, Any]] = []
    track_info: dict[str, tuple[str, str, str]] = {}
    artist_name_map: dict[str, str] = {}
    album_info: dict[str, tuple[str, str]] = {}

    with csv_path.open("r", encoding="utf-8", errors="replace", newline="") as handle:
        reader = csv.DictReader(handle)
        missing = [c for c in CSV_COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            print(
                f"ERROR: CSV is missing columns: {', '.join(missing)}", file=sys.stderr
            )
            sys.exit(1)

        for record in reader:
            uri = _norm(record.get("spotify_track_uri"))
            if not uri.startswith("spotify:track:"):
                continue

            try:
                ts = _parse_ts(record.get("ts", ""))
            except ValueError:
                continue

            tname = _norm(record.get("master_metadata_track_name")) or "Unknown Track"
            aname = (
                _norm(record.get("master_metadata_album_artist_name"))
                or "Unknown Artist"
            )
            alname = (
                _norm(record.get("master_metadata_album_album_name")) or "Unknown Album"
            )

            track_info.setdefault(uri, (tname, aname, alname))
            artist_name_map.setdefault(_artist_uri(aname), aname)
            album_info.setdefault(
                _album_uri(aname, alname), (alname, _artist_uri(aname))
            )

            rows.append(
                {
                    "ts": ts,
                    "platform": _norm(record.get("platform")),
                    "ms_played": int(_norm(record.get("ms_played")) or 0),
                    "conn_country": _norm(record.get("conn_country")),
                    "track_uri": uri,
                    "reason_start": _norm(record.get("reason_start")),
                    "reason_end": _norm(record.get("reason_end")),
                    "shuffle": _as_bool(record.get("shuffle")),
                    "skipped": _as_bool(record.get("skipped")),
                    "offline": _as_bool(record.get("offline")),
                    "incognito_mode": _as_bool(record.get("incognito_mode")),
                }
            )

            if limit is not None and len(rows) >= limit:
                break

    return rows, track_info, artist_name_map, album_info


def _ensure_unique_index(conn) -> None:
    """Create the dedup index used by ``ON CONFLICT DO NOTHING``."""
    exists = conn.execute(
        text("SELECT 1 FROM pg_indexes WHERE indexname = 'uq_listening_history_play'")
    ).scalar()
    if exists:
        print("  [index] uq_listening_history_play already exists")
        return

    removed = conn.execute(
        text(
            "WITH dups AS ("
            "  SELECT id, ROW_NUMBER() OVER ("
            "    PARTITION BY ts, track_id, ms_played ORDER BY id"
            "  ) AS rn FROM listening_history"
            ") DELETE FROM listening_history WHERE id IN (SELECT id FROM dups WHERE rn > 1)"
        )
    ).rowcount
    if removed:
        print(f"  [cleanup] removed {removed} duplicate rows")

    conn.execute(
        text(
            "CREATE UNIQUE INDEX uq_listening_history_play "
            "ON listening_history (ts, track_id, ms_played)"
        )
    )
    print("  [index] created uq_listening_history_play")


def _chunks(items: list, size: int = 500) -> list[list]:
    """Split a list into bounded chunks so no statement gets thousands of rows."""
    return [items[i : i + size] for i in range(0, len(items), size)]


def _insert_missing(model: Any, rows: list[dict[str, Any]], conflict_on: str):
    """Build one multi-row ``INSERT ... ON CONFLICT DO NOTHING`` for *rows*.

    Passing a list of parameter sets to ``Connection.execute`` makes SQLAlchemy
    emit *executemany* — a separate INSERT per row, so every row costs a full
    round trip.  Against Cloud SQL through the Auth Proxy that is ~65,000 round
    trips for this dataset (minutes to hours); a single multi-row VALUES
    statement per chunk brings it down to a few hundred statements.  On
    conflict targets the column is also set explicitly, because
    ``on_conflict_do_nothing(index_elements=...)`` requires the row keys to
    match the column names.
    """
    table = cast(Table, model.__table__)
    return (
        pg_insert(table)
        .values(rows)
        .on_conflict_do_nothing(index_elements=[conflict_on])
    )


def sync_entities(
    conn, track_info: dict, artist_name_map: dict, album_info: dict
) -> dict[str, int]:
    """Insert missing artists, albums and tracks; return uri -> track id.

    Every statement is bounded to ``_CHUNK`` rows: a single INSERT carrying
    tens of thousands of parameter sets compiles slowly and can exceed the
    statement size limits of a small Cloud SQL instance.
    """
    artist_ids: dict[str, int] = {}
    new_artist_total = 0
    for chunk in _chunks(list(artist_name_map.items())):
        uris = [uri for uri, _ in chunk]
        artist_ids.update(
            dict(
                conn.execute(
                    text(
                        "SELECT spotify_uri, id FROM artists WHERE spotify_uri = ANY(:uris)"
                    ),
                    {"uris": uris},
                ).fetchall()
            )
        )
        new_rows = [
            {"spotify_uri": uri, "name": name}
            for uri, name in chunk
            if uri not in artist_ids
        ]
        if new_rows:
            conn.execute(_insert_missing(Artist, new_rows, "spotify_uri"))
            artist_ids.update(
                dict(
                    conn.execute(
                        text(
                            "SELECT spotify_uri, id FROM artists WHERE spotify_uri = ANY(:uris)"
                        ),
                        {"uris": [d["spotify_uri"] for d in new_rows]},
                    ).fetchall()
                )
            )
            new_artist_total += len(new_rows)
    print(f"  [artists] {len(artist_ids)} total ({new_artist_total} new)")

    album_ids: dict[str, int] = {}
    new_album_total = 0
    for chunk in _chunks(list(album_info.items())):
        uris = [uri for uri, _ in chunk]
        album_ids.update(
            dict(
                conn.execute(
                    text(
                        "SELECT spotify_uri, id FROM albums WHERE spotify_uri = ANY(:uris)"
                    ),
                    {"uris": uris},
                ).fetchall()
            )
        )
        new_rows = [
            {"spotify_uri": uri, "name": name}
            for uri, (name, _artist) in chunk
            if uri not in album_ids
        ]
        if new_rows:
            conn.execute(_insert_missing(Album, new_rows, "spotify_uri"))
            album_ids.update(
                dict(
                    conn.execute(
                        text(
                            "SELECT spotify_uri, id FROM albums WHERE spotify_uri = ANY(:uris)"
                        ),
                        {"uris": [d["spotify_uri"] for d in new_rows]},
                    ).fetchall()
                )
            )
            new_album_total += len(new_rows)
    print(f"  [albums]  {len(album_ids)} total ({new_album_total} new)")

    track_ids: dict[str, int] = {}
    new_track_total = 0
    for chunk in _chunks(list(track_info.items())):
        uris = [uri for uri, _ in chunk]
        track_ids.update(
            dict(
                conn.execute(
                    text(
                        "SELECT spotify_uri, id FROM tracks WHERE spotify_uri = ANY(:uris)"
                    ),
                    {"uris": uris},
                ).fetchall()
            )
        )
        new_rows = []
        for uri, (tname, aname, alname) in chunk:
            if uri in track_ids:
                continue
            new_rows.append(
                {
                    "spotify_uri": uri,
                    "name": tname,
                    "artist_id": artist_ids.get(_artist_uri(aname)),
                    "album_id": album_ids.get(_album_uri(aname, alname)),
                }
            )
        if new_rows:
            conn.execute(_insert_missing(Track, new_rows, "spotify_uri"))
            track_ids.update(
                dict(
                    conn.execute(
                        text(
                            "SELECT spotify_uri, id FROM tracks WHERE spotify_uri = ANY(:uris)"
                        ),
                        {"uris": [d["spotify_uri"] for d in new_rows]},
                    ).fetchall()
                )
            )
            new_track_total += len(new_rows)
    print(f"  [tracks]  {len(track_ids)} total ({new_track_total} new)")
    return track_ids


def main() -> None:
    """Run the import end to end."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--csv",
        default=os.environ.get("SPOTIFY_EXTENDED_CSV", "extended_spotify_history.csv"),
        help="Path to extended_spotify_history.csv",
    )
    parser.add_argument(
        "--limit", type=int, default=None, help="Import at most N play events"
    )
    parser.add_argument(
        "--batch-size", type=int, default=BATCH_SIZE, help="Insert batch size"
    )
    args = parser.parse_args()

    started = time.time()
    csv_path = Path(args.csv).expanduser()

    print(f"Reading {csv_path} ...", end=" ", flush=True)
    rows, track_info, artist_name_map, album_info = read_rows(csv_path, args.limit)
    print(f"{len(rows)} play events with track URIs")
    if not rows:
        print("Nothing to import.")
        return
    print(
        f"  unique tracks: {len(track_info)}  artists: {len(artist_name_map)}  "
        f"albums: {len(album_info)}"
    )

    with sync_engine.begin() as conn:
        conn.execute(text("SET LOCAL synchronous_commit = off"))
        _ensure_unique_index(conn)
        track_ids = sync_entities(conn, track_info, artist_name_map, album_info)

    lh_rows = [
        {
            "ts": row["ts"],
            "platform": row["platform"],
            "ms_played": row["ms_played"],
            "conn_country": row["conn_country"],
            "track_id": track_ids.get(row["track_uri"]),
            "reason_start": row["reason_start"],
            "reason_end": row["reason_end"],
            "shuffle": row["shuffle"],
            "skipped": row["skipped"],
            "offline": row["offline"],
            "incognito_mode": row["incognito_mode"],
            "data_source": DATA_SOURCE,
        }
        for row in rows
        if track_ids.get(row["track_uri"]) is not None
    ]

    inserted_total = 0
    skipped_total = 0
    table = ListeningHistory.__table__
    batches = (len(lh_rows) + args.batch_size - 1) // args.batch_size

    for index in range(batches):
        batch = lh_rows[index * args.batch_size : (index + 1) * args.batch_size]
        with sync_engine.begin() as conn:
            # Bulk load: skip the per-commit fsync.  Duplicates are already
            # excluded by the unique index, so a lost last batch is recoverable
            # by simply re-running the script.
            conn.execute(text("SET LOCAL synchronous_commit = off"))
            statement = pg_insert(table).values(batch)
            statement = statement.on_conflict_do_nothing(
                index_elements=["ts", "track_id", "ms_played"]
            )
            statement = statement.returning(table.c.id)
            inserted = len(conn.execute(statement).fetchall())
        inserted_total += inserted
        skipped_total += len(batch) - inserted
        if index < 3 or (index + 1) % 10 == 0 or index + 1 == batches:
            done = 100.0 * (index * args.batch_size + len(batch)) / len(lh_rows)
            print(
                f"  batch {index + 1}/{batches}: +{inserted} inserted, "
                f"{len(batch) - inserted} duplicates [{done:.0f}%]"
            )

    with sync_engine.connect() as conn:
        totals = conn.execute(
            text(
                "SELECT (SELECT count(*) FROM tracks), "
                "(SELECT count(*) FROM artists), "
                "(SELECT count(*) FROM albums), "
                "(SELECT count(*) FROM listening_history)"
            )
        ).one()

    # The analytics matviews are not maintained by the raw inserts above; a
    # stale refresh silently zeroes the endpoints that read them.
    with sync_engine.begin() as conn:
        view_counts = refresh_matviews(conn)

    print(
        f"\nDone in {time.time() - started:.1f}s: {inserted_total} inserted, "
        f"{skipped_total} duplicates skipped"
    )
    print(
        f"DB totals — tracks: {totals[0]}  artists: {totals[1]}  "
        f"albums: {totals[2]}  listening_history: {totals[3]}"
    )
    print(
        "matviews refreshed — "
        + "  ".join(f"{view}: {rows}" for view, rows in view_counts.items())
    )


if __name__ == "__main__":
    main()
