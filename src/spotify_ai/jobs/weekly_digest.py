"""The weekly digest job (roadmap G-4).

What it produces, and where every number comes from — none of it is invented:

* **top artists** — plays and hours over the trailing seven days of *data*, read
  from ``listening_history`` (the same ``artists`` join ``get_top_artists``
  uses);
* **hours** — ``SUM(ms_played) / 3600000`` over the same window, so the number is
  the player's own accounting rather than a duration estimate;
* **one discovery** — a track whose **first-ever** play falls inside the window,
  ranked by how often it came back.  "New to you" is computed from the whole
  history, not from a label, so a re-listen can never masquerade as a discovery;
* **one memory callback** — the owner's least-recently-recalled
  ``conversation_memory`` row, quoted back in the digest.  Reading is the whole
  callback: the job does not touch ``last_recalled_at``, so it neither mutates
  the shared table nor changes what the *next* digest calls a callback;
* **one cost line** — ``learning_runs.details->>'cost_usd'`` summed for the week
  and for the calendar month, with the number of runs that carried a cost stated
  alongside it (v2's ``S-3``).  A week with no costed runs says so instead of
  printing a confident ``$0.00``.

The window is anchored on the **newest play** (KI-006), not on the wall clock:
this dataset stops in the past, so ``NOW() - 7 days`` would answer with nothing
and call it a quiet week.

Delivery is the other half of the item and lives in
:mod:`spotify_ai.services.digest_channel`: the job resolves the configured
channel, sends once, and records the provider's receipt — or records that the
channel is undecided, which is the state roadmap decision 3 leaves it in.  Both
halves land in one ``learning_runs`` row (``kind='digest.weekly'``), which is
also exactly what the in-app ``/digest`` page reads back, so "the owner can read
it in the app" and "a scheduled job produces a digest" are the same write.
"""

import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.config.settings import Settings
from spotify_ai.services.digest_channel import (
    CHANNEL_DECISION_NOTE,
    DigestDelivery,
    resolve_channel,
)

logger = logging.getLogger(__name__)

#: The ``learning_runs.kind`` a digest row carries.  The model's own doc names
#: this exact string, so the ledger and the page agree by construction.
DIGEST_KIND = "digest.weekly"

#: The window, in days, and how many artists the digest names.
DEFAULT_WINDOW_DAYS = 7
DEFAULT_TOP_ARTISTS = 3

#: The email/webhook subject line — stable, so a mail filter can find it.
DIGEST_SUBJECT = "Your weekly listening digest"


@dataclass
class WeeklyDigest:
    """One digest, as stored in ``learning_runs.details`` and rendered in-app."""

    window_start: datetime | None = None
    window_end: datetime | None = None
    window_days: int = DEFAULT_WINDOW_DAYS
    plays: int = 0
    hours: float = 0.0
    top_artists: list[dict[str, Any]] = field(default_factory=list)
    discovery: dict[str, Any] | None = None
    memory: dict[str, Any] | None = None
    cost: dict[str, Any] = field(default_factory=dict)
    delivery: dict[str, Any] = field(default_factory=dict)
    status: str = "success"
    duration_seconds: float = 0.0
    needs_owner: list[str] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        """Whether the window held no plays at all.

        Not a failure — a week the owner did not listen is a true digest — but
        the surface must be able to say so rather than render zeroes as if they
        were findings.
        """
        return self.plays == 0

    def as_dict(self) -> dict[str, Any]:
        """Serialise with plain JSON types (``learning_runs.details`` is JSONB)."""
        return {
            "kind": DIGEST_KIND,
            "status": self.status,
            "window": {
                "start": self.window_start.isoformat() if self.window_start else None,
                "end": self.window_end.isoformat() if self.window_end else None,
                "days": self.window_days,
            },
            "plays": self.plays,
            "hours": round(self.hours, 4),
            "top_artists": self.top_artists,
            "discovery": self.discovery,
            "memory": self.memory,
            "cost": self.cost,
            "delivery": self.delivery,
            "needs_owner": self.needs_owner,
            "duration_seconds": round(self.duration_seconds, 3),
        }


class DigestChannelLike(Protocol):
    """What the job needs of a channel — the same surface as ``DigestChannel``."""

    name: str

    async def deliver(self, subject: str, body: str) -> DigestDelivery: ...


# ---------------------------------------------------------------------------
# The SQL — every number in the digest is one of these five reads
# ---------------------------------------------------------------------------

#: Plays and milliseconds in the window.  ``ms_played`` is what the player
#: reported, so hours are measured, not estimated.
_TOTALS_SQL = text(
    """
    SELECT COUNT(*) AS plays,
           COALESCE(SUM(ms_played), 0) AS ms_played
    FROM listening_history
    WHERE ts >= :start AND ts <= :end
    """
)

#: The same leaderboard shape as ``get_top_artists``, scoped to the window the
#: digest names rather than a trailing window computed in SQL.
_TOP_ARTISTS_SQL = text(
    """
    SELECT a.name AS name,
           COUNT(*) AS plays,
           COALESCE(SUM(lh.ms_played), 0) / 3600000.0 AS hours
    FROM listening_history lh
    JOIN tracks t ON t.id = lh.track_id
    JOIN artists a ON a.id = t.artist_id
    WHERE lh.ts >= :start AND lh.ts <= :end
    GROUP BY a.id, a.name
    ORDER BY plays DESC, a.name
    LIMIT :limit
    """
)

#: A discovery is a track whose *first ever* play is inside the window.  The
#: inner aggregate covers the whole history on purpose: "new to you" is a fact
#: about the history, and a window-local MIN would call every week's favourite a
#: discovery.
_DISCOVERY_SQL = text(
    """
    WITH first_play AS (
        SELECT track_id, MIN(ts) AS first_ts
        FROM listening_history
        WHERE track_id IS NOT NULL
        GROUP BY track_id
    )
    SELECT t.name AS track,
           COALESCE(ar.name, '(unknown artist)') AS artist,
           f.first_ts AS first_played,
           COUNT(*) AS plays
    FROM first_play f
    JOIN tracks t ON t.id = f.track_id
    LEFT JOIN artists ar ON ar.id = t.artist_id
    JOIN listening_history lh
      ON lh.track_id = f.track_id AND lh.ts >= :start AND lh.ts <= :end
    WHERE f.first_ts >= :start AND f.first_ts <= :end
    GROUP BY t.name, ar.name, f.first_ts
    ORDER BY plays DESC, f.first_ts DESC, t.name
    LIMIT 1
    """
)

#: The least-recently-recalled memory: the one the owner is least likely to have
#: seen lately.  Read-only — the digest quotes it back without marking it
#: recalled, so the callback is a real surfacing and not a silent mutation of the
#: shared table.
_MEMORY_SQL = text(
    """
    SELECT id, memory_type, memory_text, created_at, last_recalled_at, mood_tag
    FROM conversation_memory
    ORDER BY COALESCE(last_recalled_at, created_at) ASC, id ASC
    LIMIT 1
    """
)

#: The cost line: what the background work itself recorded it cost.  Only rows
#: that actually carry ``cost_usd`` contribute to the total, and their count is
#: returned beside the sum so "no costed runs" can be stated instead of rounded
#: away into ``$0.00``.
_COST_SQL = text(
    """
    SELECT COUNT(*) AS runs,
           COUNT(*) FILTER (WHERE details ? 'cost_usd') AS costed_runs,
           COALESCE(SUM((details ->> 'cost_usd')::numeric)
                    FILTER (WHERE details ? 'cost_usd'), 0) AS cost_usd,
           COUNT(*) FILTER (WHERE status = 'error') AS errored_runs
    FROM learning_runs
    WHERE started_at >= :start AND started_at <= :end
    """
)


def _float(value: Any) -> float:
    """Coerce a numeric/Decimal/None from the driver into a float."""
    if value is None:
        return 0.0
    return float(value)


def _iso(moment: datetime | None) -> str | None:
    """ISO-8601 for a timestamp, or ``None``."""
    return moment.isoformat() if moment else None


class WeeklyDigestJob:
    """Produce one weekly digest, deliver it, and record both.

    Usage::

        async with async_session_factory() as session:
            result = await WeeklyDigestJob().run(session)

    The channel is injectable (``channel=...``) and otherwise resolved from
    settings; ``channel=None`` after resolution is a *valid* configuration — the
    digest is still produced and stored, and the row says the owner has not
    chosen a destination yet.
    """

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        channel: DigestChannelLike | None = None,
        window_days: int | None = None,
        top_artists: int = DEFAULT_TOP_ARTISTS,
        recorder: Any = None,
    ) -> None:
        self._settings = settings or Settings()
        self._window_days = max(
            1,
            window_days
            if window_days is not None
            else int(
                getattr(self._settings, "digest_window_days", DEFAULT_WINDOW_DAYS)
                or DEFAULT_WINDOW_DAYS
            ),
        )
        self._top_artists = max(1, int(top_artists))
        self._channel_given = channel is not None
        self._channel: DigestChannelLike | None = channel
        self._recorder = recorder or _write_learning_run

    # ── Public API ──────────────────────────────────────────────────────────

    def channel(self) -> DigestChannelLike | None:
        """The configured channel, resolved once and remembered.

        ``None`` is a real answer — roadmap decision 3 is open — and the job
        records it as ``unconfigured`` rather than inventing a destination.
        """
        if not self._channel_given:
            self._channel = resolve_channel(self._settings)
            self._channel_given = True
        return self._channel

    async def build(
        self, session: AsyncSession, *, now: datetime | None = None
    ) -> WeeklyDigest:
        """Read the five components of the digest.  Sends nothing."""
        end = await self._window_end(session)
        start = end - timedelta(days=self._window_days) if end else None
        digest = WeeklyDigest(
            window_days=self._window_days, window_end=end, window_start=start
        )
        if end is None or start is None:
            # No plays at all: an honest empty digest, not an exception.
            digest.status = "empty"
            digest.cost = await self._cost(session, None)
            return digest

        totals = (
            (await session.execute(_TOTALS_SQL, {"start": start, "end": end}))
            .mappings()
            .one()
        )
        digest.plays = int(totals["plays"] or 0)
        digest.hours = _float(totals["ms_played"]) / 3_600_000.0

        artist_rows = (
            (
                await session.execute(
                    _TOP_ARTISTS_SQL,
                    {"start": start, "end": end, "limit": self._top_artists},
                )
            )
            .mappings()
            .all()
        )
        digest.top_artists = [
            {
                "name": row["name"],
                "plays": int(row["plays"] or 0),
                "hours": round(_float(row["hours"]), 4),
            }
            for row in artist_rows
        ]

        discovery = (
            (await session.execute(_DISCOVERY_SQL, {"start": start, "end": end}))
            .mappings()
            .first()
        )
        if discovery is not None:
            digest.discovery = {
                "track": discovery["track"],
                "artist": discovery["artist"],
                "first_played": _iso(discovery["first_played"]),
                "plays": int(discovery["plays"] or 0),
            }

        memory = (await session.execute(_MEMORY_SQL)).mappings().first()
        if memory is not None:
            digest.memory = {
                "id": int(memory["id"]),
                "memory_type": memory["memory_type"],
                "memory_text": memory["memory_text"],
                "saved_at": _iso(memory["created_at"]),
                "last_recalled_at": _iso(memory["last_recalled_at"]),
                "mood_tag": memory["mood_tag"],
            }

        digest.cost = await self._cost(session, end)
        if digest.empty:
            digest.status = "empty"
        return digest

    async def run(
        self, session: AsyncSession, *, now: datetime | None = None
    ) -> dict[str, Any]:
        """Build the digest, deliver it, record it, and return the payload.

        The run's ``status`` never claims more than happened, and it maps onto the
        alerting that already exists (A-9 keys on ``learning_runs.status``):

        * ``success`` — a receipt came back from a channel;
        * ``error`` — a channel was configured and the delivery **failed**, which
          is the silent failure the roadmap's A-9 dependency exists to prevent, so
          the job's exit code fails the Cloud Run execution too;
        * ``partial`` — no channel is configured, which is roadmap decision 3
          still open.  It is *not* an error: nothing was attempted and nothing was
          lost, and failing the job every week would fire the alert for a
          decision only the owner can make.  The payload names it instead.
        """
        started = time.monotonic()
        digest = await self.build(session, now=now)
        digest.delivery = await self._deliver(digest)
        delivery_status = str(digest.delivery.get("status", "unknown"))
        if delivery_status == "delivered":
            digest.status = "success"
        elif delivery_status == "failed":
            digest.status = "error"
        else:
            digest.status = "partial"
        if digest.status != "success":
            digest.needs_owner = [CHANNEL_DECISION_NOTE]
        digest.duration_seconds = time.monotonic() - started
        payload = digest.as_dict()
        self._recorder(payload)
        return payload

    async def _deliver(self, digest: WeeklyDigest) -> dict[str, Any]:
        """Send the digest once through the resolved channel.

        No channel is not an error and not a success: it is ``unconfigured``,
        with the open decision named.  The build half of the item is complete
        either way, which is why the run still records and the page still reads.
        """
        channel = self.channel()
        if channel is None:
            return DigestDelivery(
                channel="none", status="unconfigured", detail=CHANNEL_DECISION_NOTE
            ).as_dict()
        try:
            delivery = await channel.deliver(DIGEST_SUBJECT, render_text(digest))
        except Exception as exc:  # noqa: BLE001 — a delivery must not fail the digest
            logger.exception("Digest delivery raised")
            return DigestDelivery(
                channel=getattr(channel, "name", "unknown"),
                status="failed",
                detail=f"{type(exc).__name__}: {str(exc)[:300]}",
            ).as_dict()
        return delivery.as_dict()

    # ── Internals ───────────────────────────────────────────────────────────

    async def _window_end(self, session: AsyncSession) -> datetime | None:
        """The newest play, which is where the digest's week ends (KI-006)."""
        value = await session.scalar(text("SELECT MAX(ts) FROM listening_history"))
        return value

    async def _cost(
        self, session: AsyncSession, end: datetime | None
    ) -> dict[str, Any]:
        """The cost line: this week's recorded cost, and the month's.

        The month is the calendar month the window ends in, computed from the
        anchor rather than from ``NOW()`` for the same reason the window is.
        """
        if end is None:
            return {
                "week_usd": 0.0,
                "month_usd": 0.0,
                "runs": 0,
                "costed_runs": 0,
                "errored_runs": 0,
                "line": "no listening data — no reportable background cost",
            }
        week_start = end - timedelta(days=self._window_days)
        month_start = end.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        week = (
            (await session.execute(_COST_SQL, {"start": week_start, "end": end}))
            .mappings()
            .one()
        )
        month = (
            (await session.execute(_COST_SQL, {"start": month_start, "end": end}))
            .mappings()
            .one()
        )
        week_usd = _float(week["cost_usd"])
        month_usd = _float(month["cost_usd"])
        runs = int(week["runs"] or 0)
        costed = int(week["costed_runs"] or 0)
        errored = int(week["errored_runs"] or 0)
        run_noun = "run" if runs == 1 else "runs"
        if costed == 0:
            line = (
                f"no costed runs this week; {runs} background {run_noun} recorded, "
                f"none carrying a cost_usd figure (month to date ${month_usd:.4f})"
            )
        else:
            line = (
                f"background work cost ${week_usd:.4f} this week across {runs} "
                f"{run_noun}, {costed} of them costed "
                f"(month to date ${month_usd:.4f})"
            )
        return {
            "week_usd": round(week_usd, 6),
            "month_usd": round(month_usd, 6),
            "runs": runs,
            "costed_runs": costed,
            "errored_runs": errored,
            "line": line,
        }


def render_text(digest: WeeklyDigest) -> str:
    """The digest as the message a channel delivers.

    Plain text on purpose: the same string goes to Telegram, to a webhook and to
    any mail bridge, and none of them needs markup to be readable.
    """
    start = digest.window_start
    end = digest.window_end
    span = (
        f"{start.date().isoformat()} → {end.date().isoformat()}"
        if start and end
        else "no listening data"
    )
    lines = [
        f"{DIGEST_SUBJECT} ({span})",
        f"{digest.hours:.1f} hours across {digest.plays} plays",
    ]
    if digest.top_artists:
        ranked = ", ".join(
            f"{index}. {artist['name']} ({artist['plays']} plays)"
            for index, artist in enumerate(digest.top_artists, start=1)
        )
        lines.append(f"Top artists: {ranked}")
    else:
        lines.append("Top artists: none in this window")
    if digest.discovery:
        lines.append(
            f"Discovery: {digest.discovery['track']} by {digest.discovery['artist']} "
            f"({digest.discovery['plays']} plays, first heard this week)"
        )
    else:
        lines.append("Discovery: nothing new in this window")
    if digest.memory:
        lines.append(f"Memory: {digest.memory['memory_text']}")
    else:
        lines.append("Memory: nothing saved yet")
    lines.append(f"Cost: {digest.cost.get('line', 'unknown')}")
    delivery = digest.delivery or {}
    if not delivery.get("verified"):
        lines.append(f"Delivery unverified: {delivery.get('status', 'unknown')}")
    return "\n".join(lines)


def _write_learning_run(payload: dict[str, Any]) -> None:
    """Record one digest in ``learning_runs`` — the row the app reads back.

    Best-effort on purpose, like the vibe backfill's audit hook: a database
    hiccup while recording must not turn a good digest into a crash, and the
    payload is also returned to the caller.  The *error* path of the A-9 alert
    policy keys on this row's ``status``, so a failed digest is visible to the
    alerting that already exists rather than being swallowed here.
    """
    try:
        from spotify_ai.db.models import LearningRun
        from spotify_ai.db.session import sync_session_factory

        now = datetime.now(UTC)
        with sync_session_factory() as db:
            db.add(
                LearningRun(
                    kind=DIGEST_KIND,
                    status=str(payload.get("status", "partial")),
                    started_at=now,
                    finished_at=now,
                    items_processed=int(payload.get("plays", 0) or 0),
                    items_created=len(payload.get("top_artists") or []),
                    details=payload,
                )
            )
            db.commit()
    except Exception:  # noqa: BLE001 — auditing must never break the digest
        logger.warning("Could not record the weekly digest in learning_runs")
