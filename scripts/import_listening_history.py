#!/usr/bin/env python3
"""Import Spotify Extended Streaming History into the analytics database.

Reads full_spotify_extended.zip, extracts all rows with spotify_track_uri
(music + video), resolves artist/album/track records (creating new ones as
needed), and inserts listening_history entries in batches of 500, skipping
duplicates by (ts, track_id, ms_played).

Usage:
    cd /home/ubuntu/spotify-ai
    uv run python3 scripts/import_listening_history.py
"""

import argparse
from datetime import UTC, datetime
import hashlib
import json
import sys
import time
import zipfile
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert as pg_insert

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from spotify_ai.db.matviews import refresh_matviews
from spotify_ai.db.models import ListeningHistory
from spotify_ai.db.session import sync_engine

BATCH_SIZE = 2000
DATA_SOURCE = "spotify_extended_streaming"


# ── Helpers ─────────────────────────────────────────────────────────────


def _norm(s: str | None) -> str:
    """Return stripped value; None → ''."""
    return (s or "").strip()


def _artist_uri(name: str) -> str:
    """Deterministic local artist URI derived from the artist name.

    The extended streaming history does not contain artist URIs, so we
    generate a stable hash-based local URI so we can still create artist
    records and FK-reference them.
    """
    raw = _norm(name).lower()
    if not raw:
        return "local:artist:__unknown__"
    h = hashlib.sha256(raw.encode()).hexdigest()[:16]
    return f"local:artist:{h}"


def _album_uri(artist_name: str, album_name: str) -> str:
    """Deterministic local album URI derived from artist + album name."""
    an = _norm(album_name)
    if not an:
        return "local:album:__unknown__"
    raw = f"{_norm(artist_name).lower()}::{an.lower()}"
    h = hashlib.sha256(raw.encode()).hexdigest()[:16]
    return f"local:album:{h}"


def extract_rows(zip_path: Path) -> list[dict]:
    """Return all JSON rows with a ``spotify:track:`` URI from the zip."""
    if not zip_path.exists():
        print(f"ERROR: {zip_path} not found", file=sys.stderr)
        sys.exit(1)

    rows: list[dict] = []
    with zipfile.ZipFile(str(zip_path)) as z:
        for name in sorted(z.namelist()):
            if not name.endswith(".json"):
                continue
            data = json.loads(z.read(name))
            for item in data:
                uri = item.get("spotify_track_uri") or ""
                if uri.startswith("spotify:track:"):
                    rows.append(item)
    return rows


# ── Main ────────────────────────────────────────────────────────────────


def _parse_ts(raw: object) -> datetime:
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=UTC)
    s = str(raw or "").strip()
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Import Spotify Extended Streaming History ZIP."
    )
    parser.add_argument(
        "--zip",
        dest="zip_path",
        default=None,
        help="Path to full_spotify_extended.zip (defaults to repo root / full_spotify_extended.zip)",
    )
    parser.add_argument(
        "--skip-matviews",
        action="store_true",
        help="Skip refreshing materialized views after import",
    )
    args = parser.parse_args(argv)

    t0 = time.time()
    engine = sync_engine
    project_root = Path(__file__).resolve().parent.parent
    zip_path = (
        Path(args.zip_path)
        if args.zip_path
        else (project_root / "full_spotify_extended.zip")
    )

    # ====================================================================
    # Phase 1 — Extract all rows from the zip
    # ====================================================================
    print(f"Extracting rows from {zip_path.name} ...", end=" ", flush=True)
    rows = extract_rows(zip_path)
    print(f"{len(rows)} rows with track URIs found")

    if not rows:
        print("Nothing to import. Exiting.")
        return

    # ====================================================================
    # Phase 2 — Collect unique entities
    # ====================================================================
    track_info: dict[str, tuple[str, str, str]] = {}
    artist_name_map: dict[str, str] = {}
    album_info: dict[str, tuple[str, str]] = {}

    for row in rows:
        uri = row["spotify_track_uri"]
        tname = _norm(row.get("master_metadata_track_name") or "Unknown Track")
        aname = _norm(row.get("master_metadata_album_artist_name") or "Unknown Artist")
        alname = _norm(row.get("master_metadata_album_album_name") or "Unknown Album")

        if uri not in track_info:
            track_info[uri] = (tname, aname, alname)

        auri = _artist_uri(aname)
        artist_name_map.setdefault(auri, aname)

        aluri = _album_uri(aname, alname)
        album_info.setdefault(aluri, (alname, auri))

    print(
        f"  Tracks: {len(track_info)}  "
        f"Artists: {len(artist_name_map)}  "
        f"Albums:  {len(album_info)}"
    )

    # ====================================================================
    # Phase 3 — Sync artists, albums, and tracks to the database
    # ====================================================================
    with engine.begin() as conn:
        # ── Ensure unique index for dedup ──────────────────────────────
        idx_exists = conn.execute(
            text(
                "SELECT 1 FROM pg_indexes WHERE indexname = 'uq_listening_history_play'"
            )
        ).scalar()

        if not idx_exists:
            dup_count = conn.execute(
                text(
                    "WITH dups AS ("
                    "  SELECT id, ROW_NUMBER() OVER ("
                    "    PARTITION BY ts, track_id, ms_played ORDER BY id"
                    "  ) AS rn"
                    "  FROM listening_history"
                    ") "
                    "DELETE FROM listening_history "
                    "WHERE id IN (SELECT id FROM dups WHERE rn > 1)"
                )
            ).rowcount
            if dup_count:
                print(f"  [cleanup] Removed {dup_count} duplicate rows")

            conn.execute(
                text(
                    "CREATE UNIQUE INDEX uq_listening_history_play "
                    "ON listening_history (ts, track_id, ms_played)"
                )
            )
            print("  [index] Created unique index uq_listening_history_play")
        else:
            print("  [index] Unique index uq_listening_history_play already exists")

        # ── Artists ────────────────────────────────────────────────────
        result = conn.execute(
            text("SELECT spotify_uri, id FROM artists WHERE spotify_uri = ANY(:uris)"),
            {"uris": list(artist_name_map.keys())},
        )
        artist_uri_to_id: dict[str, int] = dict(result.fetchall())

        new_artists = [
            {"uri": u, "name": n}
            for u, n in artist_name_map.items()
            if u not in artist_uri_to_id
        ]
        if new_artists:
            conn.execute(
                text(
                    "INSERT INTO artists (spotify_uri, name) "
                    "VALUES (:uri, :name) "
                    "ON CONFLICT (spotify_uri) DO NOTHING"
                ),
                new_artists,
            )
            result = conn.execute(
                text(
                    "SELECT spotify_uri, id FROM artists WHERE spotify_uri = ANY(:uris)"
                ),
                {"uris": [d["uri"] for d in new_artists]},
            )
            for u, i in result.fetchall():
                artist_uri_to_id[u] = i

        print(f"  [artists] {len(artist_uri_to_id)} total ({len(new_artists)} new)")

        # ── Albums ─────────────────────────────────────────────────────
        result = conn.execute(
            text("SELECT spotify_uri, id FROM albums WHERE spotify_uri = ANY(:uris)"),
            {"uris": list(album_info.keys())},
        )
        album_uri_to_id: dict[str, int] = dict(result.fetchall())

        new_albums = []
        for u, (alname, _) in album_info.items():
            if u not in album_uri_to_id:
                new_albums.append({"uri": u, "name": alname})
        if new_albums:
            conn.execute(
                text(
                    "INSERT INTO albums (spotify_uri, name) "
                    "VALUES (:uri, :name) "
                    "ON CONFLICT (spotify_uri) DO NOTHING"
                ),
                new_albums,
            )
            result = conn.execute(
                text(
                    "SELECT spotify_uri, id FROM albums WHERE spotify_uri = ANY(:uris)"
                ),
                {"uris": [d["uri"] for d in new_albums]},
            )
            for u, i in result.fetchall():
                album_uri_to_id[u] = i

        print(f"  [albums]  {len(album_uri_to_id)} total ({len(new_albums)} new)")

        # ── Tracks ─────────────────────────────────────────────────────
        result = conn.execute(
            text("SELECT spotify_uri, id FROM tracks WHERE spotify_uri = ANY(:uris)"),
            {"uris": list(track_info.keys())},
        )
        track_uri_to_id: dict[str, int] = dict(result.fetchall())

        new_tracks = []
        for uri, (tname, aname, alname) in track_info.items():
            if uri not in track_uri_to_id:
                auri = _artist_uri(aname)
                aluri = _album_uri(aname, alname)
                new_tracks.append(
                    {
                        "uri": uri,
                        "name": tname,
                        "artist_id": artist_uri_to_id.get(auri),
                        "album_id": album_uri_to_id.get(aluri),
                    }
                )
        if new_tracks:
            conn.execute(
                text(
                    "INSERT INTO tracks "
                    "(spotify_uri, name, artist_id, album_id) "
                    "VALUES (:uri, :name, :artist_id, :album_id) "
                    "ON CONFLICT (spotify_uri) DO NOTHING"
                ),
                new_tracks,
            )
            result = conn.execute(
                text(
                    "SELECT spotify_uri, id FROM tracks WHERE spotify_uri = ANY(:uris)"
                ),
                {"uris": [d["uri"] for d in new_tracks]},
            )
            for u, i in result.fetchall():
                track_uri_to_id[u] = i

        print(f"  [tracks]  {len(track_uri_to_id)} total ({len(new_tracks)} new)")

    # ====================================================================
    # Phase 4 — Prepare and insert listening_history records in batches
    # ====================================================================
    lh_rows: list[dict] = []
    for row in rows:
        tid = track_uri_to_id.get(row["spotify_track_uri"])
        if tid is None:
            continue

        lh_rows.append(
            {
                "ts": _parse_ts(row["ts"]),
                "platform": _norm(row.get("platform"))[:255],
                "ms_played": int(row.get("ms_played") or 0),
                "conn_country": _norm(row.get("conn_country"))[:2],
                "track_id": tid,
                "reason_start": _norm(row.get("reason_start"))[:64],
                "reason_end": _norm(row.get("reason_end"))[:64],
                "shuffle": bool(row.get("shuffle")),
                "skipped": bool(row.get("skipped")),
                "offline": bool(row.get("offline")),
                "incognito_mode": bool(row.get("incognito_mode")),
                "data_source": DATA_SOURCE,
            }
        )

    print(f"Prepared {len(lh_rows)} listening history rows for insert")
    total_inserted = 0
    total_skipped = 0
    lh_table = ListeningHistory.__table__

    for offset in range(0, len(lh_rows), BATCH_SIZE):
        batch = lh_rows[offset : offset + BATCH_SIZE]

        with engine.begin() as conn:
            conn.execute(text("SET LOCAL synchronous_commit = off"))
            stmt = pg_insert(lh_table).values(batch)
            stmt = stmt.on_conflict_do_nothing(
                index_elements=["ts", "track_id", "ms_played"],
            )
            stmt = stmt.returning(lh_table.c.id)
            result = conn.execute(stmt)
            inserted = len(result.fetchall())

        total_inserted += inserted
        total_skipped += len(batch) - inserted

        batch_num = offset // BATCH_SIZE + 1
        num_batches = (len(lh_rows) + BATCH_SIZE - 1) // BATCH_SIZE
        if batch_num <= 3 or batch_num % 20 == 0 or offset + BATCH_SIZE >= len(lh_rows):
            pct = 100.0 * min(offset + len(batch), len(lh_rows)) / len(lh_rows)
            print(
                f"  Batch {batch_num}/{num_batches}:  "
                f"+{inserted} inserted / "
                f"skipped {len(batch) - inserted}  "
                f"[{pct:.0f}%]"
            )

    if not args.skip_matviews:
        with engine.begin() as conn:
            mv_counts = refresh_matviews(conn)
        print(f"  [matviews] refreshed: {mv_counts}")

    elapsed = time.time() - t0
    print(
        f"\nDone: {total_inserted} rows inserted, "
        f"{total_skipped} duplicates skipped, "
        f"{elapsed:.1f}s elapsed"
    )

    # Final summary
    with engine.connect() as conn:
        total_tracks = conn.execute(text("SELECT count(*) FROM tracks")).scalar()
        total_history = conn.execute(
            text("SELECT count(*) FROM listening_history")
        ).scalar()
        unique_tracks_played = conn.execute(
            text("SELECT count(DISTINCT track_id) FROM listening_history")
        ).scalar()

    print(
        f"  Tracks in DB: {total_tracks}  |  "
        f"Listening history rows: {total_history}  |  "
        f"Unique tracks played: {unique_tracks_played}"
    )


if __name__ == "__main__":
    main()
