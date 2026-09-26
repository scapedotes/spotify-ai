#!/usr/bin/env python3
"""Verify data integrity after importing Spotify data into the analytics database.

Connects via sync_engine from spotify_ai.db.session and runs comprehensive
checks against all tables, comparing against the "before import" baseline.

Usage::

    cd /home/ubuntu/spotify-ai && uv run python3 scripts/verify_import.py
"""

import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from sqlalchemy import text

from spotify_ai.db.session import sync_engine

# ── Before-state baseline (hardcoded from prior import) ──────────────
BEFORE = {
    "listening_history": 280_328,
    "tracks": 52_248,
    "artists": 12_049,
    "albums": 24_801,
    "track_features": 52_040,
    "user_playlists": 0,
    "playlist_tracks": 0,
    "saved_tracks": 0,
    "saved_albums": 0,
    "followed_artists": 0,
    "followed_users": 0,
}

ALL_TABLES = [
    "artists",
    "albums",
    "tracks",
    "listening_history",
    "track_features",
    "semantic_vibe_vectors",
    "conversation_memory",
    "cultural_references",
    "enrichment_jobs",
    "spotify_tokens",
    "user_playlists",
    "playlist_tracks",
    "saved_tracks",
    "saved_albums",
    "followed_artists",
    "followed_users",
]

BEFORE_PLAYBACK_TABLES = [
    "user_playlists",
    "playlist_tracks",
    "saved_tracks",
    "saved_albums",
    "followed_artists",
    "followed_users",
]


def fmt(n: int) -> str:
    """Format integer with thousands-separator."""
    return f"{n:>12,}"


def check_exists(conn, table: str) -> bool:
    """Return True if *table* exists in the database."""
    r = conn.execute(
        text(
            "SELECT 1 FROM information_schema.tables "
            "WHERE table_name = :t AND table_schema = 'public'"
        ),
        {"t": table},
    )
    return r.scalar() is not None


def count_rows(conn, table: str) -> int:
    """Return the row count for *table*."""
    try:
        r = conn.execute(text(f"SELECT count(*) FROM {table}"))
        return r.scalar() or 0
    except Exception:
        return 0


def pct_change(current: int, before: int) -> str:
    """Return formatted percentage change string."""
    if before == 0:
        if current > 0:
            return "      (new)"
        return "        --"
    diff = current - before
    pct = 100.0 * diff / before
    sign = "+" if diff >= 0 else ""
    return f"{sign}{pct:>6.1f}%  ({sign}{diff:>+9,})"


def main() -> None:
    engine = sync_engine

    print("=" * 78)
    print("  SPOTIFY AI — DATA IMPORT VERIFICATION")
    print(f"  Run at: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 78)

    with engine.connect() as conn:
        # ================================================================
        # 1.  Table existence + row counts
        # ================================================================
        print("\n── Table Counts ──────────────────────────────────────────────")
        print(f"  {'Table':<30} {'Before':>12} {'After':>12}  {'Change':>30}")
        print(f"  {'-' * 29:<30} {'-' * 12:>12} {'-' * 12:>12}  {'-' * 29:>30}")

        after: dict[str, int] = {}
        for tbl in ALL_TABLES:
            exists = check_exists(conn, tbl)
            if not exists:
                after[tbl] = 0
                print(f"  {tbl:<30} {'—':>12} {'(missing)':>12}")
                continue

            cnt = count_rows(conn, tbl)
            after[tbl] = cnt

            before_val = BEFORE.get(tbl, 0)
            change_str = pct_change(cnt, before_val)
            before_display = fmt(before_val) if tbl in BEFORE else "   (n/a)"
            print(f"  {tbl:<30} {before_display:>12} {fmt(cnt):>12}  {change_str:>30}")

        # ================================================================
        # 2.  Date range in listening_history
        # ================================================================
        print("\n── Date Range (listening_history) ────────────────────────────")
        if after.get("listening_history", 0) > 0:
            r = conn.execute(
                text(
                    "SELECT min(ts) AT TIME ZONE 'UTC', max(ts) AT TIME ZONE 'UTC' "
                    "FROM listening_history"
                )
            )
            min_dt, max_dt = r.fetchone()
            print(f"  Earliest:  {min_dt}")
            print(f"  Latest:    {max_dt}")
            span_days = (max_dt - min_dt).days if min_dt and max_dt else 0
            print(f"  Span:      {span_days:,} days ({span_days / 365.25:.1f} years)")

            # Expected range: ~2009-02-17 to 2026-07-14
            expected_min = "2009-02-17"
            expected_max = "2026-07-14"
            min_ok = str(min_dt.date()) <= expected_min if min_dt else False
            max_ok = str(max_dt.date()) >= expected_max if max_dt else False
            print(
                f"  Expected earliest <= {expected_min}: {'PASS' if min_ok else 'FAIL'}"
            )
            print(
                f"  Expected latest   >= {expected_max}: {'PASS' if max_ok else 'FAIL'}"
            )
        else:
            print("  (no data — cannot check)")

        # ================================================================
        # 3. Tracks with features vs without
        # ================================================================
        print("\n── Track Features ────────────────────────────────────────────")
        if after.get("tracks", 0) > 0:
            r = conn.execute(text("SELECT count(*) FROM tracks"))
            total_t = r.scalar() or 0
            r = conn.execute(text("SELECT count(*) FROM track_features"))
            total_f = r.scalar() or 0
            missing = total_t - total_f
            print(f"  Total tracks:            {fmt(total_t)}")
            print(f"  With features:           {fmt(total_f)}")
            print(f"  Without features:        {fmt(missing)}")
            if total_t > 0:
                print(f"  Feature coverage:        {100.0 * total_f / total_t:5.1f}%")
        else:
            print("  (no tracks — cannot check features)")

        # ================================================================
        # 4. Playlist / library counts
        # ================================================================
        print("\n── Playlists & Library ──────────────────────────────────────")
        any_playback = any(after.get(t, 0) > 0 for t in BEFORE_PLAYBACK_TABLES)
        if not any_playback:
            print("  (no playlist or library data present yet)")
        else:
            for tbl in BEFORE_PLAYBACK_TABLES:
                cnt = after.get(tbl, 0)
                print(f"  {tbl:<25} {fmt(cnt)}")

        # ================================================================
        # 5.  Foreign key violations — orphan track_ids in listening_history
        # ================================================================
        print("\n── Foreign Key Integrity ────────────────────────────────────")
        if after.get("listening_history", 0) > 0 and after.get("tracks", 0) > 0:
            r = conn.execute(
                text(
                    "SELECT count(*) FROM listening_history lh "
                    "WHERE lh.track_id IS NOT NULL "
                    "AND NOT EXISTS ("
                    "  SELECT 1 FROM tracks t WHERE t.id = lh.track_id"
                    ")"
                )
            )
            orphan_count = r.scalar() or 0
            print(
                f"  Orphan listening_history rows "
                f"(track_id missing from tracks): {orphan_count}"
            )
            if orphan_count == 0:
                print("  PASS — all track_ids reference valid tracks")
            else:
                print("  FAIL — orphan rows found")

            # Also check tracks referencing missing artists / albums
            r = conn.execute(
                text(
                    "SELECT count(*) FROM tracks "
                    "WHERE artist_id IS NOT NULL "
                    "AND NOT EXISTS ("
                    "  SELECT 1 FROM artists a WHERE a.id = tracks.artist_id"
                    ")"
                )
            )
            orphan_artist = r.scalar() or 0
            print(f"  Orphan tracks (artist_id missing from artists): {orphan_artist}")

            r = conn.execute(
                text(
                    "SELECT count(*) FROM tracks "
                    "WHERE album_id IS NOT NULL "
                    "AND NOT EXISTS ("
                    "  SELECT 1 FROM albums a WHERE a.id = tracks.album_id"
                    ")"
                )
            )
            orphan_album = r.scalar() or 0
            print(f"  Orphan tracks (album_id missing from albums):  {orphan_album}")
        else:
            print("  (insufficient data to check FK integrity)")

        # ================================================================
        # 6.  Sample rows from key tables
        # ================================================================
        print("\n── Random Row Samples ───────────────────────────────────────")

        # Sample from listening_history
        cnt = after.get("listening_history", 0)
        if cnt > 0:
            print(f"\n  listening_history ({fmt(cnt)} total — 5 random rows):")
            rows = conn.execute(
                text(
                    "SELECT id, ts, ms_played, track_id, reason_start "
                    "FROM listening_history ORDER BY RANDOM() LIMIT 5"
                )
            ).fetchall()
            cols = ["id", "ts", "ms_played", "track_id", "reason_start"]
            for row in rows:
                print(f"    {dict(zip(cols, row))}")
        else:
            print("\n  listening_history: (no data)")

        # Sample from tracks
        cnt = after.get("tracks", 0)
        if cnt > 0:
            print(f"\n  tracks ({fmt(cnt)} total — 5 random rows):")
            rows = conn.execute(
                text(
                    "SELECT id, name, artist_id, album_id, spotify_uri "
                    "FROM tracks ORDER BY RANDOM() LIMIT 5"
                )
            ).fetchall()
            cols = ["id", "name", "artist_id", "album_id", "spotify_uri"]
            for row in rows:
                print(f"    {dict(zip(cols, row))}")
        else:
            print("\n  tracks: (no data)")

        # ================================================================
        # 7.  Materialised views
        # ================================================================
        print("\n── Materialised Views ───────────────────────────────────────")
        for view in (
            "daily_listening",
            "artist_affinity",
            "hourly_patterns",
            "platform_usage",
        ):
            exists = check_exists(conn, view)
            cnt = count_rows(conn, view) if exists else 0
            status = f"OK ({fmt(cnt)} rows)" if exists else "MISSING"
            print(f"  {view:<30} {status}")

        # ================================================================
        # 8.  Summary / improvement
        # ================================================================
        print("\n── Summary ─────────────────────────────────────────────────")
        for key in (
            "listening_history",
            "tracks",
            "artists",
            "albums",
            "track_features",
        ):
            before_v = BEFORE.get(key, 0)
            after_v = after.get(key, 0)
            diff = after_v - before_v
            if before_v > 0:
                pct_val = 100.0 * diff / before_v
                print(
                    f"  {key:<25} {fmt(before_v):>12} → {fmt(after_v):<12}"
                    f"  ({pct_val:+.1f}%)"
                )
            else:
                print(f"  {key:<25} {fmt(before_v):>12} → {fmt(after_v):<12}")

    print("\n" + "=" * 78)
    print("  VERIFICATION COMPLETE")
    print("=" * 78)


if __name__ == "__main__":
    main()
