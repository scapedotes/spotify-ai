#!/usr/bin/env python3
"""Remove the older export generation's near-duplicate plays.

Keeps the newest archive's play set exactly: every row whose (track_id, ts,
ms_played) is an archive key stays; a row that is not an archive key and has an
archive row of the same track within a couple of seconds is the same play as
recorded by the older export, and goes. Rows with no twin are never touched
(the analysis found none, so nothing unique is lost).

Usage:
    python reconcile_history.py --dry-run   # show sample pairs, write nothing
    python reconcile_history.py --execute
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, "/home/hoffe/repos/my-repo/src")

from sqlalchemy import text  # noqa: E402

from spotify_ai.db.matviews import refresh_matviews  # noqa: E402
from spotify_ai.db.session import sync_engine  # noqa: E402

DELETE_IDS = Path("/home/hoffe/.hermes/cache/scratch/dedup_delete_ids.json")
BATCH = 5000


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    if not (args.dry_run or args.execute):
        parser.error("pass --dry-run or --execute")

    ids = json.loads(DELETE_IDS.read_text())
    print(f"recorded duplicate ids: {len(ids):,}")

    with sync_engine.connect() as conn:
        before = conn.execute(
            text("SELECT count(*) FROM listening_history")
        ).scalar_one()
        print(f"db rows before: {before:,}")

        # Evidence: show the pairs being collapsed, with track names.
        samples = ids[:: max(1, len(ids) // 6)][:6]
        rows = conn.execute(
            text(
                "SELECT h.id, h.track_id, h.ts, h.ms_played, t.name, a.name "
                "FROM listening_history h "
                "JOIN tracks t ON t.id = h.track_id "
                "LEFT JOIN artists a ON a.id = t.artist_id "
                "WHERE h.id = ANY(:ids)"
            ),
            {"ids": samples},
        ).fetchall()
        print("\nsample rows marked duplicate (each keeps an archive twin 1-2s away):")
        for rid, tid, ts, ms, tname, aname in rows:
            twin = conn.execute(
                text(
                    "SELECT id, ts, ms_played FROM listening_history "
                    "WHERE track_id = :tid AND id <> :rid "
                    "AND ts BETWEEN :ts - interval '2 seconds' AND :ts + interval '2 seconds' "
                    "ORDER BY abs(extract(epoch FROM (ts - :ts))) LIMIT 1"
                ),
                {"tid": tid, "rid": rid, "ts": ts},
            ).first()
            print(
                f"  drop id {rid} {ts} {ms}ms | {tname} — {aname}\n"
                f"       keep id {twin[0]} {twin[1]} {twin[2]}ms"
                if twin
                else f"  drop id {rid} {ts} {ms}ms | {tname} — {aname}  (NO TWIN FOUND)"
            )

    if args.dry_run:
        print("\ndry run: nothing deleted")
        return

    removed = 0
    for i in range(0, len(ids), BATCH):
        chunk = ids[i : i + BATCH]
        with sync_engine.begin() as conn:
            removed += conn.execute(
                text("DELETE FROM listening_history WHERE id = ANY(:ids)"),
                {"ids": chunk},
            ).rowcount
        print(f"  deleted {removed:,}/{len(ids):,}")

    with sync_engine.begin() as conn:
        counts = refresh_matviews(conn)

    with sync_engine.connect() as conn:
        after = conn.execute(
            text("SELECT count(*) FROM listening_history")
        ).scalar_one()
        span = conn.execute(
            text(
                "SELECT min(ts), max(ts), count(DISTINCT track_id) FROM listening_history"
            )
        ).one()
        residual = conn.execute(
            text(
                "SELECT count(*) FROM listening_history h WHERE EXISTS ("
                "  SELECT 1 FROM listening_history o WHERE o.track_id = h.track_id "
                "  AND o.id <> h.id AND abs(extract(epoch FROM (o.ts - h.ts))) <= 2)"
            )
        ).scalar_one()

    print(f"\nrows {before:,} -> {after:,} (removed {removed:,})")
    print(f"span {span[0]} -> {span[1]}   distinct tracks played {span[2]:,}")
    print(f"rows still within 2s of another play of the same track: {residual:,}")
    print(f"matviews refreshed: {counts}")


if __name__ == "__main__":
    main()
