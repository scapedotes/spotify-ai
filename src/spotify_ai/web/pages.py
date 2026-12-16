"""Server-rendered pages — Jinja2 + HTMX.

The templates in ``web/templates`` are the application's user interface, but
they were shipped without anything that renders them: they extend
``base.html``, read their data from :class:`AnalyticsService` and refresh in
place with HTMX. This module is that missing layer — one route per page, plus
the fragment endpoints the templates point at with ``hx-get``.

Layout::

    GET /                     dashboard (the page the sidebar links to)
    GET /onboarding           first-run screen (B-9); POST /onboarding/dismiss
    GET /chat|/insights|/recommend|/memory|/explore|/visualizer
    GET /cultural|/compatibility|/quiz|/system-status
    GET /discover                   the discovery hub: five entry points (E-1)
    GET /discover/<slug>            a surface's entry screen (E-1)
    GET /discover/genres?genre=<tag>  explore genres: the picker, then the playlist (E-4)
    GET /discover/mood-dj?seed=&mood=&length=&skipped=  Mood DJ: a seeded stream
                                        with a skip loop (E-7)
    GET /jobs                      the last runs of every job (G-6)
    GET /history                   playback history, newest first (C-5)
    GET /time-machine              "this week in 2013" + the rediscovery queue (C-11)
    GET /track/<track_id>           one track: features, plays, memories (C-5)
    GET /playlist/<playlist_id>     one playlist: metadata, ordered tracks (D-2)
    GET /playlist/<playlist_id>/cover  that playlist's cover picker (D-10)
    GET /album/cover/<album_id>     one album's candidate artwork (D-10)
    GET /insights/session           one listening session: its plays in order (C-10)
    GET /playlist/<playlist_id>/studio     an edit's preview: merge/split/order/
                                           shuffle/dedupe (D-5)
    GET /playlist/<playlist_id>/insights  that playlist crossed with history (D-6)
    GET /playlist/<playlist_id>/sync    bulk like/follow sync: six operations, each
                                        with its exact count (D-7)
    POST /playlist/<playlist_id>/sync/run  run one of them — a dry run by default
    GET /recommend/similar                 a proposed playlist from one track or a
                                           playlist, with a reason per row (D-3)
    GET /playlist/<playlist_id>/copy       a copy's preview — nothing is written (D-8)
    POST /playlist/<playlist_id>/copy      the confirmed copy, with its provenance (D-8)
    GET /playlist/<playlist_id>/export     one playlist as csv | m3u | json, into
                                           the export bucket (D-8)
    GET /playlist/<playlist_id>/writeback  the six write-back operations, behind
                                        A-11's scope check and preview-first (D-9)
    POST /playlist/<playlist_id>/writeback/run  run one — a dry run by default,
                                        re-read through the API before it counts

    GET /dashboard/stats-bar        fragment: lifetime totals
    GET /dashboard/streak           fragment: current/longest streak
    GET /dashboard/top-artists      fragment: ranked artists
    GET /dashboard/top-tracks       fragment: ranked tracks
    GET /dashboard/genres           fragment: genre distribution
    GET /dashboard/daily-trend      fragment: daily plays line chart
    GET /explore/chart              fragment: bar | line | heatmap
    GET /history/rows               fragment: the next page of the history (C-5)
    GET /playlist/<id>/rows         fragment: the next page of a playlist (D-2)

Every page renders the degraded banner (``db_offline``) instead of a 500 when
the database is unreachable, matching the API's degrade policy.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from jinja2 import Environment, FileSystemLoader
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.web.build_info import build_info
from spotify_ai.analytics.schemas import (
    DashboardSummary,
    InsightsSummary,
    LibraryGrid,
    PlaybackHistoryPage,
    TimeMachine,
    TotalStats,
)
from spotify_ai.ai.memory import lifecycle as memory_lifecycle
from spotify_ai.api.ui_routes import CONFIDENCE_OPTIONS, PERIOD_WINDOWS
from spotify_ai.ai.surface_context import (
    artist_surface,
    period_surface,
    playlist_surface,
    track_surface,
)
from spotify_ai.analytics.cursor import InvalidCursor, decode_session_address
from spotify_ai.analytics.filters import (
    FILTER_LABELS,
    ResolvedFilters,
    option_groups,
    resolve_track_filters,
)
from spotify_ai.analytics.service import (
    AnalyticsService,
    anniversary_window,
    window_label,
)
from spotify_ai.caching import data_generation, invalidate_on_write
from spotify_ai.bulk_sync import engine as bulk_engine
from spotify_ai.bulk_sync import ops as bulk_ops
from spotify_ai.bulk_sync import preview as bulk_preview
from spotify_ai.bulk_sync import schemas as bulk_schemas
from spotify_ai.bulk_sync import scope as bulk_scope
from spotify_ai.bulk_sync.client import build_client as build_bulk_client
from spotify_ai.db.playlist_copies import (
    COPY_READ_LIMIT_MAX,
    CopySourceMissing,
    copy_provenance,
    copy_source,
    create_copy,
    existing_names as playlist_names,
)
from spotify_ai.playlist_studio.exports import (
    EXPORT_CSV,
    EXPORT_FORMATS,
    is_export_format,
)
from spotify_ai.playlist_studio.preview import (
    STATUS_MISSING_PLAYLIST,
    request_for_path,
    studio_links,
)
from spotify_ai.playlist_studio.transfer import (
    copy_name,
    copy_preview,
    spotify_transfer_state,
)
from spotify_ai.writeback import engine as writeback_engine
from spotify_ai.writeback import ops as writeback_ops
from spotify_ai.writeback.client import build_client as build_writeback_client
from spotify_ai.services import job_runs
from spotify_ai.services import releases as releases_surface
from spotify_ai.services.chat_thread import owner_thread_id
from spotify_ai.services.playlist_export import (
    ExportStorageError,
    export_playlist,
)
from spotify_ai.services.learning_journal import (
    DEFAULT_DAYS as JOURNAL_DAYS,
    MAX_DAYS as JOURNAL_MAX_DAYS,
    build_journal,
    parse_day,
)
from spotify_ai.services.period import PERIODS, parse_period, resolve_period
from spotify_ai.services.playback import POLL_INTERVAL_SECONDS
from spotify_ai.ai.memory.provenance import MEMORY_SIGNAL
from spotify_ai.config.settings import Settings
from spotify_ai.db.models import (
    Album,
    AppFeedback,
    ConversationMemory,
    LearningRun,
    ListeningHistory,
    SyncState,
    TasteProfile,
    UserPlaylist,
)
from spotify_ai.db.queries import (
    ALBUM_RELEASE_DATE_AVAILABLE,
    DISCOGRAPHY_TRACKS_LIMIT_DEFAULT,
    LIBRARY_FILTERS,
    LIBRARY_SORTS,
    PLAYBACK_HISTORY_LIMIT_DEFAULT,
    PLAYBACK_HISTORY_LIMIT_MAX,
    PLAYLIST_INSIGHTS_LIMIT_DEFAULT,
    PLAYLIST_INSIGHTS_LIMIT_MAX,
    PLAYLIST_TRACKS_LIMIT_DEFAULT,
    PLAYLIST_TRACKS_LIMIT_MAX,
    REDISCOVERY_YEARS_DEFAULT,
    TIME_MACHINE_WINDOW_DEFAULT,
    TIME_MACHINE_WINDOW_MAX,
    unknown_artist_order_words,
)
from spotify_ai.db import playlist_covers
from spotify_ai.db.session import get_db, sync_session_factory
from spotify_ai.jobs.weekly_digest import DIGEST_KIND
from spotify_ai.services.insight_service import (
    SESSION_GAP_CEILING,
    SESSION_GAP_FLOOR,
    SESSION_PLAYS_LIMIT,
    InsightService,
    configured_gap_minutes,
)
from spotify_ai.web import discography as discography_copy
from spotify_ai.services.genre_explore import (
    DEFAULT_PLAYLIST_SIZE,
    SURFACE_SLUG as GENRE_SURFACE_SLUG,
    allocation_sentence,
    exclusion_sentence,
    genre_menu_share,
    missing_genre_reason,
    no_genres_reason,
    playlist_size,
    top_artist_sentence,
)
from spotify_ai.services.unknown import (
    DEFAULT_LIMIT as UNKNOWN_DEFAULT_LIMIT,
    EXCLUSION_RULE as UNKNOWN_EXCLUSION_RULE,
    RANKING_RULE as UNKNOWN_RANKING_RULE,
    SURFACE_SLUG as UNKNOWN_SURFACE_SLUG,
    TasteCentroid,
    UnknownArtist,
    limit_value,
    taste_evidence,
    unplayed_share_sentence,
)
from spotify_ai.services.create_similar import (
    SOURCE_PLAYLIST,
    request_from_query,
)
from spotify_ai.services.similar_songs import (
    D3_PREVIEW_PATH,
    DEFAULT_MOOD,
    MOODS,
    SURFACE_SLUG,
    create_playlist_handoff,
    mood_filter,
)
from spotify_ai.services.mood_dj import (
    DEFAULT_LENGTH as MOOD_DJ_DEFAULT_LENGTH,
    LENGTH_CHOICES as MOOD_DJ_LENGTH_CHOICES,
    MAX_LENGTH as MOOD_DJ_MAX_LENGTH,
    MIN_LENGTH as MOOD_DJ_MIN_LENGTH,
    SURFACE_LABEL as MOOD_DJ_LABEL,
    SURFACE_SLUG as MOOD_DJ_SURFACE_SLUG,
    SURFACE_SUMMARY as MOOD_DJ_SUMMARY,
    DjSession,
    length_href as mood_dj_length_href,
    length_value as mood_dj_length_value,
    load_mood as mood_dj_load_mood,
    mood_href as mood_dj_mood_href,
    progress_label as mood_dj_progress_label,
    session_url as mood_dj_session_url,
    skip_url as mood_dj_skip_url,
)
from spotify_ai.web.covers import (
    album_cover_svg,
    cover_etag,
    cover_etag_for,
    cover_path,
    cover_source,
    cover_svg,
    spotify_artwork_url,
)
from spotify_ai.web.deep_links import TEMPLATE_GLOBALS
from spotify_ai.web.year_review_export import (
    export_etag,
    render_year_export,
    unavailable_review,
)
from spotify_ai.web.discovery import (
    ENTRY_POINTS,
    HUB_PATH,
    HUB_SUBTITLE,
    HUB_TITLE,
    entry_point,
)

log = logging.getLogger(__name__)

_TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"

# ``jinja2.ext.do`` is required: the chart partials build SVG path strings with
# ``{% do parts.append(...) %}``. Starlette's Jinja2Templates no longer forwards
# Environment options, so the environment is built here and handed over.
_jinja_env = Environment(
    loader=FileSystemLoader(str(_TEMPLATES_DIR)),
    extensions=["jinja2.ext.do"],
    autoescape=True,
)
# E-10 · the Spotify link shapes are built by ``web/deep_links.py`` and handed to
# the environment, so no template spells a scheme or an origin itself.  The bare
# ``Environment`` in ``tests/test_action_row.py`` registers the same dict, which
# is what keeps both render paths on the same markup.
_jinja_env.globals.update(TEMPLATE_GLOBALS)
# F-3 · the now-playing strip's poll interval, stated once.  It is a Jinja
# global rather than a per-render context key because two render paths need it
# (the dashboard's card carries the ``hx-trigger``, and the fragment answers the
# poll) and neither should be able to state a different number.
_jinja_env.globals.setdefault("now_playing_poll", POLL_INTERVAL_SECONDS)
templates = Jinja2Templates(env=_jinja_env)


# ---------------------------------------------------------------------------
# The theme on the owner's profile (B-7)
# ---------------------------------------------------------------------------
#: ``sync_state.source`` under which the owner's theme choice is recorded.
#:
#: The choice belongs on the *profile*, not in one browser: B-7 asks that it
#: follow the owner to a second device, and a cookie cannot.  As with the
#: first-run dismissal, ``sync_state`` already is the app's server-side flag
#: store — a ``source`` primary key plus a JSONB ``details`` payload — so the
#: choice costs no migration and no new table.
_THEME_SOURCE = "web_theme"

#: The only theme names the template and the token sheet know.  Anything else
#: (a garbage form value, a stale row) is ignored rather than rendered, exactly
#: as base.html ignores an unknown name.
_THEME_NAMES = ("dark", "light")


def _safe_next_path(raw: str | None) -> str:
    """The path a theme POST may send the browser back to — same-origin only.

    A form field is caller-controlled input, and a redirect that follows it
    verbatim is an open redirect.  Only a rooted, relative path is honoured;
    absolute URLs (``https://…``), scheme-relative ones (``//host``) and the
    backslash form a browser normalises into one are all discarded.
    """
    if not raw or not raw.startswith("/"):
        return "/"
    if raw.startswith("//") or "\\" in raw or raw.startswith("/\t"):
        return "/"
    return raw


def _with_theme(path: str, theme: str) -> str:
    """*path* with ``?theme=`` set to *theme*, any earlier value replaced.

    The redirect carries the choice so the switch is immediate even when the
    row could not be written, and so ``theme.js`` — which reads the query
    string to remember the choice in the cookie — sees a value it can store.
    """
    parts = urlsplit(path)
    query = [(key, value) for key, value in parse_qsl(parts.query) if key != "theme"]
    query.append(("theme", theme))
    return urlunsplit(parts._replace(query=urlencode(query)))


async def _stored_profile_theme(request: Request, db: AsyncSession) -> str | None:
    """The theme the owner last chose, or ``None``.

    Degraded mode is the same here as everywhere in this module: an
    unavailable or unreadable database means "no stored choice", never an
    error.  A failed read is also rolled back, because the aborted transaction
    would otherwise refuse every later statement in the same request (KI-026).
    """
    if _db_offline(request):
        return None
    try:
        stmt = select(SyncState.details).where(SyncState.source == _THEME_SOURCE)
        details = (await db.execute(stmt)).scalar_one_or_none()
    except Exception as exc:  # noqa: BLE001
        await _discard_failed_read(db)
        log.warning(
            "stored theme unreadable (%s) - the browser's cookie still applies", exc
        )
        return None
    theme = details.get("theme") if isinstance(details, dict) else None
    return theme if theme in _THEME_NAMES else None


async def _record_profile_theme(request: Request, db: AsyncSession, theme: str) -> None:
    """Persist *theme* on the profile, idempotently.

    One row, keyed by ``source``, exactly like the first-run dismissal; the
    ``details`` payload carries the name and when it was last set.
    """
    if _db_offline(request):
        return
    stmt = pg_insert(SyncState).values(
        source=_THEME_SOURCE,
        details={"theme": theme, "updated_at": datetime.now(UTC).isoformat()},
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[SyncState.source],
        set_={"details": stmt.excluded.details},
    )
    await db.execute(stmt)
    await db.commit()


async def _profile_theme(request: Request, db: AsyncSession = Depends(get_db)) -> None:
    """Read the stored choice onto ``request.state`` before the page renders.

    Registered as a router-level dependency so *every* page in the shell
    honours the profile rather than only the routes that happen to declare a
    session.  Reading it before the endpoint is what lets ``_render`` put it in
    the template context, which is how base.html sees it on the first byte.

    Gated the way the first-run screen is gated: an app that was never stamped
    with the owner session (``_first_run_wired``) has no owner profile to read,
    so a router mounted into a minimal app keeps behaving exactly as before.
    """
    if not _first_run_wired(request):
        return
    request.state.profile_theme = await _stored_profile_theme(request, db)


router = APIRouter(tags=["pages"], dependencies=[Depends(_profile_theme)])

_settings = Settings()

_EMPTY_TOTAL_STATS = TotalStats(
    total_plays=0,
    total_hours=0.0,
    timespan_years=0.0,
    unique_artists=0,
    unique_tracks=0,
    avg_daily_plays=0.0,
)


def get_service(db: AsyncSession = Depends(get_db)) -> AnalyticsService:
    """FastAPI dependency — the analytics service backing every page."""
    return AnalyticsService(db, data_anchor_date=_settings.effective_data_anchor_date())


ServiceDep = Depends(get_service)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _db_offline(request: Request) -> bool:
    """Whether the lifespan probe failed to reach the database."""
    return not getattr(request.app.state, "db_available", False)


def _render(
    request: Request,
    template: str,
    context: dict[str, Any] | None = None,
    *,
    status_code: int = 200,
) -> HTMLResponse:
    ctx = dict(context or {})
    ctx.setdefault("db_offline", _db_offline(request))
    # I-10 · every page states when *it* rendered and which data generation it
    # is showing, so a stale number is labelled as one instead of being drawn as
    # if it were live.  ``setdefault`` so a fragment that stamps its own (the
    # stats-bar partial does) keeps that value.
    rendered_at = datetime.now(UTC)
    ctx.setdefault("refreshed_at", rendered_at.isoformat(timespec="seconds"))
    ctx.setdefault("refreshed_display", rendered_at.strftime("%H:%M:%S"))
    ctx.setdefault("data_generation", data_generation())
    # B-7 · the owner's stored choice, when this request read one (the
    # ``_profile_theme`` dependency above).  It is ``setdefault`` on purpose: a
    # route that passes its own ``theme`` (the B-1 component gallery) keeps it,
    # and base.html still lets an explicit ``?theme=`` outrank both.
    stored_theme = getattr(request.state, "profile_theme", None)
    if stored_theme is not None:
        ctx.setdefault("theme", stored_theme)
    # F-1 · the chat sheet is part of the shell, so every page has to say whose
    # thread it opens on — the composer posts it as the session id.  Derived
    # from the owner's identity and not from this request or this process
    # (``services/chat_thread.py``), because a thread has to still be there
    # after the process that started it is gone.  Without a configured session
    # secret it is "default", which is what the page-shaped chat used before
    # this item, so the turns already stored under that id stay reachable.
    ctx.setdefault(
        "chat_thread_id",
        owner_thread_id(
            getattr(request.app.state, "session_settings", None) or _settings
        ),
    )
    # F-2 · and which surface that thread is being asked *about*.  The page
    # decides (``ai/surface_context.py``): a route that has an entity to name
    # passes a ``SurfaceContext``, and every other page leaves this ``None`` and
    # renders no chip -- the sheet never carries a context in from anywhere but
    # the document being rendered.
    ctx.setdefault("chat_context", None)
    return templates.TemplateResponse(request, template, ctx, status_code=status_code)


async def _safe(
    request: Request,
    call: Callable[[], Awaitable[Any]],
    fallback: Any,
    *,
    what: str,
) -> Any:
    """Run an analytics query, falling back to *fallback* on any failure.

    A page must never 500 because one aggregate query timed out or the
    database dropped: it renders with empty data and the degraded banner.

    When the startup probe already failed (``db_available`` is False) the query
    is skipped entirely rather than attempted and caught: there is no point
    holding a request open on a database we know is unreachable.
    """
    if _db_offline(request):
        return fallback
    try:
        return await call()
    except Exception as exc:  # noqa: BLE001
        log.warning("page query %s failed (%s) — rendering empty", what, exc)
        return fallback


async def _latest_digest(request: Request, db: AsyncSession) -> dict[str, Any] | None:
    """The newest recorded weekly digest (G-4), or ``None``.

    The job's own ``learning_runs`` row *is* the digest — the delivery receipt
    and the numbers are written into it — so the page reads that artifact back
    rather than recomputing it.  Reading what was actually produced is what
    makes "the owner can read it in the app" true of the same object the job
    sent, not of a second computation that could disagree with it.

    Degraded mode is this module's usual contract: no database, an unreadable
    row or a failed query returns ``None`` and the template says so instead of
    the page 500-ing.
    """
    if _db_offline(request):
        return None
    try:
        stmt = (
            select(LearningRun.started_at, LearningRun.status, LearningRun.details)
            .where(LearningRun.kind == DIGEST_KIND)
            .order_by(LearningRun.id.desc())
            .limit(1)
        )
        row = (await db.execute(stmt)).first()
    except Exception as exc:  # noqa: BLE001
        await _discard_failed_read(db)
        log.warning("weekly digest unreadable (%s) - rendering the empty state", exc)
        return None
    if row is None:
        return None
    started_at, status, details = row
    payload: dict[str, Any] = dict(details) if isinstance(details, dict) else {}
    payload.setdefault("status", status)
    payload["generated_at"] = started_at.isoformat() if started_at else None
    return payload


def _empty_dashboard() -> DashboardSummary:
    return DashboardSummary(
        top_artists=[],
        top_tracks=[],
        total_stats=_EMPTY_TOTAL_STATS,
        hourly_patterns=[],
        platform_breakdown=[],
        recent_trend=[],
    )


def _empty_insights() -> InsightsSummary:
    return InsightsSummary(
        total_stats=_EMPTY_TOTAL_STATS,
        monthly_trend=[],
        day_of_week=[],
        platform_breakdown=[],
        overall_skip_rate=None,
        top_artists_all_time=[],
        top_tracks_all_time=[],
    )


# ---------------------------------------------------------------------------
# First-run onboarding (B-9)
# ---------------------------------------------------------------------------

#: ``sync_state.source`` under which the first-run dismissal is recorded.
#:
#: The dismissal is *server state*, not a cookie: a phone that has never opened
#: the app must not be greeted by it either, and a redeploy must not bring it
#: back.  ``sync_state`` is the app's existing server-side flag store — a
#: ``source`` primary key plus a JSONB ``details`` payload — so the flag costs
#: no migration and no new table (models and migrations are owned elsewhere);
#: the row is bookkeeping, exactly like the ingest cursors sharing the table.
_ONBOARDING_SOURCE = "onboarding"

#: Genre window used when the history has no readable first play (empty or
#: unreachable database).  Otherwise the window is derived from the data.
_FALLBACK_GENRE_WINDOW_DAYS = 3650


def _first_run_wired(request: Request) -> bool:
    """Whether this app instance carries the owner-facing first-run screen.

    ``create_app`` stamps every instance it builds with the settings it was
    built from (``app.state.session_settings``).  A bare ASGI app that mounted
    only this router has no owner session and no first-run state, so its
    dashboard renders as it did before this screen existed rather than sending
    the browser to a page the mounting app never served.
    """
    return getattr(request.app.state, "session_settings", None) is not None


def _custom_period_days(period: str | None, period_days: int | None) -> int:
    """The window the explorer's chart should use.

    Two ways to ask, and neither is a second source of truth: the five-value selector (``period``,
    resolved by the shared table) or a date range the owner picked on the page (``period_days``),
    which is deliberately not one of the five and therefore cannot be written as a slug. A custom
    range wins when present, because it is the more specific request - without this the picker would
    show 30 days while the input said 45.
    """
    if period_days is not None:
        return period_days
    return _period_context(period)["period"]


def _period_context(raw: str | None) -> dict[str, Any]:
    """Resolve a requested period and describe it for the response.

    Every surface asks here, so nobody re-derives a default or invents a range (C-1). The day count
    stays under ``period`` because existing templates and their scripts pass it straight back in a
    query string; the slug and label ride along for links and for a selector.

    An unrecognised value is not an error: it resolves to the default and the response says so, so a
    bad query string is visible rather than a 500 or a silently different number.
    """
    period, fell_back = parse_period(raw)
    context: dict[str, Any] = {
        "period": period.days,
        "period_slug": period.slug,
        "period_label": period.label,
        # The control renders from the same table it resolves with, so a sixth value could never
        # appear in the HTML without appearing here too (C-1).
        "periods": [{"slug": entry.slug, "label": entry.label} for entry in PERIODS],
    }
    if fell_back:
        context["period_fell_back"] = True
    return context


# ---------------------------------------------------------------------------
# The library grid's sort and filter sheet (D-1)
# ---------------------------------------------------------------------------

#: How long a browser may keep a generated cover (D-1).  A day is long enough
#: that a phone re-scrolling the grid re-uses every cover it already has, and
#: short enough that a renamed playlist repaints without a hard reload; the
#: ``ETag`` is what actually decides, this is only the fallback.
_COVER_CACHE_CONTROL = "private, max-age=86400"

#: The sheet's two vocabularies, and their labels.  The values come from
#: ``db.queries`` (the statement that understands them), the labels live here
#: because they are presentation — exactly as the period control renders from the
#: resolver's table rather than a second list in the template (C-1).
_LIBRARY_SORT_LABELS: dict[str, str] = {
    "custom": "Custom order",
    "name": "Name",
    "recency": "Recently added",
}
_LIBRARY_FILTER_LABELS: dict[str, str] = {
    "all": "All playlists",
    "owned": "Owned",
    "followed": "Followed",
}

#: What the sheet shows when the URL names nothing it recognises.  The page
#: renders the fallback and says so rather than 500-ing on a hand-edited link.
_LIBRARY_DEFAULT_SORT = LIBRARY_SORTS[0]
_LIBRARY_DEFAULT_FILTER = LIBRARY_FILTERS[0]


def _library_state(raw_sort: str | None, raw_filter: str | None) -> dict[str, Any]:
    """Resolve the library sheet's two choices out of the query string (D-1).

    Same discipline as :func:`_period_context`: an unrecognised value is not an
    error, it resolves to the canonical default *and the response says it fell
    back*, so a stale or hand-edited link shows what it is showing instead of
    silently rendering something else.  The resolved pair is what the page
    echoes back into every sheet link, which is what makes the state shareable.
    """
    sort = (raw_sort or "").strip().lower()
    ownership = (raw_filter or "").strip().lower()
    resolved_sort = sort if sort in LIBRARY_SORTS else _LIBRARY_DEFAULT_SORT
    resolved_filter = (
        ownership if ownership in LIBRARY_FILTERS else _LIBRARY_DEFAULT_FILTER
    )
    state: dict[str, Any] = {
        "sort": resolved_sort,
        "filter": resolved_filter,
        "sort_label": _LIBRARY_SORT_LABELS[resolved_sort],
        "filter_label": _LIBRARY_FILTER_LABELS[resolved_filter],
        "sort_options": [
            {"value": name, "label": _LIBRARY_SORT_LABELS[name]}
            for name in LIBRARY_SORTS
        ],
        "filter_options": [
            {"value": name, "label": _LIBRARY_FILTER_LABELS[name]}
            for name in LIBRARY_FILTERS
        ],
    }
    if sort and sort not in LIBRARY_SORTS:
        state["sort_fell_back"] = True
        state["sort_requested"] = raw_sort or ""
    if ownership and ownership not in LIBRARY_FILTERS:
        state["filter_fell_back"] = True
        state["filter_requested"] = raw_filter or ""
    return state


def library_href(
    *,
    sort: str,
    filter: str,
    query: str = "",
    filters: Mapping[str, str] | None = None,
) -> str:
    """The URL for one state of the library sheet (D-1, **D-4**).

    Built with ``urlencode`` rather than string-joined in the template, so a
    playlist search for ``rock & roll`` round-trips as ``q=rock+%26+roll`` and the
    link is a URL a browser, a share sheet and the back button all agree on.  The
    parameter is spelled ``filter`` because that is the name the page reads.

    *filters* is the applied D-4 set (:meth:`filters.TrackFilters.params`), and it
    rides on every href for the same reason the search term does: choosing a sort
    must not silently drop the six filters the reader just set.  It is a mapping
    rather than a resolved object so the one place that formats a filter value is
    :mod:`spotify_ai.analytics.filters`.
    """
    params: dict[str, str] = {"sort": sort, "filter": filter}
    if query:
        params["q"] = query
    if filters:
        params.update(filters)
    return f"/library?{urlencode(params)}"


def filter_kwargs(resolved: ResolvedFilters) -> dict[str, Any]:
    """The service's ``filters`` keyword — or nothing, when no filter applies (D-4).

    A request that carries no *usable* filter is passed on exactly as it was
    before this item: the calls the two pages make stay identical to D-1's and
    D-2's, which keeps their own tests (and their stubs) a regression net for the
    unfiltered surfaces instead of something D-4 rewrote.  A request that does
    carry one passes the applicable set, so every filtered read is explicit in the
    call and in the statement it builds.

    A requested-but-unavailable filter (a release year, today) is *not* usable and
    is not in the set — the page states that rather than pretending to have
    filtered on it (see :mod:`spotify_ai.analytics.filters`).
    """
    applied = resolved.applied
    return {"filters": applied} if applied.is_active else {}


def track_filter_context(
    resolved: ResolvedFilters,
    *,
    path: str,
    base_params: Mapping[str, str] | None = None,
    genre_tags: Sequence[str] = (),
) -> dict[str, Any]:
    """Everything the D-4 filter sheet renders, from one resolved filter set.

    The chips come from :func:`spotify_ai.analytics.filters.option_groups` — the
    group's own keys are cleared and every *other* filter is kept — and each chip's
    ``href`` is built by ``urlencode`` over the base's own state (``sort``,
    ``filter`` and ``q`` on the library; nothing on a playlist, whose id is in the
    path) merged with that chip's filter state.  That is how a tap composes: the
    URL it lands on carries the whole state, and the back button undoes exactly
    one choice.

    *base_params* is what the surface already has in the query string; *path* is
    the form's action, so the sheet's own text fields (a BPM pair, a genre, a
    year) submit to the same surface with the same base.
    """
    base = dict(base_params or {})

    def href(filter_params: Mapping[str, str]) -> str:
        params: dict[str, str] = dict(base)
        params.update(filter_params)
        return f"{path}?{urlencode(params)}" if params else path

    groups: list[dict[str, Any]] = [
        {
            "name": group.name,
            "legend": group.legend,
            "unavailable": group.unavailable,
            "options": [
                {
                    "label": option.label,
                    "href": href(option.params),
                    "params": option.params,
                    "active": option.active,
                    "unavailable": option.unavailable,
                }
                for option in group.options
            ],
        }
        for group in option_groups(resolved, genre_tags=genre_tags)
    ]
    applied = resolved.params()
    return {
        "track_filters": resolved,
        "filters_groups": groups,
        "filters_labels": list(resolved.labels()),
        "filters_active": resolved.is_active,
        "filters_params": applied,
        "filters_query": urlencode(applied),
        # The form is prefilled from what the URL *asked for*, not from what could
        # be applied: a value that fell back, or a release year this schema cannot
        # use, still appears in its box with the page saying why — a blank field
        # would read as "you never asked".
        "filters_values": dict(resolved.requested),
        "filters_labels_by_param": FILTER_LABELS,
        "filters_clear_href": href({}),
        "filters_action": path,
        "filters_hidden": sorted(base.items()),
    }


def library_duration(milliseconds: int | None) -> str:
    """A playlist's total length, as a line a phone card can carry (D-1).

    ``0``/``None`` renders as the empty string rather than "0 min", and the
    template drops the separator with it, because a card that says "0 min" claims
    a length it does not have.  **Today that is every card**: measured
    2026-09-28, all 1,739 rows carry ``total_duration_ms = 0`` — the account
    import stored the column and never filled it, and D-2's acceptance line
    ("renders from ``playlist_tracks`` with real durations") is the item that
    derives real lengths from the track rows.  The formatter stays because the row
    field does; the grid will show lengths the day the column does.

    D-2 keeps using it for exactly that real length: the *playlist detail*
    header renders ``PlaylistDetail.total_duration_ms``, which is summed from
    the tracks' own durations rather than read off that zeroed column.
    """
    if not milliseconds or milliseconds <= 0:
        return ""
    seconds = milliseconds // 1000
    if seconds < 60:
        return f"{seconds} s"
    minutes = seconds // 60
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min" if hours else f"{minutes} min"


def track_duration(milliseconds: int | None) -> str:
    """One track's length as ``m:ss`` (D-2).

    A playlist row is shorter than a phone line, so it needs a clock, not the
    card's prose ("4 min").  ``None``/``0`` renders empty and the template drops
    the slot: 83,781 of the 84,195 tracks carry a duration and the rest must read
    as *unknown* rather than as ``0:00``, which is a length a track does not
    have.
    """
    if not milliseconds or milliseconds <= 0:
        return ""
    seconds = milliseconds // 1000
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return (
        f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"
    )


def _humanise_enum(text: str) -> str:
    """``Partner Google cast_tv`` → ``Partner Google Cast TV``.

    The platform column carries Spotify's own machine names in snake_case, and
    one of them (``cast_tv``) is the only product segment that still read as an
    enum after the separator fix.  Acronyms stay uppercase.
    """
    acronyms = {"tv", "hd", "os", "ios", "usb", "pc"}
    words = []
    for chunk in text.split("_"):
        for word in chunk.split():
            if word.lower() in acronyms:
                words.append(word.upper())
            elif word.islower():
                words.append(word[:1].upper() + word[1:])
            else:
                words.append(word)
    return " ".join(words) if words else text


def platform_label(raw: str | None) -> str:
    """A play's platform as one human line, from Spotify's own ``;`` triple.

    The column holds ``product;reason;version`` — ``Partner Spotify Web
    Player;;1.0.0``, ``Partner Android Auto;Android Auto;4.2`` — and the history
    row printed it verbatim, so users saw ``;;`` where a separator belongs and a
    repeated product name where there was nothing new to say.  Keep the product,
    drop a segment that repeats it, keep a version, and join with ``·``.
    """
    if not raw:
        return ""
    parts = [part.strip() for part in str(raw).split(";") if part.strip()]
    if not parts:
        return ""
    product = _humanise_enum(parts[0])
    version = ""
    rest = parts[1:]
    if rest and rest[-1].replace(".", "").isdigit():
        version = rest[-1]
    return f"{product} · {version}" if version else product


def source_label(raw: str | None) -> str:
    """Name a play's ingest source without leaking the fixture's internal name.

    Seeded development rows carry ``fixture`` in the ``source`` column; printing
    that as if it were a platform told the reader nothing true about their
    listening, so it reads as what it is.
    """
    name = (raw or "").strip()
    if not name:
        return ""
    lowered = name.lower()
    _SOURCE_LABELS = {
        "fixture": "sample data",
        "spotify_api_sync": "Spotify",
        "spotify_recent": "Spotify",
        "spotify_export": "Spotify export",
        "spotify_history": "Spotify history",
    }
    return _SOURCE_LABELS.get(lowered, name)


# The template builds every sheet link through the one function above.
_jinja_env.globals["build_info"] = build_info
_jinja_env.globals["library_href"] = library_href
# ...and every card's cover through the one path builder (``web/covers.py``).
_jinja_env.globals["cover_path"] = cover_path
_jinja_env.globals["cover_source"] = cover_source
_jinja_env.globals["spotify_artwork_url"] = spotify_artwork_url
_jinja_env.filters["library_duration"] = library_duration
_jinja_env.filters["track_duration"] = track_duration
_jinja_env.filters["platform_label"] = platform_label
_jinja_env.filters["source_label"] = source_label


async def _discard_failed_read(db: AsyncSession) -> None:
    """End a transaction that a failed statement left aborted.

    Postgres refuses every statement on a connection until it is rolled back
    (``InFailedSqlTransaction``), so a failed read here would otherwise poison the rest of the
    request. Best effort: if the rollback itself fails, the caller still answers.
    """
    try:
        await db.rollback()
    except Exception as exc:  # noqa: BLE001
        log.warning("could not roll back after a failed read: %s", exc)


async def _onboarding_dismissed(request: Request, db: AsyncSession) -> bool:
    """Whether the owner has already dismissed the first-run screen."""
    if _db_offline(request):
        return False
    try:
        stmt = select(SyncState.details).where(SyncState.source == _ONBOARDING_SOURCE)
        details = (await db.execute(stmt)).scalar_one_or_none()
    except Exception as exc:  # noqa: BLE001
        # A read that FAILS is not a flag that is ABSENT, and the difference is user-visible
        # (KI-026): treating a failure as "first run" redirects a returning owner to a screen they
        # already dismissed. A failure therefore fails OPEN - the dashboard renders, which is what
        # the app did before this gate existed and never contradicts a choice already made. The
        # session is rolled back first, because the failed statement left it refusing every later
        # statement in the same request.
        await _discard_failed_read(db)
        log.warning(
            "onboarding flag unreadable (%s) - rendering the dashboard rather than claiming a "
            "first run (KI-026)",
            exc,
        )
        return True
    return bool(details and details.get("dismissed"))


async def _record_onboarding_dismissed(db: AsyncSession) -> None:
    """Persist the dismissal server-side, idempotently."""
    stmt = pg_insert(SyncState).values(
        source=_ONBOARDING_SOURCE,
        details={"dismissed": True, "dismissed_at": datetime.now(UTC).isoformat()},
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[SyncState.source],
        set_={"details": stmt.excluded.details},
    )
    await db.execute(stmt)
    await db.commit()


async def _onboarding_facts(request: Request, db: AsyncSession) -> dict[str, Any]:
    """The facts only a live query can answer: span, memory size, taste model.

    The play count and the genres come from :class:`AnalyticsService`; there is
    no analytics method for the span, the memory count or the taste-model
    version, so those three are read straight from their tables here — the
    smallest query that answers the question, in the module that renders it.
    """
    facts: dict[str, Any] = {
        "first_play": None,
        "last_play": None,
        "memory_count": None,
        "taste_version": None,
        "taste_confidence": None,
        "taste_computed_at": None,
    }
    if _db_offline(request):
        return facts
    try:
        span = (
            await db.execute(
                select(func.min(ListeningHistory.ts), func.max(ListeningHistory.ts))
            )
        ).one()
        facts["first_play"], facts["last_play"] = span[0], span[1]
        count = (
            await db.execute(select(func.count()).select_from(ConversationMemory))
        ).scalar()
        facts["memory_count"] = int(count or 0)
        profile = (
            await db.execute(
                select(
                    TasteProfile.version,
                    TasteProfile.confidence,
                    TasteProfile.computed_at,
                )
                .order_by(TasteProfile.id.desc())
                .limit(1)
            )
        ).one_or_none()
        if profile is not None:
            facts["taste_version"] = int(profile[0])
            facts["taste_confidence"] = round(float(profile[1]), 3)
            facts["taste_computed_at"] = profile[2]
    except Exception as exc:  # noqa: BLE001
        log.warning("onboarding facts query failed (%s) — rendering what is known", exc)
    return facts


async def _onboarding_context(
    request: Request, service: AnalyticsService, db: AsyncSession
) -> dict[str, Any]:
    """Everything the first-run screen renders, all of it from a live query."""
    stats = await _safe(
        request,
        service.total_stats,
        _EMPTY_TOTAL_STATS,
        what="onboarding_total_stats",
    )
    facts = await _onboarding_facts(request, db)
    first_play = facts["first_play"]
    # Ask for a genre window that actually covers the history: the fixed 30-day
    # default would render a near-empty chart beside a decade of plays.
    window = (
        max((datetime.now(UTC).date() - first_play.date()).days + 1, 30)
        if first_play is not None
        else _FALLBACK_GENRE_WINDOW_DAYS
    )
    genres = await _safe(
        request,
        lambda: service.genre_distribution(period_days=window),
        [],
        what="onboarding_genres",
    )
    return {
        "total_plays": stats.total_plays,
        "total_hours": stats.total_hours,
        "first_play": first_play,
        "last_play": facts["last_play"],
        "memory_count": facts["memory_count"],
        "taste_version": facts["taste_version"],
        "taste_confidence": facts["taste_confidence"],
        "taste_computed_at": facts["taste_computed_at"],
        "top_genres": list(genres)[:5],
        "genre_window_days": window,
    }


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------


@router.get("/demo/components", response_class=HTMLResponse, include_in_schema=False)
async def page_components(request: Request, theme: str = "dark") -> HTMLResponse:
    """Component gallery for the B-1 token/component set.

    Renders every ``ui-*`` component over both themes so a browser (and the
    design review) can see the whole vocabulary at once.  ``?theme=`` picks
    the palette; anything other than ``dark``/``light`` falls back to dark.
    """
    current = theme if theme in ("dark", "light") else "dark"
    return _render(request, "components.html", {"theme": current})


@router.get("/", response_class=HTMLResponse, include_in_schema=False)
async def page_dashboard(
    request: Request,
    service: AnalyticsService = ServiceDep,
    db: AsyncSession = Depends(get_db),
    period: str | None = Query(None),
) -> Response:
    """Analytics dashboard — lifetime totals, rankings and recent trend.

    On the owner's first run the dashboard steps aside for the onboarding
    screen (B-9): until that screen is dismissed the dashboard redirects to
    it, so the first thing the app says is what it already knows.
    """
    if (
        not _db_offline(request)
        and _first_run_wired(request)
        and not await _onboarding_dismissed(request, db)
    ):
        return RedirectResponse("/onboarding", status_code=303)
    data = await _safe(
        request, service.dashboard_summary, _empty_dashboard(), what="dashboard_summary"
    )
    clock = await _safe(request, service.listening_clock, None, what="listening_clock")
    # C-13 / S2 · the trend card draws the *page's* window.  It used to be pinned
    # to 30 days while every other card honoured the selector, so a page at
    # ``?period=7d`` showed a 7-day KPI row above a 30-day chart and said so in
    # both headers.  Resolve the period first, then measure the series over it —
    # one point per day, gaps included.
    period_ctx = _period_context(period)
    trend_series = await _safe(
        request,
        lambda: service.daily_trend_series(
            days=period_ctx["period"], period_label=period_ctx["period_label"]
        ),
        None,
        what="daily_trend",
    )
    period_stats = await _safe(
        request,
        lambda: service.period_totals(period_ctx["period"]),
        _EMPTY_TOTAL_STATS,
        what="stats_bar",
    )
    platform_families = await _safe(
        request, lambda: service.platform_families(), [], what="platform_families"
    )
    # C-21 · the ranked lists are windowed too.  They came out of the memoised
    # summary, which measures a fixed 30 days, so a page at ``?period=7d`` showed
    # a four-play hero above a track with five plays — two different windows on
    # one page, and the second one unlabelled.
    windowed_artists = await _safe(
        request,
        lambda: service.top_artists(period_days=period_ctx["period"], limit=10),
        None,
        what="top_artists",
    )
    windowed_tracks = await _safe(
        request,
        lambda: service.top_tracks(period_days=period_ctx["period"], limit=10),
        None,
        what="top_tracks",
    )
    if windowed_artists is not None and windowed_tracks is not None:
        data = data.model_copy(
            update={"top_artists": windowed_artists, "top_tracks": windowed_tracks}
        )
    return _render(
        request,
        "dashboard.html",
        {
            "data": data,
            "clock": clock,
            "trend_series": trend_series,
            "period_stats": period_stats,
            "platform_families": platform_families,
            **period_ctx,
            # F-2 · the dashboard's numbers are counted over this window, so the
            # sheet can say which window "this period" is.
            "chat_context": period_surface(
                period_ctx["period"], period_ctx["period_label"]
            ),
        },
    )


@router.get("/dashboard", response_class=HTMLResponse, include_in_schema=False)
async def page_dashboard_alias(
    request: Request,
    service: AnalyticsService = ServiceDep,
    db: AsyncSession = Depends(get_db),
    period: str | None = Query(None),
) -> Response:
    """Alias for ``/`` — the sidebar's Dashboard link uses the root path."""
    return await page_dashboard(request, service, db, period)


@router.get("/chat", response_class=HTMLResponse, include_in_schema=False)
async def page_chat(request: Request) -> HTMLResponse:
    """Conversational analytics — the page talks to ``/api/chat/*``.

    F-1 · ``chat_page_surface`` is the one page the shell's chat *sheet* is not
    rendered on: this page already is a chat surface, and a second hidden copy
    of the same composer would only duplicate ids and accessible names.  The
    flag is set here rather than in the template because a child template's
    top-level ``{% set %}`` is not visible to ``base.html``.
    """
    return _render(request, "chat.html", {"chat_page_surface": True})


@router.post("/theme", include_in_schema=False)
async def choose_theme(
    request: Request, db: AsyncSession = Depends(get_db)
) -> RedirectResponse:
    """Store the theme choice on the profile, then return to the same page.

    A plain form POST — no JavaScript is involved, so this is also the whole
    mechanism with scripting off.  The write is best effort: a database that
    refuses the row must not turn a click into a 500, and the redirect carries
    the choice in the query string either way, so the switch is immediate and
    ``theme.js`` can remember it in the cookie as well.

    The page to come back to is a form field, so it is validated before it is
    handed to a redirect: only a rooted, same-origin path is honoured.
    """
    try:
        form = await request.form()
    except Exception as exc:  # noqa: BLE001
        log.warning("theme form unreadable (%s)", exc)
        return RedirectResponse("/", status_code=303)
    theme = str(form.get("theme") or "")
    target = _safe_next_path(str(form.get("next") or ""))
    if theme not in _THEME_NAMES:
        return RedirectResponse(target, status_code=303)
    try:
        await _record_profile_theme(request, db, theme)
    except Exception as exc:  # noqa: BLE001
        # As with the dismissal: the click is not lost, the choice is simply
        # remembered by this browser only.  The session is rolled back so a
        # half-failed transaction cannot poison the redirect (KI-026).
        log.warning("theme choice could not be persisted (%s)", exc)
        await _discard_failed_read(db)
    return RedirectResponse(_with_theme(target, theme), status_code=303)


@router.get("/favicon.ico", include_in_schema=False)
async def favicon() -> RedirectResponse:
    """Browsers ask for this even when the page declares an SVG icon.

    Without it every page logs a 404 in the console, which buries the real
    errors.  The declared icon is ``/static/favicon.svg``; this only catches
    clients that still probe the legacy path.
    """
    return RedirectResponse("/static/favicon.svg", status_code=307)


@router.get("/insights", response_class=HTMLResponse, include_in_schema=False)
async def page_insights(
    request: Request,
    service: AnalyticsService = ServiceDep,
    period: str | None = Query(None),
) -> HTMLResponse:
    """Lifetime insights: monthly trend, day-of-week, platforms, skip rate.

    The window is resolved here so the stats home renders with real rows on first paint instead of
    asking each panel for a fragment (C-2). A failed stats query degrades to ``None`` and the panels
    fall back to the fragment routes, which is the same discipline the rest of the page follows.

    The C-3 mood map follows the same shape: resolved here, rendered server-side from the period's
    own rows, and degraded to ``None`` (the partial renders nothing) if its query fails.

    The C-9 recent-sound radar follows it too: one service call returns both the period's six
    feature means and the previous period's, and ``None`` here means the query failed — the
    partial's own empty state is what an empty *period* renders.

    The C-14 streak calendar is a year by definition, not by the page's period: it is resolved
    here too, and degrades to ``None`` the same way.
    """
    context = _period_context(period)
    data = await _safe(
        request, service.insights_summary, _empty_insights(), what="insights_summary"
    )
    home = await _safe(
        request,
        lambda: service.stats_home(period_days=context["period"]),
        None,
        what="stats_home",
    )
    # C-22 · the monthly trend is the page's window too.  It read the whole
    # archive while every sibling card honoured the selector, so ?period=7d
    # showed three month-buckets under a seven-day label.
    windowed_monthly = await _safe(
        request,
        lambda: service.monthly_trend(period_days=context["period"]),
        None,
        what="monthly_trend",
    )
    if windowed_monthly is not None:
        data = data.model_copy(update={"monthly_trend": windowed_monthly})
    # The page's KPI bento must speak the same window as its ranked lists: it
    # used to render lifetime totals under a "· 7 days" label while the lists
    # below were windowed (round-4 critic, major).
    period_stats = await _safe(
        request,
        lambda: service.period_totals(context["period"]),
        _EMPTY_TOTAL_STATS,
        what="stats_bar",
    )
    platform_families = await _safe(
        request, lambda: service.platform_families(), [], what="platform_families"
    )
    mood_map = await _safe(
        request,
        lambda: service.mood_map(period_days=context["period"]),
        None,
        what="mood_map",
    )
    clock = await _safe(request, service.listening_clock, None, what="listening_clock")
    tempo = await _safe(
        request,
        lambda: service.tempo_breakdown(period_days=context["period"]),
        None,
        what="tempo_breakdown",
    )
    radar = await _safe(
        request,
        lambda: service.recent_sound_radar(period_days=context["period"]),
        None,
        what="recent_sound_radar",
    )
    streak_calendar = await _safe(
        request, lambda: service.streak_calendar(), None, what="streak_calendar"
    )
    return _render(
        request,
        "insights.html",
        {
            "data": data,
            "stats_home": home,
            "period_stats": period_stats,
            "platform_families": platform_families,
            "mood_map": mood_map,
            "clock": clock,
            "tempo_breakdown": tempo,
            "sound_radar": radar,
            "streak_calendar": streak_calendar,
            **context,
            # F-2 · every number on this page is counted over one window.
            "chat_context": period_surface(context["period"], context["period_label"]),
        },
    )


#: C-10 · "the read failed", which is not "there is no such session": the page
#: renders the degraded banner for the first and 404s the second, the same
#: three-way distinction ``/playlist/<id>`` makes (D-2).
_SESSION_READ_FAILED = object()


async def load_session_detail(
    address: str,
    *,
    days: int,
    gap_minutes: int,
    limit: int = SESSION_PLAYS_LIMIT,
) -> dict[str, Any] | None:
    """Read one listening session, off the event loop (C-10).

    The session analyses live in :mod:`spotify_ai.services.insight_service` —
    sync SQL over a sync session, which is what the insight routes already run in
    a worker thread — and a session's plays are one of them.  Reading them
    *through* that service rather than re-deriving the islands here is what keeps
    the detail page and the summary that links to it delimited by one rule.

    ``None`` means "this page has no session to show", which is two cases that
    are answered the same way: no session starts at the address in the ``days``
    window, and an address this app never minted (a truncated or hand-edited
    token).  Neither is a *failed read* — that is the caller's ``_safe``
    fallback — and neither may quietly render some other session.
    """
    try:
        started_at = decode_session_address(address)
    except InvalidCursor:
        return None
    if started_at is None:
        return None

    def _run() -> dict[str, Any] | None:
        with sync_session_factory() as db:
            return InsightService.session_detail(
                db, started_at, days=days, gap_minutes=gap_minutes, limit=limit
            )

    return await asyncio.to_thread(_run)


@router.get("/insights/session", response_class=HTMLResponse, include_in_schema=False)
async def page_session(
    request: Request,
    session: str = Query(
        ...,
        description=(
            "The session's address, as the insight card's links carry it "
            "(an opaque token for its start instant)"
        ),
    ),
    days: int = Query(90, ge=1, le=3650),
    gap_minutes: int = Query(
        configured_gap_minutes(), ge=SESSION_GAP_FLOOR, le=SESSION_GAP_CEILING
    ),
) -> HTMLResponse:
    """One listening session: its tracks, in order (C-10).

    The session is a *sitting*, and the page is what makes the summary's numbers
    checkable: the plays come back in the order they were heard, each with the
    clock time it started, and the tracks played more than once inside the
    session are called out — the "what gets repeated inside one" half of the
    item.  The header states the definition the sessions were cut with (the gap
    in minutes) and the window they were cut from, because a session's length is
    a function of both.

    A window and gap that no longer produce this session is a 404 — the address
    names the session by its start instant, and a *database* that could not be
    read is not a 404: it renders the degraded banner, because "we could not
    look" and "it is not there" are different answers (the rule every page here
    follows).
    """
    if _db_offline(request):
        detail: Any = _SESSION_READ_FAILED
    else:
        detail = await _safe(
            request,
            lambda: load_session_detail(session, days=days, gap_minutes=gap_minutes),
            _SESSION_READ_FAILED,
            what="session_detail",
        )
    return _render(
        request,
        "session.html",
        {
            "session": detail if detail is not _SESSION_READ_FAILED else None,
            "session_read_failed": detail is _SESSION_READ_FAILED,
            "address": session,
            "days": days,
            "gap_minutes": gap_minutes,
        },
        status_code=404 if detail is None else 200,
    )


#: The bounds a year request is validated against.  Deliberately wide: a year
#: outside C-12's promised range is not a client error, it is a year this app
#: holds nothing for, and the page says so (C-12's honest empty state).  These
#: bounds only keep a nonsense value (``?year=-5``, ``?year=99999``) from
#: reaching the SQL, where it would be a 500 instead of an explanation.
YEAR_QUERY_MIN = 1000
YEAR_QUERY_MAX = 2999

#: How long a browser may keep a rendered export.  ``private`` because the file
#: is one account's listening; the ``ETag`` is what actually decides, so an hour
#: is only the fallback for a client that ignores validators.
_YEAR_EXPORT_CACHE_CONTROL = "private, max-age=3600"

#: Why an export can be drawn while the numbers could not be read.  Named once so
#: the SVG and the PDF say the same sentence about the same failure.
_EXPORT_UNREADABLE_REASON = (
    "The listening database could not be read, so nothing here was measured."
)


def _export_timezone() -> str:
    """The display timezone for an export of a year whose read failed."""
    try:
        return Settings().display_timezone or "UTC"
    except Exception:  # noqa: BLE001 — a broken setting is not a failed export
        return "UTC"


def _year_export_response(
    request: Request, suffix: str, review_payload: Any
) -> Response:
    """One rendered export as a download, with a validator (C-12).

    ``Content-Disposition: attachment`` because this *is* a file the owner asked
    to keep; the page links to it with ``download`` for the same reason.
    """
    export = render_year_export(review_payload, suffix)
    etag = export_etag(export.content)
    headers = {
        "ETag": etag,
        "Cache-Control": _YEAR_EXPORT_CACHE_CONTROL,
        "Content-Disposition": f'attachment; filename="{export.filename}"',
    }
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return Response(
        content=export.content, media_type=export.media_type, headers=headers
    )


@router.get("/year-in-review", response_class=HTMLResponse, include_in_schema=False)
async def page_year_in_review(
    request: Request,
    service: AnalyticsService = ServiceDep,
    year: int | None = Query(None, ge=YEAR_QUERY_MIN, le=YEAR_QUERY_MAX),
) -> HTMLResponse:
    """C-12 · one calendar year of listening, on demand, with its export.

    The year is resolved in the service against the *data* (the newest year it
    holds when nothing is asked for).  A failed read degrades to ``None``, which
    the page reports as a degraded region rather than a 500 — the same discipline
    every other surface here follows.  A year with no listening is not a failure:
    the payload carries ``has_data=False`` and the honest sentence, and the page
    renders that empty state.
    """
    review = await _safe(
        request,
        lambda: service.year_in_review(year),
        None,
        what="year_in_review",
    )
    return _render(
        request,
        "year_review.html",
        {"review": review, "requested_year": year},
    )


@router.get("/year-in-review/export.svg", include_in_schema=False)
async def year_in_review_export_svg(
    request: Request,
    service: AnalyticsService = ServiceDep,
    year: int | None = Query(None, ge=YEAR_QUERY_MIN, le=YEAR_QUERY_MAX),
) -> Response:
    """C-12 · the year-in-review poster as a real, downloadable SVG image.

    The drawing is Python, not a screenshot: this app's deployed image has no
    browser in it (see :mod:`spotify_ai.web.year_review_export`).  An unreadable
    database still answers with a real image — the honest empty state — because a
    download that 500s is not a file at all.
    """
    review = await _safe(
        request, lambda: service.year_in_review(year), None, what="year_in_review"
    )
    if review is None:
        review = unavailable_review(year, _export_timezone(), _EXPORT_UNREADABLE_REASON)
    return _year_export_response(request, "svg", review)


@router.get("/year-in-review/export.pdf", include_in_schema=False)
async def year_in_review_export_pdf(
    request: Request,
    service: AnalyticsService = ServiceDep,
    year: int | None = Query(None, ge=YEAR_QUERY_MIN, le=YEAR_QUERY_MAX),
) -> Response:
    """C-12 · the same review as a real, one-page, printable PDF.

    Same payload, same rules, different medium: the two exports cannot disagree
    about a number because they are handed the same object.
    """
    review = await _safe(
        request, lambda: service.year_in_review(year), None, what="year_in_review"
    )
    if review is None:
        review = unavailable_review(year, _export_timezone(), _EXPORT_UNREADABLE_REASON)
    return _year_export_response(request, "pdf", review)


@router.get("/library", response_class=HTMLResponse, include_in_schema=False)
async def page_library(
    request: Request,
    service: AnalyticsService = ServiceDep,
    q: str | None = Query(None),
    sort: str | None = Query(None),
    library_filter: str | None = Query(None, alias="filter"),
) -> HTMLResponse:
    """The library: every playlist as a cover card, with the sort/filter sheet (D-1).

    **State lives in the URL.**  ``?q=``, ``?sort=``, ``?filter=`` and the six
    D-4 filters (``?bpm_min=&bpm_max=&genre=&mood=&popularity_min=&decade=&
    year=``) are the page's whole state: the sheets render plain ``<a href>``
    links built by :func:`library_href` and :func:`track_filter_context` (both
    ``urlencode``-escaped, so a search for ``rock & roll`` survives), the search
    box is an ordinary GET form, and nothing here needs JavaScript.  A back tap
    therefore restores the previous sort, filter, search and filter set, and a
    copied link reproduces the screen — the two halves of D-1's "shareable and
    back-navigable" criterion, now covering D-4's filters too.

    **Both halves are resolved server-side.**  An unknown ``sort``/``filter``
    resolves to the canonical default and the response says it fell back, and the
    grid itself is filtered and ordered by the database
    (:func:`spotify_ai.db.queries.library_grid`), not by the client.  A D-4 filter
    narrows the shelf to the playlists that *contain* a matching track, and the
    counts in the sheet narrow with it.

    A failed read degrades to an empty grid with the chips still rendered — the
    same discipline every other page here follows.
    """
    state = _library_state(sort, library_filter)
    term = (q or "").strip()
    filters = resolve_track_filters(request.query_params)
    grid = await _safe(
        request,
        lambda: service.library_grid(
            sort=state["sort"],
            ownership=state["filter"],
            query=term,
            **filter_kwargs(filters),
        ),
        LibraryGrid(query=term, sort=state["sort"], filter=state["filter"]),
        what="library_grid",
    )
    # The genre chips name tags the library actually carries, so a tap cannot ask
    # for a tag nothing has; the read is cached (see ``AnalyticsService.genre_tags``).
    tags = await _safe(request, lambda: service.genre_tags(), [], what="genre_tags")
    base_params: dict[str, str] = {"sort": state["sort"], "filter": state["filter"]}
    if term:
        base_params["q"] = term
    # Paginate the grid server-side: the owner's library holds >1,100 playlists,
    # and rendering every card at once made /library a 2 MB document with
    # thousands of controls.  Page state is in the URL like every other filter.
    page_size = 60
    all_cards = list(getattr(grid, "cards", []) or [])
    pages = max(1, (len(all_cards) + page_size - 1) // page_size)
    try:
        page = max(1, int(request.query_params.get("page", "1")))
    except TypeError, ValueError:
        page = 1
    page = min(page, pages)
    visible_cards = all_cards[(page - 1) * page_size : page * page_size]

    def _page_url(target: int) -> str:
        items = [
            (key, value)
            for key, value in request.query_params.multi_items()
            if key != "page"
        ]
        if target > 1:
            items.append(("page", str(target)))
        return "/library" + (f"?{urlencode(items)}" if items else "")

    # Count Liked Songs from saved_tracks so /library pins a first-class
    # "Liked Songs" card right above the playlist grid.
    async def _count_liked() -> int:
        from spotify_ai.db.session import async_session_factory

        async with async_session_factory() as db_sess:
            val = (
                await db_sess.execute(text("SELECT COUNT(*) FROM saved_tracks"))
            ).scalar()
            return int(val or 0)

    liked_count = await _safe(request, _count_liked, 0, what="liked_count")

    return _render(
        request,
        "library.html",
        {
            "grid": grid,
            "liked_count": liked_count,
            "visible_cards": visible_cards,
            "page": page,
            "pages": pages,
            "page_size": page_size,
            "prev_page_url": _page_url(page - 1) if page > 1 else None,
            "next_page_url": _page_url(page + 1) if page < pages else None,
            **state,
            **track_filter_context(
                filters,
                path="/library",
                base_params=base_params,
                genre_tags=tags or [],
            ),
        },
    )


@router.get("/library/liked", response_class=HTMLResponse, include_in_schema=False)
async def page_library_liked(
    request: Request,
    q: str | None = Query(None),
    sort: str = Query("recent"),
    page: int = Query(1, ge=1),
) -> HTMLResponse:
    """Full-page Liked Songs view under Playlists (backed by ``saved_tracks``)."""
    term = (q or "").strip()
    sort_key = sort if sort in ("recent", "title", "artist") else "recent"
    order_sql = {
        "recent": "st.added_at DESC NULLS LAST, st.position ASC",
        "title": "LOWER(t.name) ASC, st.added_at DESC NULLS LAST",
        "artist": "LOWER(COALESCE(a.name, '')) ASC, LOWER(t.name) ASC",
    }[sort_key]
    page_size = 50
    offset = (page - 1) * page_size

    async def _load_liked() -> tuple[int, list[dict[str, Any]]]:
        from spotify_ai.db.session import async_session_factory

        async with async_session_factory() as db_sess:
            where = ""
            params: dict[str, Any] = {"limit": page_size, "offset": offset}
            if term:
                where = "WHERE LOWER(t.name) LIKE :pat OR LOWER(a.name) LIKE :pat"
                params["pat"] = f"%{term.lower()}%"

            total = int(
                (
                    await db_sess.execute(
                        text(
                            f"""
                            SELECT COUNT(*)
                            FROM saved_tracks st
                            JOIN tracks t ON t.id = st.track_id
                            LEFT JOIN artists a ON a.id = t.artist_id
                            {where}
                            """
                        ),
                        params,
                    )
                ).scalar()
                or 0
            )
            rows = (
                (
                    await db_sess.execute(
                        text(
                            f"""
                        SELECT
                            t.id AS track_id,
                            t.name AS track_name,
                            t.spotify_uri AS spotify_uri,
                            t.duration_ms AS duration_ms,
                            COALESCE(a.name, 'Unknown artist') AS artist_name,
                            COALESCE(al.name, '') AS album_name,
                            st.added_at AS added_at
                        FROM saved_tracks st
                        JOIN tracks t ON t.id = st.track_id
                        LEFT JOIN artists a ON a.id = t.artist_id
                        LEFT JOIN albums al ON al.id = t.album_id
                        {where}
                        ORDER BY {order_sql}
                        LIMIT :limit OFFSET :offset
                        """
                        ),
                        params,
                    )
                )
                .mappings()
                .all()
            )
            items: list[dict[str, Any]] = []
            for row in rows:
                uri = str(row["spotify_uri"] or "")
                sid = uri.rsplit(":", 1)[-1] if uri.startswith("spotify:track:") else ""
                added = row["added_at"]
                items.append(
                    {
                        "track_id": row["track_id"],
                        "name": row["track_name"],
                        "artist": row["artist_name"],
                        "album": row["album_name"],
                        "uri": uri,
                        "spotify_id": sid,
                        "spotify_url": f"https://open.spotify.com/track/{sid}"
                        if sid
                        else None,
                        "duration_ms": row["duration_ms"],
                        "added_at": added.date().isoformat() if added else "",
                    }
                )
            return total, items

    total, tracks = await _safe(
        request, _load_liked, (0, []), what="library_liked_tracks"
    )
    pages = max(1, (total + page_size - 1) // page_size)
    page = min(page, pages)

    def _liked_url(target: int) -> str:
        qs: list[tuple[str, str]] = []
        if term:
            qs.append(("q", term))
        if sort_key != "recent":
            qs.append(("sort", sort_key))
        if target > 1:
            qs.append(("page", str(target)))
        return "/library/liked" + (f"?{urlencode(qs)}" if qs else "")

    return _render(
        request,
        "liked.html",
        {
            "tracks": tracks,
            "total": total,
            "query": term,
            "sort": sort_key,
            "page": page,
            "pages": pages,
            "page_size": page_size,
            "prev_page_url": _liked_url(page - 1) if page > 1 else None,
            "next_page_url": _liked_url(page + 1) if page < pages else None,
        },
    )


# ---------------------------------------------------------------------------
# D-10 · a playlist's chosen cover — the picker, and the image it serves
# ---------------------------------------------------------------------------
# The store (``spotify_ai.db.playlist_covers``) answers in *codes*; the wording
# is here, on the page side, so a code can be asserted on and a sentence can be
# reworded without touching the store.  Three of these are the store's own
# refusals (``upload_rejection``); the last two are the ones only a request can
# discover — an album this playlist does not hold, and a database that would not
# take the row.  Every one of them is reachable, so none is dead wording.
_COVER_ERRORS: dict[str, str] = {
    "empty-upload": "No image was selected. Choose a file, then submit again.",
    "too-large": (
        f"That image is larger than the {playlist_covers.UPLOAD_MAX_BYTES // (1024 * 1024)} MB "
        "cover limit. A cover renders small, so a smaller image loses nothing."
    ),
    "not-an-image": (
        "That file is not a PNG, JPEG, GIF or WebP — the type is read from the "
        "file's own bytes, and SVG is refused because a cover is served from "
        "this site's own origin."
    ),
    "not-candidate": (
        "That album is not in this playlist, so its artwork is not one of the "
        "candidates. Pick one of the albums this playlist holds."
    ),
    "store-unavailable": (
        "The database refused the change, so nothing was stored and the cover is "
        "what it was. Try again when the database answers."
    ),
}

#: What a successful change says.  ``?result=`` carries one code and the page
#: renders whichever table holds it, so the success half and the refusal half
#: are one mechanism rather than two.
_COVER_NOTES: dict[str, str] = {
    "album": "The cover now comes from that album's artwork.",
    "upload": "The cover is now the image you uploaded.",
    "reset": "The cover is back to the generated one.",
}

#: How many candidates the picker asks for.  The store clamps as well; the page
#: asks for its own default so the two limits cannot drift apart silently.
_COVER_CANDIDATES_LIMIT = playlist_covers.COVER_CANDIDATES_LIMIT_DEFAULT


def _cover_redirect(playlist_id: int, result: str) -> RedirectResponse:
    """Send the picker back to itself, with the outcome in the query string.

    POST/redirect/GET on purpose: a reload after a write re-reads the stored row
    instead of re-submitting it, and ``result`` is the code the page turns into a
    sentence (``_COVER_ERRORS`` or ``_COVER_NOTES``).  The codes are this
    module's own literals, so nothing user-supplied reaches the Location header.
    """
    return RedirectResponse(
        f"/playlist/{playlist_id}/cover?result={result}", status_code=303
    )


async def _cover_choice_or_none(db: AsyncSession, playlist_id: int) -> Any:
    """The stored cover choice, or ``None`` when there is none *or it is unreadable*.

    The two are one answer here on purpose: ``covers.playlist_covers`` is
    migration 015's table, so on a database where that additive migration has not
    been applied yet every read raises — and a card must still be an image, which
    is exactly the generated fallback D-1 already served.  The distinction is not
    lost: the picker page keeps it (``cover_unavailable``).
    """
    try:
        return await playlist_covers.cover_choice(db, playlist_id)
    except Exception as exc:  # noqa: BLE001
        await _discard_failed_read(db)
        log.info("cover %s: stored choice unreadable: %s", playlist_id, exc)
        return None


async def _cover_bytes_or_none(
    db: AsyncSession, playlist_id: int
) -> tuple[bytes, str] | None:
    """An uploaded cover's bytes and type, or ``None`` when unreadable (D-10)."""
    try:
        return await playlist_covers.cover_image_bytes(db, playlist_id)
    except Exception as exc:  # noqa: BLE001
        await _discard_failed_read(db)
        log.info("cover %s: stored bytes unreadable: %s", playlist_id, exc)
        return None


def _cover_image_response(
    request: Request, content: bytes | str, media_type: str, etag: str
) -> Response:
    """One cover image, revalidating on *etag* (the 304 is the whole point).

    ``private`` caching, deliberately: the response is one playlist's name or the
    owner's own upload, and a shared proxy has no business holding a page of a
    signed-in app.
    """
    headers = {"ETag": etag, "Cache-Control": _COVER_CACHE_CONTROL}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return Response(content=content, media_type=media_type, headers=headers)


async def _cover_picker_state(
    request: Request, db: AsyncSession, playlist_id: int
) -> dict[str, Any]:
    """Everything the picker renders, degrading instead of 500-ing (D-10).

    Three answers kept apart, exactly as the playlist page keeps them: the
    playlist is **not there** (``missing`` — the only 404), the reads worked, or a
    read **failed** (``read_failed``).  A database that could not be asked is not
    proof that a playlist is gone, so it is never a 404.

    ``cover_unavailable`` is narrower still and is the expected shape on a
    database whose ``covers`` schema predates this item: the *stored choice*
    could not be read while the candidates — which come from tables that have
    always been here — still could, so the picker offers them and says the
    current choice could not be read.
    """
    state: dict[str, Any] = {
        "name": None,
        "candidates": [],
        "choice": None,
        "missing": False,
        "read_failed": False,
        "cover_unavailable": False,
    }
    if _db_offline(request):
        state["read_failed"] = True
        return state
    try:
        name = await playlist_covers.playlist_name(db, playlist_id)
    except Exception as exc:  # noqa: BLE001
        await _discard_failed_read(db)
        log.warning("cover picker %s: name lookup failed: %s", playlist_id, exc)
        state["read_failed"] = True
        return state
    if name is None:
        state["missing"] = True
        return state
    state["name"] = name
    try:
        state["candidates"] = await playlist_covers.cover_candidates(
            db, playlist_id, limit=_COVER_CANDIDATES_LIMIT
        )
    except Exception as exc:  # noqa: BLE001
        await _discard_failed_read(db)
        log.info("cover picker %s: candidates unreadable: %s", playlist_id, exc)
        state["read_failed"] = True
    choice = await _cover_choice_or_none(db, playlist_id)
    if choice is None:
        # ``None`` means either "no row" or "the read failed"; ask the store once
        # more so the page can say which, rather than claiming there is no choice
        # when it could not look.  (``library_cover`` does not need the
        # distinction — a missing choice and an unreadable one both mean "draw
        # the generated cover".)
        try:
            state["choice"] = await playlist_covers.cover_choice(db, playlist_id)
        except Exception as exc:  # noqa: BLE001
            await _discard_failed_read(db)
            log.info("cover picker %s: stored choice unreadable: %s", playlist_id, exc)
            state["cover_unavailable"] = True
    else:
        state["choice"] = choice
    return state


@router.get("/library/cover/{playlist_id}", include_in_schema=False)
async def library_cover(
    request: Request,
    playlist_id: int,
    db: AsyncSession = Depends(get_db),
) -> Response:
    """One playlist's cover image — the chosen one, or the generated (D-1, D-10).

    D-1 drew every cover from the playlist's id and name.  D-10 makes this route
    the one place a **stored choice** becomes a response: an album the playlist
    already holds (its deterministic candidate artwork) or an uploaded image.  No
    stored row means the generated cover, which is unchanged — so a card is never
    a broken image, on any of the three paths.

    The name lookup is the 404 (a playlist that is not there has no cover), and it
    is a point lookup by primary key — that is what puts a readable monogram on
    the generated cover.  ``loading="lazy"`` on the cards means only the covers a
    phone is actually showing are fetched.

    ``private`` caching, deliberately: the response is one playlist's name or the
    owner's own upload, and a shared proxy has no business holding a page of a
    signed-in app.  The ``ETag`` is derived from the same inputs as the drawing —
    id and name for the generated one, the album (and its name) or the upload's
    timestamp and size for a chosen one — so a renamed playlist, a different
    album, or a replaced image all revalidate, and a repeat scroll is a 304.
    """
    name: str | None = None
    choice: Any = None
    if not _db_offline(request):
        try:
            stmt = select(UserPlaylist.name).where(UserPlaylist.id == playlist_id)
            name = (await db.execute(stmt)).scalar_one_or_none()
        except Exception as exc:  # noqa: BLE001
            log.warning("library cover %s: name lookup failed: %s", playlist_id, exc)
            await _discard_failed_read(db)
        else:
            if name is None:
                return Response(status_code=404)
            choice = await _cover_choice_or_none(db, playlist_id)

    if choice is not None and choice.source == playlist_covers.COVER_SOURCE_ALBUM:
        if choice.album_id is not None:
            album_name = choice.album_name or ""
            return _cover_image_response(
                request,
                album_cover_svg(choice.album_id, album_name),
                "image/svg+xml",
                cover_etag_for("album", choice.album_id, album_name),
            )
    elif choice is not None and choice.source == playlist_covers.COVER_SOURCE_UPLOAD:
        stored = await _cover_bytes_or_none(db, playlist_id)
        if stored is not None:
            data, mime = stored
            return _cover_image_response(
                request,
                data,
                mime,
                cover_etag_for("upload", playlist_id, choice.updated_at, len(data)),
            )

    # A degraded database still gets an image: the cover is drawn from the id
    # alone (the monogram falls back), rather than leaving every card broken.
    etag = cover_etag(playlist_id, name or "")
    return _cover_image_response(
        request, cover_svg(playlist_id, name or ""), "image/svg+xml", etag
    )


@router.get("/album/cover/{album_id}", include_in_schema=False)
async def album_cover(
    request: Request,
    album_id: int,
    db: AsyncSession = Depends(get_db),
) -> Response:
    """One album's candidate artwork, drawn deterministically (D-10).

    The picker's candidates are album *rows* the playlist already contains, and
    this database carries no artwork URL or image bytes for any album, so the
    image is :func:`spotify_ai.web.covers.album_cover_svg`'s deterministic
    drawing — the same discipline D-1's playlist covers follow.  A real artwork
    URL would become a third source in ``covers.playlist_covers`` and this route
    would serve it instead; nothing about the choice changes.

    No playlist is involved, so the only 404 is an album this database does not
    have.  The ``ETag`` is the album's id and name — the drawing's own inputs —
    so a renamed album repaints and a repeat scroll is a 304.
    """
    name: str | None = None
    if not _db_offline(request):
        try:
            stmt = select(Album.name).where(Album.id == album_id)
            name = (await db.execute(stmt)).scalar_one_or_none()
        except Exception as exc:  # noqa: BLE001
            log.warning("album cover %s: name lookup failed: %s", album_id, exc)
            await _discard_failed_read(db)
        else:
            if name is None:
                return Response(status_code=404)
    return _cover_image_response(
        request,
        album_cover_svg(album_id, name or ""),
        "image/svg+xml",
        cover_etag_for("album", album_id, name or ""),
    )


@router.get(
    "/playlist/{playlist_id}/cover",
    response_class=HTMLResponse,
    include_in_schema=False,
)
async def page_playlist_cover(
    request: Request,
    playlist_id: int,
    db: AsyncSession = Depends(get_db),
    result: str | None = Query(None),
) -> HTMLResponse:
    """The cover picker for one playlist (D-10).

    The acceptance line's own surface: *"a cover can be chosen from candidate
    artwork already in the DB"*.  The candidates are the albums this playlist's
    own tracks belong to (``playlist_covers.cover_candidates``), most-represented
    first, each shown through ``/album/cover/<id>``; choosing one stores the
    album, and the card's own image route (``/library/cover/<id>``) serves it from
    then on.

    An uploaded image is the store's *real bytes* half — the type is sniffed from
    the bytes, never taken from the client's declared content type.  Both writes
    are plain form POSTs (the upload is ``multipart/form-data``), so the whole
    picker works with scripting off; each answers with a redirect back here, and
    ``?result=`` is the outcome the page turns into a sentence.

    The playlist's *current* cover is shown through the same image route the grid
    uses, so what the owner sees here is what the cards will show.
    """
    state = await _cover_picker_state(request, db, playlist_id)
    return _render(
        request,
        "playlist_cover.html",
        {
            "playlist_id": playlist_id,
            "playlist_name": state["name"],
            "candidates": state["candidates"],
            "choice": state["choice"],
            "cover_read_failed": state["read_failed"],
            "cover_unavailable": state["cover_unavailable"],
            "cover_error": _COVER_ERRORS.get(result or ""),
            "cover_note": _COVER_NOTES.get(result or ""),
        },
        status_code=404 if state["missing"] else 200,
    )


@router.post("/playlist/{playlist_id}/cover/album", include_in_schema=False)
async def choose_album_cover(
    request: Request,
    playlist_id: int,
    db: AsyncSession = Depends(get_db),
    album_id: int = Form(0),
) -> RedirectResponse:
    """Set the playlist's cover from an album it already holds (D-10).

    The store refuses an album the playlist does not contain (``is_candidate``)
    rather than storing a cover that could never be reproduced, and this route
    turns that refusal into ``not-candidate`` — the acceptance's own invariant,
    stated back to the reader instead of assumed.
    """
    if _db_offline(request):
        return _cover_redirect(playlist_id, "store-unavailable")
    try:
        chosen = await playlist_covers.set_album_cover(db, playlist_id, album_id)
    except Exception as exc:  # noqa: BLE001
        await _discard_failed_read(db)
        log.warning("cover album choice %s: %s", playlist_id, exc)
        return _cover_redirect(playlist_id, "store-unavailable")
    log.info(
        "cover album choice: playlist=%s album=%s stored=%s",
        playlist_id,
        album_id,
        chosen,
    )
    return _cover_redirect(playlist_id, "album" if chosen else "not-candidate")


@router.post("/playlist/{playlist_id}/cover/upload", include_in_schema=False)
async def upload_playlist_cover(
    request: Request,
    playlist_id: int,
    db: AsyncSession = Depends(get_db),
    image: UploadFile | None = File(None),
) -> RedirectResponse:
    """Store an uploaded image as the playlist's cover (D-10).

    The bytes are read first and judged by :func:`upload_rejection` — nothing
    selected, too large, or not one of the four raster types — and only then
    stored, with the type *sniffed from the bytes*.  The client's declared
    ``Content-Type`` and file name are never consulted.
    """
    if _db_offline(request):
        return _cover_redirect(playlist_id, "store-unavailable")
    data = b""
    if image is not None:
        try:
            data = await image.read()
        except Exception as exc:  # noqa: BLE001
            log.warning("cover upload %s: body unreadable: %s", playlist_id, exc)
            data = b""
    refusal = playlist_covers.upload_rejection(data)
    if refusal is not None:
        return _cover_redirect(playlist_id, refusal)
    mime = playlist_covers.sniff_image_mime(data)
    if mime is None:  # unreachable after upload_rejection, kept as the guard
        return _cover_redirect(playlist_id, "not-an-image")
    try:
        await playlist_covers.set_upload_cover(db, playlist_id, data, mime)
    except Exception as exc:  # noqa: BLE001
        await _discard_failed_read(db)
        log.warning("cover upload %s: store failed: %s", playlist_id, exc)
        return _cover_redirect(playlist_id, "store-unavailable")
    log.info("cover upload: playlist=%s bytes=%s mime=%s", playlist_id, len(data), mime)
    return _cover_redirect(playlist_id, "upload")


@router.post("/playlist/{playlist_id}/cover/reset", include_in_schema=False)
async def reset_playlist_cover(
    request: Request,
    playlist_id: int,
    db: AsyncSession = Depends(get_db),
) -> RedirectResponse:
    """Drop the chosen cover, returning the playlist to the generated one (D-10).

    A delete, not a stored ``generated`` value: "no row means the generated
    cover" is the schema's own rule, so the reset cannot leave a row that claims
    a cover nothing draws.  A playlist that never had a choice is not an error.
    """
    if _db_offline(request):
        return _cover_redirect(playlist_id, "store-unavailable")
    try:
        await playlist_covers.clear_cover(db, playlist_id)
    except Exception as exc:  # noqa: BLE001
        await _discard_failed_read(db)
        log.warning("cover reset %s: %s", playlist_id, exc)
        return _cover_redirect(playlist_id, "store-unavailable")
    log.info("cover reset: playlist=%s", playlist_id)
    return _cover_redirect(playlist_id, "reset")


@router.get("/recommend", response_class=HTMLResponse, include_in_schema=False)
async def page_recommend(request: Request) -> HTMLResponse:
    """Recommendation workbench — backed by ``/api/ui/recommend/*``."""
    return _render(request, "recommend.html")


# ── E-3 · the artist discography — E-1's door, with the list behind it ─────────
# Registered **above** E-1's ``HUB_PATH + "/{slug}"`` route on purpose: that
# pattern matches this exact path too, and Starlette resolves routes in
# registration order, so the generic "results are not built yet" entry screen
# would shadow the delivered surface.  The order of these two decorators is
# therefore load-bearing, and ``tests/test_discovery_hub.py`` asserts that the
# discography card's href answers with the real list.
#
# Both pages read only our own tables (E-3's first criterion): the picker is one
# statement over ``artists``/``tracks``/``listening_history``, and the detail is
# two — a header and one ordered row statement — with the marks, the coverage
# statement and the playlist preview all derived from that single row set, so
# the page cannot show a list and a count that disagree.

_DISCOGRAPHY_SLUG = "discography"

#: The sentinel ``_safe`` returns when the *read* failed, as distinct from
#: ``None``, which means the catalogue has no such artist.  The two must not be
#: conflated: an unreadable database is not proof that the artist is gone, so
#: only the second answers 404 (the rule D-2's playlist page follows).
_DISCOGRAPHY_READ_FAILED = object()


def _discography_entry() -> Any:
    """E-1's registry row for this surface — the door's own label and sentence.

    Read from the registry rather than retyped here, so the card on the hub and
    the screen behind it keep stating the same one sentence (E-1's contract).
    """
    return entry_point(_DISCOGRAPHY_SLUG)


@router.get(
    HUB_PATH + "/" + _DISCOGRAPHY_SLUG,
    response_class=HTMLResponse,
    include_in_schema=False,
)
async def page_discography(
    request: Request,
    service: AnalyticsService = ServiceDep,
    q: str | None = Query(None, max_length=120),
) -> HTMLResponse:
    """Pick an artist, from a ranked list of the ones we hold material for (E-3).

    ``?q=`` filters by artist name — the search box is an ordinary GET form, so
    the page needs no JavaScript and a pasted link reproduces the screen, the
    rule D-1 set for the library.  The filter is one ``ILIKE`` on one column in
    :func:`spotify_ai.db.queries.discography_artists`; it is not E-9's
    catalogue-wide field, which lives in the shell.

    A failed read renders the degraded state with the rule and the gaps still
    stated — an empty list is never allowed to look like "you have no artists".
    """
    entry = _discography_entry()
    term = (q or "").strip()
    artists: list[Any] = []
    if not _db_offline(request):
        artists = await _safe(
            request,
            lambda: service.discography_artists(query=term or None),
            [],
            what="discography_artists",
        )
    return _render(
        request,
        "discography.html",
        {
            "entry": entry,
            "hub_path": HUB_PATH,
            "artists": artists,
            "query": term,
            "order_description": discography_copy.order_description(),
            "coverage_scope": discography_copy.COVERAGE_SCOPE,
        },
    )


@router.get(
    HUB_PATH + "/" + _DISCOGRAPHY_SLUG + "/{artist_id}",
    response_class=HTMLResponse,
    include_in_schema=False,
)
async def page_discography_artist(
    request: Request,
    artist_id: int,
    service: AnalyticsService = ServiceDep,
    limit: int = Query(DISCOGRAPHY_TRACKS_LIMIT_DEFAULT, ge=1),
) -> HTMLResponse:
    """One artist's whole discography, ordered, marked and stated (E-3).

    “No such artist” is a 404 and “we hold nothing by this artist” is a page
    that says so — the distinction C-6 established, kept here because the two
    lead to different next steps.

    ``?limit=`` exists so the capped path is reachable and testable; the
    coverage block states the truncation in words rather than drawing a short
    list as if it were the whole catalogue.
    """
    entry = _discography_entry()
    offline = _db_offline(request)
    discography: Any = None
    if not offline:
        discography = await _safe(
            request,
            lambda: service.discography(artist_id, limit=limit),
            _DISCOGRAPHY_READ_FAILED,
            what="discography",
        )
    read_failed = discography is _DISCOGRAPHY_READ_FAILED
    if read_failed:
        discography = None
    coverage = discography.coverage if discography else None
    return _render(
        request,
        "discography_artist.html",
        {
            "entry": entry,
            "hub_path": HUB_PATH,
            "discography": discography,
            "artist_id": artist_id,
            "read_failed": read_failed,
            "albums_by_id": (
                {album.album_id: album for album in discography.albums}
                if discography
                else {}
            ),
            "album_less_heading": discography_copy.ALBUM_LESS_HEADING,
            "marks": discography_copy.MARKS,
            "mark_labels": discography_copy.MARK_LABELS,
            "mark_definitions": discography_copy.MARK_DEFINITIONS,
            "order_description": discography_copy.order_description(),
            "fallback_reason": (
                None
                if ALBUM_RELEASE_DATE_AVAILABLE
                else discography_copy.ORDER_FALLBACK_REASON
            ),
            "catalogue_gap": (
                discography_copy.catalogue_gap(coverage.tracks, coverage.albums)
                if coverage
                else None
            ),
            "truncation_gap": (
                discography_copy.truncated_gap(coverage.listed_tracks, coverage.tracks)
                if coverage and coverage.truncated
                else None
            ),
            "spotify_gap": (
                discography_copy.spotify_id_gap(
                    coverage.listed_tracks, coverage.with_spotify_id
                )
                if coverage
                else None
            ),
            "features_gap": (
                discography_copy.features_gap(
                    coverage.listed_tracks, coverage.with_features
                )
                if coverage
                else None
            ),
            "playlist_gate": discography_copy.PLAYLIST_GATE,
            "playlist_name": (
                discography_copy.playlist_name(discography.name)
                if discography
                else None
            ),
        },
        status_code=404
        if (discography is None and not offline and not read_failed)
        else 200,
    )


# ── E-1 · the discovery hub, and the entry points it names ────────────────────
# The hub and the five entry screens behind it.  Both routes are pure template
# renders: the five rows are a constant (``discovery.ENTRY_POINTS``), so the hub
# needs no seed selection and no page data to read, and an entry screen states
# which item (E-2…E-6) fills that surface's results rather than inventing a list.


@router.get(HUB_PATH, response_class=HTMLResponse, include_in_schema=False)
async def page_discover(request: Request) -> HTMLResponse:
    """The discovery hub: five named entry points, each one tap away (E-1)."""
    return _render(
        request,
        "discover.html",
        {
            "entry_points": ENTRY_POINTS,
            "hub_title": HUB_TITLE,
            "hub_subtitle": HUB_SUBTITLE,
        },
    )


@router.get(f"{HUB_PATH}/liked", response_class=HTMLResponse, include_in_schema=False)
async def fragment_discover_liked(
    request: Request, service: AnalyticsService = ServiceDep
) -> HTMLResponse:
    """The hub's Liked Songs rail, fetched by HTMX after the hub renders.

    Keeping this on its own fragment route is deliberate: the hub itself stays
    dependency-free (the "no service, no prior selection" contract that
    ``tests/test_discovery_hub.py`` pins), while the rail still shows the
    owner's newest saves without opening the library.
    """
    liked = await _safe(
        request,
        lambda: service.liked_tracks(limit=12),
        [],
        what="liked_tracks",
    )
    return _render(
        request,
        "partials/_discover_liked.html",
        {"liked_tracks": liked or []},
    )


# ── E-2 · Similar songs — the surface E-1's first card opens ──────────────────
# Registered *above* ``HUB_PATH/{slug}`` on purpose: FastAPI matches in
# registration order, so this exact path is E-2's screen and the door below keeps
# serving the four entry points whose results are still E-3…E-6's work.  A test
# pins that order — moving these two blocks silently returns the placeholder.

SIMILAR_PATH = f"{HUB_PATH}/{SURFACE_SLUG}"


@router.get(SIMILAR_PATH, response_class=HTMLResponse, include_in_schema=False)
async def page_similar(
    request: Request,
    q: str | None = None,
    seed: int | None = None,
    mood: str | None = None,
    service: AnalyticsService = ServiceDep,
) -> HTMLResponse:
    """Similar songs: seeded by one track, pre-filtered by one mood (E-2).

    Three stages on one route, because IMG-11 and IMG-12 are one flow: no seed
    is the chooser, a ``seed`` is the ranked list and the mood list above it.
    A missing track is a 404; a read that failed is *not* (that is C-5's rule,
    applied here) — it renders the surface's degraded state instead.
    """
    entry = entry_point(SURFACE_SLUG)
    chosen = mood_filter(mood)
    offline = _db_offline(request)

    if seed is None:
        return _render(
            request,
            "similar.html",
            await _similar_chooser_context(
                request, service, entry=entry, q=q or "", mood=chosen
            ),
        )

    similar = None
    read_failed = False
    if not offline:
        try:
            similar = await service.similar_songs(seed, mood=chosen.slug)
        except Exception as exc:  # noqa: BLE001
            read_failed = True
            log.warning("page query similar_songs failed (%s) — rendering empty", exc)
    if similar is None and not offline and not read_failed:
        raise HTTPException(status_code=404, detail=f"no track {seed}")

    return _render(
        request,
        "similar.html",
        await _similar_result_context(
            request,
            entry=entry,
            similar=similar,
            mood=chosen,
            read_failed=read_failed,
        ),
    )


async def _similar_chooser_context(
    request: Request,
    service: AnalyticsService,
    *,
    entry: Any,
    q: str,
    mood: Any,
) -> dict[str, Any]:
    """The chooser stage: E-9's track search, or the most-played tracks.

    A lookup that failed is stated on the page rather than raised: the chooser
    is reachable with the database down (E-1's test walks every card), so it has
    to render an answer either way.
    """
    term = q.strip()
    picks: list[Any] = []
    error: str | None = None
    if not _db_offline(request):
        try:
            page = await service.similar_seed_picks(term)
            picks = list(page.picks)
            term = page.query
        except Exception as exc:  # noqa: BLE001
            error = "The track lookup could not be read just now."
            log.warning("page query similar_seed_picks failed (%s)", exc)
    return {
        "entry": entry,
        "surface_path": SIMILAR_PATH,
        "stage": "pick",
        "mood": mood,
        "moods": MOODS,
        "picks": {"query": term, "picks": picks, "error": error},
        "similar": None,
        "handoff": None,
    }


async def _similar_result_context(
    request: Request,
    *,
    entry: Any,
    similar: Any,
    mood: Any,
    read_failed: bool,
) -> dict[str, Any]:
    """The results stage, including the *Create playlist* handoff (D-3).

    ``db_offline`` is widened to cover a read that failed: the surface must say
    it could not look rather than that there was nothing to find, and a failed
    read is not proof the seed's list is empty.
    """
    handoff: dict[str, Any] | None = None
    if similar is not None:
        rows = list(similar.rows)
        handoff = (
            create_playlist_handoff(
                request.app,
                seed_track_id=similar.seed.track_id,
                mood=mood,
                track_ids=[row.track_id for row in rows],
            )
            if rows
            else {
                "available": False,
                "url": None,
                "reason": (
                    "There is no list to hand over yet: this seed and mood "
                    "produced no rows."
                ),
            }
        )
    return {
        "entry": entry,
        "surface_path": SIMILAR_PATH,
        "stage": "result",
        "mood": mood,
        "moods": MOODS,
        "picks": None,
        "similar": similar,
        "handoff": handoff,
        "mood_dj_path": MOOD_DJ_PATH,
        "db_offline": _db_offline(request) or read_failed,
    }


# ── E-7 · Mood DJ / vibe radio — the session E-2's seed screen launches ──────
# Registered *above* ``HUB_PATH/{slug}`` for E-2's, E-3's, E-4's, E-5's and E-6's
# reason: FastAPI matches in registration order, so this exact path is E-7's
# screen and the generic "results are not built yet" door below never answers
# for it.  E-1's hub keeps its five cards (the roadmap fixes them), so E-7 is
# not a sixth: it is entered from E-2's seed screen, which already carries the
# seed the stream needs, with ``?seed=&mood=``.
#
# Two stages on one route, like E-2's: no seed is the picker (IMG-12's mood list
# plus E-2's most-played chooser), a seed is the stream.  The whole session —
# the mood, the length and the skip list — lives in the address, so a *Skip* is
# a plain link, the loop needs no script, and the back button undoes a skip.

MOOD_DJ_PATH = f"{HUB_PATH}/{MOOD_DJ_SURFACE_SLUG}"


@router.get(MOOD_DJ_PATH, response_class=HTMLResponse, include_in_schema=False)
async def page_mood_dj(
    request: Request,
    q: str | None = None,
    seed: int | None = None,
    mood: str | None = None,
    length: str | None = None,
    skipped: str | None = None,
    service: AnalyticsService = ServiceDep,
) -> HTMLResponse:
    """Mood DJ: one mood, one seed, a stream you skip through (E-7).

    No ``seed`` is the picker (the mood list and the seed chooser), a ``seed``
    is the stream.  A missing track is a 404; a read that failed is *not* — it
    renders the surface's degraded state instead, E-2's own rule.
    """
    chosen = mood_dj_load_mood(mood)
    size = mood_dj_length_value(length)
    offline = _db_offline(request)

    if seed is None:
        return _render(
            request,
            "mood_dj.html",
            await _mood_dj_picker_context(
                request, service, q=q or "", chosen=chosen, size=size
            ),
        )

    stream = None
    read_failed = False
    if not offline:
        try:
            stream = await service.mood_dj(
                seed, mood=chosen.slug, length=length, skipped=skipped
            )
        except Exception as exc:  # noqa: BLE001
            read_failed = True
            log.warning("page query mood_dj failed (%s) — rendering empty", exc)
    if stream is None and not offline and not read_failed:
        raise HTTPException(status_code=404, detail=f"no track {seed}")

    return _render(
        request,
        "mood_dj.html",
        _mood_dj_stream_context(
            request, stream=stream, chosen=chosen, size=size, read_failed=read_failed
        ),
    )


async def _mood_dj_picker_context(
    request: Request,
    service: AnalyticsService,
    *,
    q: str,
    chosen: Any,
    size: int,
) -> dict[str, Any]:
    """The picker stage: IMG-12's moods and E-2's own seed chooser.

    A lookup that failed is stated on the page rather than raised: the picker
    is reachable with the database down, so it has to render an answer either
    way (E-1's test walks doors in exactly this state).
    """
    term = q.strip()
    picks: list[Any] = []
    error: str | None = None
    if not _db_offline(request):
        try:
            page = await service.similar_seed_picks(term)
            picks = list(page.picks)
            term = page.query
        except Exception as exc:  # noqa: BLE001
            error = "The track lookup could not be read just now."
            log.warning("page query similar_seed_picks failed (%s)", exc)
    return {
        "surface_path": MOOD_DJ_PATH,
        "surface_label": MOOD_DJ_LABEL,
        "surface_summary": MOOD_DJ_SUMMARY,
        "stage": "pick",
        "mood": chosen,
        "moods": MOODS,
        "session": None,
        "stream": None,
        "picks": {"query": term, "picks": picks, "error": error},
        "length": size,
        "length_choices": MOOD_DJ_LENGTH_CHOICES,
        "default_length": MOOD_DJ_DEFAULT_LENGTH,
        "min_length": MOOD_DJ_MIN_LENGTH,
        "max_length": MOOD_DJ_MAX_LENGTH,
        "skipped_count": 0,
        "progress": None,
        "stream_url": None,
        "restart_url": None,
        "length_links": {},
        "mood_links": {},
        "skip_links": {},
    }


def _mood_dj_stream_context(
    request: Request,
    *,
    stream: Any,
    chosen: Any,
    size: int,
    read_failed: bool,
) -> dict[str, Any]:
    """The stream stage: the picks, their whys, the loop's links and the length.

    The session the links are built from is rebuilt from the *service's* own
    answer (``stream.length``, ``stream.skipped_track_ids``) rather than from
    the raw query string, so a hand-typed ``?length=100000`` cannot leave the
    controls pointing at one session while the screen renders another.
    """
    session = None
    stream_url = None
    restart_url = None
    length_links: dict[int, str] = {}
    mood_links: dict[str, str] = {}
    skip_links: dict[int, str] = {}
    progress = None
    if stream is not None:
        session = DjSession(
            seed_track_id=stream.seed.track_id,
            mood=chosen,
            length=stream.length,
            skipped_track_ids=tuple(stream.skipped_track_ids),
        )
        stream_url = mood_dj_session_url(path=MOOD_DJ_PATH, session=session)
        restart_url = mood_dj_session_url(
            path=MOOD_DJ_PATH, session=session.restarted()
        )
        length_links = {
            choice: mood_dj_length_href(
                choice,
                path=MOOD_DJ_PATH,
                seed_track_id=session.seed_track_id,
                mood=chosen,
            )
            for choice in MOOD_DJ_LENGTH_CHOICES
        }
        mood_links = {
            entry.slug: mood_dj_mood_href(
                entry, path=MOOD_DJ_PATH, seed_track_id=session.seed_track_id
            )
            for entry in MOODS
        }
        skip_links = {
            row.track_id: mood_dj_skip_url(
                path=MOOD_DJ_PATH, session=session, track_id=row.track_id
            )
            for row in stream.rows
        }
        progress = mood_dj_progress_label(session, len(stream.rows))
    return {
        "surface_path": MOOD_DJ_PATH,
        "surface_label": MOOD_DJ_LABEL,
        "surface_summary": MOOD_DJ_SUMMARY,
        "stage": "stream",
        "mood": chosen,
        "moods": MOODS,
        "session": session,
        "stream": stream,
        "picks": None,
        "length": size,
        "length_choices": MOOD_DJ_LENGTH_CHOICES,
        "default_length": MOOD_DJ_DEFAULT_LENGTH,
        "min_length": MOOD_DJ_MIN_LENGTH,
        "max_length": MOOD_DJ_MAX_LENGTH,
        "skipped_count": session.skipped_count if session else 0,
        "progress": progress,
        "stream_url": stream_url,
        "restart_url": restart_url,
        "length_links": length_links,
        "mood_links": mood_links,
        "skip_links": skip_links,
        "db_offline": _db_offline(request) or read_failed,
    }


# ── D-3 · Create similar — the preview E-2's *Create playlist* hands off to ───
# The address is E-2's own (``similar_songs.D3_PREVIEW_PATH``), and this decorator
# is what makes it real: ``preview_available(app)`` asks the running application
# whether this route exists, so the moment it lands E-2's *Create playlist*
# button renders as a live link to this screen instead of a disabled control.
# It is registered on the pages router because that is the router E-2's probe
# reads and the one ``api/main.py`` mounts — a route registered anywhere else
# would leave the button inert while claiming D-3 had landed.
#
# Three outcomes, told apart the way D-2's page tells them apart:
#   * a preview — 200, with the source, its coverage, the proposed rows and the
#     reason each row carries;
#   * a track or playlist the library does not hold — 404, because "it is not
#     there" is not "we could not look";
#   * a *read* that failed — 200 with the degraded banner and no numbers.

#: The sentinel ``_safe`` returns when the *read* failed, as distinct from
#: ``None``, which means the library holds no such source.  The two must not be
#: conflated: an unreadable database is not proof the track is gone.
_CREATE_SIMILAR_READ_FAILED = object()


@router.get(D3_PREVIEW_PATH, response_class=HTMLResponse, include_in_schema=False)
async def page_create_similar(
    request: Request,
    service: AnalyticsService = ServiceDep,
) -> HTMLResponse:
    """One proposed playlist, generated from a source and previewed (D-3).

    **The URL is the whole state**, exactly as it is on E-2's screen and D-5's
    studio: ``?seed=`` or ``?playlist=`` names the source, ``?mood=`` the
    pre-filter and ``?limit=`` the size.  Every choice the page offers is a plain
    ``<a href>``, so the screen needs no JavaScript and a pasted link reproduces
    it.  E-2's handoff (``?seed=&mood=&tracks=``) is accepted in full — the
    address must not 404 — and the ``tracks`` it carries is *disclosed* rather
    than ranked on, because this item generates its own list.

    **Nothing here writes.**  The preview is the product; creating the playlist
    on Spotify is D-9's job behind A-11's scope check, and this page says so
    beside the control it disables rather than offering a button that would lie.
    """
    create_request = request_from_query(request.query_params)
    if create_request is None:
        return _render(
            request,
            "create_similar.html",
            {
                "stage": "pick",
                "surface_path": D3_PREVIEW_PATH,
                "chooser_path": SIMILAR_PATH,
                "plan": None,
                "missing": False,
                "moods": MOODS,
                "mood": DEFAULT_MOOD,
                "source_query": "",
                "create_request": None,
            },
        )
    chosen = create_request.mood_object
    plan = await _safe(
        request,
        lambda: service.create_similar_preview(create_request),
        _CREATE_SIMILAR_READ_FAILED,
        what="create_similar_preview",
    )
    failed = plan is _CREATE_SIMILAR_READ_FAILED
    missing = not failed and plan is None
    if create_request.kind == SOURCE_PLAYLIST:
        source_query = urlencode({"playlist": create_request.playlist_id})
    else:
        source_query = urlencode({"seed": create_request.track_id})
    return _render(
        request,
        "create_similar.html",
        {
            "stage": "plan",
            "surface_path": D3_PREVIEW_PATH,
            "chooser_path": SIMILAR_PATH,
            "plan": None if failed else plan,
            "missing": missing,
            "moods": MOODS,
            "mood": chosen,
            "source_query": source_query,
            "create_request": create_request,
            # A failed read is the degraded state even when the startup probe
            # thinks the database is up: the surface must say it could not look
            # rather than that there was nothing to find (E-2's own rule).
            "db_offline": _db_offline(request) or failed,
        },
        status_code=404 if missing else 200,
    )


# ── E-4 · Explore genres — the surface E-1's third card opens ─────────────────
# Registered *above* ``HUB_PATH + "/{slug}"`` for the same reason E-2's and E-3's
# routes are: Starlette resolves in registration order, so the generic "results
# are not built yet" entry screen would otherwise answer for this exact path.
# ``tests/test_discovery_hub.py`` asserts the card's href answers with the
# picker rather than the placeholder.
#
# One route, two stages (E-2's shape): no ``?genre=`` is the menu — every tag
# with the owner's play count in it, and KI-011's exclusion count — and
# ``?genre=<tag>`` is that genre's affinity ranking plus the playlist weighted
# toward it.  The tag travels as a *query* parameter rather than a path segment
# because a real tag can contain ``/`` (``r&b/hip hop``) and would then not be
# addressable as one segment.
#
# Every sentence this page prints comes from ``services/genre_explore`` — the
# play count's own line, the allocation's, the exclusion's and each row's
# ``why`` — so the screen and the tests read one wording instead of two.

GENRE_EXPLORE_PATH = f"{HUB_PATH}/{GENRE_SURFACE_SLUG}"

#: The sentinel ``_safe`` returns when the *read* failed, as distinct from a
#: genre with nothing behind it (the service answers that with ``empty_reason``).
#: Only a failed read renders the degraded state, and it must not be reported as
#: "this genre has no plays" (E-3's rule, at the same kind of boundary).
_GENRE_READ_FAILED = object()


@router.get(GENRE_EXPLORE_PATH, response_class=HTMLResponse, include_in_schema=False)
async def page_genre_explore(
    request: Request,
    genre: str | None = Query(None, max_length=120),
    limit: int = Query(DEFAULT_PLAYLIST_SIZE, ge=1),
    service: AnalyticsService = ServiceDep,
) -> HTMLResponse:
    """E-4: pick a genre, get a playlist weighted to your top artists in it.

    All three of the item's criteria are on this one page: every genre row
    carries the owner's play count in it (``genre_menu_share``), the playlist is
    apportioned across the genre's top artists by the owner's plays *in that
    genre* (``allocation_sentence``, and each row's own ``why``), and the
    artists no genre can reach are excluded **and counted** (``exclusion_sentence``,
    KI-011's number, read live).

    A genre this library does not carry is not a 404: it renders the menu with
    the service's own ``empty_reason``, the distinction E-2 draws between a
    missing seed and a list that came back empty.  A read that failed is neither
    — ``db_offline`` is widened to cover it, so the surface says it could not
    look rather than that the genre is empty.
    """
    entry = entry_point(GENRE_SURFACE_SLUG)
    term = (genre or "").strip()
    explore: Any = None
    read_failed = False
    if not _db_offline(request):
        explore = await _safe(
            request,
            lambda: service.genre_explore(term or None, limit=limit),
            _GENRE_READ_FAILED,
            what="genre_explore",
        )
        read_failed = explore is _GENRE_READ_FAILED
        if read_failed:
            explore = None
    menu = (
        [
            {
                "genre": row,
                "line": genre_menu_share(row),
                "href": f"{GENRE_EXPLORE_PATH}?{urlencode({'genre': row.genre})}",
            }
            for row in explore.genres
        ]
        if explore
        else []
    )
    return _render(
        request,
        "genres.html",
        {
            "entry": entry,
            "surface_path": GENRE_EXPLORE_PATH,
            "stage": "result" if term else "pick",
            "query": term,
            "explore": explore,
            "menu": menu,
            "read_failed": read_failed,
            "limit": playlist_size(limit),
            "allocation_line": (
                allocation_sentence(explore.playlist) if explore else None
            ),
            "exclusion_line": (
                exclusion_sentence(explore.exclusion) if explore else None
            ),
            "no_genres_line": no_genres_reason(),
            "missing_genre_line": (
                missing_genre_reason(term) if (term and explore) else None
            ),
            "top_artist_sentence": top_artist_sentence,
            "db_offline": _db_offline(request) or read_failed,
        },
    )


# ── E-6 · Releases — the surface E-1's fifth card opens ─────────────────────
# Registered *above* ``HUB_PATH/{slug}`` for the same reason E-2's, E-3's and
# E-4's blocks are: FastAPI matches routes in registration order, so this exact
# path is E-6's screen and the generic entry screen below keeps serving the two
# entry points whose results are still their own item's work.  A test pins the
# order, so moving this block silently returns the placeholder.

RELEASES_PATH = f"{HUB_PATH}/{releases_surface.SURFACE_SLUG}"


@router.get(RELEASES_PATH, response_class=HTMLResponse, include_in_schema=False)
async def page_releases(
    request: Request,
    window: int | None = Query(None, ge=1, le=releases_surface.WINDOW_MAX_DAYS),
    limit: int | None = Query(None, ge=1, le=releases_surface.MAX_LIMIT),
    service: AnalyticsService = ServiceDep,
) -> HTMLResponse:
    """New albums and singles from the followed artists, scored (E-6).

    One stage, because there is nothing to pick first: the list, its window (an
    ordinary ``?window=`` link set, so the screen needs no JavaScript) and the
    ingest's own freshness.

    The window and the limit are clamped here as well as in the statement — the
    URL is a caller, and a caller may not raise either ceiling.

    A read that failed renders the degraded state instead of an empty one and is
    never a 404: "the database could not be read" and "nothing came out" are
    different answers (E-3's rule, applied here), and this surface's empty state
    carries the ingest's own reason on top of it.
    """
    entry = entry_point(releases_surface.SURFACE_SLUG)
    window_days = min(
        max(1, int(window or releases_surface.WINDOW_DAYS)),
        releases_surface.WINDOW_MAX_DAYS,
    )
    size = min(
        max(1, int(limit or releases_surface.DEFAULT_LIMIT)),
        releases_surface.MAX_LIMIT,
    )
    releases_page = None
    read_failed = False
    if not _db_offline(request):
        try:
            releases_page = await service.new_releases(
                window_days=window_days, limit=size
            )
        except Exception as exc:  # noqa: BLE001 — a page must not 500 on a read
            log.warning("page query new_releases failed (%s) — degraded state", exc)
            read_failed = True
    return _render(
        request,
        "releases.html",
        {
            "entry": entry,
            "surface_path": RELEASES_PATH,
            "window_days": window_days,
            "window_choices": list(releases_surface.WINDOW_CHOICES),
            "window_max_days": releases_surface.WINDOW_MAX_DAYS,
            "window_sentence": releases_surface.window_sentence(window_days),
            "order_words": releases_surface.order_description(),
            "scope_statement": releases_surface.SCOPE_STATEMENT,
            "releases": releases_page,
            "db_offline": _db_offline(request) or read_failed,
        },
    )


# ── E-5 · Discover unknown — the surface E-1's fourth card opens ──────────────
# Registered *above* ``HUB_PATH + "/{slug}"`` for the same reason E-2's, E-3's
# and E-4's routes are: Starlette resolves in registration order, so the generic
# "results are not built yet" entry screen would otherwise answer for
# ``/discover/unknown``.  ``tests/test_discovery_hub.py`` asserts the card's href
# answers with the picker rather than the placeholder.
#
# Two stages (E-3's shape, because this surface is artist-centric too):
#
# * **``/discover/unknown``** — the picker: the artists we hold material for, most
#   played first, each row stating how many of its tracks have never been played,
#   so a tap does not discover an empty screen;
# * **``/discover/unknown/<artist id>``** — the list: that artist's never-played
#   tracks, ranked by 12-d feature cosine to the play-weighted centroid of what
#   the owner has already played.  The id travels as a *path* segment (E-3's
#   route shape) because it is an integer, unlike E-4's genre tag, which can
#   contain ``/``.
#
# Every sentence this page prints comes from ``services/unknown`` — the ranking
# rule, the exclusion rule, each row's ``why``, the taste evidence and the three
# empty reasons — so the screen and the tests read one wording instead of two.
# The one thing the page computes is which of the states it is in.

UNKNOWN_PATH = f"{HUB_PATH}/{UNKNOWN_SURFACE_SLUG}"

#: The sentinel ``_safe`` returns when the *read* failed, as distinct from an
#: artist with nothing unplayed (the service answers that with ``empty_reason``).
#: Only a failed read renders the degraded state, and it must not be reported as
#: "you have heard it all" (E-3's rule, at the same kind of boundary).
_UNKNOWN_READ_FAILED = object()


@router.get(UNKNOWN_PATH, response_class=HTMLResponse, include_in_schema=False)
async def page_unknown(
    request: Request,
    q: str | None = Query(None, max_length=120),
    service: AnalyticsService = ServiceDep,
) -> HTMLResponse:
    """E-5, step one: which artist's unknown material to open.

    The candidate list is one statement over our own tables
    (``queries.unknown_artists``): the artists we hold at least one track for,
    most played first, with the number of tracks that have never been played on
    the row.  ``?q=`` is one ``ILIKE`` on ``artists.name`` — an ordinary GET form,
    no JavaScript and no network call.
    """
    entry = entry_point(UNKNOWN_SURFACE_SLUG)
    term = (q or "").strip()
    picks: list[Any] = []
    if not _db_offline(request):
        picks = await _safe(
            request,
            lambda: service.unknown_artist_picks(term or None),
            [],
            what="unknown_artists",
        )
    rows = [
        {
            "artist": pick,
            "line": unplayed_share_sentence(_as_unknown_artist(pick)),
            "href": f"{UNKNOWN_PATH}/{pick.artist_id}",
        }
        for pick in picks
    ]
    return _render(
        request,
        "unknown.html",
        {
            "entry": entry,
            "surface_path": UNKNOWN_PATH,
            "hub_path": HUB_PATH,
            "stage": "pick",
            "query": term,
            "picks": picks,
            "rows": rows,
            "tracks": None,
            "read_failed": False,
            "limit": UNKNOWN_DEFAULT_LIMIT,
            "order_description": unknown_artist_order_words(),
            "ranking_rule": UNKNOWN_RANKING_RULE,
            "exclusion_rule": UNKNOWN_EXCLUSION_RULE,
            "taste_line": None,
            "ranking_line": None,
            "db_offline": _db_offline(request),
        },
    )


@router.get(
    UNKNOWN_PATH + "/{artist_id}",
    response_class=HTMLResponse,
    include_in_schema=False,
)
async def page_unknown_artist(
    request: Request,
    artist_id: int,
    limit: int = Query(UNKNOWN_DEFAULT_LIMIT, ge=1),
    service: AnalyticsService = ServiceDep,
) -> HTMLResponse:
    """E-5, step two: one artist's never-played tracks, ranked by your taste.

    The list is ``queries.unknown_artist_tracks``: the artist's catalogue minus
    everything already played, ranked by the 12-d feature cosine to the centroid
    of what the owner has played — **not** by popularity, which is the item's
    whole point.  ``None`` from the service is the 404 (there is no such artist);
    the three empty states carry the service's own ``empty_reason``; and a read
    that failed renders the degraded state instead of any of them.
    """
    entry = entry_point(UNKNOWN_SURFACE_SLUG)
    offline = _db_offline(request)
    tracks: Any = None
    read_failed = False
    if not offline:
        tracks = await _safe(
            request,
            lambda: service.unknown_tracks(artist_id, limit=limit),
            _UNKNOWN_READ_FAILED,
            what="unknown_tracks",
        )
        read_failed = tracks is _UNKNOWN_READ_FAILED
        if read_failed:
            tracks = None
    not_found = tracks is None and not offline and not read_failed
    centroid = (
        TasteCentroid(play_weight=tracks.taste_plays, has_vector=tracks.taste_plays > 0)
        if tracks
        else TasteCentroid()
    )
    return _render(
        request,
        "unknown.html",
        {
            "entry": entry,
            "surface_path": UNKNOWN_PATH,
            "hub_path": HUB_PATH,
            "stage": "result",
            "query": "",
            "picks": [],
            "rows": [],
            "artist_id": artist_id,
            "tracks": tracks,
            "read_failed": read_failed,
            "not_found": not_found,
            "limit": limit_value(limit),
            "ranking_rule": UNKNOWN_RANKING_RULE,
            "exclusion_rule": UNKNOWN_EXCLUSION_RULE,
            "taste_line": taste_evidence(centroid) if tracks else None,
            "ranking_line": (
                await service.unknown_ranking_sentence(tracks)
                if (tracks and tracks.rows)
                else None
            ),
            "db_offline": offline or read_failed,
        },
        status_code=404 if not_found else 200,
    )


def _as_unknown_artist(pick: Any) -> Any:
    """The picker's row as the service's own ``UnknownArtist`` for its sentence.

    ``unknown_artist_picks`` returns the payload schema (``UnknownArtistChoice``);
    the share sentence is owned by ``services/unknown`` and reads the internal
    dataclass, so the conversion lives here rather than a second spelling of the
    sentence in the template.
    """
    return UnknownArtist(
        artist_id=pick.artist_id,
        name=pick.name,
        genres=tuple(pick.genres),
        tracks=pick.tracks,
        albums=pick.albums,
        unplayed=pick.unplayed,
        plays=pick.plays,
    )


@router.get(HUB_PATH + "/{slug}", response_class=HTMLResponse, include_in_schema=False)
async def page_discovery_surface(request: Request, slug: str) -> Response:
    """The screen one hub card opens — E-1 owns the door, E-2…E-6 the results."""
    entry = entry_point(slug)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"no discovery surface {slug!r}")
    return _render(
        request, "discover_surface.html", {"entry": entry, "hub_path": HUB_PATH}
    )


#: Where the job audit trail is reached from the journal.  G-6 owns the surface
#: that renders the two ledgers (``learning_runs`` for the learning family,
#: ``enrichment_jobs`` for enrichment passes); F-11 **links** to it rather than
#: restating runs on the memory page, so the app does not grow two job-history
#: views that can disagree.
_JOB_HISTORY_PATH = "/jobs"


async def _memory_facts(db: AsyncSession) -> dict[str, Any]:
    """The two numbers the memory page states: the total, and the last write.

    Both are read straight from ``conversation_memory`` — the store's own table is
    the only thing that can answer "how many" and "when was the newest one" without
    the answer going stale between the count and the page.
    """
    total = (
        await db.execute(select(func.count()).select_from(ConversationMemory))
    ).scalar()
    last_write = (
        await db.execute(select(func.max(ConversationMemory.created_at)))
    ).scalar()
    return {
        "total": int(total or 0),
        "last_write": last_write,
        "retired": await memory_lifecycle.count_retired(db),
    }


def _filter_slug(value: Any) -> str:
    """A filter value as an element id: ``None`` → ``any``, 0.7 → ``0.7``."""
    if value is None:
        return "any"
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def _memory_filter_url(
    *,
    memory_type: str | None,
    period: str | None,
    min_confidence: float | None,
) -> str:
    """One ``/memory`` URL with only the filters that are actually set.

    An unset filter is *absent* rather than empty: ``period=`` would be refused by
    the API (an unknown window), and a URL that carries its defaults is a URL whose
    reader cannot tell a filter from its absence.
    """
    params: list[tuple[str, str]] = [("view", "memories")]
    if memory_type:
        params.append(("memory_type", memory_type))
    if period and period != "all":
        params.append(("period", period))
    if min_confidence is not None:
        params.append(("min_confidence", f"{min_confidence:g}"))
    return "/memory?" + urlencode(params)


def _memory_filter_links(
    *,
    key: str,
    id_prefix: str,
    options: Any,
    active: Any,
    memory_type: str | None,
    period: str | None,
    min_confidence: float | None,
) -> list[dict[str, Any]]:
    """One link per filter option, each carrying the *other* filters and its own.

    Built here rather than in the template for one reason: a link that quietly
    drops the filter it is not about produces a result the owner did not ask for
    and cannot see why.  One function means the three filters cannot drift apart.
    """
    links: list[dict[str, Any]] = []
    for option in options:
        value, label = option[0], option[1]
        # The URL is the current state with *this* filter replaced, built once so
        # the key under construction cannot be passed twice.
        selected: dict[str, Any] = {
            "memory_type": memory_type,
            "period": period,
            "min_confidence": min_confidence,
        }
        selected[key] = value
        links.append(
            {
                "id": f"{id_prefix}-{_filter_slug(value)}",
                "label": label,
                "href": _memory_filter_url(**selected),
                "active": value == active,
            }
        )
    return links


def _memory_type_options() -> list[tuple[str | None, str]]:
    """The per-type filter's options: ``All``, then one per memory type.

    The labels are the page's own (a raw ``behavioral_pattern`` is a type, not a
    label), and they live here so all three filter rows are built by one function.
    """
    options: list[tuple[str | None, str]] = [(None, "All")]
    for name in memory_lifecycle.MEMORY_TYPES:
        label = "Behavioral" if name == "behavioral_pattern" else name.capitalize()
        options.append((name, label))
    return options


@router.get("/memory", response_class=HTMLResponse, include_in_schema=False)
async def page_memory(
    request: Request,
    db: AsyncSession = Depends(get_db),
    view: Annotated[
        str, Query(pattern="^(timeline|insights|vault|memories|journal)$")
    ] = "memories",
    day: Annotated[str | None, Query()] = None,
    days: Annotated[int, Query(ge=1, le=JOURNAL_MAX_DAYS)] = JOURNAL_DAYS,
    memory_type: Annotated[
        str | None, Query(description="One memory type; the per-type filter")
    ] = None,
    period: Annotated[
        str | None,
        Query(pattern="^(all|today|7d|30d|365d)$", description="The date window"),
    ] = None,
    min_confidence: Annotated[
        float | None,
        Query(ge=0.0, le=1.0, description="The confidence threshold"),
    ] = None,
) -> HTMLResponse:
    """Memory browser *and* learning journal — one page, two views (F-11/F-10).

    ``?view=memories&memory_type=preference`` browses memories by type, each with
    its provenance, editable and retirable; F-10 adds the date window and the
    confidence threshold beside it, so one URL can ask "the trusted ones from this
    week" without the page having to know how any of it is queried.
    ``?view=journal&day=2026-09-27`` narrates one night.  They are the same
    destination because two surfaces narrating the same memories would be one nav
    destination too many — the review's reason for merging the items, and the
    reason the filters sit beside each other here.
    """
    journal = None
    facts: dict[str, Any] = {"total": None, "last_write": None, "retired": None}
    insights: list[dict[str, Any]] = []
    timeline_memories: list[dict[str, Any]] = []
    if not _db_offline(request):
        try:
            journal = await build_journal(db, days=days)
        except Exception as exc:  # noqa: BLE001
            # The failed statement left the session refusing every later one, so
            # the facts below would fail too; roll back first and render the
            # journal as absent rather than the whole page as an error.
            await _discard_failed_read(db)
            log.warning("journal query failed (%s) — rendering without it", exc)
        try:
            facts = await _memory_facts(db)
        except Exception as exc:  # noqa: BLE001
            await _discard_failed_read(db)
            log.warning("memory facts query failed (%s) — rendering without them", exc)
        try:
            # Fetch synthesized behavioral patterns for Hindsight Insights view
            b_stmt = (
                select(ConversationMemory)
                .where(ConversationMemory.memory_type == "behavioral_pattern")
                .order_by(ConversationMemory.created_at.desc())
                .limit(50)
            )
            b_rows = (await db.execute(b_stmt)).scalars().all()
            if b_rows:
                pattern_ids = [str(r.id) for r in b_rows]
                fb_stmt = select(AppFeedback.context).where(
                    AppFeedback.signal == MEMORY_SIGNAL,
                    AppFeedback.context["memory_id"].astext.in_(pattern_ids),
                )
                fb_res = await db.execute(fb_stmt)
                meta_map: dict[int, tuple[list[int], str | None]] = {}
                for ctx in fb_res.scalars().all():
                    if isinstance(ctx, dict):
                        mid = ctx.get("memory_id")
                        if mid is not None:
                            try:
                                sids = ctx.get("source_memory_ids") or ctx.get(
                                    "details", {}
                                ).get("source_memory_ids", [])
                                topic = ctx.get("topic") or ctx.get("details", {}).get(
                                    "topic"
                                )
                                meta_map[int(mid)] = (
                                    [int(x) for x in sids]
                                    if isinstance(sids, list)
                                    else [],
                                    topic,
                                )
                            except ValueError, TypeError:
                                pass

                for r in b_rows:
                    sids, topic = meta_map.get(r.id, ([], None))
                    insights.append(
                        {
                            "id": r.id,
                            "content": r.memory_text,
                            "created_at": r.created_at,
                            "sentiment_score": r.sentiment_score,
                            "mood_tag": r.mood_tag,
                            "source_memory_ids": sids,
                            "topic": topic or "Behavioral Insight",
                        }
                    )

            # Fetch recent memories for Unified Timeline view
            tm_stmt = (
                select(ConversationMemory)
                .order_by(ConversationMemory.created_at.desc())
                .limit(40)
            )
            tm_rows = (await db.execute(tm_stmt)).scalars().all()
            for r in tm_rows:
                timeline_memories.append(
                    {
                        "id": r.id,
                        "memory_type": r.memory_type,
                        "memory_text": r.memory_text,
                        "created_at": r.created_at,
                        "date_str": r.created_at.strftime("%Y-%m-%d")
                        if r.created_at
                        else "",
                        "sentiment_score": r.sentiment_score,
                        "mood_tag": r.mood_tag,
                    }
                )
        except Exception as exc:  # noqa: BLE001
            await _discard_failed_read(db)
            log.warning("insights/timeline query failed (%s)", exc)

    selected = parse_day(day) or (journal.newest_first_day if journal else None)
    entry = journal.on(selected) if (journal and selected is not None) else None
    return _render(
        request,
        "memory.html",
        {
            "view": view,
            "memory_types": memory_lifecycle.MEMORY_TYPES,
            "memory_type": memory_type,
            "memory_period": period or "all",
            "memory_min_confidence": min_confidence,
            "memory_type_links": _memory_filter_links(
                key="memory_type",
                id_prefix="tab",
                options=_memory_type_options(),
                active=memory_type,
                memory_type=memory_type,
                period=period,
                min_confidence=min_confidence,
            ),
            "memory_period_links": _memory_filter_links(
                key="period",
                id_prefix="period",
                options=PERIOD_WINDOWS,
                active=period or "all",
                memory_type=memory_type,
                period=period,
                min_confidence=min_confidence,
            ),
            "memory_confidence_links": _memory_filter_links(
                key="min_confidence",
                id_prefix="confidence",
                options=CONFIDENCE_OPTIONS,
                active=min_confidence,
                memory_type=memory_type,
                period=period,
                min_confidence=min_confidence,
            ),
            "memory_total": facts["total"],
            "memory_last_write": facts["last_write"],
            "memory_retired": facts["retired"],
            "journal": journal.days if journal else [],
            "journal_entry": entry,
            "journal_counted_through": journal.counted_through if journal else None,
            "journal_days": days,
            "journal_selected_day": selected.isoformat() if selected else None,
            "insights": insights,
            "timeline_memories": timeline_memories,
            "job_history_path": _JOB_HISTORY_PATH,
        },
    )


@router.get("/explore", response_class=HTMLResponse, include_in_schema=False)
async def page_explore(
    request: Request,
    service: AnalyticsService = ServiceDep,
    chart_type: str = Query("bar", pattern="^(bar|line|heatmap)$"),
    period: str | None = Query(None),
) -> HTMLResponse:
    """Interactive explorer: pick a chart type and a trailing period."""
    period_ctx = _period_context(period)
    chart_data = await _chart_data(request, service, chart_type, period_ctx["period"])
    context: dict[str, Any] = {
        "chart_type": chart_type,
        **period_ctx,
        "chart_data": chart_data,
        # F-2 · the explorer charts one window; the sheet names it.
        "chat_context": period_surface(
            period_ctx["period"], period_ctx["period_label"]
        ),
        "artists": await _safe(
            request,
            # "all time" is a named period, not a magic number - same table as everything else
            lambda: service.top_artists(
                period_days=resolve_period("all").days, limit=50
            ),
            [],
            what="explore_artists",
        ),
        "genres": await _safe(
            request,
            lambda: service.genre_distribution(period_days=period_ctx["period"]),
            [],
            what="explore_genres",
        ),
        "platforms": await _safe(
            request, service.platform_breakdown, [], what="explore_platforms"
        ),
        "platform_families": await _safe(
            request,
            lambda: service.platform_families(),
            [],
            what="explore_platform_families",
        ),
    }
    return _render(request, "explore.html", context)


@router.get("/visualizer", response_class=HTMLResponse, include_in_schema=False)
async def page_visualizer(request: Request) -> HTMLResponse:
    """Audio visualiser — samples tracks via ``/api/visualizer/sample-tracks``."""
    return _render(request, "visualizer.html")


@router.get("/cultural", response_class=HTMLResponse, include_in_schema=False)
async def page_cultural(request: Request) -> HTMLResponse:
    """External cultural discovery — backed by ``/api/cultural/*``."""
    return _render(request, "cultural.html")


@router.get("/compatibility", response_class=HTMLResponse, include_in_schema=False)
async def page_compatibility(request: Request) -> HTMLResponse:
    """Taste compatibility / blend — backed by ``/api/compatibility/*``."""
    return _render(request, "compatibility.html")


@router.get("/quiz", response_class=HTMLResponse, include_in_schema=False)
async def page_quiz(request: Request) -> HTMLResponse:
    """Vibe quiz — backed by ``/api/quiz/*``."""
    return _render(request, "quiz.html")


@router.get("/system-status", response_class=HTMLResponse, include_in_schema=False)
async def page_system_status(request: Request) -> HTMLResponse:
    """Observability page — polls ``/api/system/status`` for live telemetry."""
    return _render(request, "system_status.html")


# ---------------------------------------------------------------------------
# Settings (S5) — the five things the owner can change, on one page
# ---------------------------------------------------------------------------
# The page owns no state of its own: every control either calls the endpoint
# that already owns the state (``/api/system/llm``, ``/ingest-health/sync-now``)
# or is a *statement* about a value this app cannot change from the browser
# (the retention windows, which live in ``services/data_lifecycle.py``).  That
# is the whole honesty rule of this surface: a control that looks settable and
# writes nothing is worse than a labelled fact.

#: The explicit themes ``design-tokens.css`` defines.  ``auto`` is not one of
#: them — it is the *absence* of a choice, which ``prefers-color-scheme``
#: resolves, and the segment offers it so the owner can undo a choice.
_EXPLICIT_THEMES: tuple[str, ...] = ("dark", "light")


def get_owner_token_reader() -> Callable[..., Any]:
    """The broker token read the Spotify section reports on.

    A dependency rather than a call inside the handler, so the suite can render
    the page without a broker — and therefore without waiting out the reader's
    15-second timeout — the same way ``ingest_health_routes`` injects its sync
    runner.
    """
    from spotify_ai.services import spotify_scopes

    return spotify_scopes.load_owner_token


def _page_settings(request: Request) -> Settings:
    """The settings this app was started with (kept for test injection)."""
    candidate = getattr(request.app.state, "session_settings", None)
    if isinstance(candidate, Settings):
        return candidate
    return _settings


def _llm_section(request: Request) -> dict[str, Any]:
    """The three chat rails, the active selection and the picker's options.

    No probe runs while rendering.  Reachability is the ``Test`` button's job,
    and a page load that spent three HTTP round-trips inside a 2.5-second
    timeout would be slow to say nothing — so every rail renders *unchecked*,
    in those words, rather than with a green dot nothing measured.
    """
    from spotify_ai.ai import runtime_llm
    from spotify_ai.api.llm_routes import RAIL_PROVIDERS, rail_base_url

    settings = _page_settings(request)
    selection = runtime_llm.get_selection(settings)
    providers = {row["provider"]: row for row in runtime_llm.list_providers(settings)}
    rails: list[dict[str, Any]] = []
    for name in RAIL_PROVIDERS:
        spec = providers.get(name)
        if spec is None:  # a rail the registry dropped: nothing to draw
            continue
        active = selection is not None and selection.provider == name
        rails.append(
            {
                "provider": name,
                "label": spec["label"],
                "note": spec["note"],
                "needs_key": spec["needs_key"],
                "has_key": spec["has_key"],
                "default_model": spec["default_model"],
                "model": (selection.model if active and selection is not None else None)
                or spec["default_model"],
                "base_url": rail_base_url(name, settings, selection),
                "active": active,
            }
        )
    return {
        "rails": rails,
        "providers": [providers[name] for name in providers],
        "selection": selection.as_public() if selection is not None else None,
        "default_provider": settings.llm_provider,
        "default_model": settings.llm_model,
    }


def _retention_section() -> dict[str, Any]:
    """The retention windows, read from the one module that defines them.

    Nothing here is settable from this page, and the template says so: the
    windows are deployment constants (``services/data_lifecycle.RETENTION``)
    that the sweeps and the export bucket's lifecycle rule read, so a switch
    that appeared to change them would be a lie with a thumb on it.
    """
    from spotify_ai.services import data_lifecycle as lifecycle

    retention = lifecycle.RETENTION
    return {
        "source": "spotify_ai.services.data_lifecycle.RETENTION",
        "windows": [
            {
                "key": "memory",
                "label": "Chat memories",
                "days": retention.memory_days,
                "note": "Older entries are retired by the sweep; until then they "
                "list and can be retired by hand on the memory page.",
            },
            {
                "key": "logs",
                "label": "Job history",
                "days": retention.logs_days,
                "note": "Enough to read a quarter of ingest and learn passes.",
            },
            {
                "key": "exports",
                "label": "Stored exports",
                "days": retention.exports_days,
                "note": "The same number the export bucket's lifecycle rule uses.",
            },
            {
                "key": "audit",
                "label": "Erasure audit",
                "days": retention.audit_days,
                "note": "Kept forever: sweeping the proof of a deletion would "
                "defeat the point of writing it.",
            },
        ],
    }


async def _memory_counts(request: Request, db: AsyncSession) -> dict[str, Any] | None:
    """The store's size and newest write, or ``None`` when they cannot be read.

    Brief section 4 bans a toggle nothing persists, and the honest inverse of a
    switch is a *number*.  These totals are read here — the same rows the
    memory page lists, one source of truth — so a failed read is said ("could
    not be read") rather than replaced with a zero that looks like an empty
    store; an empty store and an unreadable one are different answers.
    """
    if _db_offline(request):
        return None
    try:
        row = (
            await db.execute(
                select(func.count(), func.max(ConversationMemory.created_at))
            )
        ).first()
    except Exception as exc:  # noqa: BLE001 — a page must not 500 here
        log.warning("memory totals unreadable on /settings (%s)", exc)
        return None
    if row is None:
        return None
    total, last_write = row
    try:
        retired = await memory_lifecycle.count_retired(db)
    except Exception as exc:  # noqa: BLE001
        log.warning("retired count unreadable on /settings (%s)", exc)
        return None
    return {
        "total": int(total or 0),
        "retired": int(retired or 0),
        "last_write": (
            last_write.strftime("%Y-%m-%d %H:%M UTC") if last_write else None
        ),
    }


async def _spotify_section(
    request: Request, reader: Callable[..., Any]
) -> dict[str, Any]:
    """Whether the owner's Spotify token is there, and which scopes it carries.

    The token itself never reaches this dict, let alone the template: the
    section reports the broker's *answer* (source, expiry, the scope string
    measured into a report) and nothing that could be replayed.
    """
    from spotify_ai.services import spotify_scopes

    settings = _page_settings(request)
    try:
        owner = await asyncio.to_thread(reader, settings)
    except Exception as exc:  # noqa: BLE001 — "could not read it" is an answer
        log.warning("owner token read failed (%s) — settings says so", exc)
        return {
            "state": "unknown",
            "error": f"{type(exc).__name__}: {exc}",
            "source": None,
            "expires_at": None,
            "measured": False,
            "granted_count": 0,
            "required_count": len(spotify_scopes.REQUIRED_SCOPES),
            "missing": [
                {"scope": scope, "capability_label": "—"}
                for scope in spotify_scopes.REQUIRED_SCOPES
            ],
            "checked_at": None,
        }

    report = spotify_scopes.token_report(owner)
    rows = report.scope_rows()
    return {
        "state": "connected" if owner.token else "unavailable",
        "error": owner.error,
        "source": owner.source,
        "expires_at": owner.expires_at,
        "measured": report.measured,
        "granted_count": len(report.granted),
        "required_count": len(rows),
        "missing": [
            {
                "scope": row["scope"],
                "capability_label": row["capability_label"],
            }
            for row in rows
            if not row["granted"]
        ],
        "checked_at": report.checked_at.isoformat(timespec="seconds"),
    }


def _theme_section(request: Request) -> dict[str, Any]:
    """The theme in force, and the three states the segment offers.

    The precedence is ``base.html``'s, restated here only so the segment can
    mark the current choice: ``?theme=`` beats the page's own theme, which beats
    the stored cookie, and nothing resolved means ``auto``.
    """
    requested = request.query_params.get("theme")
    route_theme = getattr(request.state, "profile_theme", None)
    stored = request.cookies.get("spotify_theme")
    if requested in _EXPLICIT_THEMES:
        current = requested
    elif route_theme in _EXPLICIT_THEMES:
        current = route_theme
    elif stored in _EXPLICIT_THEMES:
        current = stored
    else:
        current = "auto"
    return {
        "current": current,
        "choices": [
            {
                "value": "auto",
                "label": "Auto",
                "detail": "Follow this device's colour scheme",
            },
            {"value": "dark", "label": "Dark", "detail": "Always the dark palette"},
            {"value": "light", "label": "Light", "detail": "Always the light palette"},
        ],
    }


async def _ingest_section(request: Request, db: AsyncSession) -> dict[str, Any]:
    """The ingest rail's state, with the same three-way honesty as its table.

    ``read_failed`` and ``health == []`` are different answers: the table draws
    the error state for the first and "nothing registered" for the second, and
    a page that printed one for the other would be the false comfort
    ``ingest_health_routes`` exists to avoid.
    """
    from spotify_ai.services import ingest_health

    if _db_offline(request):
        return {"health": None, "read_failed": True}
    try:
        return {"health": await ingest_health.collect_health(db), "read_failed": False}
    except Exception as exc:  # noqa: BLE001 — a page must not 500 here
        log.warning("ingest health read failed on /settings (%s)", exc)
        return {"health": None, "read_failed": True}


@router.get("/settings", response_class=HTMLResponse, include_in_schema=False)
async def page_settings(
    request: Request,
    db: AsyncSession = Depends(get_db),
    reader: Callable[..., Any] = Depends(get_owner_token_reader),
) -> HTMLResponse:
    """The one page for the five things that are actually configurable.

    LLM rails (with a live Test and a Use per rail), the ingest/sync manager
    whose ``Sync now`` posts the guarded route, the Spotify connection's real
    scope coverage, the memory/retention windows stated as read-only facts, and
    the theme control.  Every control either calls the endpoint that owns the
    state or renders as a labelled fact — none of them is a place to pretend.
    """
    return _render(
        request,
        "settings.html",
        {
            "llm": _llm_section(request),
            "ingest": await _ingest_section(request, db),
            "spotify": await _spotify_section(request, reader),
            "retention": _retention_section(),
            "memory_counts": await _memory_counts(request, db),
            "theme_choice": _theme_section(request),
        },
    )


@router.get("/digest", response_class=HTMLResponse, include_in_schema=False)
async def page_digest(
    request: Request, db: AsyncSession = Depends(get_db)
) -> HTMLResponse:
    """The weekly digest (G-4) — the last one the job produced, read in the app."""
    return _render(
        request, "digest.html", {"digest": await _latest_digest(request, db)}
    )


async def _job_history(
    request: Request, db: AsyncSession, *, limit: int = job_runs.DEFAULT_LIMIT
) -> job_runs.JobHistory | None:
    """The last runs of every job, from the two ledgers (G-6).

    Returns ``None`` when the ledgers could not be read at all, which the page
    renders as its own banner: "we could not read it" and "there is nothing
    there" are different statements, and a page that shows an empty ledger for a
    failed read is exactly the false comfort this item removes.  When the startup
    probe already failed there is nothing to try — the template's offline banner
    covers that case and this returns an empty history.
    """
    if _db_offline(request):
        return job_runs.JobHistory(limit=limit)
    try:
        runs = await job_runs.read_runs(db)
    except Exception as exc:  # noqa: BLE001
        await _discard_failed_read(db)
        log.warning("job ledger unreadable (%s) — saying so on the page", exc)
        return None
    return job_runs.history(runs, limit=limit)


@router.get("/jobs", response_class=HTMLResponse, include_in_schema=False)
async def page_jobs(
    request: Request,
    db: AsyncSession = Depends(get_db),
    limit: Annotated[int, Query(ge=1, le=job_runs.MAX_LIMIT)] = job_runs.DEFAULT_LIMIT,
) -> HTMLResponse:
    """Job history (G-6) — the last runs of every job, with rows in/out, cost,
    duration and a verdict.

    Every number on it was written by the job that ran: ``learning_runs`` for
    ingest, taste, snapshots, the digest and the backfill; ``enrichment_jobs``
    for every enrichment pass, whichever trigger started it.  A run that ended in
    an error is a word on this page — with the error text beside it — rather than
    a line in a log somebody has to go and read.
    """
    history = await _job_history(request, db, limit=limit)
    return _render(
        request,
        "jobs.html",
        {
            "history": history,
            "history_limit": limit,
            "max_limit": job_runs.MAX_LIMIT,
            "window": job_runs.RUN_WINDOW,
        },
    )


# ---------------------------------------------------------------------------
# Playback history and the Open context page (C-5)
# ---------------------------------------------------------------------------


def _empty_history(limit: int) -> PlaybackHistoryPage:
    """What a failed history query degrades to: no rows, and no cursor.

    No cursor matters: it is the statement "there is nothing after this", so a
    degraded page cannot invite a second request that will also fail.
    """
    return PlaybackHistoryPage(rows=[], next_cursor=None, limit=limit)


async def _history_page(
    request: Request, service: AnalyticsService, cursor: str | None, limit: int
) -> PlaybackHistoryPage:
    """One page of the history, newest first.

    The cursor is the previous page's own token.  A stale or hand-made one is
    reported by the service (:class:`~spotify_ai.analytics.cursor.InvalidCursor`)
    and ignored — the page then starts from the newest play rather than turning
    a bookmarked cursor into a 500, which is how a paging bug would present.
    """
    return await _safe(
        request,
        lambda: service.recent_plays(limit=limit, cursor=cursor),
        _empty_history(limit),
        what="recent_plays",
    )


@router.get("/history", response_class=HTMLResponse, include_in_schema=False)
async def page_history(
    request: Request,
    service: AnalyticsService = ServiceDep,
    cursor: str | None = Query(None),
    limit: int = Query(
        PLAYBACK_HISTORY_LIMIT_DEFAULT, ge=1, le=PLAYBACK_HISTORY_LIMIT_MAX
    ),
) -> HTMLResponse:
    """The browsable playback history (C-5, ``IMG-13``) — newest first.

    Run the newest play, then the relative time it happened ("a day ago", a
    phrase rendered here rather than in a script), the genre tag, where the play
    came from, and the shared dual-action row (B-6) whose *Open context* opens
    our own view of that track.

    The first page renders inside the response; each later page comes from
    ``/history/rows`` with the cursor the last row on screen produced.
    """
    history = await _history_page(request, service, cursor, limit)
    return _render(request, "history.html", {"history": history})


@router.get("/history/rows", response_class=HTMLResponse, include_in_schema=False)
async def fragment_history_rows(
    request: Request,
    service: AnalyticsService = ServiceDep,
    cursor: str | None = Query(None),
    limit: int = Query(
        PLAYBACK_HISTORY_LIMIT_DEFAULT, ge=1, le=PLAYBACK_HISTORY_LIMIT_MAX
    ),
) -> HTMLResponse:
    """The next page of the history — its rows, then the cursor after them.

    Paged by cursor and never by offset (C-5).  A play that arrives between two
    requests carries a timestamp newer than the cursor, so it sorts *before*
    everything already delivered: it cannot duplicate a row on the page being
    read, and it cannot push one past the page boundary either.
    """
    history = await _history_page(request, service, cursor, limit)
    return _render(request, "partials/_history_rows.html", {"history": history})


# ---------------------------------------------------------------------------
# Time machine / anniversaries and the rediscovery queue (C-11)
# ---------------------------------------------------------------------------


def _empty_time_machine(anchor: date, window_days: int) -> TimeMachine:
    """What a failed time-machine read degrades to: the window, and nothing in it.

    It states the *same* window a successful read would have stated — the
    arithmetic comes from the service's own helper — so a degraded page cannot
    look like a different week, only like a week with nothing read from it.  The
    years list is empty rather than fabricated: a year row nobody counted is
    exactly the invented number this repository refuses.
    """
    start, end = anniversary_window(anchor, window_days)
    return TimeMachine(
        anchor=anchor,
        window_days=window_days,
        window_start=start,
        window_end=end,
        window_label=window_label(start, end),
        years=[],
        years_with_plays=0,
        data_anchor=anchor,
        rediscovery_years=REDISCOVERY_YEARS_DEFAULT,
        rediscovery=[],
    )


@router.get("/time-machine", response_class=HTMLResponse, include_in_schema=False)
async def page_time_machine(
    request: Request,
    service: AnalyticsService = ServiceDep,
    on: str | None = Query(None),
    window_days: int = Query(
        TIME_MACHINE_WINDOW_DEFAULT, ge=0, le=TIME_MACHINE_WINDOW_MAX
    ),
) -> HTMLResponse:
    """C-11 · *"this week in 2013"*, play anniversaries, and a rediscovery queue.

    ``?on=YYYY-MM-DD`` is the day the view is centred on and ``?window_days=``
    is how far either side of it counts as *on/around that date*; together they
    are the window every year row states, and the page prints both so the reader
    can check the claim.  Without ``?on=`` the surface anchors on the data's own
    newest day (KI-006) — a wall-clock default would render an empty page for a
    dataset that stops in the past.

    An unreadable ``?on=`` is not a 422: it resolves to that same default and the
    page says the link was ignored, which is how a hand-edited or truncated URL
    presents rather than as an error page.
    """
    requested = parse_day(on)
    # Whether the *link* asked for something the page could not read — the
    # service's own fallback (the data anchor) is what was actually shown.
    fell_back = on is not None and requested is None
    # ``None`` is the degraded answer here, and it can only be: the service
    # always returns a model.  Building the placeholder lazily means a page that
    # read its data never asks the settings for the anchor it did not need.
    machine = await _safe(
        request,
        lambda: service.time_machine(on=requested, window_days=window_days),
        None,
        what="time_machine",
    )
    if machine is None:
        machine = _empty_time_machine(
            requested or _settings.effective_data_anchor_date() or date.today(),
            window_days,
        )
    return _render(
        request,
        "time_machine.html",
        {
            "machine": machine,
            "window_max": TIME_MACHINE_WINDOW_MAX,
            "date_fell_back": fell_back,
        },
    )


@router.get("/track/{track_id}", response_class=HTMLResponse, include_in_schema=False)
async def page_track(
    request: Request,
    track_id: int,
    service: AnalyticsService = ServiceDep,
) -> HTMLResponse:
    """What *Open context* opens (C-5): one track, in our own terms.

    The audio features the repository holds, the track's own play history (the
    same rows the history page renders, from the same partial), and the stored
    memories that name the track or its artist.

    A track the catalogue does not have is a 404; a *database* that could not be
    read is not — it renders the degraded banner, because "we could not look"
    and "it is not there" are different answers.
    """
    offline = _db_offline(request)
    track = None
    if not offline:
        track = await _safe(
            request,
            lambda: service.track_context(track_id),
            None,
            what="track_context",
        )
    plays = list(track.history) if track else []
    return _render(
        request,
        "track.html",
        {
            "track": track,
            # The track's plays are one final page: they are the newest of this
            # track's history, so there is no cursor to continue with.
            "track_history": PlaybackHistoryPage(
                rows=plays, next_cursor=None, limit=max(1, len(plays))
            ),
            "track_id": track_id,
            # F-2 · "make this track louder" has something to refer to.
            "chat_context": track_surface(track_id, track.name) if track else None,
        },
        status_code=404 if (track is None and not offline) else 200,
    )


@router.get("/artist/{artist_id}", response_class=HTMLResponse, include_in_schema=False)
async def page_artist(
    request: Request,
    artist_id: int,
    service: AnalyticsService = ServiceDep,
    period: str | None = Query(None),
) -> HTMLResponse:
    """The page a *Top artists* row opens (C-6, ``IMG-15``): one artist, period-aware.

    The row arrived with the window it was counted over (``?period=``), so the
    page resolves the same value and renders every number from it — the selector
    writes the choice back into the URL, and nothing here re-derives a default
    of its own (C-1).

    An artist the catalogue does not have is a 404; a *database* that could not
    be read is not — it renders the degraded banner, because "we could not look"
    and "it is not there" are different answers.
    """
    context = _period_context(period)
    offline = _db_offline(request)
    artist = None
    if not offline:
        artist = await _safe(
            request,
            lambda: service.artist_context(artist_id, period_days=context["period"]),
            None,
            what="artist_context",
        )
    return _render(
        request,
        "artist.html",
        {
            "artist": artist,
            "artist_id": artist_id,
            **context,
            # F-2 · the artist is the surface's entity; the window rides along in
            # the page's own ``period_*`` values, not in a second chip.
            "chat_context": artist_surface(artist_id, artist.name) if artist else None,
        },
        status_code=404 if (artist is None and not offline) else 200,
    )


# ---------------------------------------------------------------------------
# Playlist detail (D-2)
# ---------------------------------------------------------------------------

#: The sentinel ``_safe`` returns when the *read* failed, as distinct from
#: ``None``, which means the playlist does not exist.  The two must not be
#: conflated: a database that could not be read is not proof that a playlist is
#: gone, so only the second answers 404.
_PLAYLIST_READ_FAILED = object()


async def _playlist_detail(
    request: Request,
    service: AnalyticsService,
    playlist_id: int,
    cursor: str | None,
    limit: int,
    filters: Any = None,
) -> Any:
    """One page of a playlist's detail, degrading rather than 500-ing (D-2, **D-4**).

    A malformed or stale cursor is already ignored by the service (it renders
    the first page); this is the layer for a *database* failure, and it keeps the
    three outcomes distinct — a playlist, no such playlist (``None``) and a read
    that failed (:data:`_PLAYLIST_READ_FAILED`).
    """
    if _db_offline(request):
        return _PLAYLIST_READ_FAILED
    return await _safe(
        request,
        lambda: service.playlist_detail(
            playlist_id, limit=limit, cursor=cursor, **filter_kwargs(filters)
        ),
        _PLAYLIST_READ_FAILED,
        what="playlist_detail",
    )


@router.get(
    "/playlist/{playlist_id}", response_class=HTMLResponse, include_in_schema=False
)
async def page_playlist(
    request: Request,
    playlist_id: str,
    service: AnalyticsService = ServiceDep,
    cursor: str | None = Query(None),
    limit: int = Query(
        PLAYLIST_TRACKS_LIMIT_DEFAULT, ge=1, le=PLAYLIST_TRACKS_LIMIT_MAX
    ),
) -> HTMLResponse:
    """One playlist: its metadata and its tracks, in the playlist's own order (D-2).

    The header states what the roadmap's acceptance asks for and nothing it does
    not: whether the playlist is **owned** (the account's own, so writable once
    D-9 lands the write-back) or **followed** (somebody else curates it), from
    the *same* classification the D-1 grid renders.  Beside it: who added most of
    the tracks, how many tracks resolve, the total length **summed from the
    tracks' own durations**, and the first/last addition moment.

    The first page renders inside the response; each later page comes from
    ``/playlist/<id>/rows`` with the cursor the last row on screen produced —
    keyset, so paging is stable while the sync imports (D-2's acceptance).

    A playlist the catalogue does not have is a 404; a *database* that could not
    be read is not — it renders the degraded banner, because "we could not look"
    and "it is not there" are different answers.

    **D-4's filters narrow the track list**, and the header states the count that
    follows from them ("N of M tracks match").  The cursor is a position in the
    playlist's own order, so it keeps meaning that under a filter and paging stays
    stable; the filter is carried on the "load more" request by
    ``partials/_playlist_rows.html``, built from the same resolved set.
    """
    try:
        numeric_id = int(playlist_id)
    except ValueError:
        row = None
        try:
            with sync_session_factory() as sdb:
                row = sdb.execute(
                    text(
                        "SELECT id FROM user_playlists WHERE spotify_id = :sid LIMIT 1"
                    ),
                    {"sid": playlist_id},
                ).first()
        except Exception:  # noqa: BLE001
            row = None
        if row is None:
            return RedirectResponse(url="/library", status_code=303)
        return RedirectResponse(url=f"/playlist/{int(row[0])}", status_code=303)
    playlist_id = numeric_id
    filters = resolve_track_filters(request.query_params)
    detail = await _playlist_detail(
        request, service, playlist_id, cursor, limit, filters
    )
    status = 404 if detail is None else 200
    playlist = detail if detail is not _PLAYLIST_READ_FAILED else None
    return _render(
        request,
        "playlist.html",
        {
            "playlist": playlist,
            "playlist_id": playlist_id,
            "playlist_read_failed": detail is _PLAYLIST_READ_FAILED,
            # F-2 · an unreadable playlist names no entity, so the sheet claims
            # none: "we could not read it" is not a name to answer with.
            "chat_context": (
                playlist_surface(playlist_id, playlist.name) if playlist else None
            ),
            **track_filter_context(
                filters,
                path=f"/playlist/{playlist_id}",
                base_params={},
            ),
        },
        status_code=status,
    )


@router.get(
    "/playlist/{playlist_id}/rows",
    response_class=HTMLResponse,
    include_in_schema=False,
)
async def fragment_playlist_rows(
    request: Request,
    playlist_id: int,
    service: AnalyticsService = ServiceDep,
    cursor: str | None = Query(None),
    limit: int = Query(
        PLAYLIST_TRACKS_LIMIT_DEFAULT, ge=1, le=PLAYLIST_TRACKS_LIMIT_MAX
    ),
) -> HTMLResponse:
    """The next page of a playlist's tracks — its rows, then the cursor after them.

    Paged by cursor and never by offset (D-2).  A row inserted between two
    requests carries a position at or after the cursor, so it sorts *after*
    everything already delivered: it cannot duplicate a row on the page being
    read, and it cannot push one past the page boundary either.

    A D-4 filter set arrives with the request and is carried forward into the
    *next* page's link, so "load more" pages the filtered list rather than
    silently switching back to the whole playlist — the row partial reads the
    query string it was built with, which is why this route resolves it again
    instead of trusting the previous response.
    """
    filters = resolve_track_filters(request.query_params)
    detail = await _playlist_detail(
        request, service, playlist_id, cursor, limit, filters
    )
    return _render(
        request,
        "partials/_playlist_rows.html",
        {
            "playlist": detail if detail is not _PLAYLIST_READ_FAILED else None,
            "playlist_id": playlist_id,
            "playlist_read_failed": detail is _PLAYLIST_READ_FAILED,
            "filters_query": urlencode(filters.params()),
            "filters_active": filters.is_active,
        },
        status_code=404 if detail is None else 200,
    )


# ---------------------------------------------------------------------------
# Playlist studio — merge / split / order / shuffle / dedupe (D-5)
# ---------------------------------------------------------------------------


@router.get(
    "/playlist/{playlist_id}/studio",
    response_class=HTMLResponse,
    include_in_schema=False,
)
async def page_playlist_studio(
    request: Request,
    playlist_id: int,
    service: AnalyticsService = ServiceDep,
) -> HTMLResponse:
    """The editing block for one playlist: a preview of one operation (D-5).

    **The URL is the whole state**, exactly as it is on the library sheet: the
    operation, the order rule, the dedupe key, the split axis and size, the seed
    and the extra playlists of a merge are all query parameters, and every choice
    the page offers is a plain ``<a href>`` built by
    :func:`spotify_ai.playlist_studio.preview.studio_links`.  A merge is reached
    from the playlist being looked at (the path) plus ``?playlist_id=`` for each
    other source, in the order they are given — which is the order the
    concatenation keeps.

    Three outcomes, told apart the way D-2's page tells them apart:

    * a preview — 200, with the counts, the sample and what would be removed;
    * a playlist the library does not hold — 404
      (``status="missing_playlist"``, and the page says which id), because "it is
      not there" is not "we could not look";
    * a *read* that failed, or a database the startup probe already knows is
      down — 200 with the degraded banner and no numbers, because a guess here
      would be a claim about somebody's playlists.

    An operation this data cannot do (the decade split, which needs a release
    date the catalogue does not hold) is not an error and not a silent fallback:
    it renders with ``status="unavailable"`` and the reason in the notes.

    **Nothing here writes.**  The preview is the product; D-9 owns the write-back
    behind A-11's scope check.
    """
    edit_request = request_for_path(playlist_id, request.query_params)
    preview = await _safe(
        request,
        lambda: service.studio_preview(edit_request),
        _PLAYLIST_READ_FAILED,
        what="studio_preview",
    )
    failed = preview is _PLAYLIST_READ_FAILED
    missing = not failed and preview.status == STATUS_MISSING_PLAYLIST
    return _render(
        request,
        "studio.html",
        {
            "preview": None if failed else preview,
            "studio_read_failed": failed,
            "playlist_id": playlist_id,
            "links": studio_links(edit_request, playlist_id),
        },
        status_code=404 if missing else 200,
    )


# ---------------------------------------------------------------------------
# Bulk like / follow sync (D-7) — the six syncing tools, preview-first
# ---------------------------------------------------------------------------
#
# IMG-7's syncing tools are six (Like/Unlike all songs, Remove liked/unliked
# songs, Follow/Unfollow all artists).  This surface renders **all six at once,
# each with its exact count**, because the roadmap's acceptance line is "the
# preview states the exact number of items affected before anything happens" —
# and the number has to be on screen before a control can be offered.
#
# The write path is the item's other two thirds: the run is chunked to Spotify's
# request ceilings with backoff, every batch writes a ``learning_runs`` audit row,
# and **the default is a dry run** — a dry run sends nothing, so it is always
# offered, and the real run's control is hidden unless A-11's measurement says the
# capability is granted.  Nothing here mutates Spotify on a GET.

#: The sentences the page turns a run's result code into.  The codes are this
#: module's own literals, so nothing user-supplied reaches the Location header
#: (the same rule ``_cover_redirect`` follows).
_SYNC_RESULTS: dict[str, str] = {
    "dry_run": "Dry run — nothing was sent to Spotify.",
    "ok": "Finished; every batch was applied and audited.",
    "nothing-to-do": "Nothing to do — the playlist is already in the state that operation wants.",
    "partial": "Finished with problems — the audit rows carry the detail.",
    "error": "Nothing was applied — the audit rows carry the failures.",
    "refused": "Refused before sending anything; the operation's reason is below.",
    "count-mismatch": (
        "The confirmation number did not match the count this preview stated, so "
        "nothing was sent."
    ),
    "unknown-operation": "That is not one of the six sync operations.",
    "missing-playlist": "There is no such playlist.",
    "store-unavailable": "The database could not be reached.",
}

#: Form values that mean "actually write".  Anything else — including an absent
#: field — is a dry run, which is the safe default the tests rely on.
_SYNC_WRITE_VALUES = frozenset({"0", "false", "no", "off"})


def _sync_report(request: Request) -> Any:
    """A-11's scope report as the app measured it at startup, or ``None``.

    ``None`` is *not measured*, which hides the write affordance without claiming
    the token lacks the scope — A-11's own distinction, restated in
    :mod:`spotify_ai.bulk_sync.scope`.
    """
    return getattr(request.app.state, "spotify_scope_report", None)


def _sync_redirect(
    playlist_id: int,
    result: str,
    *,
    op: str | None = None,
    applied: int | None = None,
) -> RedirectResponse:
    """POST/redirect/GET back to the sync page with the outcome in the query.

    A real run redirects rather than rendering: a reload of a POST response
    re-submits it, and this is the item with the largest blast radius.  The
    numbers that ride along are this module's own code and ints — never a value
    the caller supplied.
    """
    params: dict[str, str] = {"result": result}
    if op:
        params["op"] = op
    if applied is not None:
        params["applied"] = str(int(applied))
    return RedirectResponse(
        f"/playlist/{playlist_id}/sync?{urlencode(params)}", status_code=303
    )


async def _sync_write_client(request: Request) -> Any:
    """The real Spotify client for a non-dry run, or ``None`` when no token exists.

    Only reached on a run that is *not* a dry run, which the template offers only
    while A-11's measurement says the capability is granted.  The broker read is
    off the event loop because it is a blocking HTTP call.
    """
    from spotify_ai.config.settings import Settings
    from spotify_ai.services import spotify_scopes

    settings = getattr(request.app.state, "session_settings", None) or Settings()
    token = await asyncio.to_thread(spotify_scopes.load_owner_token, settings)
    return build_bulk_client(token.token)


def _sync_context(
    request: Request,
    playlist_id: int,
    *,
    preview: Any,
    read_failed: bool,
    result: str | None = None,
    op: str | None = None,
    applied: int | None = None,
    run: Any = None,
) -> dict[str, Any]:
    """The context ``sync.html`` renders, whether it is a page or a dry run."""
    note = _SYNC_RESULTS.get(result or "")
    if note and applied is not None and result in {"ok", "partial"}:
        note = f"{note} {applied} item(s) applied."
    return {
        "preview": preview,
        "sync_read_failed": read_failed,
        "playlist_id": playlist_id,
        "sync_result": result,
        "sync_result_note": note,
        "sync_result_op": op if op in bulk_ops.SYNC_OPS else None,
        "sync_applied": applied,
        "run": run,
        "sync_report": _sync_report(request),
    }


@router.get(
    "/playlist/{playlist_id}/sync",
    response_class=HTMLResponse,
    include_in_schema=False,
)
async def page_playlist_sync(
    request: Request,
    playlist_id: int,
    db: AsyncSession = Depends(get_db),
    result: str | None = Query(None),
    op: str | None = Query(None),
    applied: int | None = Query(None, ge=0),
) -> HTMLResponse:
    """The six syncing tools for one playlist, each with its exact count (D-7).

    A read of our own tables — ``playlist_tracks`` joined to ``saved_tracks`` and
    ``followed_artists`` — so every number is traceable to a query and none of
    them is a Spotify call.  Three outcomes, told apart the way D-2's page tells
    them apart:

    * a preview — 200, six operations, each with its count, its sample and the
      capability that gates its write;
    * a playlist the library does not hold — 404 (``missing_playlist``), because
      "it is not there" is not "we could not look";
    * a *read* that failed — 200 with the degraded banner and no numbers, because
      a guess here would be a claim about somebody's library.

    **Nothing here writes.**  The GET is the preview; the POST below runs an
    operation, and its default is a dry run.
    """
    if _db_offline(request):
        return _render(
            request,
            "sync.html",
            _sync_context(request, playlist_id, preview=None, read_failed=True),
        )
    try:
        preview = await bulk_preview.preview_for(db, playlist_id, _sync_report(request))
    except Exception as exc:  # noqa: BLE001
        await _discard_failed_read(db)
        log.warning("sync preview %s: %s", playlist_id, exc)
        return _render(
            request,
            "sync.html",
            _sync_context(request, playlist_id, preview=None, read_failed=True),
        )
    missing = preview.status == bulk_schemas.STATUS_MISSING_PLAYLIST
    return _render(
        request,
        "sync.html",
        _sync_context(
            request,
            playlist_id,
            preview=preview,
            read_failed=False,
            result=result,
            op=op,
            applied=applied,
        ),
        status_code=404 if missing else 200,
    )


@router.post("/playlist/{playlist_id}/sync/run", include_in_schema=False)
async def run_playlist_sync(
    request: Request,
    playlist_id: int,
    db: AsyncSession = Depends(get_db),
    op: str = Form(""),
    dry_run: str = Form("1"),
    confirm: int = Form(0),
) -> Response:
    """Run one sync operation — a dry run unless the form asks otherwise (D-7).

    The four gates, in order, and each one refuses rather than half-does:

    1. the operation has to be one of the six;
    2. a *write* has to carry the exact count the preview stated (``confirm``) —
       a number the caller read off the page, so an operation cannot be fired by
       a stale form;
    3. a write is refused while A-11's measurement says the capability is missing;
    4. a plan whose read was truncated is refused, because its count is a floor.

    A dry run passes none of those gates and sends nothing: it returns the page
    with the requests that *would* have been made, which is what the tests use.
    """
    if op not in bulk_ops.SYNC_OPS:
        return _sync_redirect(playlist_id, "unknown-operation")
    if _db_offline(request):
        return _sync_redirect(playlist_id, "store-unavailable")
    try:
        read = await bulk_preview.read_playlist(db, playlist_id)
    except Exception as exc:  # noqa: BLE001
        await _discard_failed_read(db)
        log.warning("sync run read %s: %s", playlist_id, exc)
        return _sync_redirect(playlist_id, "store-unavailable")
    if read is None:
        return _sync_redirect(playlist_id, "missing-playlist")

    wants_write = dry_run.strip().lower() in _SYNC_WRITE_VALUES
    report = _sync_report(request)
    plan = bulk_preview.plan_for(read, op)
    if wants_write:
        # The gates are checked *before* a client is built: a refused write must
        # not even read a token, let alone send anything.
        if confirm != plan.count:
            return _sync_redirect(playlist_id, "count-mismatch", op=op)
        if bulk_scope.capability_view(report, plan.capability).refuses:
            return _sync_redirect(playlist_id, "refused", op=op)
        if not plan.exact:
            return _sync_redirect(playlist_id, "refused", op=op)

    client = await _sync_write_client(request) if wants_write else None
    audit = bulk_engine.LearningRunSink(db) if wants_write else None
    run = await bulk_engine.execute(
        plan, client, dry_run=not wants_write, audit=audit, report=report
    )
    log.info(
        "bulk sync %s playlist=%s dry_run=%s status=%s applied=%s batches=%s",
        op,
        playlist_id,
        run.dry_run,
        run.status,
        run.applied,
        len(run.batches),
    )
    if run.dry_run:
        return _render(
            request,
            "sync.html",
            _sync_context(
                request,
                playlist_id,
                preview=bulk_preview.build_preview(read, report),
                read_failed=False,
                run=bulk_preview.run_view(run),
            ),
        )
    if run.status == "ok" and not run.batches:
        return _sync_redirect(playlist_id, "nothing-to-do", op=op, applied=0)
    return _sync_redirect(playlist_id, run.status, op=op, applied=run.applied)


# Duplicate / transfer / export — the copy, and the file (D-8)
# ---------------------------------------------------------------------------
#
# Two affordances, and one rule: the copy is **preview-first**.  The GET states
# exactly what would be written (the source, the name the copy takes, the row
# count) and writes nothing; the POST is the confirmation and is the only place a
# copy exists.  The export is a GET because producing a file is what a download
# is — it writes to the bucket, never to a temp directory, and it refuses with a
# stated reason when the bucket is not there.


def _playlist_write_state(request: Request) -> tuple[bool, bool, str]:
    """A-11's measured verdict for ``playlist_write``, from the startup probe.

    The report is the one ``api/main.py`` stored on the app after probing the
    broker, so the page states what was **measured** rather than what we hope.
    No report at all (a local checkout with no broker) is "not measured", which
    :func:`spotify_transfer_state` renders as not offered.
    """
    report = getattr(request.app.state, "spotify_scope_report", None)
    if not isinstance(report, dict):
        return False, False, ""
    capabilities = report.get("capabilities")
    if not isinstance(capabilities, dict):
        return False, False, ""
    capability = capabilities.get("playlist_write")
    if not isinstance(capability, dict):
        return False, False, ""
    return (
        bool(capability.get("measured")),
        bool(capability.get("enabled")),
        str(capability.get("reason") or ""),
    )


def _transfer_spotify_note(request: Request) -> tuple[bool, str]:
    """Whether a copy *to Spotify* is offered here, and the sentence why not."""
    measured, enabled, reason = _playlist_write_state(request)
    return spotify_transfer_state(measured=measured, enabled=enabled, reason=reason)


def _export_storage() -> Any:
    """The bucket's storage client, or raise :class:`ExportStorageError`.

    Constructing the facade is where a missing bucket or missing credentials
    shows up, and it becomes the same error the writer raises so the route has one
    failure to report.  There is deliberately no fallback to a local path:
    KI-005 was exports having nowhere to go, and the fix was the bucket.
    """
    from spotify_ai.cloud.s3 import CloudStorageFacade

    try:
        return CloudStorageFacade()
    except Exception as exc:  # noqa: BLE001 — every provider's own init failure
        raise ExportStorageError(
            f"the export bucket is not reachable from this instance ({exc})"
        ) from exc


@router.get(
    "/playlist/{playlist_id}/copy", response_class=HTMLResponse, include_in_schema=False
)
async def page_playlist_copy(
    request: Request,
    playlist_id: int,
    db: AsyncSession = Depends(get_db),
) -> HTMLResponse:
    """The copy's preview — and nothing else (D-8, preview-first).

    Three outcomes, told apart the way D-2's page tells them apart: a preview
    (200), a playlist the library does not hold (404, ``missing``), and a read
    that failed (200 with the degraded banner and no numbers).  **No branch here
    writes**: the confirm is ``POST /playlist/<id>/copy``, and this page's whole
    job is to make that button's effect knowable before it is pressed.
    """
    try:
        source = await copy_source(db, playlist_id, limit=COPY_READ_LIMIT_MAX)
    except CopySourceMissing:
        return _render(
            request,
            "playlist_transfer.html",
            {"missing": True, "playlist_id": playlist_id, "preview": None},
            status_code=404,
        )
    except Exception as exc:  # noqa: BLE001 — the read's own failure modes
        log.warning("playlist copy %s: source read failed (%s)", playlist_id, exc)
        return _render(
            request,
            "playlist_transfer.html",
            {
                "missing": False,
                "playlist_id": playlist_id,
                "preview": None,
                "transfer_read_failed": True,
            },
        )
    try:
        names = await playlist_names(db)
    except Exception as exc:  # noqa: BLE001
        log.warning("playlist copy %s: name read failed (%s)", playlist_id, exc)
        names = []
    try:
        provenance = await copy_provenance(db, playlist_id)
    except Exception as exc:  # noqa: BLE001
        log.warning("playlist copy %s: provenance read failed (%s)", playlist_id, exc)
        provenance = None
    preview = copy_preview(
        source_playlist_id=playlist_id,
        source_name=source.name,
        rows=source.rows,
        existing_names=names,
        spotify=_transfer_spotify_note(request),
    )
    return _render(
        request,
        "playlist_transfer.html",
        {
            "missing": False,
            "playlist_id": playlist_id,
            "source": source,
            "preview": preview,
            "provenance": provenance,
            "formats": EXPORT_FORMATS,
            "export_format": EXPORT_CSV,
        },
    )


@router.post("/playlist/{playlist_id}/copy", include_in_schema=False)
async def page_playlist_copy_confirm(
    request: Request,
    playlist_id: int,
    db: AsyncSession = Depends(get_db),
) -> Response:
    """The confirmed copy: the one place a copy is written (D-8).

    The source is read again rather than taken from the preview's form, because
    the rows are the thing being copied and a stale form would copy a playlist
    that has since changed.  A read that stopped short of the playlist's own
    length refuses (409) instead of writing a partial copy — the copy's length
    disagreeing with the source's is the one thing a copy may not do.

    The write is one transaction (``create_copy``'s inserts share this request's
    session), the provenance row goes with it, and the redirect names the new
    playlist so the owner lands on what was made.
    """
    try:
        source = await copy_source(db, playlist_id, limit=COPY_READ_LIMIT_MAX)
    except CopySourceMissing as exc:
        raise HTTPException(
            status_code=404, detail=f"no playlist with id {playlist_id}"
        ) from exc
    if source.truncated:
        raise HTTPException(
            status_code=409,
            detail=(
                f"playlist {playlist_id} holds {source.rows_total} rows and only "
                f"{source.rows_read} were read — a copy of part of a playlist is "
                "not a copy of it, so nothing was written"
            ),
        )
    names = await playlist_names(db)
    new_id = await create_copy(
        db,
        source_playlist_id=playlist_id,
        name=copy_name(source.name, names),
        rows=source.rows,
    )
    await db.commit()
    invalidate_on_write("playlist.copy")
    return RedirectResponse(
        f"/playlist/{new_id}?copied_from={playlist_id}", status_code=303
    )


@router.get(
    "/playlist/{playlist_id}/export",
    response_class=Response,
    include_in_schema=False,
)
async def page_playlist_export(
    request: Request,
    playlist_id: int,
    format: str = Query(default=EXPORT_CSV, description="csv | m3u | json"),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Write one playlist's rows to the export bucket, and hand the file over (D-8).

    ``?format=`` picks one of the three, and anything else is a 400 naming them.
    The rows are read from the library (never from a form), the file is rendered
    and stored by :func:`spotify_ai.services.playlist_export.export_playlist` —
    which parses it back before returning, so what is served is a file that has
    been read — and the answer is:

    * a 303 to the **signed URL** when the credentials can sign one (the only way
      a file leaves a bucket with public access prevention enforced, KI-005);
    * the bytes themselves, as an attachment, when they cannot — the same file,
      from the instance that stored it;
    * a 503 with the stated reason when the bucket is not configured or refused
      the upload.  Never a temporary file: an export that "worked" into ``/tmp``
      is the bug KI-005 recorded, not a fallback.

    A playlist longer than ``COPY_READ_LIMIT_MAX`` refuses (409) rather than
    exporting the part that fit: the file's row count has to be the playlist's
    own length, and a file that silently held a third of a playlist would be a
    wrong answer wearing the shape of a right one.
    """
    if not is_export_format(format):
        raise HTTPException(
            status_code=400,
            detail=f"unsupported export format {format!r}; use one of "
            + ", ".join(EXPORT_FORMATS),
        )
    try:
        source = await copy_source(db, playlist_id, limit=COPY_READ_LIMIT_MAX)
    except CopySourceMissing as exc:
        raise HTTPException(
            status_code=404, detail=f"no playlist with id {playlist_id}"
        ) from exc
    if source.truncated:
        # An export of part of a playlist is not an export of it, and a file that
        # says nothing about what it left out is a wrong answer (D-5's own rule).
        raise HTTPException(
            status_code=409,
            detail=(
                f"playlist {playlist_id} holds {source.rows_total} rows and only "
                f"{source.rows_read} could be read — an export of part of a "
                "playlist is not an export of it, so no file was written"
            ),
        )
    try:
        storage = _export_storage()
        result = await asyncio.to_thread(
            export_playlist,
            storage,
            playlist_id=playlist_id,
            playlist_name=source.name,
            rows=list(source.rows),
            fmt=format,
        )
    except ExportStorageError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if result.signed_url:
        return RedirectResponse(result.signed_url, status_code=303)
    return Response(
        content=result.content,
        media_type=result.media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{result.filename}"',
            "X-Export-Key": result.key,
            "X-Export-Read-Back": result.read_back,
        },
    )


# ---------------------------------------------------------------------------
# Write-back to Spotify — the six operations, behind A-11's scope check (D-9)
# ---------------------------------------------------------------------------
#
# The roadmap's row: *create/rename/reorder/delete a playlist and add/remove
# tracks, all preview-first*, with the scope present a created playlist visible in
# the owner's account "verified by re-reading it through the API", and with it
# absent "every write affordance hidden with a stated reason and the export path
# offered instead".
#
# Three rules, one per clause:
#
# * **the GET is the preview.**  All six operations render with their exact count,
#   the sentences they would carry out and the reason each is not offered, and
#   nothing is written — the plans are values (`writeback.ops`).
# * **the POST is the only place a call is sent, and it is a dry run by default.**
#   A real run passes the same gates D-7's does: a known operation, the
#   confirmation number the preview stated, A-11's measurement, and a count that
#   is a number rather than a floor.  The gates are checked *before* a client is
#   built, so a refused write never even reads a token.
# * **nothing claims success without a read-back.**  The engine re-reads the
#   playlist through the API after the calls and the page renders that verdict;
#   "unconfirmed" is its own outcome, not a success with a footnote.
#
# When A-11's report is absent the affordances are hidden rather than shown
# disabled, and the page offers the export links the D-8 route already serves.

#: The sentences the page turns a run's result code into.  The codes are this
#: module's own literals, so nothing user-supplied reaches the Location header.
_WRITEBACK_RESULTS: dict[str, str] = {
    "dry_run": "Dry run — these requests were not sent.",
    "ok": "Done, and the re-read confirms it.",
    "unconfirmed": (
        "The requests were sent, but the re-read did not confirm them — nothing "
        "is claimed about the account."
    ),
    "refused": "Refused before sending anything; the stated reason is below.",
    "no-client": "No Spotify token is configured on this instance, so nothing was sent.",
    "error": "Spotify refused the call or it did not complete; the message is below.",
    "count-mismatch": (
        "The confirmation number did not match the count this preview stated, so "
        "nothing was sent."
    ),
    "unknown-operation": "That is not one of the six write-back operations.",
    "missing-playlist": "There is no such playlist in the library.",
    "store-unavailable": "The database could not be reached.",
}

#: Form values that mean "actually write".  Anything else — including an absent
#: field — is a dry run, which is the safe default the tests rely on.
_WRITEBACK_WRITE_VALUES = frozenset({"0", "false", "no", "off"})

#: Form values that mean ``public`` on a create.  Anything else — including an
#: absent field — is private, which is the safe default for somebody's library.
_WRITEBACK_PUBLIC_VALUES = frozenset({"1", "true", "yes", "on"})


def _writeback_report(request: Request) -> Any:
    """A-11's measured scope report, the same one D-7's surfaces read."""
    return _sync_report(request)


def _writeback_redirect(
    playlist_id: int,
    result: str,
    *,
    op: str | None = None,
    applied: int | None = None,
) -> RedirectResponse:
    """POST/redirect/GET back to the write-back page with the outcome in the query.

    The write-back is the item with the largest blast radius in Phase D — it
    changes the owner's real account — so a real run redirects rather than
    rendering, and the numbers that ride along are this module's own code and
    ints, never a value the caller supplied.
    """
    params: dict[str, str] = {"result": result}
    if op:
        params["op"] = op
    if applied is not None:
        params["applied"] = str(int(applied))
    return RedirectResponse(
        f"/playlist/{playlist_id}/writeback?{urlencode(params)}", status_code=303
    )


async def _writeback_client(request: Request) -> Any:
    """The real Spotify client for a non-dry run, or ``None`` when no token exists.

    Only reached on a run that is *not* a dry run, which the template offers only
    while A-11's measurement says the capability is granted.  The broker read is
    off the event loop because it is a blocking HTTP call.
    """
    from spotify_ai.config.settings import Settings
    from spotify_ai.services import spotify_scopes

    settings = getattr(request.app.state, "session_settings", None) or Settings()
    token = await asyncio.to_thread(spotify_scopes.load_owner_token, settings)
    return build_writeback_client(token.token)


def _writeback_plans(
    read: Any,
    request: Request,
    *,
    new_name: str = "",
    public: bool = False,
    from_position: int | None = None,
    to_position: int | None = None,
) -> tuple[Any, ...]:
    """The six plans for one read, each carrying A-11's verdict."""
    return writeback_ops.plan_all(
        read.rows,
        playlist_id=read.playlist_id,
        playlist_name=read.name,
        spotify_id=read.spotify_id,
        report=_writeback_report(request),
        new_name=new_name or None,
        public=public,
        from_position=from_position,
        to_position=to_position,
        truncated=read.truncated,
    )


def _writeback_context(
    request: Request,
    playlist_id: int,
    *,
    plans: Any,
    read_failed: bool,
    missing: bool = False,
    result: str | None = None,
    op: str | None = None,
    applied: int | None = None,
    run: Any = None,
) -> dict[str, Any]:
    """The context ``writeback.html`` renders, whether it is a page or a dry run."""
    note = _WRITEBACK_RESULTS.get(result or "")
    if note and applied is not None and result == "ok" and applied:
        note = f"{note} {applied} change(s) applied."
    return {
        "plans": plans,
        "writeback_read_failed": read_failed,
        "missing": missing,
        "playlist_id": playlist_id,
        "writeback_result": result,
        "writeback_result_note": note,
        "writeback_result_op": op if op in writeback_ops.WRITEBACK_OPS else None,
        "writeback_applied": applied,
        "run": run,
        "formats": EXPORT_FORMATS,
    }


@router.get(
    "/playlist/{playlist_id}/writeback",
    response_class=HTMLResponse,
    include_in_schema=False,
)
async def page_playlist_writeback(
    request: Request,
    playlist_id: int,
    db: AsyncSession = Depends(get_db),
    result: str | None = Query(None),
    op: str | None = Query(None),
    applied: int | None = Query(None, ge=0),
) -> HTMLResponse:
    """The six write-back operations for one playlist, preview-first (D-9).

    A read of our own tables (the membership rows D-5, D-7 and D-8 already read)
    crossed with A-11's measured scope report, so each operation renders with its
    exact count *and* the reason it is or is not offered.  Three outcomes, told
    apart the way D-2's page tells them apart:

    * a preview — 200, six operations, each with its count and its stated verdict;
    * a playlist the library does not hold — 404 (``missing``), because "it is not
      there" is not "we could not look";
    * a *read* that failed — 200 with the degraded banner and no numbers, because
      a guess here would be a claim about somebody's Spotify account.

    **Nothing here writes**: the POST below is the only place a call is sent, and
    its default is a dry run.
    """
    if _db_offline(request):
        return _render(
            request,
            "writeback.html",
            _writeback_context(request, playlist_id, plans=(), read_failed=True),
        )
    try:
        read = await bulk_preview.read_playlist(db, playlist_id)
    except Exception as exc:  # noqa: BLE001
        await _discard_failed_read(db)
        log.warning("writeback preview %s: %s", playlist_id, exc)
        return _render(
            request,
            "writeback.html",
            _writeback_context(request, playlist_id, plans=(), read_failed=True),
        )
    if read is None:
        return _render(
            request,
            "writeback.html",
            _writeback_context(
                request, playlist_id, plans=(), read_failed=False, missing=True
            ),
            status_code=404,
        )
    return _render(
        request,
        "writeback.html",
        _writeback_context(
            request,
            playlist_id,
            plans=_writeback_plans(read, request),
            read_failed=False,
            result=result,
            op=op,
            applied=applied,
        ),
    )


@router.post("/playlist/{playlist_id}/writeback/run", include_in_schema=False)
async def run_playlist_writeback(
    request: Request,
    playlist_id: int,
    db: AsyncSession = Depends(get_db),
    op: str = Form(""),
    dry_run: str = Form("1"),
    confirm: int = Form(0),
    new_name: str = Form(""),
    public: str = Form("false"),
    from_position: int | None = Form(None),
    to_position: int | None = Form(None),
) -> Response:
    """Run one write-back operation — a dry run unless the form asks otherwise (D-9).

    The gates, in order, and each one refuses rather than half-does:

    1. the operation has to be one of the six;
    2. a *write* has to carry the exact count the preview stated (``confirm``) —
       a number the caller read off the page, so an operation cannot be fired by
       a stale form;
    3. the plan has to be executable at all: A-11's measurement granted the
       capability, and the plan itself has no gap (no Spotify id, no new name,
       nothing to do, a count that is only a floor).  A hidden scope refuses here,
       before a token is read;
    4. a plan whose read was truncated is refused, because its count is a floor.

    A dry run passes none of those gates and sends nothing: it re-renders the page
    with the requests that *would* have been made, which is what the tests use.
    """
    if op not in writeback_ops.WRITEBACK_OPS:
        return _writeback_redirect(playlist_id, "unknown-operation")
    if _db_offline(request):
        return _writeback_redirect(playlist_id, "store-unavailable")
    try:
        read = await bulk_preview.read_playlist(db, playlist_id)
    except Exception as exc:  # noqa: BLE001
        await _discard_failed_read(db)
        log.warning("writeback run read %s: %s", playlist_id, exc)
        return _writeback_redirect(playlist_id, "store-unavailable")
    if read is None:
        return _writeback_redirect(playlist_id, "missing-playlist")

    wants_write = dry_run.strip().lower() in _WRITEBACK_WRITE_VALUES
    public_flag = public.strip().lower() in _WRITEBACK_PUBLIC_VALUES
    plans = _writeback_plans(
        read,
        request,
        new_name=new_name,
        public=public_flag,
        from_position=from_position,
        to_position=to_position,
    )
    plan = plans[writeback_ops.WRITEBACK_OPS.index(op)]
    if wants_write:
        # The gates are checked *before* a client is built: a refused write must
        # not even read a token, let alone send anything.
        if confirm != plan.count:
            return _writeback_redirect(playlist_id, "count-mismatch", op=op)
        if not plan.executable:
            return _writeback_redirect(playlist_id, "refused", op=op)

    client = await _writeback_client(request) if wants_write else None
    run = await writeback_engine.execute(plan, client, dry_run=not wants_write)
    log.info(
        "writeback %s playlist=%s dry_run=%s status=%s applied=%s calls=%s",
        op,
        playlist_id,
        run.dry_run,
        run.status,
        run.applied,
        len(run.calls),
    )
    if run.dry_run:
        return _render(
            request,
            "writeback.html",
            _writeback_context(
                request,
                playlist_id,
                plans=plans,
                read_failed=False,
                result=run.status,
                op=op,
                run=run,
            ),
        )
    return _writeback_redirect(playlist_id, run.status, op=op, applied=run.applied)


# ---------------------------------------------------------------------------
# Playlist insights (D-6)
# ---------------------------------------------------------------------------


async def _playlist_insights(
    request: Request,
    service: AnalyticsService,
    playlist_id: int,
    limit: int,
) -> Any:
    """One playlist's insights, or :data:`_PLAYLIST_READ_FAILED` (D-6).

    The same three outcomes as the detail page: a ``PlaylistInsights``, ``None``
    for a playlist that does not exist, and the sentinel for a read that failed —
    because "we could not count" must not render as "there is nothing".
    """
    if _db_offline(request):
        return _PLAYLIST_READ_FAILED
    return await _safe(
        request,
        lambda: service.playlist_insights(playlist_id, limit=limit),
        _PLAYLIST_READ_FAILED,
        what="playlist_insights",
    )


@router.get(
    "/playlist/{playlist_id}/insights",
    response_class=HTMLResponse,
    include_in_schema=False,
)
async def page_playlist_insights(
    request: Request,
    playlist_id: int,
    service: AnalyticsService = ServiceDep,
    limit: int = Query(
        PLAYLIST_INSIGHTS_LIMIT_DEFAULT, ge=1, le=PLAYLIST_INSIGHTS_LIMIT_MAX
    ),
) -> HTMLResponse:
    """One playlist crossed with the play history — *View insights* (D-6).

    The playlist-internal half (tempo, mood, artist concentration, mean features)
    is what the reference app calls *View insights* and still marks BETA; the
    half it has no data for is the join: which of these tracks the owner actually
    played, when they first and last played each one, and — the answer only 17
    years of history gives — **which tracks they never played at all**.

    ``limit`` sizes the three lists (most played, neglected, artists); it does
    not touch the counts, which are always over the whole playlist.
    """
    insights = await _playlist_insights(request, service, playlist_id, limit)
    status = 404 if insights is None else 200
    return _render(
        request,
        "playlist_insights.html",
        {
            "insights": insights if insights is not _PLAYLIST_READ_FAILED else None,
            "playlist_id": playlist_id,
            "playlist_read_failed": insights is _PLAYLIST_READ_FAILED,
        },
        status_code=status,
    )


# ---------------------------------------------------------------------------
# HTMX fragments (dashboard)
# ---------------------------------------------------------------------------


@router.get(
    "/dashboard/stats-bar", response_class=HTMLResponse, include_in_schema=False
)
async def fragment_stats_bar(
    request: Request, service: AnalyticsService = ServiceDep
) -> HTMLResponse:
    """Lifetime totals — the dashboard's 30 s poll (I-10).

    The poll reads through ``global_query_cache`` like any other analytics
    reader; what makes it honest is that the *writers* invalidate that cache
    when they change a row (``spotify_ai.caching.invalidate_on_write``), so a
    number that moved in the database shows up within one cycle.  The fragment
    stamps the render time and the data generation, so a value that has been
    served from a warm cache says so instead of posing as live.
    """
    # The KPI row is counted over the page's window, not lifetime: a dashboard at
    # ?period=7d that reports the same 16 plays as "All time" is telling two
    # different stories on one screen (its trend card already follows the chips).
    period_ctx = _period_context(request.query_params.get("period"))
    stats = await _safe(
        request,
        lambda: service.period_totals(period_ctx["period"]),
        _EMPTY_TOTAL_STATS,
        what="stats_bar",
    )
    return _render(
        request,
        "partials/_stats_bar.html",
        {"stats": stats, "period_label": period_ctx["period_label"], **period_ctx},
    )


@router.post("/dashboard/refresh", include_in_schema=False)
async def refresh_dashboard() -> Response:
    """Force a real refresh: drop the derived caches, then reload the page.

    The header button used to be ``window.location.reload()``, which re-read the
    same 300 s analytics cache and redrew a five-minute-old number as if the
    click had refreshed it.  This invalidates what the dashboard reads and
    answers ``HX-Redirect``, so the reload that follows cannot hit the value it
    was already showing.

    Invalidating on an explicit click is safe in the way A-13 cares about:
    only a human pressing the button pays for the recompute.
    """
    result = invalidate_on_write("dashboard.refresh")
    log.info("dashboard refresh: %s", result)
    return Response(status_code=204, headers={"HX-Redirect": "/"})


@router.get("/dashboard/streak", response_class=HTMLResponse, include_in_schema=False)
async def fragment_streak(
    request: Request, service: AnalyticsService = ServiceDep
) -> HTMLResponse:
    """Current and longest listening streak."""
    streak = await _safe(request, service.streak, None, what="streak")
    return _render(request, "partials/_streak.html", {"streak": streak})


@router.get(
    "/dashboard/top-artists", response_class=HTMLResponse, include_in_schema=False
)
async def fragment_top_artists(
    request: Request,
    service: AnalyticsService = ServiceDep,
    period: str | None = Query(None),
    limit: int = Query(10, ge=1, le=100),
) -> HTMLResponse:
    """Ranked artists over a trailing period."""
    days = _period_context(period)["period"]
    artists = await _safe(
        request,
        lambda: service.top_artists(period_days=days, limit=limit),
        [],
        what="top_artists",
    )
    return _render(
        request,
        "partials/_top_artists.html",
        {"artists": artists, **_period_context(period)},
    )


@router.get(
    "/dashboard/top-tracks", response_class=HTMLResponse, include_in_schema=False
)
async def fragment_top_tracks(
    request: Request,
    service: AnalyticsService = ServiceDep,
    period: str | None = Query(None),
    limit: int = Query(10, ge=1, le=100),
) -> HTMLResponse:
    """Ranked tracks over a trailing period."""
    days = _period_context(period)["period"]
    tracks = await _safe(
        request,
        lambda: service.top_tracks(period_days=days, limit=limit),
        [],
        what="top_tracks",
    )
    return _render(
        request,
        "partials/_top_tracks.html",
        {"tracks": tracks, **_period_context(period)},
    )


@router.get("/dashboard/genres", response_class=HTMLResponse, include_in_schema=False)
async def fragment_genres(
    request: Request,
    service: AnalyticsService = ServiceDep,
    period: str | None = Query(None),
) -> HTMLResponse:
    """Genre distribution over a trailing period.

    The period must be forwarded: the chart is meaningless at the 30-day
    default when recent listening is quiet (a handful of plays makes one
    genre look dominant), and the surrounding dashboard is usually showing a
    longer window.
    """
    days = _period_context(period)["period"]
    genres = await _safe(
        request,
        lambda: service.genre_distribution(period_days=days),
        [],
        what="genres",
    )
    return _render(
        request, "partials/_genres.html", {"genres": genres, **_period_context(period)}
    )


@router.get(
    "/dashboard/daily-trend", response_class=HTMLResponse, include_in_schema=False
)
async def fragment_daily_trend(
    request: Request,
    service: AnalyticsService = ServiceDep,
    days: int = Query(30, ge=1, le=365),
) -> HTMLResponse:
    """Daily play counts for the last *days* days.

    C-13: the fragment answers with the *calendar* series — every day of the
    window, gaps included — so the chart can render a day the query returned no
    row for as a gap instead of a fabricated zero.
    """
    series = await _safe(
        request,
        lambda: service.daily_trend_series(days=days),
        None,
        what="daily_trend",
    )
    return _render(
        request, "partials/_daily_trend.html", {"series": series, "days": days}
    )


# ---------------------------------------------------------------------------
# HTMX fragments (explore)
# ---------------------------------------------------------------------------


async def _chart_data(
    request: Request, service: AnalyticsService, chart_type: str, period: int
) -> list[Any]:
    """Resolve the series backing an explore chart type.

    ``bar`` charts top tracks, ``line`` charts daily plays, ``heatmap`` charts
    plays per hour of day (which is a lifetime aggregate, not a period window).

    C-13: ``line`` answers with the *calendar* series (``DailyTrendSeries``), not
    a bare row list, so the explorer's line chart breaks at a day the query has no
    row for instead of drawing across it.  The other two stay row lists.
    """
    if chart_type == "bar":
        return await _safe(
            request,
            lambda: service.top_tracks(period_days=period, limit=20),
            [],
            what="explore_bar",
        )
    if chart_type == "line":
        return await _safe(
            request,
            lambda: service.daily_trend_series(days=period),
            None,
            what="explore_line",
        )
    return await _safe(request, service.hourly_patterns, [], what="explore_heatmap")


@router.get("/explore/chart", response_class=HTMLResponse, include_in_schema=False)
async def fragment_explore_chart(
    request: Request,
    service: AnalyticsService = ServiceDep,
    chart_type: str = Query("bar", pattern="^(bar|line|heatmap)$"),
    period: str | None = Query(None),
    period_days: int | None = Query(None, ge=1, le=3650),
    artist: str | None = Query(None),
    genre: str | None = Query(None),
    platform: str | None = Query(None),
) -> HTMLResponse:
    """Swappable chart fragment.

    The explorer's filter selects post ``artist``/``genre``/``platform``; the
    aggregates behind this fragment do not support per-dimension filtering yet,
    so the values are accepted (the UI sends them with ``hx-include``) and
    ignored rather than silently changing the series.
    """
    chart_data = await _chart_data(
        request,
        service,
        chart_type,
        _custom_period_days(period, period_days),
    )
    return _render(
        request,
        "partials/_explore_chart.html",
        {
            "chart_type": chart_type,
            "period": period,
            "chart_data": chart_data,
            "filters": {"artist": artist, "genre": genre, "platform": platform},
        },
    )


# ---------------------------------------------------------------------------
# First-run onboarding (B-9)
# ---------------------------------------------------------------------------


@router.get("/onboarding", response_class=HTMLResponse, include_in_schema=False)
async def page_onboarding(
    request: Request,
    service: AnalyticsService = ServiceDep,
    db: AsyncSession = Depends(get_db),
) -> Response:
    """What the app knows about the owner — history span, plays, genres, memory.

    Shown once.  Dismissal is a server-side flag, so once it is set this URL
    stops rendering the screen and simply returns to the dashboard.
    """
    if await _onboarding_dismissed(request, db):
        return RedirectResponse("/", status_code=303)
    context = await _onboarding_context(request, service, db)
    return _render(request, "onboarding.html", context)


@router.post("/onboarding/dismiss", include_in_schema=False)
async def dismiss_onboarding(db: AsyncSession = Depends(get_db)) -> RedirectResponse:
    """Record the dismissal server-side and return to the dashboard."""
    try:
        await _record_onboarding_dismissed(db)
    except Exception as exc:  # noqa: BLE001
        # The screen must not 500 because the flag could not be written; it
        # simply comes back on the next visit rather than losing the request.
        log.warning("onboarding dismissal could not be persisted (%s)", exc)
    return RedirectResponse("/", status_code=303)
