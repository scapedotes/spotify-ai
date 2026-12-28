"""Fast-path deterministic intent short-circuit for low-latency Chat (Roadmap v7 P2.1).

Handles high-frequency, unambiguous requests directly against typed services
without paying a multi-step LLM agent round-trip (0 LLM tokens, <1s latency):
1. Direct Spotify playback transport controls (pause, resume, next/skip, previous).
2. Direct "what's playing / now playing" queries.
3. Direct "top N artists / tracks" queries over standard trailing windows.

Ambiguous, compound, or open-ended questions return ``None`` so the full
``ToolCallingAgent`` handles them normally.
"""

import logging
import re
from typing import Any

from spotify_ai.ai.handlers import HandlerResult, Intent
from spotify_ai.ai.handlers.playback_handler import PlaybackHandler
from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.db.session import async_session_factory

logger = logging.getLogger(__name__)

_PLAYBACK_PATTERNS: tuple[tuple[re.Pattern[str], dict[str, Any]], ...] = (
    (
        re.compile(
            r"^(?:please\s+)?pause(?:\s+(?:the\s+)?(?:music|playback|spotify|track|song))?[.!?]*$",
            re.I,
        ),
        {"action": "pause"},
    ),
    (
        re.compile(
            r"^(?:please\s+)?(?:resume|unpause)(?:\s+(?:the\s+)?(?:music|playback|spotify))?[.!?]*$",
            re.I,
        ),
        {"action": "resume"},
    ),
    (
        re.compile(
            r"^(?:please\s+)?(?:skip|next)(?:\s+(?:this\s+)?(?:track|song))?[.!?]*$",
            re.I,
        ),
        {"action": "next"},
    ),
    (
        re.compile(
            r"^(?:please\s+)?(?:previous|prev|go\s+back)(?:\s+(?:track|song))?[.!?]*$",
            re.I,
        ),
        {"action": "previous"},
    ),
    (
        re.compile(r"^(?:turn\s+)?shuffle\s+(on|off)[.!?]*$", re.I),
        {"action": "shuffle"},
    ),
)

_TOP_RE = re.compile(
    r"^(?:what\s+(?:are|were)\s+my\s+|show\s+(?:me\s+)?my\s+)?top\s+(\d{1,2})?\s*"
    r"(artists?|tracks?|songs?)"
    r"(?:\s+(?:lately|recently|this\s+month|last\s+30\s+days|this\s+week|last\s+7\s+days|this\s+year|last\s+year|all\s+time))?"
    r"[?!.]*$",
    re.I,
)


def match_fast_playback(question: str) -> dict[str, Any] | None:
    """Return direct playback params when *question* is a bare transport command."""
    q = (question or "").strip()
    if not q or len(q) > 64:
        return None
    for pattern, base_params in _PLAYBACK_PATTERNS:
        m = pattern.match(q)
        if m:
            params = dict(base_params)
            if params.get("action") == "shuffle" and m.lastindex:
                params["shuffle"] = m.group(1).lower() == "on"
            return params
    return None


def match_fast_top_stats(question: str) -> dict[str, Any] | None:
    """Return `{kind, limit, period_days}` for simple top-artists/tracks queries."""
    q = (question or "").strip()
    if not q or len(q) > 90:
        return None
    m = _TOP_RE.match(q)
    if not m:
        return None
    raw_limit = m.group(1)
    limit = max(1, min(15, int(raw_limit))) if raw_limit else 5
    noun = m.group(2).lower()
    kind = "artists" if noun.startswith("artist") else "tracks"
    lowered = q.lower()
    if "week" in lowered or "7 days" in lowered:
        period_days = 7
    elif "year" in lowered:
        period_days = 365
    elif "all time" in lowered:
        period_days = 3650
    else:
        period_days = 30
    return {"kind": kind, "limit": limit, "period_days": period_days}


async def try_fast_path(
    question: str,
    *,
    llm: Any,
) -> tuple[Intent, HandlerResult] | None:
    """Attempt a deterministic <1s fast-path answer; return None to fall through."""
    pb_params = match_fast_playback(question)
    if pb_params is not None:
        try:
            handler = PlaybackHandler(llm=llm)
            res = await handler.execute({**pb_params, "question": question})
            return Intent.PLAYBACK_CONTROL, HandlerResult(
                intent=Intent.PLAYBACK_CONTROL,
                context={**(res.context or {}), "fast_path": True},
                answer=res.answer or (res.context or {}).get("detail") or "Done.",
                artifact=res.artifact,
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("Fast-path playback skipped (%s)", exc)
            return None

    top_params = match_fast_top_stats(question)
    if top_params is not None:
        try:
            async with async_session_factory() as db:
                svc = AnalyticsService(db)
                period = top_params["period_days"]
                limit = top_params["limit"]
                if top_params["kind"] == "artists":
                    rows = await svc.top_artists(period_days=period, limit=limit)
                    if not rows:
                        return None
                    lines = [f"Your top {len(rows)} artists (last {period} days):"]
                    for idx, a in enumerate(rows, 1):
                        lines.append(
                            f"{idx}. **{a.name}** — {a.plays:,} plays ({a.hours:.1f} h)"
                        )
                    return Intent.QUERY_DB, HandlerResult(
                        intent=Intent.QUERY_DB,
                        context={
                            "fast_path": True,
                            "period_days": period,
                            "count": len(rows),
                        },
                        answer="\n".join(lines),
                    )
                rows = await svc.top_tracks(period_days=period, limit=limit)
                if not rows:
                    return None
                lines = [f"Your top {len(rows)} tracks (last {period} days):"]
                track_cards: list[dict[str, Any]] = []
                for idx, t in enumerate(rows, 1):
                    uri = getattr(t, "spotify_uri", None) or ""
                    lines.append(
                        f"{idx}. **{t.name}** by {t.artist_name} — {t.plays:,} plays"
                    )
                    if uri:
                        track_cards.append(
                            {
                                "name": t.name,
                                "artist": t.artist_name,
                                "uri": uri,
                                "plays": t.plays,
                            }
                        )
                artifact = (
                    {
                        "type": "tracks",
                        "title": f"Top {len(rows)} Tracks ({period}d)",
                        "tracks": track_cards,
                    }
                    if track_cards
                    else None
                )
                return Intent.QUERY_DB, HandlerResult(
                    intent=Intent.QUERY_DB,
                    context={
                        "fast_path": True,
                        "period_days": period,
                        "count": len(rows),
                    },
                    answer="\n".join(lines),
                    artifact=artifact,
                )
        except Exception as exc:  # noqa: BLE001
            logger.debug("Fast-path top stats skipped (%s)", exc)
            return None

    return None
