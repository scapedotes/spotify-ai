"""Tests for the cost guardrails (roadmap H-8).

Three halves are pinned here, one per acceptance criterion:

* the **alerts** fire at 50/80/100 %, once per ``(month, threshold)``, and leave
  both artefacts behind — a ``learning_runs`` row and a ``COST_ALERT`` log line;
* the **digest line** carries the *month's* cost, split into the priced half and
  the measured half, with the run counts that keep a partial ledger from reading
  as a confident zero;
* the **free-tier ledger** agrees with ``docs/deployment-status.md``, which is
  where the owner reads "when does this stop being free".

Everything here is offline: the two SQL reads are answered by a fake session that
matches on the statement's shape, and firings go to an in-memory sink.  The real
database round trip is exercised by ``spotify-ai cost --check`` (see the item's
report), not by the unit suite — the shared Cloud SQL instance is not a fixture.
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import text

from spotify_ai.cli.main import build_parser
from spotify_ai.services import cost_guardrails as guardrails
from spotify_ai.services.cost_guardrails import (
    ALERT_KIND,
    ALERT_MARKER,
    BUDGET_THRESHOLDS,
    FREE_TIER_LEDGER,
    PRICED_MONTH,
    SPENDING_JOBS,
    CostGuardrails,
    InMemoryAlertSink,
    LearningRunAlertSink,
    ThresholdAlert,
    crossed_thresholds,
    infra_month_usd,
    month_bounds,
    month_key,
    month_label,
    next_threshold,
    percent_of_budget,
)

#: A fixed moment inside a month: the 28th of September 2026, the dataset's own
#: "today".  Pinning it keeps the month window in the assertions stable.
FIXED_NOW = datetime(2026, 9, 28, 12, 0, tzinfo=UTC)

#: The deployment documents the owner reads the prices and the free tiers from.
DEPLOYMENT_DOC = Path("docs/deployment-status.md")


class _Result:
    """The two shapes the module reads: a mapping row, or a column of scalars."""

    def __init__(self, mapping: dict | None = None, scalars: tuple = ()) -> None:
        self._mapping = mapping or {}
        self._scalars = tuple(scalars)

    def mappings(self) -> "_Result":
        return self

    def one(self) -> dict:
        return self._mapping

    def scalars(self) -> "_Result":
        return self

    def all(self) -> list:
        return list(self._scalars)


class _FakeSession:
    """Answers the cost reads from canned rows, by statement type.

    Deliberately dumb: it distinguishes the LLM aggregate from the fired-threshold
    read by which function column the statement selects, and records the
    parameters so a test can assert the window the module asked for.
    """

    def __init__(
        self,
        llm_usd: float = 0.0,
        costed_runs: int = 0,
        runs: int = 0,
        fired: tuple[int, ...] = (),
        explode: bool = False,
    ) -> None:
        self.llm_usd = llm_usd
        self.costed_runs = costed_runs
        self.runs = runs
        self.fired = fired
        self.explode = explode
        self.calls: list[tuple[str, dict | None]] = []
        self.added: list[object] = []
        self.commits = 0

    def execute(self, statement, params=None) -> _Result:
        if self.explode:
            raise RuntimeError("ledger unreachable")
        sql = str(statement)
        self.calls.append((sql, params))
        if "SUM((details ->> 'cost_usd')::numeric)" in sql:
            return _Result(
                mapping={
                    "cost_usd": self.llm_usd,
                    "costed_runs": self.costed_runs,
                    "runs": self.runs,
                }
            )
        return _Result(scalars=self.fired)

    def add(self, row) -> None:
        """Stand in for a session's ``add`` — the sink writes one row per firing."""
        self.added.append(row)

    def commit(self) -> None:
        """Stand in for ``commit`` — counted so a test can see the row persisted."""
        self.commits += 1


def _guardrails(
    budget_usd: float = 50.0,
    sink=None,
    brake_enabled: bool = True,
) -> CostGuardrails:
    """A guardrail with an injected sink and no settings file in the way."""
    return CostGuardrails(
        budget_usd=budget_usd,
        sink=sink or InMemoryAlertSink(),
        brake_enabled=brake_enabled,
    )


class TestThresholds:
    """The three thresholds and the arithmetic that decides what has been crossed."""

    def test_the_roadmaps_three_thresholds_are_the_constant(self) -> None:
        assert BUDGET_THRESHOLDS == (50, 80, 100)

    @pytest.mark.parametrize(
        ("percent", "expected"),
        [
            (0.0, ()),
            (49.9, ()),
            (50.0, (50,)),
            (79.9, (50,)),
            (80.0, (50, 80)),
            (99.9, (50, 80)),
            (100.0, (50, 80, 100)),
            (137.5, (50, 80, 100)),
        ],
    )
    def test_a_threshold_fires_at_or_above_itself(self, percent, expected) -> None:
        assert crossed_thresholds(percent) == expected

    def test_the_next_threshold_is_the_first_one_not_reached(self) -> None:
        assert next_threshold(49.9) == 50
        assert next_threshold(80.0) == 100
        assert next_threshold(100.0) is None

    def test_a_missing_budget_reads_as_spent_not_as_free(self) -> None:
        """A zero budget must not look like 0 % and disable the brake by accident."""
        assert percent_of_budget(36.2, 0) == 100.0
        assert percent_of_budget(0.0, 0) == 0.0

    def test_percentage_is_rounded_to_one_decimal(self) -> None:
        assert percent_of_budget(36.2, 50.0) == 72.4


class TestMonthWindow:
    """The calendar month the ledger is summed over, in UTC."""

    def test_the_key_and_label_describe_the_month(self) -> None:
        assert month_key(FIXED_NOW) == "2026-09"
        assert month_label(FIXED_NOW) == "September 2026"

    def test_the_window_is_half_open_and_starts_at_midnight_utc(self) -> None:
        start, end = month_bounds(FIXED_NOW)
        assert start == datetime(2026, 9, 1, tzinfo=UTC)
        assert end == datetime(2026, 10, 1, tzinfo=UTC)

    def test_december_rolls_into_next_january(self) -> None:
        start, end = month_bounds(datetime(2026, 12, 31, 23, 59, tzinfo=UTC))
        assert start == datetime(2026, 12, 1, tzinfo=UTC)
        assert end == datetime(2027, 1, 1, tzinfo=UTC)

    def test_a_local_midnight_is_placed_in_the_utc_month_it_belongs_to(self) -> None:
        """1 September 00:30 in CEST is still August in UTC — the month must not drift."""
        local = datetime(2026, 9, 1, 0, 30, tzinfo=timezone(timedelta(hours=2)))
        assert month_key(local) == "2026-08"


class TestTheMonthsCost:
    """Priced infrastructure plus measured LLM spend, with both halves named."""

    def test_the_priced_month_lands_inside_the_deployment_documents_total(self) -> None:
        prices = infra_month_usd()
        assert prices["low"] == round(sum(item.low_usd for item in PRICED_MONTH), 4)
        assert prices["high"] == round(sum(item.high_usd for item in PRICED_MONTH), 4)
        assert prices["low"] < prices["mid"] < prices["high"]
        # The document says "≈ $35–45 / month, dominated by Cloud SQL".  Its
        # total is a realistic month, not the sum of the per-item floors (Cloud
        # SQL's own range starts at $25), so the code's *midpoint* is what has
        # to sit inside the document's range — and nothing may exceed its top.
        assert 35.0 <= prices["mid"] <= 45.0
        assert prices["high"] <= 45.0
        assert "≈ $35–45 / month" in DEPLOYMENT_DOC.read_text(encoding="utf-8")

    def test_cloud_sql_dominates_the_priced_month(self) -> None:
        sql = next(item for item in PRICED_MONTH if "Cloud SQL" in item.resource)
        assert sql.mid_usd > 0.75 * infra_month_usd()["high"]

    def test_the_spend_adds_the_measured_llm_half_to_the_priced_half(self) -> None:
        db = _FakeSession(llm_usd=0.31, costed_runs=4, runs=362)
        spend = _guardrails().spend(db, moment=FIXED_NOW)

        assert spend.month == "2026-09"
        assert spend.infra_mid_usd == infra_month_usd()["mid"]
        assert spend.llm_usd == 0.31
        assert spend.usd == round(spend.infra_mid_usd + 0.31, 4)
        assert spend.low_usd < spend.usd < spend.high_usd

    def test_the_month_read_asks_for_exactly_this_month(self) -> None:
        db = _FakeSession(llm_usd=0.31)
        _guardrails().spend(db, moment=FIXED_NOW)

        sql, params = db.calls[0]
        assert params == {
            "start": datetime(2026, 9, 1, tzinfo=UTC),
            "end": datetime(2026, 10, 1, tzinfo=UTC),
        }
        assert "learning_runs" in sql and ":start" in sql and ":end" in sql

    def test_runs_without_a_cost_figure_are_counted_but_not_summed(self) -> None:
        """The honest-zero rule: a partial ledger must not read as a clean month."""
        db = _FakeSession(llm_usd=0.0, costed_runs=0, runs=362)
        spend = _guardrails().spend(db, moment=FIXED_NOW)

        assert spend.llm_usd == 0.0
        assert spend.costed_runs == 0
        assert spend.runs == 362

    def test_the_sql_constants_are_parameterised_statements(self) -> None:
        """No interpolation into SQL: the window arrives as binds."""
        for statement in (guardrails._LLM_MONTH_SQL, guardrails._FIRED_SQL):
            assert isinstance(statement, type(text("SELECT 1")))
            assert ":start" in str(statement) and ":end" in str(statement)


class TestFiring:
    """Firing the alerts: once per threshold per month, on both surfaces."""

    def test_a_month_at_75_percent_fires_the_first_threshold_only(self) -> None:
        sink = InMemoryAlertSink()
        db = _FakeSession(llm_usd=1.3, costed_runs=1, runs=20)
        report = _guardrails(budget_usd=50.0, sink=sink).check(db, moment=FIXED_NOW)

        assert [alert.threshold for alert in sink.alerts] == [50]
        assert [item["threshold"] for item in report["fired"]] == [50]
        assert report["alerts"]["fired"] == [50]
        assert report["alerts"]["next"] == 80

    def test_a_month_over_budget_fires_all_three(self) -> None:
        sink = InMemoryAlertSink()
        db = _FakeSession(llm_usd=20.0, costed_runs=2, runs=40)
        report = _guardrails(budget_usd=50.0, sink=sink).check(db, moment=FIXED_NOW)

        assert [alert.threshold for alert in sink.alerts] == [50, 80, 100]
        assert report["brake"]["engaged"] is True

    def test_a_second_check_in_the_same_month_fires_nothing(self) -> None:
        sink = InMemoryAlertSink()
        db = _FakeSession(llm_usd=20.0)
        guardrails_ = _guardrails(budget_usd=50.0, sink=sink)

        guardrails_.check(db, moment=FIXED_NOW)
        second = guardrails_.check(db, moment=FIXED_NOW)

        assert len(sink.alerts) == 3
        assert second["fired"] == []
        assert second["alerts"]["fired"] == [50, 80, 100]

    def test_force_refires_on_purpose(self) -> None:
        sink = InMemoryAlertSink()
        db = _FakeSession(llm_usd=1.3)
        guardrails_ = _guardrails(budget_usd=50.0, sink=sink)

        guardrails_.check(db, moment=FIXED_NOW)
        forced = guardrails_.check(db, moment=FIXED_NOW, force=True)

        assert len(sink.alerts) == 2
        assert [item["threshold"] for item in forced["fired"]] == [50]

    def test_thresholds_already_in_the_ledger_are_not_refired_by_a_new_process(
        self,
    ) -> None:
        """The dedupe read is the table, so a fresh CLI run still knows.

        This is the case the in-memory sink cannot show: the sink here is the
        real :class:`LearningRunAlertSink`, and the threshold it finds is one an
        *earlier process* recorded.
        """
        db = _FakeSession(llm_usd=1.3, fired=(50,))
        report = CostGuardrails(
            budget_usd=50.0, sink=LearningRunAlertSink(), brake_enabled=True
        ).check(db, moment=FIXED_NOW)

        assert db.added == []
        assert report["alerts"]["fired"] == [50]
        assert report["fired"] == []

    def test_lowering_the_budget_fires_the_thresholds_it_has_already_crossed(
        self,
    ) -> None:
        sink = InMemoryAlertSink()
        db = _FakeSession(llm_usd=1.3)
        _guardrails(budget_usd=50.0, sink=sink).check(db, moment=FIXED_NOW)
        # $37.50 of spend is 75 % of $50 (50 fires) and 104 % of $36 — cutting
        # the budget is exactly the moment the higher thresholds matter.
        lowered = _guardrails(budget_usd=36.0, sink=sink).check(db, moment=FIXED_NOW)

        assert [item["threshold"] for item in lowered["fired"]] == [80, 100]

    def test_dry_run_says_what_would_fire_and_records_nothing(self) -> None:
        sink = InMemoryAlertSink()
        db = _FakeSession(llm_usd=20.0)
        report = _guardrails(budget_usd=50.0, sink=sink).check(
            db, moment=FIXED_NOW, dry_run=True
        )

        assert sink.alerts == []
        assert report["dry_run"] is True
        assert [item["threshold"] for item in report["fired"]] == [50, 80, 100]
        # "What would fire" is not "what is recorded": the ledger stays clean.
        assert report["alerts"]["fired"] == []
        assert db.added == [] and db.commits == 0

    def test_the_firing_is_logged_with_the_marker_an_alert_policy_filters_on(
        self, caplog
    ) -> None:
        """The log line is the deployable half: a log-based alert policy matches it."""
        db = _FakeSession(llm_usd=0.0, costed_runs=0, runs=362)
        with caplog.at_level(logging.WARNING):
            _guardrails(budget_usd=50.0).check(db, moment=FIXED_NOW)

        assert ALERT_MARKER in caplog.text
        assert "50% of the 2026-09 budget reached" in caplog.text
        assert "$36.20 of $50.00" in caplog.text

    def test_a_dry_run_logs_nothing(self, caplog) -> None:
        db = _FakeSession(llm_usd=20.0)
        with caplog.at_level(logging.WARNING):
            _guardrails(budget_usd=50.0).check(db, moment=FIXED_NOW, dry_run=True)

        assert ALERT_MARKER not in caplog.text


class TestTheLedgerRow:
    """What a firing leaves behind in ``learning_runs``."""

    def test_the_sink_finds_the_thresholds_already_recorded(self) -> None:
        db = _FakeSession(fired=(50, 80))
        assert LearningRunAlertSink().fired(db, *month_bounds(FIXED_NOW)) == frozenset(
            {50, 80}
        )

    def test_the_fired_read_is_bounded_to_the_cost_alert_kind_and_month(self) -> None:
        db = _FakeSession(fired=(80,))
        LearningRunAlertSink().fired(db, *month_bounds(FIXED_NOW))

        sql, params = db.calls[0]
        assert params == {
            "kind": ALERT_KIND,
            "start": datetime(2026, 9, 1, tzinfo=UTC),
            "end": datetime(2026, 10, 1, tzinfo=UTC),
        }
        assert "details ->> 'threshold'" in sql

    def test_a_firing_is_one_learning_run_row_with_its_own_details(self) -> None:
        db = _FakeSession()
        alert = ThresholdAlert(
            month="2026-09",
            threshold=80,
            percent=72.4,
            spent_usd=36.2,
            budget_usd=50.0,
        )

        LearningRunAlertSink().record(db, alert)

        assert len(db.added) == 1
        row = db.added[0]
        assert row.kind == ALERT_KIND
        assert row.status == "success"
        assert row.items_processed == 80
        assert row.details["threshold"] == 80
        assert row.details["month"] == "2026-09"
        assert row.details["spent_usd"] == 36.2
        assert row.details["budget_usd"] == 50.0
        assert db.commits == 1

    def test_the_alert_line_names_the_threshold_and_the_money(self) -> None:
        line = ThresholdAlert(
            month="2026-09",
            threshold=100,
            percent=110.0,
            spent_usd=55.0,
            budget_usd=50.0,
        ).line

        assert line.startswith(ALERT_MARKER)
        assert "100%" in line and "$55.00" in line and "$50.00" in line


class TestTheBrake:
    """The spend brake: closes at 100 %, fails open, and names the jobs it gates."""

    def test_the_brake_is_open_below_the_budget(self) -> None:
        decision = _guardrails(budget_usd=50.0).guard(
            "enrich", _FakeSession(llm_usd=1.3), moment=FIXED_NOW
        )

        assert decision["allowed"] is True
        assert decision["brake"] == "open"

    def test_the_brake_closes_at_the_budget(self) -> None:
        decision = _guardrails(budget_usd=30.0).guard(
            "enrich", _FakeSession(llm_usd=1.3), moment=FIXED_NOW
        )

        assert decision["allowed"] is False
        assert decision["brake"] == "engaged"
        assert "30.00" in decision["reason"]

    def test_the_brake_fails_open_when_the_ledger_cannot_be_read(self, caplog) -> None:
        """A guardrail that stops the work it protects on a DB hiccup is worse."""
        with caplog.at_level(logging.WARNING):
            decision = _guardrails(budget_usd=1.0).guard(
                "enrich", _FakeSession(explode=True), moment=FIXED_NOW
            )

        assert decision["allowed"] is True
        assert decision["brake"] == "unknown"
        assert "failing open" in decision["reason"]
        assert "COST_BRAKE" in caplog.text

    def test_the_brake_can_be_switched_off_on_purpose(self) -> None:
        decision = _guardrails(budget_usd=1.0, brake_enabled=False).guard(
            "enrich", _FakeSession(llm_usd=99.0), moment=FIXED_NOW
        )

        assert decision["allowed"] is True
        assert decision["brake"] == "disabled"

    def test_only_the_jobs_that_buy_tokens_are_gated(self) -> None:
        assert SPENDING_JOBS == {"enrich", "vibe-backfill"}

    def test_every_gated_job_is_one_the_cli_and_scheduler_can_run(self) -> None:
        parser = build_parser()
        for name in sorted(SPENDING_JOBS | {"cost"}):
            assert parser.parse_args(["job", name]).name == name


class TestTheDigestLine:
    """The month's cost as the digest's own sentence."""

    def _section(self, budget_usd: float = 50.0, **kwargs):
        db = _FakeSession(**kwargs)
        return _guardrails(budget_usd=budget_usd).digest_cost_section(
            db, moment=FIXED_NOW
        )

    def test_the_line_names_the_month_the_budget_and_both_halves(self) -> None:
        section = self._section(llm_usd=0.31, costed_runs=4, runs=362)
        line = section["line"]

        assert line.startswith("September 2026: ")
        assert "$50.00 budget" in line
        assert "infrastructure $36.20 at list price" in line
        assert "no free tier" in line
        assert "LLM usage $0.31 measured over 4 run(s)" in line

    def test_the_section_keeps_the_keys_the_digest_already_publishes(self) -> None:
        section = self._section(llm_usd=0.31, costed_runs=4, runs=362)

        assert {"line", "month", "month_usd", "runs", "costed_runs"} <= set(section)
        assert section["month"] == "2026-09"
        assert section["month_usd"] == round(infra_month_usd()["mid"] + 0.31, 4)
        assert section["priced_usd"] == infra_month_usd()["mid"]
        assert section["measured_usd"] == 0.31
        assert section["costed_runs"] == 4 and section["runs"] == 362
        assert section["thresholds"] == list(BUDGET_THRESHOLDS)
        assert section["next_threshold"] == 80

    def test_a_month_with_no_costed_runs_says_so_instead_of_zero(self) -> None:
        section = self._section(llm_usd=0.0, costed_runs=0, runs=362)

        assert (
            "no costed run this month (0 of 362 run(s) carried a cost_usd)"
            in section["line"]
        )

    def test_the_report_is_json_serialisable(self) -> None:
        """The CLI's ``--json`` and the API serve this mapping unchanged."""
        import json

        report = _guardrails().report(
            _FakeSession(llm_usd=0.31, costed_runs=4, runs=362), moment=FIXED_NOW
        )
        payload = json.loads(json.dumps(report))

        assert payload["digest_line"] == report["digest_line"]
        assert payload["free_tier"][0]["resource"] == FREE_TIER_LEDGER[0].resource


class TestTheFreeTierLedger:
    """Which resources are free-tier, when that ends, and that the doc says so."""

    def test_cloud_sql_is_the_line_with_no_free_tier(self) -> None:
        cloud_sql = next(
            item for item in FREE_TIER_LEDGER if "Cloud SQL" in item.resource
        )
        assert cloud_sql.free_tier is False
        assert "no free tier" in cloud_sql.ends

    def test_the_trial_credit_is_the_row_with_a_deadline(self) -> None:
        credit = next(item for item in FREE_TIER_LEDGER if "$300" in item.resource)
        assert credit.free_tier is True
        assert "90 days" in credit.ends
        # The expiry date is not in this repository, and the row says so rather
        # than inventing one: that is the whole point of the item.
        assert "NOT recorded in this repository" in credit.note

    def test_the_free_tiers_that_never_end_say_never(self) -> None:
        permanent = [
            item
            for item in FREE_TIER_LEDGER
            if item.free_tier and "$300" not in item.resource
        ]
        assert permanent, "the ledger must name the allowances that renew"
        assert all("never ends" in item.ends for item in permanent)

    def test_the_deployment_document_states_every_row_of_the_ledger(self) -> None:
        """Acceptance 3: the deployment doc states what is free-tier and when it ends."""
        doc = DEPLOYMENT_DOC.read_text(encoding="utf-8")

        for item in FREE_TIER_LEDGER:
            assert item.resource in doc, f"deployment doc is missing {item.resource!r}"
            assert item.ends in doc, f"deployment doc disagrees about {item.resource!r}"

    def test_the_ledger_reaches_the_operator_as_plain_dicts(self) -> None:
        rows = CostGuardrails.free_tier_report()
        assert len(rows) == len(FREE_TIER_LEDGER)
        assert rows[0]["free_tier"] is False
        summary = _guardrails().free_tier_summary()
        assert "Cloud SQL for PostgreSQL" in summary
        assert summary.count(";") == len(FREE_TIER_LEDGER) - 1


class TestTheSchedulerHonoursTheBrake:
    """``spotify-ai job <spending job>`` skips instead of spending."""

    def test_a_braked_job_returns_skipped_and_does_not_run(self, monkeypatch) -> None:
        from spotify_ai.services.learning_scheduler import LearningScheduler

        monkeypatch.setattr(
            CostGuardrails,
            "guard",
            lambda self, job, db=None, moment=None: {
                "allowed": False,
                "brake": "engaged",
                "reason": "the 2026-09 budget is spent",
                "spent_usd": 55.0,
                "budget_usd": 50.0,
            },
        )

        result = asyncio.run(LearningScheduler().run_job("enrich"))

        assert result["status"] == "skipped"
        assert result["job"] == "enrich"
        assert result["items_processed"] == 0
        assert result["reason"] == "the 2026-09 budget is spent"

    def test_a_free_job_is_not_consulted_about_the_budget(self, monkeypatch) -> None:
        from spotify_ai.services.learning_scheduler import LearningScheduler

        called: list[str] = []

        def _record(self, job, db=None, moment=None):
            called.append(job)
            return {"allowed": True, "brake": "open", "reason": "", "spent_usd": 0.0}

        monkeypatch.setattr(CostGuardrails, "guard", _record)
        scheduler = LearningScheduler()
        monkeypatch.setattr(
            scheduler,
            "_job_ingest",
            lambda: asyncio.sleep(0, result={"status": "success"}),
        )

        asyncio.run(scheduler.run_job("ingest"))

        assert called == []


class TestTheCliAndTheRoute:
    """The two operator surfaces: the command, and the read-only endpoint."""

    def test_the_cost_command_parses_its_flags(self) -> None:
        args = build_parser().parse_args(
            ["cost", "--check", "--json", "--budget", "20"]
        )
        assert args.command == "cost"
        assert args.check is True and args.json is True and args.budget == 20.0

    def test_the_check_runs_without_a_check_flag(self) -> None:
        args = build_parser().parse_args(["cost"])
        assert args.check is False and args.dry_run is False and args.budget is None

    def test_a_skipped_job_exits_zero_with_the_reason_on_stderr(
        self, monkeypatch, capsys
    ) -> None:
        """A brake is not a failure: exiting 1 would fire the wrong alert."""
        from spotify_ai.cli import main as cli_main

        class _Skipper:
            def __init__(self, *args, **kwargs) -> None:
                pass

            async def run_job(self, name: str) -> dict:
                return {"status": "skipped", "job": name, "reason": "budget spent"}

        monkeypatch.setattr(
            "spotify_ai.services.learning_scheduler.LearningScheduler", _Skipper
        )

        cli_main.main(["job", "vibe-backfill"])

        captured = capsys.readouterr()
        assert "skipped: budget spent" in captured.err
        assert '"status": "skipped"' in captured.out

    def test_the_cost_route_serves_the_report_and_never_fires(
        self, monkeypatch
    ) -> None:
        from spotify_ai.api import system_routes

        captured: dict = {}

        def _report(self, db=None, moment=None):
            captured["budget"] = self.budget_usd
            return {"month": "2026-09", "spent_usd": 36.2, "digest_line": "…"}

        monkeypatch.setattr(CostGuardrails, "report", _report)
        monkeypatch.setattr(
            system_routes, "sync_session_factory", lambda: _NullContext()
        )

        payload = asyncio.run(system_routes.get_cost_report(budget=42.0))

        assert payload["status"] == "ok"
        assert payload["month"] == "2026-09"
        assert captured["budget"] == 42.0
        # An endpoint that fired alerts would be a scrape away from a false alarm.
        assert not hasattr(CostGuardrails, "check") or "fired" not in payload


class _NullContext:
    """A stand-in for ``sync_session_factory()`` that yields a fake session."""

    def __enter__(self) -> _FakeSession:
        return _FakeSession()

    def __exit__(self, *exc_info) -> bool:
        return False
