#!/usr/bin/env uv run
"""Seed the local development database with realistic sample data.

Usage:
    uv run python scripts/seed_data.py

Populates all 13 tables with multi-year listening history, artists,
albums, tracks, audio features, and enrichment data suitable for
development and testing.
"""

import asyncio
import logging
import random
import uuid
from datetime import date, datetime, timedelta, timezone

import numpy as np
from sqlalchemy import text

from spotify_ai.config.settings import Settings
from spotify_ai.db.session import async_session_factory

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

# ── Artist seed data ──────────────────────────────────────────────────────
ARTISTS_DATA = [
    ("spotify:artist:06HL4z0CvFAxyc27GXpf02", "Taylor Swift"),
    ("spotify:artist:6eUKZXaKkcviH0Ku9w2n3V", "Ed Sheeran"),
    ("spotify:artist:3TVXtAsR1Inumwj472S9r4", "Drake"),
    ("spotify:artist:6qqNVTkY8uBg9cP3Jd7DAH", "Billie Eilish"),
    ("spotify:artist:1Xyo4u8uXC1ZmMpatF05PJ", "The Weeknd"),
    ("spotify:artist:4q3ewBCX7rLTPp1I8nCkXN", "Dua Lipa"),
    ("spotify:artist:6KImCVD70vtIoJWnq6nGn3", "Harry Styles"),
    ("spotify:artist:4dpARuHxo51G3z768sgnrY", "Adele"),
    ("spotify:artist:2YZyLoL8N0Wb9xBt1NhZWg", "Kendrick Lamar"),
    ("spotify:artist:6vWDO969PvNqNYHIOW5v0m", "Beyoncé"),
    ("spotify:artist:1McMsnEElThX1knmY4oliG", "Olivia Rodrigo"),
    ("spotify:artist:7hJcb9fa4alzcOq3EaNPoG", "SZA"),
    ("spotify:artist:5lwmRuXgjX8xIwlnauTZIP", "Morgan Wallen"),
    ("spotify:artist:4MCBfE4596Uoi2O4DtmEMz", "Megan Thee Stallion"),
    ("spotify:artist:1r1uxoy19fzMxunt3ONAkG", "Phoebe Bridgers"),
    ("spotify:artist:0iEtIxbK0K4aQ1dau1Gy6W", "Bad Bunny"),
    ("spotify:artist:4tZwfgrHOc3mvqYlEYSvVi", "Dolly Parton"),
    ("spotify:artist:0du5cEVh5yTK9QJze8zA0C", "Bruno Mars"),
]

# ── Album / Track seed data ───────────────────────────────────────────────
# Format: (artist_index, album_name, [(track_name, duration_ms), ...])
ALBUMS_DATA = [
    # Taylor Swift (idx 0)
    (
        0,
        "Midnights",
        [
            ("Lavender Haze", 234000),
            ("Maroon", 218000),
            ("Anti-Hero", 220000),
            ("Snow on the Beach", 240000),
            ("You're on Your Own, Kid", 214000),
            ("Midnight Rain", 178000),
            ("Question...?", 190000),
        ],
    ),
    (
        0,
        "1989 (Taylor's Version)",
        [
            ("Welcome to New York", 212000),
            ("Blank Space", 231000),
            ("Style", 231000),
            ("Out of the Woods", 235000),
            ("Shake It Off", 219000),
            ("Bad Blood", 211000),
            ("Wildest Dreams", 220000),
        ],
    ),
    # Ed Sheeran (idx 1)
    (
        1,
        "÷ (Divide)",
        [
            ("Shape of You", 234000),
            ("Castle on the Hill", 261000),
            ("Galway Girl", 170000),
            ("Perfect", 262000),
            ("Happier", 207000),
            ("New Man", 189000),
        ],
    ),
    (
        1,
        "No.6 Collaborations Project",
        [
            ("Beautiful People", 197000),
            ("South of the Border", 206000),
            ("Cross Me", 204000),
            ("Take Me Back to London", 175000),
            ("I Don't Care", 219000),
        ],
    ),
    # Drake (idx 2)
    (
        2,
        "Scorpion",
        [
            ("God's Plan", 199000),
            ("In My Feelings", 217000),
            ("Nice for What", 210000),
            ("Nonstop", 209000),
            ("Emotionless", 298000),
            ("Don't Matter to Me", 247000),
        ],
    ),
    (
        2,
        "Certified Lover Boy",
        [
            ("Champagne Poetry", 148000),
            ("Way 2 Sexy", 242000),
            ("Girls Want Girls", 218000),
            ("Fair Trade", 291000),
            ("Knife Talk", 242000),
        ],
    ),
    # Billie Eilish (idx 3)
    (
        3,
        "Happier Than Ever",
        [
            ("Therefore I Am", 175000),
            ("Happier Than Ever", 298000),
            ("Your Power", 245000),
            ("NDA", 199000),
            ("My Future", 210000),
            ("Lost Cause", 212000),
        ],
    ),
    (
        3,
        "When We All Fall Asleep",
        [
            ("bad guy", 194000),
            ("bury a friend", 193000),
            ("when the party's over", 198000),
            ("you should see me in a crown", 181000),
            ("wish you were gay", 222000),
            ("all the good girls go to hell", 203000),
        ],
    ),
    # The Weeknd (idx 4)
    (
        4,
        "After Hours",
        [
            ("Blinding Lights", 200000),
            ("Save Your Tears", 215000),
            ("Heartless", 219000),
            ("In Your Eyes", 238000),
            ("After Hours", 361000),
        ],
    ),
    (
        4,
        "Starboy",
        [
            ("Starboy", 230000),
            ("I Feel It Coming", 269000),
            ("The Hills", 242000),
            ("Can't Feel My Face", 213000),
            ("Party Monster", 257000),
        ],
    ),
    # Dua Lipa (idx 5)
    (
        5,
        "Future Nostalgia",
        [
            ("Don't Start Now", 183000),
            ("Physical", 193000),
            ("Levitating", 203000),
            ("Break My Heart", 221000),
            ("Hallucinate", 208000),
        ],
    ),
    (
        5,
        "Radical Optimism",
        [
            ("Houdini", 205000),
            ("Training Season", 196000),
            ("Illusion", 194000),
            ("These Walls", 218000),
        ],
    ),
    # Harry Styles (idx 6)
    (
        6,
        "Harry's House",
        [
            ("As It Was", 167000),
            ("Late Night Talking", 178000),
            ("Music for a Sushi Restaurant", 194000),
            ("Matilda", 245000),
            ("Little Freak", 202000),
        ],
    ),
    # Adele (idx 7)
    (
        7,
        "30",
        [
            ("Easy on Me", 224000),
            ("Oh My God", 225000),
            ("I Drink Wine", 376000),
            ("Can I Get It", 210000),
        ],
    ),
    # Kendrick Lamar (idx 8)
    (
        8,
        "Mr. Morale & the Big Steppers",
        [
            ("United in Grief", 315000),
            ("N95", 195000),
            ("Silent Hill", 221000),
            ("Die Hard", 299000),
        ],
    ),
    # Beyoncé (idx 9)
    (
        9,
        "RENAISSANCE",
        [
            ("BREAK MY SOUL", 278000),
            ("CUFF IT", 225000),
            ("ALIEN SUPERSTAR", 215000),
            ("ENERGY", 236000),
            ("PLASTIC OFF THE SOFA", 254000),
        ],
    ),
    # Olivia Rodrigo (idx 10)
    (
        10,
        "SOUR",
        [
            ("drivers license", 242000),
            ("good 4 u", 177000),
            ("deja vu", 215000),
            ("traitor", 229000),
            ("brutal", 184000),
        ],
    ),
    # SZA (idx 11)
    (
        11,
        "SOS",
        [
            ("Kill Bill", 153000),
            ("Snooze", 201000),
            ("Nobody Gets Me", 180000),
            ("Shirt", 189000),
            ("Low", 180000),
        ],
    ),
    # Morgan Wallen (idx 12)
    (
        12,
        "One Thing at a Time",
        [
            ("Last Night", 163000),
            ("Everything I Love", 205000),
            ("Thinkin' Bout Me", 182000),
            ("Man Made a Bar", 210000),
            ("Whiskey Friends", 210000),
        ],
    ),
    # Megan Thee Stallion (idx 13)
    (
        13,
        "Traumazine",
        [
            ("Sweetest Pie", 199000),
            ("Plan B", 146000),
            ("Ungrateful", 213000),
            ("Pressurelicious", 177000),
        ],
    ),
    # Phoebe Bridgers (idx 14)
    (
        14,
        "Punisher",
        [
            ("Motion Sickness", 229000),
            ("Kyoto", 179000),
            ("Garden Song", 185000),
            ("Punisher", 281000),
        ],
    ),
    # Bad Bunny (idx 15)
    (
        15,
        "Un Verano Sin Ti",
        [
            ("Tití Me Preguntó", 244000),
            ("Me Porto Bonito", 178000),
            ("Moscow Mule", 245000),
            ("Ojitos Lindos", 258000),
        ],
    ),
    # Dolly Parton (idx 16)
    (
        16,
        "Rockstar",
        [
            ("World on Fire", 258000),
            ("Magic Man", 226000),
            ("What's Up?", 284000),
        ],
    ),
    # Bruno Mars (idx 17)
    (
        17,
        "An Evening with Silk Sonic",
        [
            ("Leave the Door Open", 242000),
            ("Smokin out the Window", 226000),
            ("Skate", 205000),
            ("After Last Night", 260000),
            ("Fly as Me", 204000),
        ],
    ),
]

# ── Genre mapping (for reference, not a table) ───────────────────────────
ARTIST_GENRES = [
    "pop",
    "pop",
    "hip-hop",
    "pop",
    "r&b",
    "pop",
    "pop",
    "pop",
    "hip-hop",
    "r&b",
    "pop",
    "r&b",
    "country",
    "hip-hop",
    "indie",
    "latin",
    "country",
    "pop",
]

PLATFORMS = ["spotify", "apple_music", "youtube_music", "tidal", "deezer"]

REASON_START = ["trackdone", "clickrow", "appload", "playbtn", "remote"]
REASON_END = ["trackdone", "fwdbtn", "backbtn", "endplay", "logout"]


def _noise(min_v: float, max_v: float) -> float:
    return round(random.uniform(min_v, max_v), 4)


def _make_track_features(track_id: int) -> dict:
    """Generate realistic audio features for a track."""
    return {
        "track_id": track_id,
        "danceability": _noise(0.2, 0.95),
        "energy": _noise(0.15, 0.95),
        "loudness": _noise(-14.0, -2.0),
        "speechiness": _noise(0.02, 0.5),
        "acousticness": _noise(0.0, 0.9),
        "instrumentalness": _noise(0.0, 0.7),
        "liveness": _noise(0.05, 0.4),
        "valence": _noise(0.1, 0.9),
        "tempo": _noise(60, 180),
        "key": random.choice(
            ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
        ),
        "mode": random.choice(["major", "minor"]),
        "time_signature": random.choice(["3/4", "4/4", "5/4", "6/8"]),
    }


async def seed_database(settings: Settings | None = None) -> int:
    """Insert seed data into all tables. Returns total rows inserted."""
    if settings is None:
        settings = Settings(_env_file=".env")  # type: ignore[call-arg]

    total_rows = 0

    async with async_session_factory() as session:
        # ── 1. Clear existing data ──────────────────────────────────────────
        logger.info("Clearing existing data…")
        for table in [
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
            await session.execute(text(f"DELETE FROM {table}"))
        for mv in [
            "daily_listening",
            "artist_affinity",
            "hourly_patterns",
            "platform_usage",
        ]:
            await session.execute(text(f"REFRESH MATERIALIZED VIEW {mv} WITH NO DATA"))
        await session.commit()
        logger.info("Cleared all tables.")

        # ── 2. Insert artists ──────────────────────────────────────────────
        logger.info("Inserting %d artists…", len(ARTISTS_DATA))
        artist_ids: list[int] = []
        for uri, name in ARTISTS_DATA:
            result = await session.execute(
                text(
                    "INSERT INTO artists (spotify_uri, name) VALUES (:uri, :name) RETURNING id"
                ),
                {"uri": uri, "name": name},
            )
            artist_ids.append(result.scalar())
        total_rows += len(ARTISTS_DATA)
        logger.info("  artists: %d", len(ARTISTS_DATA))

        # ── 3. Insert albums ───────────────────────────────────────────────
        logger.info("Inserting albums and tracks…")
        album_map: dict[int, list[int]] = {}  # album_idx -> [track_ids]

        for album_idx, (artist_pos, album_name, tracks) in enumerate(ALBUMS_DATA):
            artist_id = artist_ids[artist_pos]
            result = await session.execute(
                text(
                    "INSERT INTO albums (spotify_uri, name) VALUES (:uri, :name) RETURNING id"
                ),
                {
                    "uri": f"spotify:album:seed-album-{album_idx:03d}",
                    "name": album_name,
                },
            )
            album_id = result.scalar()

            track_ids: list[int] = []
            for track_name, duration_ms in tracks:
                result = await session.execute(
                    text(
                        "INSERT INTO tracks (spotify_uri, name, artist_id, album_id, duration_ms) "
                        "VALUES (:uri, :name, :artist_id, :album_id, :duration_ms) RETURNING id"
                    ),
                    {
                        "uri": f"spotify:track:seed-{artist_pos:02d}-{album_idx:02d}-{len(track_ids):02d}",
                        "name": track_name,
                        "artist_id": artist_id,
                        "album_id": album_id,
                        "duration_ms": duration_ms,
                    },
                )
                track_ids.append(result.scalar())

            album_map[album_idx] = track_ids

        all_track_ids = [tid for ids in album_map.values() for tid in ids]
        total_rows += len(ALBUMS_DATA) + len(all_track_ids)
        logger.info("  albums: %d", len(ALBUMS_DATA))
        logger.info("  tracks: %d", len(all_track_ids))

        # ── 4. Insert track_features (12-dim audio features + pgvector) ────
        logger.info("Inserting track features…")
        feat_count = 0
        for track_id in all_track_ids:
            feat = _make_track_features(track_id)
            vec = np.array(
                [
                    feat["danceability"],
                    feat["energy"],
                    abs(feat["loudness"]) / 14.0,
                    feat["speechiness"],
                    feat["acousticness"],
                    feat["instrumentalness"],
                    feat["liveness"],
                    feat["valence"],
                    feat["tempo"] / 180.0,
                    0.5,
                    0.5,
                    0.5,
                ],
                dtype=np.float32,
            )
            vec_str = "[" + ",".join(f"{v:.6f}" for v in vec) + "]"
            # Use inline CAST literal to avoid asyncpg :param::type ambiguity
            await session.execute(
                text(
                    "INSERT INTO track_features "
                    "(track_id, danceability, energy, loudness, speechiness, acousticness, "
                    " instrumentalness, liveness, valence, tempo, key, mode, time_signature, feature_vector) "
                    "VALUES (:tid, :d, :e, :l, :sp, :a, :i, :li, :v, :t, :k, :m, :ts, "
                    f"'{vec_str}'::vector)"
                ),
                {
                    "tid": track_id,
                    "d": feat["danceability"],
                    "e": feat["energy"],
                    "l": feat["loudness"],
                    "sp": feat["speechiness"],
                    "a": feat["acousticness"],
                    "i": feat["instrumentalness"],
                    "li": feat["liveness"],
                    "v": feat["valence"],
                    "t": feat["tempo"],
                    "k": feat["key"],
                    "m": feat["mode"],
                    "ts": feat["time_signature"],
                },
            )
            feat_count += 1
        total_rows += feat_count
        logger.info("  track_features: %d", feat_count)

        # ── 5. Insert listening_history ─────────────────────────────────────
        # Generate ~300,000 plays spread across the last 365 days with realistic patterns.
        logger.info("Inserting listening history (~300,000 plays)…")
        anchor = date(2026, 7, 26)  # DATA_ANCHOR_DATE
        lh_count = 0
        BATCH_SIZE = 5000

        def _gen_listen_row(day_offset: int) -> dict:
            """Generate a single listening event."""
            day = anchor - timedelta(days=day_offset)
            hour = random.randint(0, 23)
            minute = random.randint(0, 59)
            ts = datetime(
                day.year, day.month, day.day, hour, minute, 0, tzinfo=timezone.utc
            )
            track_id = random.choice(all_track_ids)
            ms_played = random.randint(
                15000, min(420000, 300000 + random.randint(-50000, 50000))
            )
            skipped = ms_played < 30000
            return {
                "ts": ts,
                "platform": random.choice(PLATFORMS),
                "ms_played": ms_played,
                "conn_country": random.choices(
                    ["US", "US", "US", "GB", "CA", "AU", "DE", "SE", "BR", "JP"],
                    weights=[40, 30, 20, 5, 3, 3, 2, 2, 2, 1],
                )[0],
                "track_id": track_id,
                "reason_start": random.choice(REASON_START),
                "reason_end": random.choice(REASON_END),
                "shuffle": random.choices([True, False], weights=[30, 70])[0],
                "skipped": skipped,
                "offline": random.choices([True, False], weights=[5, 95])[0],
                "incognito_mode": random.choices([True, False], weights=[2, 98])[0],
                "data_source": random.choice(
                    ["import", "streaming", "import", "streaming"]
                ),
            }

        # Weighted distribution spanning 2014-01-01 to 2026-07-26 (~4588 days).
        # Recent-heavy but gives historical coverage:
        #   last 30d: 15% | 31-180d: 20% | 181-365d: 20%
        #   1-3y: 25% | 3-5y: 10% | 5-8y: 7% | 8-12.5y: 3%
        start_date = date(2014, 1, 1)
        total_days = (anchor - start_date).days
        target_count = 300000
        for _ in range(target_count):
            day_roll = random.random()
            if day_roll < 0.15:
                day_offset = random.randint(0, 30)  # last month
            elif day_roll < 0.35:
                day_offset = random.randint(31, 180)  # 1-6 months
            elif day_roll < 0.55:
                day_offset = random.randint(181, 365)  # 6-12 months
            elif day_roll < 0.80:
                day_offset = random.randint(366, 1095)  # 1-3 years
            elif day_roll < 0.90:
                day_offset = random.randint(1096, 1825)  # 3-5 years
            elif day_roll < 0.97:
                day_offset = random.randint(1826, 2920)  # 5-8 years
            else:
                day_offset = random.randint(2921, total_days)  # 8-12.5 years

            row = _gen_listen_row(day_offset)
            await session.execute(
                text(
                    "INSERT INTO listening_history "
                    "(ts, platform, ms_played, conn_country, track_id, "
                    " reason_start, reason_end, shuffle, skipped, offline, incognito_mode, data_source) "
                    "VALUES (:ts, :platform, :ms_played, :conn_country, :track_id, "
                    " :reason_start, :reason_end, :shuffle, :skipped, :offline, :incognito_mode, :data_source)"
                ),
                row,
            )
            lh_count += 1

            if lh_count % BATCH_SIZE == 0:
                await session.commit()
                logger.info("  ... %d listening events committed", lh_count)

        await session.commit()
        total_rows += lh_count
        logger.info("  listening_history: %d", lh_count)

        # ── 6. Insert semantic_vibe_vectors ─────────────────────────────────
        # NOTE: These are random vectors for development/testing only.
        # The production pipeline (VibeVectorService + EnrichmentPipeline)
        # generates real LLM-based vectors when run manually via CLI/API.
        # There is currently no automated scheduler to trigger vibration vector
        # generation — see src/spotify_ai/enrichment/vibe_vector_service.py.
        logger.info("Inserting semantic vibe vectors…")
        sv_count = 0
        for track_id in all_track_ids[:50]:  # First 50 tracks
            vec_128 = (
                "["
                + ",".join(f"{random.uniform(-1.0, 1.0):.6f}" for _ in range(128))
                + "]"
            )
            await session.execute(
                text(
                    "INSERT INTO semantic_vibe_vectors (track_id, semantic_vibe_vector) "
                    f"VALUES (:tid, '{vec_128}'::vector)"
                ),
                {"tid": track_id},
            )
            sv_count += 1
        total_rows += sv_count
        logger.info("  semantic_vibe_vectors: %d", sv_count)

        # ── 7. Refresh materialized views ─────────────────────────────────────
        logger.info("Refreshing materialized views…")

        for mv in [
            "daily_listening",
            "artist_affinity",
            "hourly_patterns",
            "platform_usage",
        ]:
            await session.execute(text(f"REFRESH MATERIALIZED VIEW {mv}"))
        await session.commit()

        cnt = (
            await session.execute(text("SELECT count(*) FROM daily_listening"))
        ).scalar() or 0
        total_rows += cnt
        logger.info("  daily_listening: %d", cnt)

        cnt = (
            await session.execute(text("SELECT count(*) FROM artist_affinity"))
        ).scalar() or 0
        total_rows += cnt
        logger.info("  artist_affinity: %d", cnt)

        cnt = (
            await session.execute(text("SELECT count(*) FROM hourly_patterns"))
        ).scalar() or 0
        total_rows += cnt
        logger.info("  hourly_patterns: %d", cnt)

        cnt = (
            await session.execute(text("SELECT count(*) FROM platform_usage"))
        ).scalar() or 0
        total_rows += cnt
        logger.info("  platform_usage: %d", cnt)

        # ── 8. Insert conversation_memory ───────────────────────────────────
        logger.info("Inserting conversation memory…")
        memories = [
            (
                "user-1",
                "preference",
                "User prefers pop and R&B music, especially Taylor Swift and SZA.",
            ),
            (
                "user-1",
                "observation",
                "User frequently listens to music in the evening (8-11 PM).",
            ),
            (
                "user-1",
                "behavioral_pattern",
                "User rarely skips Taylor Swift tracks (skip rate < 5%).",
            ),
            (
                "user-1",
                "preference",
                "User enjoys discovering new artists through recommendations.",
            ),
            (
                "user-1",
                "observation",
                "User listens primarily on Spotify (80% of plays).",
            ),
            (
                "user-1",
                "preference",
                "User prefers full albums over single tracks for new releases.",
            ),
            (
                "user-1",
                "behavioral_pattern",
                "User has the highest listening activity on weekends.",
            ),
            ("user-1", "preference", "User dislikes heavy metal and hard rock genres."),
            (
                "user-1",
                "observation",
                "User tends to replay favorite tracks 3-5 times in a session.",
            ),
            (
                "user-1",
                "preference",
                "User values lyrics-oriented music with strong storytelling.",
            ),
        ]
        for session_id, mem_type, mem_text in memories:
            mood = random.choice(
                ["happy", "excited", "neutral", "thoughtful", "energetic"]
            )
            sentiment = random.uniform(0.3, 0.95)
            vec_768 = (
                "[" + ",".join(f"{random.uniform(-1, 1):.6f}" for _ in range(768)) + "]"
            )
            await session.execute(
                text(
                    "INSERT INTO conversation_memory "
                    "(session_id, memory_type, memory_text, memory_vector, sentiment_score, mood_tag) "
                    f"VALUES (:sid, :typ, :txt, '{vec_768}'::vector, :sent, :mood)"
                ),
                {
                    "sid": session_id,
                    "typ": mem_type,
                    "txt": mem_text,
                    "sent": sentiment,
                    "mood": mood,
                },
            )
        total_rows += len(memories)
        logger.info("  conversation_memory: %d", len(memories))

        # ── 9. Insert cultural_references ──────────────────────────────────
        logger.info("Inserting cultural references…")
        refs = [
            (
                "Taylor Swift",
                "pitchfork",
                "https://pitchfork.com/artists/12345",
                "Taylor Swift's 'Midnights' breaks streaming records with 1.2B first-week streams.",
            ),
            (
                "Taylor Swift",
                "news_article",
                "https://example.com/swift-eras-tour",
                "Eras Tour becomes highest-grossing tour in history, surpassing $2B.",
            ),
            (
                "Billie Eilish",
                "pitchfork",
                "https://pitchfork.com/artists/23456",
                "Billie Eilish's 'Happier Than Ever' receives critical acclaim for its genre-bending production.",
            ),
            (
                "Drake",
                "trap_radio",
                "https://example.com/drake-scorpion",
                "Drake's 'Scorpion' breaks Apple Music single-day streaming record.",
            ),
            (
                "Bad Bunny",
                "pitchfork",
                "https://pitchfork.com/artists/34567",
                "Bad Bunny's 'Un Verano Sin Ti' named Album of the Year by multiple publications.",
            ),
            (
                "The Weeknd",
                "podcast",
                "https://example.com/weeknd-interview",
                "The Weeknd discusses the creative process behind 'After Hours' on The Joe Rogan Experience.",
            ),
            (
                "Beyoncé",
                "news_article",
                "https://example.com/beyonce-renaissance-tour",
                "Beyoncé's Renaissance World Tour becomes highest-grossing tour by a female artist.",
            ),
            (
                "SZA",
                "pitchfork",
                "https://pitchfork.com/artists/45678",
                "SZA's 'SOS' earns Grammy nominations including Album of the Year.",
            ),
            (
                "Kendrick Lamar",
                "news_article",
                "https://example.com/kendrick-pulitzer",
                "Kendrick Lamar wins Pulitzer Prize for Music for 'DAMN.', first non-classical/jazz artist.",
            ),
            (
                "Olivia Rodrigo",
                "podcast",
                "https://example.com/olivia-interview",
                "Olivia Rodrigo discusses songwriting process and 'SOUR' success on NPR.",
            ),
            (
                "Morgan Wallen",
                "trap_radio",
                "https://example.com/wallen-country",
                "Morgan Wallen dominates country charts with 40-week run at #1.",
            ),
            (
                "Dolly Parton",
                "news_article",
                "https://example.com/dolly-rockstar",
                "Dolly Parton's first rock album 'Rockstar' debuts at #1 with all-star collaborations.",
            ),
        ]
        for artist_name, source_type, source_url, ref_text in refs:
            await session.execute(
                text(
                    "INSERT INTO cultural_references "
                    "(artist_name, source_type, source_url, reference_text, active) "
                    "VALUES (:artist, :src, :url, :txt, true)"
                ),
                {
                    "artist": artist_name,
                    "src": source_type,
                    "url": source_url,
                    "txt": ref_text,
                },
            )
        total_rows += len(refs)
        logger.info("  cultural_references: %d", len(refs))

        # ── 10. Insert enrichment_jobs ──────────────────────────────────────
        logger.info("Inserting enrichment jobs…")
        jobs = [
            ("all", "completed", 500, None),
            ("lyrics", "completed", 200, None),
            ("cultural", "completed", 300, None),
            ("vibe", "completed", 250, None),
            ("stats", "completed", 500, None),
            ("all", "failed", 100, "Genius API rate limit exceeded"),
        ]
        for mode, status, limit_tracks, error in jobs:
            jid = str(uuid.uuid4())
            started = datetime(
                random.randint(2014, 2026),
                random.randint(1, 12),
                random.randint(1, 28),
                tzinfo=timezone.utc,
            )
            completed = started + timedelta(minutes=random.randint(2, 30))
            await session.execute(
                text(
                    "INSERT INTO enrichment_jobs "
                    "(job_id, status, mode, limit_tracks, started_at, completed_at, error) "
                    "VALUES (:jid, :status, :mode, :limit, :started, :completed, :err)"
                ),
                {
                    "jid": jid,
                    "status": status,
                    "mode": mode,
                    "limit": limit_tracks,
                    "started": started,
                    "completed": completed if status == "completed" else None,
                    "err": error,
                },
            )
        total_rows += len(jobs)
        logger.info("  enrichment_jobs: %d", len(jobs))

        await session.commit()
        logger.info("")
        logger.info("✅ Seed data complete! Total rows: %d", total_rows)

    return total_rows


if __name__ == "__main__":
    total = asyncio.run(seed_database())
    print(f"Seeded {total} rows across all tables.")
