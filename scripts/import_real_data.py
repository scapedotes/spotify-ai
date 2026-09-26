#!/usr/bin/env uv run
"""Import real Spotify streaming history from NDJSON into the app's database.

Reads the BigQuery-export NDJSON file (endsong format with embedded audio_features)
and populates all 13 tables of the spotify-ai schema.

Usage:
    uv run python scripts/import_real_data.py \\
        --json /path/to/bq-results-...json \\
        [--batch 5000] [--clear]
"""

import argparse
import asyncio
import json
import logging
import time
from collections import OrderedDict
from datetime import datetime, timezone

import numpy as np
from sqlalchemy import text

from spotify_ai.config.settings import Settings

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")


def parse_ts(ts_str: str) -> str:
    """Parse Spotify timestamp -> ISO string."""
    if ts_str.endswith(" UTC"):
        ts_str = ts_str[:-4]
    dt = datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    return dt.isoformat()


def parse_ts_dt(ts_str: str) -> datetime:
    """Parse Spotify timestamp -> datetime."""
    if ts_str.endswith(" UTC"):
        ts_str = ts_str[:-4]
    return datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)


def normalize_row(raw: dict) -> dict | None:
    """Normalize one NDJSON endsong row -> flat dict.

    Returns None for rows without a track URI (podcasts, ads, etc.).
    """
    uri = raw.get("spotify_track_uri")
    artist = raw.get("master_metadata_album_artist_name")
    track_name = raw.get("master_metadata_track_name")
    if not uri or not artist or not track_name:
        return None

    audio = raw.get("audio_features") or {}
    ms_played = int(raw.get("ms_played", 0))

    # Build 12-dim feature vector (matching app schema)
    loudness_norm = max(0.0, min(1.0, (audio.get("loudness", -60) + 60) / 60))
    tempo_norm = max(0.0, min(1.0, audio.get("tempo", 120) / 250))
    key_encoded = (
        float(audio.get("key", 0)) / 11.0 if audio.get("key") is not None else 0.0
    )
    mode_encoded = float(audio.get("mode", 1))
    time_sig_encoded = float(audio.get("time_signature", 4)) / 12.0

    return {
        "ts": parse_ts(raw["ts"]),
        "ts_dt": parse_ts_dt(raw["ts"]),
        "platform": raw.get("platform"),
        "ms_played": ms_played,
        "conn_country": raw.get("conn_country"),
        "track_name": track_name,
        "artist_name": artist,
        "album_name": raw.get("master_metadata_album_album_name"),
        "spotify_track_uri": uri,
        "artist_uri": f"artist:{artist.lower().replace(' ', '-')}",
        "album_uri": f"album:{(raw.get('master_metadata_album_album_name') or 'unknown').lower().replace(' ', '-')}",
        "reason_start": raw.get("reason_start"),
        "reason_end": raw.get("reason_end"),
        "shuffle": bool(raw.get("shuffle", False)),
        "skipped": bool(raw.get("skipped", False)),
        "offline": bool(raw.get("offline", False)),
        "incognito_mode": bool(raw.get("incognito_mode", False)),
        "data_source": raw.get("data_source", "extended"),
        # Audio features
        "danceability": audio.get("danceability"),
        "energy": audio.get("energy"),
        "loudness": audio.get("loudness"),
        "speechiness": audio.get("speechiness"),
        "acousticness": audio.get("acousticness"),
        "instrumentalness": audio.get("instrumentalness"),
        "liveness": audio.get("liveness"),
        "valence": audio.get("valence"),
        "tempo": audio.get("tempo"),
        "key": str(audio.get("key", "")),
        "mode": str(audio.get("mode", "")),
        "time_signature": str(audio.get("time_signature", "")),
        # Feature vector (12-dim)
        "feature_vector": [
            audio.get("danceability", 0),
            audio.get("energy", 0),
            loudness_norm,
            audio.get("speechiness", 0),
            audio.get("acousticness", 0),
            audio.get("instrumentalness", 0),
            audio.get("liveness", 0),
            audio.get("valence", 0),
            tempo_norm,
            key_encoded,
            mode_encoded,
            time_sig_encoded,
        ],
    }


async def import_ndjson(
    json_path: str, batch_size: int = 5000, clear: bool = False
) -> int:
    """Import an NDJSON file into the database. Returns total rows inserted."""
    from sqlalchemy.ext.asyncio import create_async_engine

    settings = Settings(_env_file=".env")
    db = settings.get_db_config()
    dsn = f"postgresql+asyncpg://{db['username']}:{db['password']}@{db['host']}:{db['port']}/{db['database']}"
    engine = create_async_engine(dsn, pool_size=5, max_overflow=10)

    t0 = time.time()

    async with engine.connect() as conn:
        if clear:
            logger.info("Clearing all tables…")
            for tbl in [
                "semantic_vibe_vectors",
                "track_features",
                "conversation_memory",
                "cultural_references",
                "enrichment_jobs",
                "listening_history",
                "tracks",
                "albums",
                "artists",
            ]:
                await conn.execute(text(f"DELETE FROM {tbl}"))
            for mv in [
                "daily_listening",
                "artist_affinity",
                "hourly_patterns",
                "platform_usage",
            ]:
                await conn.execute(text(f"REFRESH MATERIALIZED VIEW {mv} WITH NO DATA"))
            await conn.commit()
            logger.info("All tables cleared.")

        # ── Phase 1: Read & normalize ──
        logger.info("Reading %s…", json_path)
        rows: list[dict] = []
        line_count = 0
        skipped = 0
        with open(json_path, "r") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                line_count += 1
                try:
                    raw = json.loads(line)
                    normalized = normalize_row(raw)
                    if normalized:
                        rows.append(normalized)
                    else:
                        skipped += 1
                except json.JSONDecodeError, KeyError, ValueError:
                    skipped += 1

                if line_count % 50000 == 0:
                    logger.info("  Read %d lines (%d valid)…", line_count, len(rows))

        logger.info(
            "Read %d lines, %d valid rows, %d skipped", line_count, len(rows), skipped
        )

        # ── Phase 2: Deduplicate & insert artists ──
        logger.info("Inserting artists…")
        artists_seen: dict[str, str] = OrderedDict()
        for r in rows:
            name = r["artist_name"]
            uri = r["artist_uri"]
            if name not in artists_seen:
                artists_seen[name] = uri

        artist_inserts = [(uri, name) for name, uri in artists_seen.items()]
        for i in range(0, len(artist_inserts), batch_size):
            batch = artist_inserts[i : i + batch_size]
            await conn.execute(
                text(
                    "INSERT INTO artists (spotify_uri, name) VALUES (:uri, :name) ON CONFLICT (spotify_uri) DO NOTHING"
                ),
                [{"uri": uri, "name": name} for uri, name in batch],
            )
        await conn.commit()

        # Build artist_id lookup
        artist_rows = await conn.execute(text("SELECT id, name FROM artists"))
        artist_id_map: dict[str, int] = {
            name: rid for rid, name in artist_rows.fetchall()
        }
        logger.info("  %d artists inserted", len(artist_id_map))

        # ── Phase 3: Insert albums ──
        logger.info("Inserting albums…")
        albums_seen: dict[str, str] = OrderedDict()
        for r in rows:
            album_name = r["album_name"]
            if album_name:
                uri = r["album_uri"]
                if uri not in albums_seen:
                    albums_seen[uri] = album_name

        album_inserts = [(uri, name) for uri, name in albums_seen.items()]
        for i in range(0, len(album_inserts), batch_size):
            batch = album_inserts[i : i + batch_size]
            await conn.execute(
                text(
                    "INSERT INTO albums (spotify_uri, name) VALUES (:uri, :name) ON CONFLICT (spotify_uri) DO NOTHING"
                ),
                [{"uri": uri, "name": name} for uri, name in batch],
            )
        await conn.commit()

        album_rows = await conn.execute(text("SELECT id, spotify_uri FROM albums"))
        album_uri_map: dict[str, int] = {uri: rid for rid, uri in album_rows.fetchall()}
        logger.info("  %d albums inserted", len(album_uri_map))

        # ── Phase 4: Insert tracks ──
        logger.info("Inserting tracks…")
        track_seen: dict[str, dict] = OrderedDict()
        for r in rows:
            uri = r["spotify_track_uri"]
            if uri not in track_seen:
                artist_id = artist_id_map.get(r["artist_name"])
                album_uri = r["album_uri"]
                album_id = album_uri_map.get(album_uri)
                track_seen[uri] = {
                    "name": r["track_name"],
                    "artist_id": artist_id,
                    "album_id": album_id,
                }

        track_inserts = [
            (uri, info["name"], info["artist_id"], info["album_id"])
            for uri, info in track_seen.items()
        ]

        track_count = 0
        for i in range(0, len(track_inserts), batch_size):
            batch = track_inserts[i : i + batch_size]
            await conn.execute(
                text(
                    "INSERT INTO tracks (spotify_uri, name, artist_id, album_id) "
                    "VALUES (:uri, :name, :artist_id, :album_id) "
                    "ON CONFLICT (spotify_uri) DO UPDATE SET name=EXCLUDED.name"
                ),
                [
                    {
                        "uri": uri,
                        "name": name,
                        "artist_id": artist_id,
                        "album_id": album_id,
                    }
                    for uri, name, artist_id, album_id in batch
                ],
            )
            track_count += len(batch)
        await conn.commit()

        track_rows = await conn.execute(text("SELECT id, spotify_uri FROM tracks"))
        track_uri_map: dict[str, int] = {uri: tid for tid, uri in track_rows.fetchall()}
        logger.info("  %d tracks inserted", len(track_uri_map))

        # ── Phase 5: Insert track_features (with vector) ──
        logger.info("Inserting track features…")
        feat_count = 0
        feat_batch: list[tuple] = []
        for r in rows:
            uri = r["spotify_track_uri"]
            tid = track_uri_map.get(uri)
            if tid is None or r["danceability"] is None:
                continue
            vec = np.array(r["feature_vector"], dtype=np.float32)
            vec_str = "[" + ",".join(f"{v:.6f}" for v in vec) + "]"
            feat_batch.append(
                (
                    tid,
                    r["danceability"],
                    r["energy"],
                    r["loudness"],
                    r["speechiness"],
                    r["acousticness"],
                    r["instrumentalness"],
                    r["liveness"],
                    r["valence"],
                    r["tempo"],
                    str(r.get("key", "")),
                    str(r.get("mode", "")),
                    str(r.get("time_signature", "")),
                    vec_str,
                )
            )

        for i in range(0, len(feat_batch), batch_size):
            batch = feat_batch[i : i + batch_size]
            await conn.execute(
                text(
                    "INSERT INTO track_features "
                    "(track_id, danceability, energy, loudness, speechiness, acousticness, "
                    "instrumentalness, liveness, valence, tempo, key, mode, time_signature, feature_vector) "
                    "VALUES (:tid, :d, :e, :loud, :sp, :ac, :ins, :li, :v, :t, "
                    ":k, :m, :ts, CAST(:vec AS vector)) "
                    "ON CONFLICT (track_id) DO NOTHING"
                ),
                [
                    {
                        "tid": tid,
                        "d": d,
                        "e": e,
                        "loud": loud,
                        "sp": sp,
                        "ac": ac,
                        "ins": ins,
                        "li": li,
                        "v": v,
                        "t": t,
                        "k": k,
                        "m": m,
                        "ts": ts,
                        "vec": vec,
                    }
                    for tid, d, e, loud, sp, ac, ins, li, v, t, k, m, ts, vec in batch
                ],
            )
            feat_count += len(batch)
        await conn.commit()
        logger.info("  %d track features inserted", feat_count)

        # ── Phase 6: Bulk insert listening_history ──
        logger.info("Inserting listening history…")
        lh_count = 0
        lh_batch: list[tuple] = []
        for r in rows:
            tid = track_uri_map.get(r["spotify_track_uri"])
            if tid is None:
                continue
            lh_batch.append(
                (
                    r["ts"],
                    r.get("platform"),
                    r["ms_played"],
                    r.get("conn_country"),
                    tid,
                    r.get("reason_start"),
                    r.get("reason_end"),
                    r["shuffle"],
                    r["skipped"],
                    r["offline"],
                    r["incognito_mode"],
                    r.get("data_source", "extended"),
                )
            )

        for i in range(0, len(lh_batch), batch_size):
            batch = lh_batch[i : i + batch_size]
            await conn.execute(
                text(
                    "INSERT INTO listening_history "
                    "(ts, platform, ms_played, conn_country, track_id, "
                    "reason_start, reason_end, shuffle, skipped, offline, incognito_mode, data_source) "
                    "VALUES (:ts, :platform, :ms_played, :conn_country, :track_id, "
                    ":reason_start, :reason_end, :shuffle, :skipped, :offline, :incognito_mode, :data_source) "
                    "ON CONFLICT DO NOTHING"
                ),
                [
                    {
                        "ts": ts,
                        "platform": platform,
                        "ms_played": ms_played,
                        "conn_country": cc,
                        "track_id": tid,
                        "reason_start": rs,
                        "reason_end": re,
                        "shuffle": sh,
                        "skipped": sk,
                        "offline": of,
                        "incognito_mode": inc,
                        "data_source": ds,
                    }
                    for ts, platform, ms_played, cc, tid, rs, re, sh, sk, of, inc, ds in batch
                ],
            )
            lh_count += len(batch)

            if lh_count % (batch_size * 2) == 0:
                logger.info("  ... %d listening events inserted", lh_count)

        await conn.commit()
        logger.info("  listening_history: %d rows", lh_count)

        # ── Phase 7: Refresh materialized views ──
        logger.info("Refreshing materialized views…")

        MATERIALIZED_VIEWS = [
            "daily_listening",
            "artist_affinity",
            "hourly_patterns",
            "platform_usage",
        ]
        for mv in MATERIALIZED_VIEWS:
            await conn.execute(text(f"REFRESH MATERIALIZED VIEW CONCURRENTLY {mv}"))
        await conn.commit()

        dl_count = (
            await conn.execute(text("SELECT count(*) FROM daily_listening"))
        ).scalar()
        logger.info("  daily_listening: %d", dl_count)

        aa_count = (
            await conn.execute(text("SELECT count(*) FROM artist_affinity"))
        ).scalar()
        logger.info("  artist_affinity: %d", aa_count)

        hp_count = (
            await conn.execute(text("SELECT count(*) FROM hourly_patterns"))
        ).scalar()
        logger.info("  hourly_patterns: %d", hp_count)

        pu_count = (
            await conn.execute(text("SELECT count(*) FROM platform_usage"))
        ).scalar()
        logger.info("  platform_usage: %d", pu_count)

    await engine.dispose()
    elapsed = time.time() - t0
    logger.info("Done! %d listening rows imported in %.1fs", lh_count, elapsed)
    return lh_count


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Import Spotify NDJSON into spotify-ai DB"
    )
    parser.add_argument(
        "--json", required=True, help="Path to NDJSON file (bq-results-*.json)"
    )
    parser.add_argument(
        "--batch", type=int, default=5000, help="Batch size for inserts"
    )
    parser.add_argument(
        "--clear", action="store_true", help="Clear all tables before import"
    )
    args = parser.parse_args()

    total = asyncio.run(import_ndjson(args.json, args.batch, args.clear))
    print(f"Imported {total} listening history rows.")


if __name__ == "__main__":
    main()
