#!/usr/bin/env python3
"""Idempotent, play-count-prioritized missing-data backfill and hygiene CLI.

Read-only (``--dry-run``) by default. Pass ``--apply`` to execute database
updates. All database access flows through ``spotify_ai.db.session``.

Supported steps (select individually or pass ``--all``):
    --playlist-durations   Recompute ``user_playlists.total_duration_ms`` from
                           ``playlist_tracks`` joined to ``tracks.duration_ms``.
    --skip-ratios          Recompute ``tracks.historical_skip_ratio`` from
                           ``listening_history``.
    --merge-artist-genres  Merge ``genre.artist_genre_source`` into empty
                           ``artists.genres`` JSONB arrays.
    --memory-vectors       Backfill missing ``conversation_memory.memory_vector``
                           rows via ``EmbeddingService`` (bounded by ``--limit``)
                           and report unsynced ``lifecycle.hindsight_sync_state``.
    --purge-fixtures       Purge synthetic ``data_source = 'fixture'`` rows from
                           ``listening_history``.
    --vibe-vectors         Report (and optionally embed with ``--apply``) top-played
                           tracks missing ``semantic_vibe_vectors``, ordered by
                           play count DESC (bounded by ``--limit``).

Usage:
    uv run python scripts/backfill_missing_data.py --all --dry-run
    uv run python scripts/backfill_missing_data.py --all --dry-run --json
    uv run python scripts/backfill_missing_data.py --playlist-durations --skip-ratios --apply
"""

import argparse
import asyncio
from collections.abc import Sequence
from dataclasses import asdict, dataclass
import json
import logging
import sys
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.ai.embedding import EmbeddingService
from spotify_ai.db.models import ConversationMemory
from spotify_ai.db.session import async_session_factory

logger = logging.getLogger(__name__)

# ── SQL statements (pure SQL, zero external API cost) ─────────────────────────

COUNT_PLAYLIST_DURATIONS_SQL = text(
    """
    SELECT COUNT(*) AS candidates
    FROM user_playlists p
    WHERE (p.total_duration_ms IS NULL OR p.total_duration_ms <= 0)
      AND EXISTS (
          SELECT 1
          FROM playlist_tracks pt
          JOIN tracks t ON t.id = pt.track_id
          WHERE pt.playlist_id = p.id
            AND t.duration_ms IS NOT NULL
            AND t.duration_ms > 0
      )
    """
)

UPDATE_PLAYLIST_DURATIONS_SQL = text(
    """
    UPDATE user_playlists p
    SET total_duration_ms = agg.total_ms
    FROM (
        SELECT pt.playlist_id, COALESCE(SUM(t.duration_ms), 0)::bigint AS total_ms
        FROM playlist_tracks pt
        JOIN tracks t ON t.id = pt.track_id
        WHERE t.duration_ms IS NOT NULL AND t.duration_ms > 0
        GROUP BY pt.playlist_id
    ) agg
    WHERE p.id = agg.playlist_id
      AND agg.total_ms > 0
      AND (p.total_duration_ms IS NULL OR p.total_duration_ms <= 0)
    """
)

COUNT_SKIP_RATIOS_SQL = text(
    """
    SELECT COUNT(*) AS candidates
    FROM tracks t
    WHERE t.historical_skip_ratio IS NULL
      AND EXISTS (
          SELECT 1 FROM listening_history lh WHERE lh.track_id = t.id
      )
    """
)

UPDATE_SKIP_RATIOS_SQL = text(
    """
    UPDATE tracks t
    SET historical_skip_ratio = stats.ratio
    FROM (
        SELECT
            track_id,
            COUNT(*) FILTER (WHERE skipped)::float8 / NULLIF(COUNT(*), 0)::float8 AS ratio
        FROM listening_history
        WHERE track_id IS NOT NULL
        GROUP BY track_id
    ) stats
    WHERE t.id = stats.track_id
      AND stats.ratio IS NOT NULL
      AND t.historical_skip_ratio IS NULL
    """
)

COUNT_MERGEABLE_ARTIST_GENRES_SQL = text(
    """
    SELECT COUNT(DISTINCT a.id) AS candidates
    FROM artists a
    JOIN genre.artist_genre_source gs ON gs.artist_id = a.id
    WHERE a.genres IS NULL
       OR jsonb_typeof(a.genres) != 'array'
       OR jsonb_array_length(a.genres) = 0
    """
)

UPDATE_MERGE_ARTIST_GENRES_SQL = text(
    """
    UPDATE artists a
    SET genres = merged.genre_list
    FROM (
        SELECT
            artist_id,
            jsonb_agg(DISTINCT gs.genre ORDER BY gs.genre) AS genre_list
        FROM genre.artist_genre_source gs
        WHERE gs.genre IS NOT NULL AND BTRIM(gs.genre) != ''
        GROUP BY artist_id
    ) merged
    WHERE a.id = merged.artist_id
      AND (
          a.genres IS NULL
          OR jsonb_typeof(a.genres) != 'array'
          OR jsonb_array_length(a.genres) = 0
      )
    """
)

COUNT_MISSING_MEMORY_VECTORS_SQL = text(
    """
    SELECT COUNT(*) AS candidates
    FROM conversation_memory
    WHERE memory_vector IS NULL
    """
)

COUNT_UNSYNCED_HINDSIGHT_SQL = text(
    """
    SELECT COUNT(*) AS unsynced
    FROM lifecycle.hindsight_sync_state
    WHERE sync_status != 'synced'
    """
)

COUNT_FIXTURE_PLAYS_SQL = text(
    """
    SELECT COUNT(*) AS candidates
    FROM listening_history
    WHERE data_source = 'fixture'
    """
)

DELETE_FIXTURE_PLAYS_SQL = text(
    """
    DELETE FROM listening_history
    WHERE data_source = 'fixture'
    """
)

COUNT_MISSING_VIBE_VECTORS_SQL = text(
    """
    SELECT COUNT(DISTINCT lh.track_id) AS candidates
    FROM listening_history lh
    LEFT JOIN semantic_vibe_vectors sv ON sv.track_id = lh.track_id
    WHERE lh.track_id IS NOT NULL
      AND (sv.track_id IS NULL OR sv.semantic_vibe_vector IS NULL)
    """
)

TOP_MISSING_VIBE_TRACKS_SQL = text(
    """
    SELECT
        t.id AS track_id,
        t.name AS track_name,
        COALESCE(a.name, '') AS artist_name,
        COUNT(lh.id) AS play_count
    FROM listening_history lh
    JOIN tracks t ON t.id = lh.track_id
    LEFT JOIN artists a ON a.id = t.artist_id
    LEFT JOIN semantic_vibe_vectors sv ON sv.track_id = t.id
    WHERE sv.track_id IS NULL OR sv.semantic_vibe_vector IS NULL
    GROUP BY t.id, t.name, a.name
    ORDER BY play_count DESC, t.id ASC
    LIMIT :limit
    """
)


@dataclass(frozen=True)
class BackfillStepResult:
    """Outcome summary for one idempotent backfill step."""

    step: str
    dry_run: bool
    candidate_count: int
    updated_count: int
    skipped_reason: str | None = None
    details: dict[str, Any] | None = None


async def _scalar_int(
    session: AsyncSession, stmt: Any, params: dict[str, Any] | None = None
) -> int:
    result = await session.execute(stmt, params or {})
    val = result.scalar()
    return int(val or 0)


async def backfill_playlist_durations(
    session: AsyncSession, *, dry_run: bool = True
) -> BackfillStepResult:
    """Recompute ``user_playlists.total_duration_ms`` from ``playlist_tracks``."""
    candidates = await _scalar_int(session, COUNT_PLAYLIST_DURATIONS_SQL)
    if dry_run or candidates == 0:
        return BackfillStepResult(
            step="playlist_durations",
            dry_run=dry_run,
            candidate_count=candidates,
            updated_count=0,
        )
    res = await session.execute(UPDATE_PLAYLIST_DURATIONS_SQL)
    await session.commit()
    return BackfillStepResult(
        step="playlist_durations",
        dry_run=False,
        candidate_count=candidates,
        updated_count=max(0, int(res.rowcount or 0)),
    )


async def backfill_skip_ratios(
    session: AsyncSession, *, dry_run: bool = True
) -> BackfillStepResult:
    """Recompute ``tracks.historical_skip_ratio`` from ``listening_history``."""
    candidates = await _scalar_int(session, COUNT_SKIP_RATIOS_SQL)
    if dry_run or candidates == 0:
        return BackfillStepResult(
            step="skip_ratios",
            dry_run=dry_run,
            candidate_count=candidates,
            updated_count=0,
        )
    res = await session.execute(UPDATE_SKIP_RATIOS_SQL)
    await session.commit()
    return BackfillStepResult(
        step="skip_ratios",
        dry_run=False,
        candidate_count=candidates,
        updated_count=max(0, int(res.rowcount or 0)),
    )


async def merge_artist_genres(
    session: AsyncSession, *, dry_run: bool = True
) -> BackfillStepResult:
    """Merge ``genre.artist_genre_source`` into empty ``artists.genres`` rows."""
    candidates = await _scalar_int(session, COUNT_MERGEABLE_ARTIST_GENRES_SQL)
    if dry_run or candidates == 0:
        return BackfillStepResult(
            step="merge_artist_genres",
            dry_run=dry_run,
            candidate_count=candidates,
            updated_count=0,
        )
    res = await session.execute(UPDATE_MERGE_ARTIST_GENRES_SQL)
    await session.commit()
    return BackfillStepResult(
        step="merge_artist_genres",
        dry_run=False,
        candidate_count=candidates,
        updated_count=max(0, int(res.rowcount or 0)),
    )


async def backfill_memory_vectors(
    session: AsyncSession,
    *,
    dry_run: bool = True,
    limit: int = 200,
    embedder: EmbeddingService | None = None,
) -> BackfillStepResult:
    """Backfill missing ``conversation_memory.memory_vector`` and count Hindsight drift."""
    candidates = await _scalar_int(session, COUNT_MISSING_MEMORY_VECTORS_SQL)
    unsynced_hindsight = 0
    try:
        unsynced_hindsight = await _scalar_int(session, COUNT_UNSYNCED_HINDSIGHT_SQL)
    except Exception:  # noqa: BLE001 — optional lifecycle schema
        unsynced_hindsight = 0

    details: dict[str, Any] = {"unsynced_hindsight_rows": unsynced_hindsight}
    if dry_run or candidates == 0:
        return BackfillStepResult(
            step="memory_vectors",
            dry_run=dry_run,
            candidate_count=candidates,
            updated_count=0,
            details=details,
        )

    service = embedder or EmbeddingService()
    stmt = (
        select(ConversationMemory.id, ConversationMemory.memory_text)
        .where(ConversationMemory.memory_vector.is_(None))
        .limit(max(1, limit))
    )
    rows = (await session.execute(stmt)).all()
    updated = 0
    failed = 0
    for mem_id, memory_text in rows:
        try:
            vector = await service.embed_text(str(memory_text or ""))
        except Exception:  # noqa: BLE001 — continue on individual failure
            logger.exception("Embedding failed for conversation_memory id=%s", mem_id)
            failed += 1
            continue
        await session.execute(
            update(ConversationMemory)
            .where(ConversationMemory.id == mem_id)
            .values(memory_vector=vector)
        )
        updated += 1
    await session.commit()
    details["failed"] = failed
    return BackfillStepResult(
        step="memory_vectors",
        dry_run=False,
        candidate_count=candidates,
        updated_count=updated,
        details=details,
    )


async def purge_fixture_rows(
    session: AsyncSession, *, dry_run: bool = True
) -> BackfillStepResult:
    """Remove synthetic ``data_source = 'fixture'`` rows from ``listening_history``."""
    candidates = await _scalar_int(session, COUNT_FIXTURE_PLAYS_SQL)
    if dry_run or candidates == 0:
        return BackfillStepResult(
            step="purge_fixtures",
            dry_run=dry_run,
            candidate_count=candidates,
            updated_count=0,
        )
    res = await session.execute(DELETE_FIXTURE_PLAYS_SQL)
    await session.commit()
    return BackfillStepResult(
        step="purge_fixtures",
        dry_run=False,
        candidate_count=candidates,
        updated_count=max(0, int(res.rowcount or 0)),
    )


async def plan_vibe_vectors_backfill(
    session: AsyncSession, *, dry_run: bool = True, limit: int = 100
) -> BackfillStepResult:
    """Identify top-played tracks missing ``semantic_vibe_vectors`` ordered by play count DESC."""
    candidates = await _scalar_int(session, COUNT_MISSING_VIBE_VECTORS_SQL)
    rows = (
        await session.execute(TOP_MISSING_VIBE_TRACKS_SQL, {"limit": max(1, limit)})
    ).all()
    top_preview = [
        {
            "track_id": row[0],
            "track_name": row[1],
            "artist_name": row[2],
            "play_count": int(row[3] or 0),
        }
        for row in rows[:10]
    ]
    return BackfillStepResult(
        step="vibe_vectors",
        dry_run=dry_run,
        candidate_count=candidates,
        updated_count=0,
        skipped_reason=(
            None
            if dry_run
            else "Run EnrichmentPipeline(mode='vibe') or scheduled vibe job to compute 128d embeddings for the prioritized track IDs."
        ),
        details={
            "batch_limit": max(1, limit),
            "prioritized_count": len(rows),
            "top_candidates": top_preview,
        },
    )


async def run_backfill(
    session: AsyncSession,
    *,
    steps: Sequence[str],
    dry_run: bool = True,
    limit: int = 200,
) -> list[BackfillStepResult]:
    """Execute the requested backfill steps in deterministic order."""
    results: list[BackfillStepResult] = []
    step_set = set(steps)
    if "playlist_durations" in step_set:
        results.append(await backfill_playlist_durations(session, dry_run=dry_run))
    if "skip_ratios" in step_set:
        results.append(await backfill_skip_ratios(session, dry_run=dry_run))
    if "merge_artist_genres" in step_set:
        results.append(await merge_artist_genres(session, dry_run=dry_run))
    if "memory_vectors" in step_set:
        results.append(
            await backfill_memory_vectors(session, dry_run=dry_run, limit=limit)
        )
    if "purge_fixtures" in step_set:
        results.append(await purge_fixture_rows(session, dry_run=dry_run))
    if "vibe_vectors" in step_set:
        results.append(
            await plan_vibe_vectors_backfill(session, dry_run=dry_run, limit=limit)
        )
    return results


ALL_STEPS: tuple[str, ...] = (
    "playlist_durations",
    "skip_ratios",
    "merge_artist_genres",
    "memory_vectors",
    "purge_fixtures",
    "vibe_vectors",
)


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser for ``backfill_missing_data.py``."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--all",
        action="store_true",
        help="Run all backfill and hygiene steps.",
    )
    parser.add_argument("--playlist-durations", action="store_true")
    parser.add_argument("--skip-ratios", action="store_true")
    parser.add_argument("--merge-artist-genres", action="store_true")
    parser.add_argument("--memory-vectors", action="store_true")
    parser.add_argument("--purge-fixtures", action="store_true")
    parser.add_argument("--vibe-vectors", action="store_true")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Persist updates to PostgreSQL (default is read-only --dry-run).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Explicitly run in read-only preview mode (the default).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=200,
        help="Batch limit for vector backfill steps (default: 200).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Print structured JSON output.",
    )
    return parser


def resolve_steps(args: argparse.Namespace) -> list[str]:
    """Resolve the ordered list of selected backfill steps from CLI flags."""
    if args.all:
        return list(ALL_STEPS)
    selected: list[str] = []
    for step in ALL_STEPS:
        if getattr(args, step, False):
            selected.append(step)
    return selected or list(ALL_STEPS)


def format_report(results: Sequence[BackfillStepResult], *, as_json: bool) -> str:
    """Format backfill step results as JSON or a compact human-readable table."""
    if as_json:
        return json.dumps([asdict(r) for r in results], indent=2)
    lines = ["STEP                  MODE      CANDIDATES  UPDATED  NOTE"]
    for item in results:
        mode = "dry-run" if item.dry_run else "apply"
        note = item.skipped_reason or ""
        lines.append(
            f"{item.step:<21} {mode:<9} {item.candidate_count:>10}  {item.updated_count:>7}  {note}"
        )
    return "\n".join(lines)


async def _run_cli(args: argparse.Namespace) -> int:
    dry_run = True if args.dry_run or not args.apply else False
    steps = resolve_steps(args)
    async with async_session_factory() as session:
        results = await run_backfill(
            session, steps=steps, dry_run=dry_run, limit=max(1, args.limit)
        )
    print(format_report(results, as_json=args.as_json))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point."""
    parser = build_parser()
    args = parser.parse_args(argv)
    return asyncio.run(_run_cli(args))


if __name__ == "__main__":
    sys.exit(main())
