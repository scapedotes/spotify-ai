"""CLI subcommand for the enrichment pipeline.

Usage::

    spotify-ai enrich --mode all --limit 100
    spotify-ai enrich --mode lyrics --limit 10
    spotify-ai enrich --dry-run --mode cultural --limit 50
"""

import argparse
import asyncio
import logging
import time
from typing import Any

from spotify_ai.db.session import async_session_factory
from spotify_ai.enrichment.pipeline import EnrichmentPipeline, EnrichmentResult

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


def build_enrich_parser() -> argparse.ArgumentParser:
    """Build the ``enrich`` subcommand parser."""
    parser = argparse.ArgumentParser(
        prog="spotify-ai enrich",
        description="Run the API enrichment pipeline",
    )
    parser.add_argument(
        "stage",
        nargs="?",
        choices=["all", "lyrics", "cultural", "vibe", "stats", "scraper", "audio"],
        default=None,
        help="Which enrichment stage/mode to run (e.g., spotify-ai enrich audio)",
    )
    parser.add_argument(
        "--mode",
        choices=["all", "lyrics", "cultural", "vibe", "stats", "scraper", "audio"],
        default="all",
        help="Which enrichment to run (default: all)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=100,
        help="Max tracks to process (default: 100)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print pending tracks without processing",
    )
    return parser


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------


def handle_enrich(args: argparse.Namespace) -> None:
    """Run the enrichment pipeline synchronously in an event loop."""
    asyncio.run(_handle_enrich_async(args))


async def _handle_enrich_async(args: argparse.Namespace) -> None:
    """Async implementation of handle_enrich."""
    pipeline = EnrichmentPipeline()
    mode = args.stage if getattr(args, "stage", None) is not None else args.mode

    async with async_session_factory() as session:
        if args.dry_run:
            await _show_pending(session, mode, args.limit)
            return

        t0 = time.time()
        result = await pipeline.run_all(
            session=session,
            mode=mode,
            limit=args.limit,
        )
        elapsed = time.time() - t0

        _print_result(result, elapsed)


async def _show_pending(session: Any, mode: str, limit: int) -> None:
    """Print pending tracks without enriching them."""
    from spotify_ai.db.queries import (
        get_tracks_needing_enrichment,
        get_tracks_needing_vibe_vectors,
    )

    if mode == "stats":
        from spotify_ai.db.queries import get_tracks_needing_stats

        query = get_tracks_needing_stats(limit=limit)
        rows_result = await session.execute(query)
        rows = rows_result.fetchall()
        if not rows:
            print("No tracks need stats backfill.")
            return
        print(f"Tracks needing stats backfill (limit={limit}):")
        print(f"  {'ID':>5}  {'Track':<40}  {'Artist':<30}")
        print(f"  {'-' * 5}  {'-' * 40}  {'-' * 30}")
        for row in rows:
            r = row._asdict()
            print(f"  {r['id']:>5}  {r['track_name']:<40}  {r['artist_name']:<30}")
        print(f"\nTotal: {len(rows)} tracks")
        return

    if mode == "scraper":
        from spotify_ai.config.settings import Settings

        s = Settings()
        print("External Cultural Reference Scrapers (dry-run):")
        print(f"  Pitchfork feed URL: {s.scraper_pitchfork_feed_url or '(not set)'}")
        print(f"  Podcast feed URLs:  {s.scraper_podcast_feed_urls or '(not set)'}")
        print(f"  Trap radio URL:     {s.scraper_trap_radio_url or '(not set)'}")
        print(f"  Days lookback:      {s.scraper_days_lookback}")
        feeds_configured = sum(
            1 for u in [s.scraper_pitchfork_feed_url, s.scraper_trap_radio_url] if u
        ) + (1 if s.scraper_podcast_feed_urls else 0)
        print(f"\n  Configured scrapers: {feeds_configured}/3")
        return

    if mode == "vibe":
        query = get_tracks_needing_vibe_vectors(limit=limit)
        rows_result = await session.execute(query)
        rows = rows_result.fetchall()
        if not rows:
            print("No tracks need vibe vectors.")
            return
        print(f"Tracks needing vibe vectors (limit={limit}):")
        print(f"  {'ID':>5}  {'Track':<40}  {'Artist':<30}")
        print(f"  {'-' * 5}  {'-' * 40}  {'-' * 30}")
        for row in rows:
            r = row._asdict()
            print(f"  {r['id']:>5}  {r['track_name']:<40}  {r['artist_name']:<30}")
        print(f"\nTotal: {len(rows)} tracks")
        return

    if mode == "audio":
        from spotify_ai.db.queries import get_tracks_needing_audio_features

        query = get_tracks_needing_audio_features(limit=limit)
        rows_result = await session.execute(query)
        rows = rows_result.fetchall()
        if not rows:
            print("No tracks need audio features.")
            return
        print(f"Tracks needing audio features (limit={limit}):")
        print(f"  {'ID':>5}  {'Track':<40}  {'Artist':<30}")
        print(f"  {'-' * 5}  {'-' * 40}  {'-' * 30}")
        for row in rows:
            r = row._asdict()
            print(f"  {r['id']:>5}  {r['track_name']:<40}  {r['artist_name']:<30}")
        print(f"\nTotal: {len(rows)} tracks")
        return

    query = get_tracks_needing_enrichment(limit=limit, mode=mode)
    rows_result = await session.execute(query)
    rows = rows_result.fetchall()

    if not rows:
        print("No tracks need enrichment.")
        return

    print(f"Tracks needing enrichment ({mode} mode, limit={limit}):")
    print(
        f"  {'ID':>5}  {'Track':<40}  {'Artist':<30}  {'Needs Lyrics':<15}  {'Needs Cultural':<15}"
    )
    print(f"  {'-' * 5}  {'-' * 40}  {'-' * 30}  {'-' * 15}  {'-' * 15}")
    for row in rows:
        r = row._asdict()
        needs_lyrics = "yes" if r["lyrical_sentiment_score"] is None else ""
        needs_cultural = "yes" if r["cultural_relevance_tags"] is None else ""
        print(
            f"  {r['id']:>5}  {r['track_name']:<40}  {r['artist_name']:<30}  {needs_lyrics:<15}  {needs_cultural:<15}"
        )
    print(f"\nTotal: {len(rows)} tracks")


def _print_result(result: EnrichmentResult, elapsed: float) -> None:
    """Print a summary of the enrichment run."""
    print(f"\nEnrichment complete ({elapsed:.1f}s)")
    print(f"  Tracks processed:              {result.tracks_processed}")
    print(f"  Lyrics enriched:               {result.lyrics_enriched}")
    print(f"  Cultural enriched:             {result.cultural_enriched}")
    print(f"  Vibe vectors created:          {result.vibe_enriched}")
    print(f"  Audio features enriched:       {result.audio_enriched}")
    print(f"  Track stats updated:           {result.tracks_stats_updated}")
    print(f"  Scraper refs stored:           {result.scraper_references_stored}")
    print(f"  Scraper errors:                {result.scraper_errors}")
    print(f"  Errors:                        {result.errors}")

    if result.details:
        print("\n  Lyrics / Cultural Details:")
        for d in result.details:
            updates = ", ".join(d.get("updates", []))
            print(f"    {d['track_name']} by {d['artist_name']}: {updates}")

    if result.tracks_vibe_details:
        print("\n  Vibe Vector Details:")
        for d in result.tracks_vibe_details:
            print(f"    {d['track_name']} by {d['artist_name']}")

    if result.tracks_audio_details:
        print("\n  Audio Feature Details:")
        for d in result.tracks_audio_details:
            print(f"    {d['track_name']} by {d['artist_name']}")

    if result.scraper_details:
        print("\n  External Scraper References:")
        for d in result.scraper_details:
            print(
                f"    {d['artist_name']} ({d['source_type']}) — "
                f"{d.get('reference_text', '')[:80]}"
            )
