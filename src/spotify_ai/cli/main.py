"""CLI entry point for the Spotify AI platform.

Subcommands:

  analytics top-artists  Show top artists for a period
  analytics top-tracks   Show top tracks for a period
  analytics stats        Aggregate listening statistics
  analytics genres       Top genres for a period
  cloud export           Export listening history and analytics to S3
  cloud list             List S3 exports
  query                  Natural-language question about listening history
  recommend              Hybrid (pgvector + LLM) track recommendations
  data import            Import streaming history JSON file
  data info              Show data range and row count from listening_history
"""

import argparse
import asyncio
import json
import sys
import time
from typing import Any

# ---------------------------------------------------------------------------
# Lazy service imports - the CLI can show help even if analytics/ai modules
# are not yet installed.  The import is deferred until the user actually
# invokes the corresponding subcommand.
# ---------------------------------------------------------------------------


async def _run_analytics(coro: Any) -> Any:
    """Create a session, run the coroutine, and return the result."""
    from spotify_ai.analytics import AnalyticsService
    from spotify_ai.config import Settings
    from spotify_ai.db.session import async_session_factory

    _settings = Settings()
    async with async_session_factory() as session:
        svc = AnalyticsService(
            session, data_anchor_date=_settings.effective_data_anchor_date()
        )
        return await coro(svc)


def _nl_engine() -> Any:
    """Return a NaturalLanguageQueryEngine instance (lazy import)."""
    from spotify_ai.ai import NaturalLanguageQueryEngine

    return NaturalLanguageQueryEngine()


def _recommender() -> Any:
    """Return a HybridRecommender instance (lazy import)."""
    from spotify_ai.ai import HybridRecommender

    return HybridRecommender()


def _enrich_parser() -> Any:
    """Return an enrich subcommand parser instance (lazy import)."""
    from spotify_ai.enrichment.cli import build_enrich_parser

    return build_enrich_parser()


def _enrich_handler() -> Any:
    """Return the enrich handler function (lazy import)."""
    from spotify_ai.enrichment.cli import handle_enrich

    return handle_enrich


def _cloud_client() -> Any:
    """Return a CloudStorageFacade instance configured from env vars (lazy import)."""
    from spotify_ai.cloud import CloudStorageFacade

    return CloudStorageFacade()


# ---------------------------------------------------------------------------
# Argument parser
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    """Construct the argument parser with all subcommands."""
    parser = argparse.ArgumentParser(
        prog="spotify-ai",
        description="AI-powered Spotify analytics platform",
    )
    sub = parser.add_subparsers(dest="command", required=False)

    # -- analytics --
    a = sub.add_parser("analytics", help="Listening analytics")
    a_sub = a.add_subparsers(dest="subcommand", required=True)

    p = a_sub.add_parser("top-artists", help="Show most-listened artists")
    p.add_argument("--period", type=int, choices=(7, 30, 90), default=30)
    p.add_argument("--limit", type=int, default=20)

    p = a_sub.add_parser("top-tracks", help="Show most-listened tracks")
    p.add_argument("--period", type=int, choices=(7, 30, 90), default=30)
    p.add_argument("--limit", type=int, default=20)

    p = a_sub.add_parser("stats", help="Aggregate listening statistics")
    p.add_argument("--from", dest="from_date", help="Start date (YYYY-MM-DD)")
    p.add_argument("--to", dest="to_date", help="End date (YYYY-MM-DD)")

    p = a_sub.add_parser("genres", help="Top genres by listening time")
    p.add_argument("--period", type=int, choices=(7, 30, 90), default=30)

    # -- query --
    q = sub.add_parser("query", help="Ask a natural-language question")
    q.add_argument("question", help="Natural-language question")
    q.add_argument("--show-sql", action="store_true", help="Print generated SQL")

    # -- recommend --
    r = sub.add_parser("recommend", help="Hybrid track recommendations")
    r.add_argument("--track-uri", required=True, help="Spotify track URI")
    r.add_argument("--limit", type=int, default=10, help="Number of recommendations")

    # -- cloud --
    c = sub.add_parser("cloud", help="S3 export and backup")
    c_sub = c.add_subparsers(dest="subcommand", required=True)

    c_export = c_sub.add_parser(
        "export", help="Export listening history and analytics to cloud storage"
    )
    c_export.add_argument(
        "--signed-url-ttl",
        type=int,
        default=15,
        help="Minutes the printed download URL stays valid (default 15)",
    )
    c_sub.add_parser("list", help="List cloud storage exports")

    # -- data --
    d = sub.add_parser("data", help="Import and inspect streaming data")
    d_sub = d.add_subparsers(dest="subcommand", required=True)

    p = d_sub.add_parser("import", help="Import a streaming history JSON file")
    p.add_argument(
        "file_path", help="Path to StreamingHistory_*.json or endsong_*.json"
    )
    p.add_argument(
        "--dry-run", action="store_true", help="Validate without writing to DB"
    )

    p = d_sub.add_parser(
        "info", help="Show data range and row count from listening_history"
    )

    p = d_sub.add_parser("sync", help="Trigger live Spotify play history sync")
    p.add_argument("--limit", type=int, default=50, help="Max recent plays to fetch")

    # -- sync-playlists --
    sp = sub.add_parser(
        "sync-playlists", help="Auto-sync AI dynamic playlists to Spotify"
    )
    sp.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulate playlist creation without modifying Spotify account",
    )
    sp.add_argument(
        "--vibe",
        type=str,
        default="Daily AI Vibe - Curated Discoveries",
        help="Target vibe or memory theme for playlist curation",
    )

    # -- enrich --
    sub.add_parser(
        "enrich",
        parents=[_enrich_parser()],
        add_help=False,
        help="API enrichment pipeline",
    )

    # -- job -- one learning job, headless, for Cloud Run Jobs + Cloud Scheduler
    j = sub.add_parser(
        "job",
        help="Run one background learning job and exit (used by Cloud Run Jobs)",
    )
    j.add_argument(
        "name",
        choices=[
            "ingest",
            "enrich",
            "taste",
            "snapshots",
            "vibe-backfill",
            "digest",
            "discover",
            "drift-notify",
            "cost",
            "memory-rebuild",
            "memory-synthesis",
            "archive",
        ],
        help="Which learning job to run once",
    )

    # -- second-genres -- the second genre source for played-but-genreless
    # artists, with a provenance row per genre (roadmap F-13 / KI-011)
    sg = sub.add_parser(
        "second-genres",
        help="Ask a second genre source about played artists Spotify gave no "
        "genres for (F-13), and report where every genre came from",
    )
    sg.add_argument(
        "--source",
        default=None,
        choices=["off", "musicbrainz", "lastfm", "discogs"],
        help="Override SECOND_GENRE_SOURCE for this run",
    )
    sg.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Max artists this run (0 = the whole queue)",
    )
    sg.add_argument(
        "--min-plays",
        type=int,
        default=None,
        help="Only artists with at least this many plays (default: SECOND_GENRE_MIN_PLAYS)",
    )
    sg.add_argument(
        "--status",
        action="store_true",
        help="Report the source, the queue and the provenance coverage; call nothing",
    )
    sg.add_argument(
        "--backfill-provenance",
        action="store_true",
        help="Label every already-stored genre 'spotify' and print the coverage",
    )
    sg.add_argument("--json", action="store_true", help="Print the result as JSON")

    # -- pool-plan -- the derived connection pool, stated (roadmap I-6)
    pp = sub.add_parser(
        "pool-plan",
        help="Print the connection-pool sizing derived from Cloud Run's maxScale "
        "and the database's max_connections",
    )
    pp.add_argument("--json", action="store_true", help="Print the numbers as JSON")

    # -- cost -- the month's number, the alerts and the spend brake (H-8)
    c = sub.add_parser(
        "cost",
        help="Show the month's cost, fire the budget alerts, report the brake (H-8)",
    )
    c.add_argument(
        "--check",
        action="store_true",
        help="Compare the month's spend to the budget and fire the alerts it has crossed",
    )
    c.add_argument(
        "--dry-run",
        action="store_true",
        help="With --check: say what would fire without recording it",
    )
    c.add_argument(
        "--force",
        action="store_true",
        help="With --check: re-fire thresholds already recorded this month",
    )
    c.add_argument(
        "--budget",
        type=float,
        default=None,
        help="Monthly budget in USD (default: MONTHLY_BUDGET_USD, else 50)",
    )
    c.add_argument("--json", action="store_true", help="Print the report as JSON")

    ms = sub.add_parser(
        "memory-sweep",
        help="Retire the memories decay has made stale and low-value (F-10)",
    )
    # The limit's default is the sweep's own constant, read in the handler: this
    # module keeps every ai/ import lazy so `--help` works without them, and the
    # number therefore has one home instead of one here and one there.
    ms.add_argument(
        "--limit",
        type=int,
        default=None,
        help="How many memories one pass reads (default: the sweep's own bounded limit)",
    )
    ms.add_argument(
        "--dry-run",
        action="store_true",
        help="Say what would be retired without retiring it",
    )

    mute = sub.add_parser("drift-mute", help="Mute or unmute drift notifications")
    mute.add_argument("state", choices=("on", "off", "status"))

    return parser


def _handle_memory_sweep(args: argparse.Namespace) -> int:
    """Retire the memories decay has made stale and low-value (roadmap F-10).

    Prints what it retired, and the ids, so *"the sweep ran and found nothing"* and
    *"the sweep never ran"* are distinguishable from the outside — which is the
    failure mode this command exists to make visible rather than the one it guards.

    Exit codes: 0 when the pass completed (whether or not it retired anything), 2
    when the lifecycle ledger is not in the database (migration 022 not applied), so
    a cron entry can tell "nothing to do" from "cannot do it yet".
    """
    from spotify_ai.ai.memory.lifecycle import SWEEP_LIMIT, sweep
    from spotify_ai.db.session import async_session_factory

    async def _run() -> list[int]:
        async with async_session_factory() as session:
            retired = await sweep(
                session,
                limit=args.limit or SWEEP_LIMIT,
                dry_run=args.dry_run,
            )
            if not args.dry_run:
                await session.commit()
            return retired

    try:
        retired = asyncio.run(_run())
    except Exception as exc:  # noqa: BLE001 — reported, and the code says which
        print(
            f"memory-sweep could not run: {type(exc).__name__}: {exc}", file=sys.stderr
        )
        return 2

    verb = "would retire" if args.dry_run else "retired"
    print(f"memory-sweep: {verb} {len(retired)} memory(ies)")
    if retired:
        shown = ", ".join(str(memory_id) for memory_id in retired[:20])
        print(f"  ids: {shown}{' …' if len(retired) > 20 else ''}")
    return 0


def _handle_pool_plan(args: argparse.Namespace) -> None:
    """Print the derived connection-pool sizing (roadmap I-6).

    The point of the derivation is that it can be *read*, so it is printed with
    its arithmetic rather than as two bare numbers: given maxScale, the database's
    ``max_connections`` and the reserve, anyone can check the result against the
    database's own limit.  ``--json`` is for a deploy script that wants the pair.
    """
    from spotify_ai.config.settings import Settings

    plan = Settings().pool_sizing()
    if args.json:
        print(
            json.dumps(
                {
                    "max_instances": plan.max_instances,
                    "max_connections": plan.max_connections,
                    "reserve": plan.reserve,
                    "per_instance": plan.per_instance,
                    "pool_size": plan.pool_size,
                    "max_overflow": plan.max_overflow,
                    "worst_case": plan.worst_case,
                    "fits": plan.fits,
                }
            )
        )
        return
    print(plan.describe())


# ---------------------------------------------------------------------------
# Display helpers
# ---------------------------------------------------------------------------


def _handle_second_genres(args: argparse.Namespace) -> int:
    """Second genre source for played-but-genreless artists (roadmap F-13).

    Three modes, all read-only unless a drain is actually asked for:

    * ``--status``               what the source is, how big the queue is, and
                                 how much of the genre data has provenance;
    * ``--backfill-provenance``  label every already-stored genre ``spotify``;
    * (default)                  drain the queue, bounded by ``--limit``.

    The drain is rate-limit aware and resumable, so a bounded run is a
    checkpoint rather than a restart: run it again and it continues.
    """
    import json

    from sqlalchemy.orm import Session

    from spotify_ai.config.settings import Settings
    from spotify_ai.db.session import sync_engine
    from spotify_ai.enrichment.genre_sources import configured_source
    from spotify_ai.services.genre_provenance_service import GenreProvenanceService

    overrides: dict[str, Any] = {}
    if args.source:
        overrides["second_genre_source"] = args.source
    settings = Settings(**overrides) if overrides else Settings()

    # The provenance half (labelling genres that are already stored) needs no
    # source and calls none, so it runs with ``off`` too; only an actual drain
    # refuses without a configured source.
    with Session(sync_engine) as db:
        service = GenreProvenanceService(
            db, configured_source(settings=settings), settings=settings
        )
        if args.backfill_provenance:
            created = service.backfill_spotify_provenance()
            payload = {
                "backfilled": created,
                "provenance": service.provenance_summary(),
            }
            print(
                json.dumps(payload, indent=2)
                if args.json
                else _format_provenance(payload)
            )
            return 0

        if args.status:
            payload = service.status()
            print(
                json.dumps(payload, indent=2) if args.json else _format_status(payload)
            )
            return 0

        if service.source is None:
            print(
                "no second genre source configured: set SECOND_GENRE_SOURCE="
                "musicbrainz (key-less) or pass --source",
                file=sys.stderr,
            )
            return 2

        result = service.run(min_plays=args.min_plays, max_artists=args.limit)
        payload = result.as_dict()
        payload["provenance"] = service.provenance_summary()
        payload["remaining"] = service.pending_count()

    print(
        json.dumps(payload, indent=2) if args.json else _format_second_genres(payload)
    )
    return 0


def _format_second_genres(payload: dict[str, Any]) -> str:
    """Human-readable summary of one secondary-genre run."""
    lines = [
        f"source:            {payload.get('source')}",
        f"artists checked:   {payload.get('artists_checked')}",
        f"artists filled:    {payload.get('artists_filled')}",
        f"genres recorded:   {payload.get('genres_recorded')}",
        f"lookups:           {payload.get('lookups')} (cache hits: {payload.get('cache_hits')})",
        f"empty answers:     {payload.get('empties')}",
        f"errors:            {payload.get('errors')}",
        f"waited:            {payload.get('waited_seconds')}s (rate limit)",
        f"still pending:     {payload.get('remaining')}",
    ]
    provenance = payload.get("provenance") or {}
    lines.append(
        "provenance:        {with_provenance}/{genre_rows} genre rows labelled, "
        "{missing} missing".format(**provenance)
        if provenance
        else "provenance:        unknown"
    )
    return "\n".join(lines)


def _format_status(payload: dict[str, Any]) -> str:
    """Human-readable provenance/queue status."""
    pending = payload.get("pending")
    lines = [
        f"second source:     {payload.get('source')} (available: {payload.get('available')})",
        f"terms:             {payload.get('terms')}",
        f"min interval:      {payload.get('min_interval_seconds')}s between calls",
        f"genreless played:  {payload.get('genreless_played')}",
        f"pending:           {pending if pending is not None else 'n/a (no source configured)'}",
    ]
    provenance = payload.get("provenance") or {}
    lines.append(
        "genre rows:        {genre_rows} ({with_provenance} labelled, {missing} missing)".format(
            **provenance
        )
        if provenance
        else "genre rows:        unknown"
    )
    if provenance.get("by_source"):
        lines.append(f"by source:         {provenance['by_source']}")
    return "\n".join(lines)


def _format_provenance(payload: dict[str, Any]) -> str:
    """Human-readable provenance backfill result."""
    provenance = payload.get("provenance") or {}
    return "\n".join(
        [
            f"rows inserted:     {payload.get('backfilled')}",
            "genre rows:        {genre_rows} ({with_provenance} labelled, "
            "{missing} missing)".format(**provenance),
            f"by source:         {provenance.get('by_source')}",
        ]
    )


def _print_table(rows: list[dict[str, Any]], headers: list[str]) -> None:
    """Print a list of dicts as a left-aligned text table."""
    if not rows:
        print("(no results)")
        return

    col_widths: list[int] = [len(h) for h in headers]
    for row in rows:
        for i, key in enumerate(headers):
            col_widths[i] = max(col_widths[i], len(str(row.get(key, ""))))

    def _sep() -> str:
        return "  ".join("-" * w for w in col_widths)

    header_line = "  ".join(
        h.ljust(w) for h, w in zip(headers, col_widths, strict=False)
    )
    print(header_line)
    print(_sep())
    for row in rows:
        print(
            "  ".join(
                str(row.get(h, "")).ljust(w)
                for h, w in zip(headers, col_widths, strict=False)
            )
        )


# ---------------------------------------------------------------------------
# Command handlers
# ---------------------------------------------------------------------------


def _handle_top_artists(args: argparse.Namespace) -> None:
    async def _run(svc: Any) -> list[dict[str, Any]]:
        return await svc.top_artists(period_days=args.period, limit=args.limit)

    rows = asyncio.run(_run_analytics(_run))
    _print_table(rows, ["#", "Artist", "Plays", "Minutes"])


def _handle_top_tracks(args: argparse.Namespace) -> None:
    async def _run(svc: Any) -> list[dict[str, Any]]:
        return await svc.top_tracks(period_days=args.period, limit=args.limit)

    rows = asyncio.run(_run_analytics(_run))
    _print_table(rows, ["#", "Track", "Artist", "Plays", "Minutes"])


def _handle_stats(args: argparse.Namespace) -> None:
    async def _run(svc: Any) -> list[dict[str, Any]]:
        result = await svc.total_stats()
        return [
            {"Metric": "Total Plays", "Value": f"{result.total_plays:,d}"},
            {"Metric": "Total Hours", "Value": f"{result.total_hours:.1f}"},
            {"Metric": "Unique Artists", "Value": f"{result.unique_artists:,d}"},
            {"Metric": "Unique Tracks", "Value": f"{result.unique_tracks:,d}"},
        ]

    rows = asyncio.run(_run_analytics(_run))
    _print_table(rows, ["Metric", "Value"])


def _handle_genres(args: argparse.Namespace) -> None:
    async def _run(svc: Any) -> list[dict[str, Any]]:
        genres = await svc.genre_distribution(period_days=args.period)
        return [
            {
                "#": i,
                "Genre": g.genre,
                "Play Count": g.plays,
                "Percentage": f"{g.percentage}%",
            }
            for i, g in enumerate(genres, 1)
        ]

    rows = asyncio.run(_run_analytics(_run))
    _print_table(rows, ["#", "Genre", "Play Count", "Percentage"])


def _handle_query(args: argparse.Namespace) -> None:
    engine = _nl_engine()
    answer = engine.ask(question=args.question, show_sql=args.show_sql)
    print(answer)


def _handle_recommend(args: argparse.Namespace) -> None:
    results = _recommender().recommend(track_uri=args.track_uri, limit=args.limit)
    for i, rec in enumerate(results, 1):
        reason = rec.get("reason", "")
        line = f"  {i}. {rec['track_name']} — {rec['artist_name']}"
        print(line)
        if reason:
            print(f"     {reason}")
        print()


def _handle_drift_mute(args: argparse.Namespace) -> int:
    from spotify_ai.db.session import async_session_factory
    from spotify_ai.services.insight_alerts import read_muted, set_muted

    async def _run() -> bool:
        async with async_session_factory() as session:
            if args.state != "status":
                await set_muted(session, args.state == "on")
                await session.commit()
            return await read_muted(session)

    try:
        print("Drift notifications: " + ("muted" if asyncio.run(_run()) else "on"))
        return 0
    except Exception as exc:  # noqa: BLE001 — CLI must fail loudly on DB errors
        print(f"drift-mute failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


def _handle_job(args: argparse.Namespace) -> int:
    """Run one learning job headlessly and return the process exit code.

    This is the Cloud Run Jobs entrypoint for work that used to happen inside the
    web process on an asyncio timer, where it only ran while an instance happened
    to be alive (KI-004).  A failed job must be a failed *execution*, otherwise
    the run history and any alert on it are worthless — hence the exit code
    rather than a printed warning.
    """
    import json

    from spotify_ai.services.learning_scheduler import LearningScheduler

    scheduler = LearningScheduler()

    async def _run() -> dict[str, Any]:
        return await scheduler.run_job(args.name)

    result = asyncio.run(_run())
    print(json.dumps(result, indent=2, default=str))

    status = (
        str(result.get("status", "success")) if isinstance(result, dict) else "success"
    )
    #: ``skipped`` is a job the cost brake refused to start (roadmap H-8): the
    #: guardrail working is not a failed execution, and exiting non-zero here
    #: would fire the *failure* alert in place of the cost one.
    if status not in {"success", "skipped"}:
        print(f"job {args.name} reported status={status}", file=sys.stderr)
        return 1
    if status == "skipped":
        print(
            f"job {args.name} skipped: {result.get('reason', 'see report')}",
            file=sys.stderr,
        )
    return 0


def _handle_cost(args: argparse.Namespace) -> int:
    """Print the month's cost; ``--check`` fires the 50/80/100 % alerts (H-8).

    Read-only unless asked: a *report* must never write, and firing an alert is
    the one thing this command does on purpose.  The budget comes from
    ``--budget`` when given, otherwise from ``MONTHLY_BUDGET_USD`` — the same
    number the scheduled ``spotify-ai job cost`` uses, so a manual run and the
    cron cannot disagree about what "80 %" means.
    """
    import json

    from spotify_ai.services.cost_guardrails import CostGuardrails

    guardrails = CostGuardrails(budget_usd=args.budget)
    if args.check:
        report = guardrails.check(dry_run=args.dry_run, force=args.force)
    else:
        report = guardrails.report()

    if args.json:
        print(json.dumps(report, indent=2, default=str))
        return 0

    print(f"Cost — {report['label']}")
    print(
        f"  budget        ${report['budget_usd']:.2f}"
        f"  (thresholds {'/'.join(str(t) for t in report['alerts']['thresholds'])} %)"
    )
    print(
        f"  spent         ${report['spent_usd']:.2f}"
        f"  ({report['percent']:.1f} % of budget;"
        f" ${report['spent_low_usd']:.2f}–${report['spent_high_usd']:.2f} across the priced range)"
    )
    print(
        f"  infrastructure ${report['infra']['usd']:.2f} at list price"
        f" (${report['infra']['low_usd']:.2f}–${report['infra']['high_usd']:.2f})"
    )
    _print_table(
        [
            {
                "resource": item["resource"],
                "usd": f"${item['mid_usd']:.2f}",
                "range": f"${item['low_usd']:.2f}–${item['high_usd']:.2f}",
                "read": item["read_on"],
            }
            for item in report["infra"]["items"]
        ],
        ["resource", "usd", "range", "read"],
    )
    llm = report["llm"]
    print(
        f"  llm usage     ${llm['usd']:.4f} measured"
        f" ({llm['costed_runs']} of {llm['runs']} run(s) carried a cost_usd)"
    )
    alerts = report["alerts"]
    print(
        f"  alerts        reached {alerts['reached'] or 'none'},"
        f" fired {alerts['fired'] or 'none'},"
        f" next {alerts['next'] if alerts['next'] is not None else 'none — budget spent'}"
    )
    if args.check:
        fired = [item["threshold"] for item in report["fired"]]
        print(
            f"  this run      {'would fire ' if args.dry_run else 'fired '}"
            f"{fired or 'nothing'}"
            + (" (dry run, nothing recorded)" if args.dry_run else "")
        )
    brake = report["brake"]
    print(
        f"  brake         {'engaged' if brake['engaged'] else 'open'}"
        f" at {brake['at_percent']} %"
        + ("" if brake["enabled"] else " (disabled by COST_BRAKE_ENABLED=false)")
        + f" — gates {', '.join(brake['jobs'])}"
    )
    print(f"  digest line   {report['digest_line']}")
    print("  free tier")
    for item in report["free_tier"]:
        mark = "free " if item["free_tier"] else "billed"
        print(f"    {mark} {item['resource']}: {item['ends']}")
    return 0


def _handle_cloud_export(args: argparse.Namespace) -> None:
    """Export listening history and analytics summary to S3."""
    from spotify_ai.db.session import get_connection_async

    client = _cloud_client()

    async def _do_export() -> dict[str, str]:
        async with get_connection_async() as session:
            return await client.export_analytics_csv(session)

    result = asyncio.run(_do_export())
    print(f"Exported to {client._provider} storage:")
    for label, key in result.items():
        print(f"  {label}: {client._bucket}/{key}")

    # A URL that works from anywhere without credentials, which is the point of
    # putting exports in a bucket whose public access is prevented.  Providers
    # that cannot sign say so instead of printing a URL that would not work.
    try:
        ttl = getattr(args, "signed_url_ttl", 15)
        print(f"\nDownload (valid {ttl} minutes, no credentials needed):")
        for label, key in result.items():
            print(f"  {label}: {client.signed_download_url(key, ttl_minutes=ttl)}")
    except NotImplementedError as exc:
        print(f"\nNo download URL: {exc}")


def _handle_cloud_list(args: argparse.Namespace) -> None:
    """List existing S3 exports."""
    client = _cloud_client()
    objects = client.list_exports()

    if not objects:
        print("No exports found.")
        return

    headers = ["Key", "Size (bytes)", "Last Modified"]
    rows = [
        {
            "Key": o["key"],
            "Size (bytes)": o["size"],
            "Last Modified": o["last_modified"],
        }
        for o in objects
    ]
    _print_table(rows, headers)


# ---------------------------------------------------------------------------
# Data handlers
# ---------------------------------------------------------------------------


def _handle_data_import(args: argparse.Namespace) -> None:
    """Import streaming history JSON into the database."""
    from spotify_ai.db.importer import import_streaming_history
    from spotify_ai.db.session import sync_session_factory

    if args.dry_run:
        _run_dry_import(args.file_path)
        return

    session = sync_session_factory()
    try:
        result = import_streaming_history(args.file_path, session)
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()

    print(f"Imported: {result.tracks_imported}")
    print(f"Skipped:  {result.tracks_skipped}")
    if result.errors:
        print(f"Errors:   {len(result.errors)}")
        for err in result.errors[:10]:
            print(f"  - {err}")
        if len(result.errors) > 10:
            print(f"  ... and {len(result.errors) - 10} more")


def _handle_data_info(args: argparse.Namespace) -> None:
    """Show data range and row count from listening_history."""
    from sqlalchemy import func, select

    from spotify_ai.db.models import ListeningHistory
    from spotify_ai.db.session import sync_session_factory

    session = sync_session_factory()
    try:
        row = session.execute(
            select(
                func.count(ListeningHistory.id),
                func.min(ListeningHistory.ts),
                func.max(ListeningHistory.ts),
            )
        ).one()
    finally:
        session.close()

    total_rows, min_ts, max_ts = row

    print(f"Total rows:  {total_rows:,d}")
    print(
        f"Date range:  {min_ts}  to  {max_ts}"
        if min_ts and max_ts
        else "Date range:  (no data)"
    )


def _run_dry_import(file_path: str) -> None:
    """Load and validate a streaming history file without writing to DB."""
    import json
    from pathlib import Path

    from spotify_ai.db.importer import _detect_format

    path = Path(file_path)
    if not path.is_file():
        print(f"File not found: {file_path}")
        return

    with open(file_path, encoding="utf-8") as f:
        records = json.load(f)

    if not isinstance(records, list):
        print(f"Expected a JSON array, got {type(records).__name__}")
        return

    fmt = _detect_format(records)
    if fmt == "unknown":
        print(
            f"Unrecognised format (first record keys: {list(records[0].keys())})"
            if records
            else "File contains an empty array"
        )
        return

    print(f"Format:      {fmt}")
    print(f"Records:     {len(records):,d}")

    # Count unique artist/track names (shallow preview)
    artists: set[str] = set()
    tracks: set[tuple[str, str]] = set()
    skipped = 0

    for r in records:
        if fmt == "streaming_history":
            aname = r.get("artistName")
            tname = r.get("trackName")
        else:
            aname = r.get("master_metadata_album_artist_name")
            tname = r.get("master_metadata_track_name")

        if not aname or not tname:
            skipped += 1
            continue
        artists.add(aname)
        tracks.add((aname, tname))

    print(f"Unique artists: {len(artists):,d}")
    print(f"Unique tracks:  {len(tracks):,d}")
    print(f"Rows skipped:   {skipped:,d} (missing metadata)")
    print("DRY RUN -- no data written.")


def _handle_sync_playlists(args: argparse.Namespace) -> None:
    """Execute playlist sync CLI command."""
    from spotify_ai.db.session import sync_session_factory
    from spotify_ai.services.spotify_service import SpotifyService

    print(
        f"Executing Spotify AI Playlist Sync (Dry Run: {args.dry_run}, Vibe: '{args.vibe}')..."
    )
    with sync_session_factory() as session:
        res = SpotifyService.run_scheduled_auto_sync(
            db=session,
            dry_run=args.dry_run,
            vibe_query=args.vibe,
        )

    status = "success" if res.get("success") or res.get("dry_run") else "failed"
    print(f"Status: {status}")
    print(f"Message: {res.get('message')}")
    if res.get("spotify_url"):
        print(f"Spotify URL: {res['spotify_url']}")


def _handle_data_sync(args: argparse.Namespace) -> None:
    """Execute live Spotify data sync CLI command."""
    from spotify_ai.db.session import sync_session_factory
    from spotify_ai.services.spotify_sync import SpotifySyncService

    print(f"Triggering live Spotify recently-played sync (limit: {args.limit})...")
    with sync_session_factory() as session:
        res = SpotifySyncService.sync_recently_played(db=session, limit=args.limit)

    print(f"Status:    {getattr(res, 'status', 'success')}")
    print(f"Fetched:   {getattr(res, 'fetched_count', 0)}")
    print(f"Inserted:  {getattr(res, 'inserted_count', 0)}")
    print(f"Duplicate: {getattr(res, 'duplicate_count', 0)}")


# ---------------------------------------------------------------------------
# Dispatcher
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> None:
    """Entry point (``spotify-ai``)."""
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command is None:
        parser.print_help()
        sys.exit(1)

    t0 = time.time()

    if args.command == "analytics":
        handler: dict[str, Any] = {
            "top-artists": _handle_top_artists,
            "top-tracks": _handle_top_tracks,
            "stats": _handle_stats,
            "genres": _handle_genres,
        }
        fn = handler.get(args.subcommand)
        if fn is None:
            parser.parse_args(["analytics", "--help"])
            sys.exit(1)
        fn(args)
    elif args.command == "query":
        _handle_query(args)
    elif args.command == "recommend":
        _handle_recommend(args)
    elif args.command == "sync-playlists":
        _handle_sync_playlists(args)
    elif args.command == "cloud":
        cloud_handler: dict[str, Any] = {
            "export": _handle_cloud_export,
            "list": _handle_cloud_list,
        }
        fn = cloud_handler.get(args.subcommand)
        if fn is None:
            parser.parse_args(["cloud", "--help"])
            sys.exit(1)
        fn(args)
    elif args.command == "data":
        data_handler: dict[str, Any] = {
            "import": _handle_data_import,
            "info": _handle_data_info,
            "sync": _handle_data_sync,
        }
        fn = data_handler.get(args.subcommand)
        if fn is None:
            parser.parse_args(["data", "--help"])
            sys.exit(1)
        fn(args)
    elif args.command == "enrich":
        _enrich_handler()(args)
    elif args.command == "second-genres":
        # Same contract as ``cost``/``job``: the report is the whole output, so
        # ``--json`` pipes into jq without a "Completed in" line in it.  The
        # exit code is the contract (2 = no second source configured).
        sys.exit(_handle_second_genres(args))
    elif args.command == "cost":
        # Same contract as ``job``: the report is the whole output, so ``--json``
        # pipes into jq without a "Completed in" line landing in the JSON.
        _handle_cost(args)
        return
    elif args.command == "job":
        # No trailing "Completed in" line: the exit code is the whole contract,
        # and the Cloud Run Jobs log should carry only the job's own JSON.
        code = _handle_job(args)
        if code != 0:
            sys.exit(code)
        return
    elif args.command == "pool-plan":
        _handle_pool_plan(args)
        return
    elif args.command == "memory-sweep":
        # The exit code is the contract (2 = nothing could be judged), so no
        # trailing "Completed in" line: a cron entry reads the code, not the prose.
        code = _handle_memory_sweep(args)
        if code != 0:
            sys.exit(code)
        return
    elif args.command == "drift-mute":
        sys.exit(_handle_drift_mute(args))
    else:
        parser.print_help()
        sys.exit(1)

    elapsed = time.time() - t0
    print(f"\nCompleted in {elapsed:.1f}s")


if __name__ == "__main__":
    main()
