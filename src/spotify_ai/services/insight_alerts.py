"""G-5 · the drift insight rule and the owner's mute switch, in one place.

Roadmap **G-5** (*insight notifications: "your listening changed this week", with
thresholds and a mute*) is three decisions and one wire:

* **What counts as drift.**  The number already exists: the ``drift_score``
  column on ``taste_snapshots``, written by :meth:`TasteEngine.build_snapshots`
  (the mean absolute movement of the normalised feature means, scaled to
  ``0..1``).  This module does not compute a second metric — it reads the
  measurement that is stored, so the notification and the drift chart on the
  insights page can never disagree.
* **Where the line is.**  :data:`DRIFT_NOTIFY_THRESHOLD` is the one constant;
  :func:`decide_notification` is the pure rule
  (drift score + mute state in, decision out), so the boundary is asserted from
  both sides in a test with no database and no socket.
* **How the owner silences it.**  :func:`read_muted` / :func:`set_muted` are the
  single seam for the flag, following ``ai/memory/lifecycle.py``'s
  ``read_retired`` / ``set_retired``: the flag lives where this app keeps every
  small owner toggle that costs no migration — a ``sync_state`` row's JSONB
  ``details`` — and everything else asks this module rather than reading the
  table itself.

Absence of measurement is not "nothing changed"
-----------------------------------------------
A missing snapshot, or one whose ``drift_score`` is ``NULL`` (the first snapshot
of a chain carries no drift, because there is no previous period to compare
with), decides as :data:`UNMEASURED_REASON` — **not** a notification and not a
quiet "all clear" either.  The rule reports *unmeasured* as a distinct outcome,
which is what keeps "we did not look" from reading as "you did not move".
"""

import logging
import math
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.db.models import SyncState

log = logging.getLogger(__name__)

#: How far the stored drift must move before the owner hears about it.
#:
#: ``drift_score`` is the mean absolute change of the normalised feature means
#: (energy, valence, tempo, …), each already scaled to ``0..1``, so ``0.10``
#: means "on average, a tenth of the measured range moved".  The number is a
#: choice, and this is why it is *this* one: below a tenth, a week-to-week move
#: is inside the noise of the measurement itself — a handful of new plays
#: reshuffles the means by a few hundredths — and a notification that fires on
#: noise is a notification the owner learns to ignore.  A tenth is the smallest
#: move that reads as *the taste changed* rather than *the sample changed*.
#:
#: The boundary belongs to the owner, not to floating point: a drift **exactly
#: equal** to this constant **notifies** (``drift >= threshold``), so the number
#: is the smallest drift worth hearing about with no one-ulp gap either side of
#: it.  :func:`decide_notification` is the only place the comparison is made.
DRIFT_NOTIFY_THRESHOLD = 0.10

#: ``sync_state.source`` under which the owner's mute switch is recorded.
MUTE_SOURCE = "insight_drift_mute"

#: The key inside ``sync_state.details`` holding the boolean flag.
_MUTE_KEY = "muted"

#: The subject line the notification carries, and the sentence its body is.
#: The body states the measured number so a reader can check the claim: the item
#: asks that the message say the drift, not merely that it is large.
DEFAULT_SUBJECT = "Your listening changed this week"

#: Why a decision came out the way it did.  One string per outcome, so the
#: ledger row, the CLI and a test all name the same thing.
NOTIFY_REASON = "drift_at_or_above_threshold"
MUTED_REASON = "muted"
UNMEASURED_REASON = "unmeasured"
BELOW_REASON = "below_threshold"


@dataclass(frozen=True)
class DriftDecision:
    """The rule's answer: whether to notify, why, and the number it used."""

    notify: bool
    reason: str
    drift_score: float | None

    def as_dict(self) -> dict[str, Any]:
        """The decision as the ledger row and the CLI report it."""
        return {
            "notify": self.notify,
            "reason": self.reason,
            "drift_score": (
                None if self.drift_score is None else round(self.drift_score, 4)
            ),
            "threshold": DRIFT_NOTIFY_THRESHOLD,
        }


def notification_text(drift_score: float) -> str:
    """The message body: the measured number, stated, to two places.

    ``"your listening changed this week: drift 0.42"`` — the item's own wording
    with the run's own number in it, so the message is checkable against the
    snapshot it came from.
    """
    return f"your listening changed this week: drift {drift_score:.2f}"


def decide_notification(drift_score: float | None, *, muted: bool) -> DriftDecision:
    """Decide whether one drift reading is worth a notification.

    Pure: a drift score and a mute flag in, a :class:`DriftDecision` out — no
    session, no clock, no channel.  The order of the questions is deliberate:

    1. **Muted wins.**  If the owner silenced the notification, the answer is
       :data:`MUTED_REASON` whatever the drift is; the switch is the more
       actionable fact, and the caller will not touch a channel at all.
    2. **Unmeasured is not a verdict.**  ``None`` or a non-finite score (a
       ``NULL`` the snapshot chains can legitimately carry, or a NaN) decides as
       :data:`UNMEASURED_REASON` — never as "nothing changed" and never as
       "changed a lot".
    3. **The boundary notifies.**  ``drift_score >= DRIFT_NOTIFY_THRESHOLD``
       fires (:data:`NOTIFY_REASON`); anything below is :data:`BELOW_REASON`.
    """
    if muted:
        return DriftDecision(notify=False, reason=MUTED_REASON, drift_score=drift_score)
    if drift_score is None or not math.isfinite(drift_score):
        return DriftDecision(notify=False, reason=UNMEASURED_REASON, drift_score=None)
    if drift_score >= DRIFT_NOTIFY_THRESHOLD:
        return DriftDecision(notify=True, reason=NOTIFY_REASON, drift_score=drift_score)
    return DriftDecision(notify=False, reason=BELOW_REASON, drift_score=drift_score)


# ---------------------------------------------------------------------------
# The mute seam — one module owns the flag
# ---------------------------------------------------------------------------


def muted_from_details(details: Any) -> bool:
    """Parse a stored ``details`` payload into the mute flag.

    Tolerant on purpose, like ``lifecycle.retired_map``: a missing row, a
    ``None`` payload or a value written by an older shape all read as *not
    muted* — the honest worst case is one notification the owner can mute
    again, not a rule that crashes on a corrupt flag.
    """
    if not isinstance(details, dict):
        return False
    return bool(details.get(_MUTE_KEY))


async def read_muted(db: AsyncSession) -> bool:
    """Whether the owner has silenced drift notifications."""
    stmt = select(SyncState.details).where(SyncState.source == MUTE_SOURCE)
    details = (await db.execute(stmt)).scalar_one_or_none()
    return muted_from_details(details)


async def set_muted(db: AsyncSession, muted: bool) -> bool:
    """Mute or unmute drift notifications; return the state written.

    The caller owns the transaction (the same contract ``set_retired`` has): the
    write is one upsert, so the stored flag is never half-written, and there is
    no commit here that could expire a row a request is still holding.

    Idempotent: muting an already-muted switch or unmuting an unmuted one
    rewrites the same value.
    """
    details: dict[str, Any] = {
        _MUTE_KEY: bool(muted),
        "updated_at": datetime.now(UTC).isoformat(),
    }
    stmt = pg_insert(SyncState).values(source=MUTE_SOURCE, details=details)
    stmt = stmt.on_conflict_do_update(
        index_elements=[SyncState.source],
        set_={"details": stmt.excluded.details},
    )
    await db.execute(stmt)
    return bool(muted)
