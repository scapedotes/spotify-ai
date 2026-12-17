"""G-5 · the drift insight notification job.

One run reads the newest ``taste_snapshots`` row, asks
:func:`spotify_ai.services.insight_alerts.decide_notification` whether its
stored ``drift_score`` is worth telling the owner about, delivers the sentence
through G-4's own channel when it is, and records what happened in
``learning_runs`` (``kind='drift.notify'``).

Reused rather than reinvented
-----------------------------
* The number is the stored drift, not a second metric (see the seam module).
* The delivery path is G-4's: :func:`resolve_channel` builds the owner's chosen
  channel (Telegram / webhook / ``None`` while roadmap decision 3 is open) and
  the channel's own ``deliver`` returns a :class:`DigestDelivery` receipt.  This
  job never opens a socket itself and never reports ``notified`` without a
  receipt.
* The mute switch is the seam's: :func:`read_muted` is asked once per run, and a
  muted run does not call a channel **at all** — the accept clause is "no
  delivery attempt", not "the message was dropped".

What a run's ``status`` means
-----------------------------
The headless entrypoint turns any status outside ``{success, skipped}`` into a
non-zero exit, so a quiet week must not fail the cron:

* ``success`` — the run was evaluated.  ``notified`` says whether a message went
  out; ``reason`` says why or why not (``drift_at_or_above_threshold``,
  ``below_threshold``, ``unmeasured``, ``muted``, ``channel_unconfigured``).
* ``error`` — a channel was configured **and the delivery failed**.  That is the
  silent failure A-9's alerting exists to catch, so the execution fails too.

A missing snapshot or a ``NULL`` drift is ``success`` with ``notified=false``
and ``reason='unmeasured'``: absence of measurement is its own outcome, never
"nothing changed".
"""

import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Awaitable, Callable, Protocol

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.config.settings import Settings
from spotify_ai.db.models import LearningRun
from spotify_ai.db.session import sync_session_factory
from spotify_ai.services.digest_channel import (
    CHANNEL_DECISION_NOTE,
    DigestDelivery,
    resolve_channel,
)
from spotify_ai.services.insight_alerts import (
    DEFAULT_SUBJECT,
    DRIFT_NOTIFY_THRESHOLD,
    decide_notification,
    notification_text,
    read_muted,
)

logger = logging.getLogger(__name__)

#: The ``learning_runs.kind`` every run of this job records itself under.
DRIFT_NOTIFY_KIND = "drift.notify"

#: The reason a run records when the drift crossed the line but no channel is
#: configured yet (roadmap decision 3 is open).  Not an error: a cron that fails
#: every week over a decision only the owner can make is noise, so the gap is
#: named in the payload instead.
CHANNEL_UNCONFIGURED_REASON = "channel_unconfigured"

#: The newest snapshot's drift — the number this job decides on.  Ordered by the
#: period it covers rather than by ``id``, because the snapshot chain is keyed on
#: the period, and read with the id as a tie-break so a re-run of the same period
#: still resolves to exactly one row.
_LATEST_DRIFT_SQL = text(
    """
    SELECT drift_score, period_start, period_end, created_at
    FROM taste_snapshots
    ORDER BY period_start DESC, id DESC
    LIMIT 1
    """
)


#: What the job needs of a channel — the same surface ``weekly_digest`` uses.
class DriftChannel(Protocol):
    """A destination the notification can be delivered to."""

    name: str

    async def deliver(self, subject: str, body: str) -> DigestDelivery:
        """Send one message and report the channel's own receipt."""
        ...


#: ``session -> is the owner's mute switch on?``  Injectable so a job test can
#: pin the muted branch without a database; the default is the real seam.
MuteReader = Callable[[AsyncSession], Awaitable[bool]]

#: ``payload -> None`` — where the run records itself.  Injectable so a test can
#: read the ledger row without writing one.
Recorder = Callable[[dict[str, Any]], None]


def _iso(value: Any) -> str | None:
    """*value* as an ISO string, or ``None`` when the column is empty."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


@dataclass(frozen=True)
class SnapshotDrift:
    """The newest snapshot's stored drift, with the period it covers."""

    drift_score: float | None
    period_start: str | None = None
    period_end: str | None = None
    created_at: str | None = None

    @property
    def measured(self) -> bool:
        """Whether the snapshot actually carries a drift number."""
        return self.drift_score is not None

    def as_dict(self) -> dict[str, Any]:
        """The reading as the ledger row reports it."""
        return {
            "drift_score": (
                None if self.drift_score is None else round(self.drift_score, 4)
            ),
            "period_start": self.period_start,
            "period_end": self.period_end,
            "created_at": self.created_at,
            "measured": self.measured,
        }


class DriftNotifyJob:
    """Notify the owner when their listening drift crosses the threshold.

    Usage::

        async with async_session_factory() as session:
            result = await DriftNotifyJob().run(session)

    ``channel`` and ``mute_reader`` are injectable so the job can be driven from
    a fixture with no network and no database.
    """

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        channel: DriftChannel | None = None,
        mute_reader: MuteReader | None = None,
        recorder: Recorder | None = None,
    ) -> None:
        self._settings = settings or Settings()
        self._channel_given = channel is not None
        self._channel: DriftChannel | None = channel
        self._mute_reader = mute_reader or read_muted
        self._recorder = recorder or _write_learning_run

    # ── Public API ──────────────────────────────────────────────────────────

    def channel(self) -> DriftChannel | None:
        """The configured channel, resolved once and remembered.

        ``None`` is a real answer (roadmap decision 3 is open) and is recorded
        as ``channel_unconfigured`` rather than invented.
        """
        if not self._channel_given:
            self._channel = resolve_channel(self._settings)
            self._channel_given = True
        return self._channel

    async def latest_drift(self, session: AsyncSession) -> SnapshotDrift:
        """Read the newest snapshot's stored drift.  Reads only."""
        row = (await session.execute(_LATEST_DRIFT_SQL)).mappings().first()
        if row is None:
            # No snapshot at all: nothing has been measured yet.
            return SnapshotDrift(drift_score=None)
        raw = row["drift_score"]
        return SnapshotDrift(
            drift_score=None if raw is None else float(raw),
            period_start=_iso(row["period_start"]),
            period_end=_iso(row["period_end"]),
            created_at=_iso(row["created_at"]),
        )

    async def run(
        self, session: AsyncSession, *, now: datetime | None = None
    ) -> dict[str, Any]:
        """Evaluate the newest drift, notify if it warrants it, record the run.

        The mute switch is read once, before any channel is resolved: a muted
        run does not resolve a channel and does not call ``deliver`` — there is
        no delivery attempt to drop.
        """
        started = time.monotonic()
        snapshot = await self.latest_drift(session)
        muted = await self._mute_reader(session)
        decision = decide_notification(snapshot.drift_score, muted=muted)
        payload: dict[str, Any] = {
            "kind": DRIFT_NOTIFY_KIND,
            "status": "success",
            "notified": False,
            "reason": decision.reason,
            "muted": muted,
            "threshold": DRIFT_NOTIFY_THRESHOLD,
            "decision": decision.as_dict(),
            "snapshot": snapshot.as_dict(),
            "text": None,
            "delivery": None,
            "error": None,
            "checked_at": _iso(now or datetime.now(UTC)),
        }
        if decision.notify:
            body = notification_text(decision.drift_score or DRIFT_NOTIFY_THRESHOLD)
            payload["text"] = body
            channel = self.channel()
            if channel is None:
                payload["reason"] = CHANNEL_UNCONFIGURED_REASON
                payload["delivery"] = DigestDelivery(
                    channel="none",
                    status="unconfigured",
                    detail=CHANNEL_DECISION_NOTE,
                ).as_dict()
            else:
                delivery = await self._deliver(channel, DEFAULT_SUBJECT, body)
                payload["delivery"] = delivery.as_dict()
                payload["notified"] = delivery.verified
                if delivery.status == "failed":
                    payload["status"] = "error"
                    payload["error"] = delivery.detail
        payload["duration_seconds"] = round(time.monotonic() - started, 4)
        self._recorder(payload)
        return payload

    async def _deliver(
        self, channel: DriftChannel, subject: str, body: str
    ) -> DigestDelivery:
        """Send the notification once; a raised send is a ``failed`` value.

        The channel already turns a refusal into a receipt; this only catches a
        transport that raises, so a delivery can never take the run down with it
        (the same contract ``WeeklyDigestJob._deliver`` has).
        """
        try:
            return await channel.deliver(subject, body)
        except Exception as exc:  # noqa: BLE001 — a failed send is a value
            logger.exception("Drift notification delivery raised")
            return DigestDelivery(
                channel=getattr(channel, "name", "unknown"),
                status="failed",
                detail=f"{type(exc).__name__}: {exc}"[:300],
            )


def learning_run_fields(payload: dict[str, Any]) -> dict[str, Any]:
    """The ``learning_runs`` columns one run's payload maps to.

    Pure, so the ledger row is assertable without a database: the writer inserts
    exactly these fields, and a test can read them out of the payload the job
    returned rather than going near a real ``learning_runs`` table.

    ``items_processed`` counts the measurement examined (one snapshot, or none);
    ``items_created`` counts the notifications actually delivered, so a muted or
    quiet week records ``0`` creations rather than looking like a sent message.
    """
    snapshot = payload.get("snapshot") or {}
    return {
        "kind": DRIFT_NOTIFY_KIND,
        "status": str(payload.get("status", "success")),
        "items_processed": 1 if snapshot.get("measured") else 0,
        "items_created": 1 if payload.get("notified") else 0,
        "error": payload.get("error"),
        "details": payload,
    }


def _write_learning_run(payload: dict[str, Any]) -> None:
    """Record one run in ``learning_runs`` — best-effort, like G-4's recorder.

    A database hiccup while recording must not turn a good run into a crash; the
    payload is also returned to the caller.  A ``status='error'`` row is what
    A-9's alerting reads.
    """
    try:
        now = datetime.now(UTC)
        fields = learning_run_fields(payload)
        with sync_session_factory() as db:
            db.add(
                LearningRun(
                    kind=fields["kind"],
                    status=fields["status"],
                    started_at=now,
                    finished_at=now,
                    items_processed=fields["items_processed"],
                    items_created=fields["items_created"],
                    error=fields["error"],
                    details=fields["details"],
                )
            )
            db.commit()
    except Exception:  # noqa: BLE001 — auditing must never break the run
        logger.warning("Could not record a drift notification run in learning_runs")
