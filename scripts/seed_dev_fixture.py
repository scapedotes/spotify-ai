#!/usr/bin/env python3
"""Load the small committed dev fixture into a freshly bootstrapped local database.

Usage::

    uv run python scripts/seed_dev_fixture.py [--fixture tests/fixtures/dev_fixture.csv]

Reads a small CSV of rows shaped like Spotify's extended streaming history, upserts
artists → albums → tracks, inserts the plays idempotently (same ``ts`` + ``track_id``
never counted twice, which is exactly what a re-run after a crashed container needs),
refreshes the daily_listening / artist_affinity / hourly_patterns /
platform_usage materialized views, and stops. Safe to call more than once.
"""

import csv
import os
import sys
from pathlib import Path

from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from spotify_ai.db.session import sync_engine  # noqa: E402

DEFAULT_FIXTURE = (
    Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "dev_fixture.csv"
)

MATVIEWS = ("daily_listening", "artist_affinity", "hourly_patterns", "platform_usage")


def _slug(value: str) -> str:
    return value.strip().replace(" ", "-").replace("&", "and").lower()


def main(csv_path: str) -> None:
    path = Path(csv_path)
    if not path.is_file():
        raise SystemExit(f"fixture not found: {path.resolve()}")

    with path.open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    if not rows:
        raise SystemExit(
            f"fixture {path} is empty — refusing to seed an empty database"
        )

    artist_ids: dict[str, bool] = {}
    album_ids: dict[tuple[str, str], bool] = {}
    track_ids: dict[str, bool] = {}

    inserted_plays = 0
    with sync_engine.begin() as conn:
        for row in rows:
            artist = row["master_metadata_album_artist_name"].strip()
            album = row["master_metadata_album_album_name"].strip()
            track_name = row["master_metadata_track_name"].strip()
            track_uri = row["spotify_uri"].strip()

            # ── artists ──
            if artist not in artist_ids:
                exists = conn.execute(
                    text("SELECT id FROM artists WHERE spotify_uri = :u"),
                    {"u": "local:artist:" + _slug(artist)},
                ).scalar()
                artist_ids[artist] = (
                    exists
                    or conn.execute(
                        text(
                            "INSERT INTO artists (spotify_uri, name) VALUES (:u, :n) RETURNING id"
                        ),
                        {"u": "local:artist:" + _slug(artist), "n": artist},
                    ).scalar()
                )

            # ── albums ──
            album_key = (artist, album)
            if album_key not in album_ids:
                album_uri = f"local:album:{_slug(artist)}-{_slug(album)}"
                exists = conn.execute(
                    text("SELECT id FROM albums WHERE spotify_uri = :u"),
                    {"u": album_uri},
                ).scalar()
                album_ids[album_key] = (
                    exists
                    or conn.execute(
                        text(
                            "INSERT INTO albums (spotify_uri, name) VALUES (:u, :n) RETURNING id"
                        ),
                        {"u": album_uri, "n": album},
                    ).scalar()
                )

            # ── tracks ──
            if track_uri not in track_ids:
                exists = conn.execute(
                    text("SELECT id FROM tracks WHERE spotify_uri = :u"),
                    {"u": track_uri},
                ).scalar()
                if exists is None:
                    track_ids[track_uri] = conn.execute(
                        text(
                            "INSERT INTO tracks (spotify_uri, name, artist_id, album_id, duration_ms) "
                            "VALUES (:u, :n, :a, :al, :d) RETURNING id"
                        ),
                        {
                            "u": track_uri,
                            "n": track_name,
                            "a": artist_ids[artist],
                            "al": album_ids[album_key],
                            "d": int(row["duration_ms"]),
                        },
                    ).scalar()
                else:
                    track_ids[track_uri] = exists

            # ── history: idempotent on (ts, track_id) ──
            tid = track_ids[track_uri]
            already = conn.execute(
                text(
                    "SELECT 1 FROM listening_history "
                    "WHERE ts = CAST(:ts AS timestamptz) AND track_id = :tid"
                ),
                {"ts": row["ts"], "tid": tid},
            ).scalar()
            if already is None:
                conn.execute(
                    text(
                        "INSERT INTO listening_history "
                        "(ts, platform, ms_played, conn_country, track_id, "
                        " reason_start, reason_end, shuffle, skipped, offline, "
                        " incognito_mode, data_source) "
                        "VALUES (CAST(:ts AS timestamptz), :platform, :ms_played, :cc, :tid, "
                        "        :reason_start, :reason_end, :shuffle, :skipped, FALSE, "
                        "        FALSE, :data_source)"
                    ),
                    {
                        "ts": row["ts"],
                        "platform": row["platform"],
                        "ms_played": int(row["ms_played"]),
                        "cc": row["conn_country"],
                        "tid": tid,
                        "reason_start": row.get("reason_start", "playbtn"),
                        "reason_end": row["reason_end"],
                        "shuffle": row["shuffle"].strip().lower() == "true",
                        "skipped": row["skipped"].strip().lower() == "true",
                        "data_source": row.get("data_source", "fixture"),
                    },
                )
                inserted_plays += 1

        # ── refresh the materialised views over whatever is loaded ──
        for view in MATVIEWS:
            try:
                conn.execute(text(f"REFRESH MATERIALIZED VIEW {view}"))
            except Exception:  # noqa: BLE001 - view may not exist yet on a bare schema
                if conn.execute(
                    text(
                        "SELECT count(*) FROM pg_class WHERE relname = :v AND relkind = 'm'"
                    ),
                    {"v": view},
                ).scalar():
                    raise

    print(f"listening_history rows inserted: {inserted_plays}")
    if os.environ.get("SEED_VERBOSE"):
        print("tracks touched:", len(track_ids), "artists:", len(artist_ids))


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description=(__doc__ or "").strip().splitlines()[0]
    )
    parser.add_argument(
        "--fixture",
        default=str(DEFAULT_FIXTURE),
        help=f"CSV fixture to load (default: {DEFAULT_FIXTURE.name})",
    )
    main(parser.parse_args().fixture)
