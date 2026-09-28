"""Cost guardrails — the month's number, the alerts and the brake (roadmap H-8).

v2's ``S-3``: a $300 trial credit expiring unnoticed is exactly how a $50
surprise happens.  Three things close that hole, and this module owns all three:

* **The month's cost** (:meth:`CostGuardrails.spend`).  Two components, kept
  apart on purpose: the *priced* infrastructure run-rate (list prices taken from
  ``docs/deployment-status.md`` / ``docs/gcp-deployment-plan.md``, each with the
  low/high range the document itself states) and the *measured* LLM spend
  (``learning_runs.details->>'cost_usd'`` — what the background jobs actually
  recorded).  Nothing here asks a billing API: reading the invoice is the
  owner's step and cloud CLIs are out of bounds for this item, so every line
  says which half is a list price and which half was measured.  The threshold
  comparison uses the **midpoint** of the priced range, because a range's high
  end is the worst case rather than the spend; the range is reported beside it
  so a threshold that is a few percent away is visible instead of surprising.
* **The alerts** (:meth:`CostGuardrails.check`).  At 50 %, 80 % and 100 % of the
  budget each threshold fires **once per calendar month**.  A firing is a
  ``learning_runs`` row (``kind='cost.alert'``) — the audit table the digest and
  the UI already read, so this needed no migration and no new table — plus a
  ``COST_ALERT`` warning line, which is what a log-based alert filter matches in
  the deployment.  The dedupe key is ``(month, threshold)``: re-running the
  check is free, and lowering the budget mid-month fires the thresholds the
  lower budget has already crossed, which is the point of lowering it.
* **The brake** (:meth:`CostGuardrails.guard`).  At 100 % the scheduled jobs
  that buy LLM tokens refuse to start.  The brake fails **open**: a guardrail
  that cannot read the ledger must not stop the work it is protecting, so a
  read error returns "allowed, ledger unreadable" and says so in the reason and
  in the log.  Scheduled spend only — an interactive request is a person asking
  for one answer, not a loop that will happily spend all month.

Who calls what
--------------
* ``spotify-ai cost`` (:mod:`spotify_ai.cli.main`) — the report, and ``--check``
  to fire the alerts on purpose; ``spotify-ai job cost`` is the same check from
  Cloud Run Jobs, scheduled daily by ``deploy/gcp/jobs.sh``.
* ``LearningScheduler.run_job`` — consults :meth:`CostGuardrails.guard` before
  ``enrich`` and ``vibe-backfill``, the two jobs that spend on the LLM rail.
* ``GET /api/system/cost`` — the live report, including the digest line.
* The weekly digest (roadmap G-4) publishes :meth:`CostGuardrails.digest_line`
  as its ``cost`` section: the month is the number that surprises an owner, and
  a digest that carried only the week's LLM pennies would report the one
  component that cannot produce a surprise.  The section keeps G-4's own keys.
"""

import logging
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from sqlalchemy import text

from spotify_ai.config.settings import Settings

logger = logging.getLogger(__name__)

#: The budget thresholds that fire an alert, in percent of the monthly budget.
#: Roadmap H-8 names exactly these three; they are a constant rather than a
#: setting so a threshold cannot drift out of the roadmap without an edit here.
BUDGET_THRESHOLDS: tuple[int, ...] = (50, 80, 100)

#: The ``learning_runs.kind`` a fired alert is recorded under.  One row per
#: (month, threshold) — the ledger of what the owner was told, and what makes
#: re-running the check idempotent.
ALERT_KIND = "cost.alert"

#: The token the log line starts with.  Kept stable and greppable: the
#: deployment's log-based alert policy filters on it, and a human greps it.
ALERT_MARKER = "COST_ALERT"

#: The jobs that buy LLM tokens, and therefore obey the brake.  ``ingest``
#: (Spotify API + SQL), ``taste`` and ``snapshots`` (SQL only) cost nothing per
#: run, so stopping them would only make the data stale without saving a cent.
SPENDING_JOBS: frozenset[str] = frozenset({"enrich", "vibe-backfill"})


@dataclass(frozen=True)
class PricedItem:
    """One line of the monthly infrastructure bill, at list price.

    ``low_usd``/``high_usd`` are the range the deployment documents state, and
    ``read_on`` is the date those prices were read — a list price without a read
    date is a guess wearing a number.
    """

    resource: str
    low_usd: float
    high_usd: float
    read_on: str
    note: str

    @property
    def mid_usd(self) -> float:
        """The midpoint of the stated range — what the threshold compares."""
        return round((self.low_usd + self.high_usd) / 2, 4)


@dataclass(frozen=True)
class FreeTierItem:
    """One resource and the honest answer to "when does this stop being free"."""

    resource: str
    free_tier: bool
    ends: str
    note: str


#: The monthly infrastructure prices, as the deployment documents state them
#: (europe-north2, read 2026-09-26).  Cloud SQL dominates and has no free tier:
#: that is the $25-40 that arrives whether or not anybody uses the app, and the
#: reason the trial credit expiring is the event this item exists for.
PRICED_MONTH: tuple[PricedItem, ...] = (
    PricedItem(
        "Cloud SQL for PostgreSQL (db-g1-small, zonal, SSD + backups/PITR)",
        30.0,
        40.0,
        "2026-09-26",
        "≈$25-30 compute + ≈$3-6 storage and backups; no free tier, billed while the instance exists",
    ),
    PricedItem(
        "Cloud Run (scale to zero, one person's traffic)",
        0.0,
        2.0,
        "2026-09-26",
        "idle costs nothing; the monthly free allowance covers 2M requests, 360k GiB-s, 180k vCPU-s",
    ),
    PricedItem(
        "Artifact Registry (one service image plus layers)",
        0.15,
        0.15,
        "2026-09-26",
        "storage-priced only; no free tier at this size",
    ),
    PricedItem(
        "Egress (a few hundred MB a month)",
        0.0,
        0.10,
        "2026-09-26",
        "the free allowance covers this volume at the traffic this app sees",
    ),
    PricedItem(
        "Cloud Build (a few minutes per deploy)",
        0.0,
        0.0,
        "2026-09-26",
        "120 build-minutes a day are free; a deploy here is far below that",
    ),
)

#: What is free-tier and when that ends — the third half of H-8's acceptance,
#: and the table ``docs/deployment-status.md`` reproduces for the owner.  The
#: trial credit is listed as *not* free-tier-forever on purpose: it is the line
#: that expires, and the one an owner is most likely to have forgotten.
FREE_TIER_LEDGER: tuple[FreeTierItem, ...] = (
    FreeTierItem(
        "Cloud SQL for PostgreSQL",
        False,
        "no free tier — billed from the moment the instance exists",
        "There is no permanent always-free Cloud SQL tier. This is the app's floor: ≈$25-40/month at db-g1-small.",
    ),
    FreeTierItem(
        "Cloud Run",
        True,
        "never ends — the free allowance renews monthly, permanently",
        "2M requests, 360k GiB-seconds and 180k vCPU-seconds per billing account per month, and scale-to-zero means idle hours are not billed.",
    ),
    FreeTierItem(
        "Cloud Build",
        True,
        "never ends — 120 build-minutes per day",
        "A deploy of this image is a few minutes, so deploys stay free.",
    ),
    FreeTierItem(
        "Artifact Registry",
        False,
        "no free tier — ≈$0.15/month at this image size",
        "Storage-priced; the first 0.5 GB is free, and the service image plus layers sits near it.",
    ),
    FreeTierItem(
        "GCS, Secret Manager, Cloud Scheduler, Logging",
        True,
        "never ends — trivial volumes stay inside the free allowances",
        "Together under $1/month at this app's volumes; the allowances are per-project and do not expire.",
    ),
    FreeTierItem(
        "$300 welcome trial credit",
        True,
        "90 days after the billing account was activated, or when the credit is exhausted — whichever comes first",
        "The credit is what has been paying the Cloud SQL line, and the expiry date is NOT recorded in this repository. Reading it is the owner's step (this item deliberately runs no cloud CLI): `gcloud billing accounts describe 01C4AA-F0AA64-279BD6` shows the account, and the credit's balance and expiry are on the billing console's Credits page. Put the date here when you read it.",
    ),
)

#: Sum for the month at list price.  Asserted against the deployment document's
#: own "~$35-45 / month" in ``tests/test_cost_guardrails.py``.
_INFRA_LOW_USD = round(sum(item.low_usd for item in PRICED_MONTH), 4)
_INFRA_HIGH_USD = round(sum(item.high_usd for item in PRICED_MONTH), 4)

#: The month's measured LLM spend.  ``cost_usd`` is what the background jobs
#: wrote; runs that carry no cost figure are counted but must not be silently
#: read as zero, so the count travels with the sum (the same reason G-4's digest
#: states ``costed_runs``).
_LLM_MONTH_SQL = text(
    """
    SELECT COALESCE(SUM((details ->> 'cost_usd')::numeric), 0) AS cost_usd,
           COUNT(*) FILTER (WHERE details ? 'cost_usd') AS costed_runs,
           COUNT(*) AS runs
      FROM learning_runs
     WHERE started_at >= :start AND started_at < :end
    """
)

#: The thresholds already fired this month — the dedupe read.  Cast in SQL so
#: the ledger is a list of ints whatever JSONB hands back.
_FIRED_SQL = text(
    """
    SELECT DISTINCT (details ->> 'threshold')::int AS threshold
      FROM learning_runs
     WHERE kind = :kind
       AND started_at >= :start
       AND started_at < :end
       AND details ? 'threshold'
    """
)


def month_bounds(moment: datetime | None = None) -> tuple[datetime, datetime]:
    """Return the half-open UTC window ``[start, next_start)`` of *moment*'s month."""
    current = (moment or datetime.now(UTC)).astimezone(UTC)
    start = current.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if start.month == 12:
        following = start.replace(year=start.year + 1, month=1)
    else:
        following = start.replace(month=start.month + 1)
    return start, following


def month_key(moment: datetime | None = None) -> str:
    """Return ``moment``'s month as ``YYYY-MM`` — the ledger's period label."""
    return month_bounds(moment)[0].strftime("%Y-%m")


def month_label(moment: datetime | None = None) -> str:
    """Return ``moment``'s month as ``September 2026`` — for prose."""
    return month_bounds(moment)[0].strftime("%B %Y")


def infra_month_usd() -> dict[str, float]:
    """Return the priced infrastructure month as ``low``/``mid``/``high`` USD."""
    return {
        "low": _INFRA_LOW_USD,
        "mid": round((_INFRA_LOW_USD + _INFRA_HIGH_USD) / 2, 4),
        "high": _INFRA_HIGH_USD,
    }


def percent_of_budget(usd: float, budget_usd: float) -> float:
    """Return *usd* as a percentage of *budget_usd*, rounded to one decimal.

    A zero or negative budget is not a division by zero to hide: it means "no
    budget configured", and a spend against it is 100 % (fully spent) rather
    than 0 %, which would disable the brake by accident.
    """
    if budget_usd <= 0:
        return 100.0 if usd > 0 else 0.0
    return round(usd / budget_usd * 100, 1)


def crossed_thresholds(
    percent: float, thresholds: Sequence[int] = BUDGET_THRESHOLDS
) -> tuple[int, ...]:
    """Return the thresholds *percent* has reached, lowest first."""
    return tuple(threshold for threshold in thresholds if percent >= threshold)


def next_threshold(
    percent: float, thresholds: Sequence[int] = BUDGET_THRESHOLDS
) -> int | None:
    """Return the first threshold *percent* has not reached yet, or ``None``."""
    for threshold in thresholds:
        if percent < threshold:
            return threshold
    return None


@dataclass(frozen=True)
class ThresholdAlert:
    """One threshold crossed by one month's spend — the record of what was fired."""

    month: str
    threshold: int
    percent: float
    spent_usd: float
    budget_usd: float

    @property
    def line(self) -> str:
        """The log line and the alert's own summary.

        The marker leads so a log-based alert policy can filter on it and a
        person can grep it out of a busy log.
        """
        return (
            f"{ALERT_MARKER} {self.threshold}% of the {self.month} budget reached — "
            f"${self.spent_usd:.2f} of ${self.budget_usd:.2f} spent"
        )

    def as_details(self) -> dict[str, Any]:
        """Serialise for ``learning_runs.details`` (idempotency reads it back)."""
        return {
            "kind": ALERT_KIND,
            "month": self.month,
            "threshold": self.threshold,
            "percent": self.percent,
            "spent_usd": round(self.spent_usd, 4),
            "budget_usd": round(self.budget_usd, 2),
            "line": self.line,
        }


@dataclass(frozen=True)
class MonthSpend:
    """The month's cost, in the two halves it is actually made of."""

    month: str
    label: str
    infra_low_usd: float
    infra_mid_usd: float
    infra_high_usd: float
    llm_usd: float
    costed_runs: int
    runs: int
    fired_thresholds: tuple[int, ...] = ()

    @property
    def usd(self) -> float:
        """The month's cost used to compare against the budget (the midpoint)."""
        return round(self.infra_mid_usd + self.llm_usd, 4)

    @property
    def low_usd(self) -> float:
        """The month's cost if every priced line lands at its low end."""
        return round(self.infra_low_usd + self.llm_usd, 4)

    @property
    def high_usd(self) -> float:
        """The month's cost if every priced line lands at its high end."""
        return round(self.infra_high_usd + self.llm_usd, 4)

    def percent(self, budget_usd: float) -> float:
        """This month's spend as a percentage of *budget_usd*."""
        return percent_of_budget(self.usd, budget_usd)


class AlertSink(Protocol):
    """Where a fired threshold goes.  Injected so tests stay offline."""

    def fired(self, db: Any, start: datetime, end: datetime) -> frozenset[int]:
        """Return the thresholds already fired in the window ``[start, end)``."""
        ...

    def record(self, db: Any, alert: ThresholdAlert) -> None:
        """Persist one fired threshold."""
        ...


class LearningRunAlertSink:
    """Records firings as ``learning_runs`` rows — the existing audit table.

    No migration and no new table: the digest, the UI and the operator already
    read this table, and "what was the owner told, and when" is exactly what it
    is for.
    """

    def __init__(self, kind: str = ALERT_KIND) -> None:
        self._kind = kind

    def fired(self, db: Any, start: datetime, end: datetime) -> frozenset[int]:
        """Return the thresholds already recorded for the month."""
        if db is None:
            return frozenset()
        rows = (
            db.execute(_FIRED_SQL, {"kind": self._kind, "start": start, "end": end})
            .scalars()
            .all()
        )
        return frozenset(int(row) for row in rows if row is not None)

    def record(self, db: Any, alert: ThresholdAlert) -> None:
        """Write one alert row, committing it so a later check sees it."""
        from spotify_ai.db.models import LearningRun

        db.add(
            LearningRun(
                kind=self._kind,
                status="success",
                started_at=datetime.now(UTC),
                finished_at=datetime.now(UTC),
                items_processed=alert.threshold,
                items_created=0,
                details=alert.as_details(),
            )
        )
        db.commit()


class InMemoryAlertSink:
    """A sink that keeps firings in a set — for tests and dry runs."""

    def __init__(self, already_fired: Iterable[int] = ()) -> None:
        self.alerts: list[ThresholdAlert] = []
        self._fired: set[int] = {int(value) for value in already_fired}

    def fired(self, db: Any, start: datetime, end: datetime) -> frozenset[int]:
        """Return the thresholds recorded so far."""
        return frozenset(self._fired)

    def record(self, db: Any, alert: ThresholdAlert) -> None:
        """Remember the firing, and its threshold for the dedupe read."""
        self.alerts.append(alert)
        self._fired.add(alert.threshold)


class CostGuardrails:
    """The month's cost, the 50/80/100 % alerts and the spend brake.

    Every method takes an optional sync session and opens its own when it is
    given none, so a scheduler or the CLI can call it without plumbing one
    through.  Reads are cheap (one aggregate over ``learning_runs``).
    """

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        budget_usd: float | None = None,
        sink: AlertSink | None = None,
        brake_enabled: bool | None = None,
    ) -> None:
        self._settings = settings or Settings()
        configured = getattr(self._settings, "monthly_budget_usd", None)
        self.budget_usd = float(
            budget_usd if budget_usd is not None else (configured or 50.0)
        )
        self._sink: AlertSink = sink or LearningRunAlertSink()
        self.brake_enabled = (
            bool(getattr(self._settings, "cost_brake_enabled", True))
            if brake_enabled is None
            else brake_enabled
        )

    # ── The month's cost ────────────────────────────────────────────────────

    @staticmethod
    def llm_spend(db: Any, start: datetime, end: datetime) -> tuple[float, int, int]:
        """Return ``(usd, costed_runs, runs)`` measured in ``[start, end)``.

        Runs that carry no ``cost_usd`` are counted but contribute nothing: the
        count is what stops a partial ledger from reading as a confident zero.
        """
        row = db.execute(_LLM_MONTH_SQL, {"start": start, "end": end}).mappings().one()
        return (
            round(float(row["cost_usd"] or 0.0), 6),
            int(row["costed_runs"] or 0),
            int(row["runs"] or 0),
        )

    def spend(self, db: Any = None, *, moment: datetime | None = None) -> MonthSpend:
        """Return the month's cost as priced infrastructure plus measured LLM.

        Opens its own session when given none, like every reader here: a
        guardrail whose measured half silently reads zero because nobody passed
        a session is a guardrail that reports calm in the one month it matters.
        """
        return self._session(
            db, lambda session: self._compute_spend(session, moment=moment)
        )

    def _compute_spend(self, db: Any, *, moment: datetime | None = None) -> MonthSpend:
        """The priced half plus the measured half, from a live session."""
        start, end = month_bounds(moment)
        prices = infra_month_usd()
        llm_usd, costed_runs, runs = self.llm_spend(db, start, end)
        fired = tuple(sorted(self._sink.fired(db, start, end)))
        return MonthSpend(
            month=month_key(moment),
            label=month_label(moment),
            infra_low_usd=prices["low"],
            infra_mid_usd=prices["mid"],
            infra_high_usd=prices["high"],
            llm_usd=llm_usd,
            costed_runs=costed_runs,
            runs=runs,
            fired_thresholds=fired,
        )

    def _session(self, db: Any, work: Callable[[Any], Any]) -> Any:
        """Run *work* against *db*, or against a fresh session when none is given."""
        if db is not None:
            return work(db)
        from spotify_ai.db.session import sync_session_factory

        with sync_session_factory() as session:
            return work(session)

    # ── The alerts ──────────────────────────────────────────────────────────

    def check(
        self,
        db: Any = None,
        *,
        moment: datetime | None = None,
        dry_run: bool = False,
        force: bool = False,
    ) -> dict[str, Any]:
        """Compare the month's spend to the budget and fire what has been crossed.

        Fires at most once per ``(month, threshold)`` unless *force* is set;
        ``dry_run`` reports which thresholds *would* fire and records nothing.
        Returns the report plus ``fired`` (this call's firings) and ``already``
        (what earlier calls in the month recorded).
        """

        def _work(session: Any) -> dict[str, Any]:
            report = self.report(session, moment=moment)
            already = set(report["alerts"]["fired"])
            reached = crossed_thresholds(report["percent"])
            pending = [
                threshold for threshold in reached if force or threshold not in already
            ]
            fired: list[ThresholdAlert] = []
            for threshold in pending:
                alert = ThresholdAlert(
                    month=report["month"],
                    threshold=threshold,
                    percent=report["percent"],
                    spent_usd=report["spent_usd"],
                    budget_usd=self.budget_usd,
                )
                if not dry_run:
                    self._sink.record(session, alert)
                    logger.warning("%s", alert.line)
                fired.append(alert)
            # ``fired`` is what the ledger will say afterwards: a dry run records
            # nothing, so the thresholds it reports stay for the "this run" list.
            if not dry_run:
                already |= {alert.threshold for alert in fired}
            report["alerts"]["fired"] = sorted(already)
            report["checked_at"] = datetime.now(UTC).isoformat()
            report["dry_run"] = dry_run
            report["fired"] = [alert.as_details() for alert in fired]
            return report

        return self._session(db, _work)

    # ── The brake ───────────────────────────────────────────────────────────

    def guard(
        self, job: str, db: Any = None, *, moment: datetime | None = None
    ) -> dict[str, Any]:
        """Decide whether a money-spending *job* may start this month.

        Fails open: if the ledger cannot be read the job is allowed and the
        reason says so, because a guardrail that stops the work it protects
        whenever the database hiccups is worse than the bill.
        """
        if not self.brake_enabled:
            return {
                "allowed": True,
                "brake": "disabled",
                "reason": "COST_BRAKE_ENABLED is off",
                "spent_usd": None,
                "budget_usd": self.budget_usd,
            }
        try:
            spend = self.spend(db, moment=moment)
        except Exception as exc:  # noqa: BLE001 — the brake fails open, loudly
            logger.warning(
                "COST_BRAKE could not read the month's ledger (%s) — allowing %s",
                exc,
                job,
            )
            return {
                "allowed": True,
                "brake": "unknown",
                "reason": f"ledger unreadable ({exc.__class__.__name__}) — failing open",
                "spent_usd": None,
                "budget_usd": self.budget_usd,
            }
        percent = spend.percent(self.budget_usd)
        engaged = percent >= 100
        reason = f"{percent:.1f}% of the {spend.month} budget spent"
        if engaged:
            reason = (
                f"the {spend.month} budget is spent — ${spend.usd:.2f} of "
                f"${self.budget_usd:.2f} ({percent:.1f}%); {job} is scheduled work "
                "that buys LLM tokens"
            )
            logger.warning("COST_BRAKE engaged — %s will not start: %s", job, reason)
        return {
            "allowed": not engaged,
            "brake": "engaged" if engaged else "open",
            "reason": reason,
            "spent_usd": spend.usd,
            "budget_usd": self.budget_usd,
        }

    def brake(
        self, db: Any = None, *, moment: datetime | None = None
    ) -> dict[str, Any]:
        """Return the brake's state for the report (a naming convenience)."""
        return self.guard("scheduled work", db, moment=moment)

    # ── The report and the digest line ──────────────────────────────────────

    def digest_line(self, spend: MonthSpend, budget_usd: float | None = None) -> str:
        """Return the month's cost as one sentence for the weekly digest.

        The month, not the week: a digest that carried only the week's LLM
        pennies would report the one component that cannot produce a surprise
        while the $25-40 Cloud SQL line — the thing the trial credit is paying
        for — went unmentioned.
        """
        budget = self.budget_usd if budget_usd is None else budget_usd
        percent = percent_of_budget(spend.usd, budget)
        measured = (
            f"LLM usage ${spend.llm_usd:.2f} measured over {spend.costed_runs} run(s)"
            if spend.costed_runs
            else f"no costed run this month (0 of {spend.runs} run(s) carried a cost_usd)"
        )
        return (
            f"{spend.label}: ${spend.usd:.2f} of a ${budget:.2f} budget ({percent:.0f}%) — "
            f"infrastructure ${spend.infra_mid_usd:.2f} at list price (Cloud SQL is the "
            f"line item and has no free tier), {measured}"
        )

    def digest_cost_section(
        self, db: Any = None, *, moment: datetime | None = None
    ) -> dict[str, Any]:
        """Return the digest's ``cost`` section — the month, with its halves named.

        The shape is the one the weekly digest already publishes (``line``,
        ``month_usd``, ``runs``, ``costed_runs``) plus the priced/measured split
        and the alert state, so attaching it is a spread rather than a rewrite.
        """
        spend = self.spend(db, moment=moment)
        percent = spend.percent(self.budget_usd)
        return {
            "line": self.digest_line(spend),
            "month": spend.month,
            "month_usd": spend.usd,
            "month_low_usd": spend.low_usd,
            "month_high_usd": spend.high_usd,
            "priced_usd": spend.infra_mid_usd,
            "measured_usd": spend.llm_usd,
            "budget_usd": round(self.budget_usd, 2),
            "percent": percent,
            "thresholds": list(BUDGET_THRESHOLDS),
            "alerts_fired": list(spend.fired_thresholds),
            "next_threshold": next_threshold(percent),
            "costed_runs": spend.costed_runs,
            "runs": spend.runs,
            "source": (
                "list prices in docs/deployment-status.md + "
                "learning_runs.details->>'cost_usd'"
            ),
        }

    def report(
        self, db: Any = None, *, moment: datetime | None = None
    ) -> dict[str, Any]:
        """Return everything an operator needs to see: cost, thresholds, brake."""
        return self._session(
            db, lambda session: self._compute_report(session, moment=moment)
        )

    def _compute_report(
        self, db: Any, *, moment: datetime | None = None
    ) -> dict[str, Any]:
        """The report mapping, from a live session."""
        spend = self._compute_spend(db, moment=moment)
        percent = spend.percent(self.budget_usd)
        return {
            "month": spend.month,
            "label": spend.label,
            "budget_usd": round(self.budget_usd, 2),
            "spent_usd": spend.usd,
            "spent_low_usd": spend.low_usd,
            "spent_high_usd": spend.high_usd,
            "percent": percent,
            "infra": {
                "usd": spend.infra_mid_usd,
                "low_usd": spend.infra_low_usd,
                "high_usd": spend.infra_high_usd,
                "items": [
                    {
                        "resource": item.resource,
                        "low_usd": item.low_usd,
                        "high_usd": item.high_usd,
                        "mid_usd": item.mid_usd,
                        "read_on": item.read_on,
                        "note": item.note,
                    }
                    for item in PRICED_MONTH
                ],
            },
            "llm": {
                "usd": spend.llm_usd,
                "costed_runs": spend.costed_runs,
                "runs": spend.runs,
                "source": "learning_runs.details->>'cost_usd'",
            },
            "alerts": {
                "thresholds": list(BUDGET_THRESHOLDS),
                "reached": list(crossed_thresholds(percent)),
                "fired": sorted(spend.fired_thresholds),
                "next": next_threshold(percent),
                "note": (
                    "fired once per (month, threshold); each row records the "
                    "budget_usd in force when it tripped, so a threshold stays "
                    "fired after the budget changes; `--force` re-fires on purpose"
                ),
            },
            "brake": {
                "enabled": self.brake_enabled,
                "engaged": percent >= 100,
                "at_percent": 100,
                "jobs": sorted(SPENDING_JOBS),
            },
            "digest_line": self.digest_line(spend),
            "free_tier": self.free_tier_report(),
        }

    @staticmethod
    def free_tier_report() -> list[dict[str, Any]]:
        """Return the free-tier ledger as plain dicts, doc-order preserved."""
        return [
            {
                "resource": item.resource,
                "free_tier": item.free_tier,
                "ends": item.ends,
                "note": item.note,
            }
            for item in FREE_TIER_LEDGER
        ]

    def free_tier_summary(self) -> str:
        """Return the ledger as one greppable line (what is free, and until when)."""
        parts = [
            f"{item.resource}: {'free — ' + item.ends if item.free_tier else item.ends}"
            for item in FREE_TIER_LEDGER
        ]
        return "; ".join(parts)


def guard_scheduled_job(
    job: str, settings: Settings | None = None, db: Any = None
) -> dict[str, Any]:
    """Ask the brake about *job* (the call a scheduler or route makes).

    Kept as a module function so a caller does not have to know the constructor;
    returns :meth:`CostGuardrails.guard`'s decision unchanged.
    """
    return CostGuardrails(settings).guard(job, db)


__all__ = [
    "ALERT_KIND",
    "ALERT_MARKER",
    "BUDGET_THRESHOLDS",
    "FREE_TIER_LEDGER",
    "PRICED_MONTH",
    "SPENDING_JOBS",
    "AlertSink",
    "CostGuardrails",
    "FreeTierItem",
    "InMemoryAlertSink",
    "LearningRunAlertSink",
    "MonthSpend",
    "PricedItem",
    "ThresholdAlert",
    "crossed_thresholds",
    "guard_scheduled_job",
    "infra_month_usd",
    "month_bounds",
    "month_key",
    "month_label",
    "next_threshold",
    "percent_of_budget",
]
