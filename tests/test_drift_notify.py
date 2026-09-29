"""G-5 · drift insight notifications: the threshold, the mute, and the delivery.

The roadmap row asks for three things, and this file pins each one:

(a) **notifications fire on real drift past a threshold** — the boundary is
    asserted from both sides against the one constant, and a run whose stored
    drift sits exactly on it notifies (the documented, inclusive rule);
(b) **they can be muted** — a muted run never calls a channel *at all*, which is
    asserted on the delivery callable itself (it has no calls), not on the
    message it might have sent; and
(c) **no measurement is not "nothing changed"** — a missing snapshot or a
    ``NULL`` drift decides as ``unmeasured``, a distinct outcome from
    ``below_threshold``.

Everything here runs without a database and without a socket: the session is a
stand-in that answers exactly the two reads the job makes, and the channel is a
stand-in whose ``deliver`` records its calls.
"""

import asyncio
import inspect
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from spotify_ai.cli.main import build_parser
from spotify_ai.jobs.drift_notify import (
    CHANNEL_UNCONFIGURED_REASON,
    DRIFT_NOTIFY_KIND,
    DriftNotifyJob,
    learning_run_fields,
)
from spotify_ai.services.digest_channel import DigestDelivery
from spotify_ai.services.insight_alerts import (
    BELOW_REASON,
    DRIFT_NOTIFY_THRESHOLD,
    MUTED_REASON,
    NOTIFY_REASON,
    UNMEASURED_REASON,
    decide_notification,
    muted_from_details,
    notification_text,
    read_muted,
    set_muted,
)

# ── The session stand-in: answers the job's two reads ───────────────────────


class _Mappings:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def first(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None

    def all(self) -> list[dict[str, Any]]:
        return list(self._rows)


class _Result:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def mappings(self) -> _Mappings:
        return _Mappings(self._rows)


class _ScalarResult:
    def __init__(self, value: Any) -> None:
        self._value = value

    def scalar_one_or_none(self) -> Any:
        return self._value


class FakeSession:
    """Dispatches the job's SQL by its own text and records what was asked."""

    def __init__(
        self,
        *,
        drift_rows: list[dict[str, Any]] | None = None,
        muted_details: Any = None,
    ) -> None:
        self._drift_rows = drift_rows if drift_rows is not None else []
        self._muted_details = muted_details
        self.queries: list[str] = []

    async def execute(self, stmt: Any, *args: Any, **kwargs: Any) -> Any:
        sql = str(stmt)
        self.queries.append(sql)
        if "taste_snapshots" in sql:
            return _Result(self._drift_rows)
        return _ScalarResult(self._muted_details)


def _snapshot_row(drift: float | None) -> dict[str, Any]:
    """One ``taste_snapshots`` row as the job's SELECT reads it."""
    return {
        "drift_score": drift,
        "period_start": "2026-09-01",
        "period_end": "2026-09-30",
        "created_at": datetime(2026, 9, 30, 5, 0, tzinfo=UTC),
    }


# ── The channel stand-in: records every delivery attempt ────────────────────


class FakeChannel:
    """A channel whose ``deliver`` calls are the thing under test."""

    name = "fake"

    def __init__(
        self,
        *,
        status: str = "delivered",
        receipt: str | None = "fake:1",
        detail: str | None = None,
    ) -> None:
        self.calls: list[tuple[str, str]] = []
        self._status = status
        self._receipt = receipt
        self._detail = detail

    async def deliver(self, subject: str, body: str) -> DigestDelivery:
        self.calls.append((subject, body))
        if self._status == "raise":
            raise RuntimeError("transport exploded")
        return DigestDelivery(
            channel=self.name,
            status=self._status,
            receipt=self._receipt if self._status == "delivered" else None,
            detail=self._detail,
        )


class _UnconfiguredSettings:
    """The settings ``resolve_channel`` needs, with no channel chosen (G-4)."""

    digest_channel = "none"


def _run(
    session: FakeSession,
    *,
    channel: Any = None,
    recorder: list[dict[str, Any]] | None = None,
    settings: Any = None,
    mute_reader: Any = None,
) -> dict[str, Any]:
    """Drive one run of the job against the stand-ins.

    The recorder defaults to a throwaway list rather than the real
    ``_write_learning_run``: these tests must not touch a ``learning_runs``
    table, and the row's *fields* are asserted through :func:`learning_run_fields`
    instead.
    """
    if recorder is None:
        recorder = []
    job = DriftNotifyJob(
        channel=channel,
        recorder=recorder.append,
        settings=settings,
        mute_reader=mute_reader,
    )
    return asyncio.run(job.run(session))


# ── (a) The threshold: one constant, both sides, documented boundary ────────


class TestTheThreshold:
    def test_it_is_a_single_module_level_constant(self) -> None:
        import spotify_ai.services.insight_alerts as alerts

        # The rule reads the module constant, so there is exactly one number.
        source = inspect.getsource(alerts.decide_notification)
        assert "DRIFT_NOTIFY_THRESHOLD" in source
        assert isinstance(DRIFT_NOTIFY_THRESHOLD, float)

    def test_below_the_threshold_does_not_notify(self) -> None:
        decision = decide_notification(DRIFT_NOTIFY_THRESHOLD - 0.0001, muted=False)

        assert decision.notify is False
        assert decision.reason == BELOW_REASON

    def test_exactly_at_the_threshold_notifies(self) -> None:
        """The documented boundary is inclusive: ``drift >= threshold`` fires."""
        decision = decide_notification(DRIFT_NOTIFY_THRESHOLD, muted=False)

        assert decision.notify is True
        assert decision.reason == NOTIFY_REASON
        assert decision.drift_score == DRIFT_NOTIFY_THRESHOLD

    def test_above_the_threshold_notifies(self) -> None:
        decision = decide_notification(DRIFT_NOTIFY_THRESHOLD + 0.0001, muted=False)

        assert decision.notify is True
        assert decision.reason == NOTIFY_REASON

    def test_a_big_drift_is_just_a_notification_like_any_other(self) -> None:
        assert decide_notification(0.99, muted=False).notify is True


# ── (c) No measurement is its own outcome ───────────────────────────────────


class TestNoMeasurement:
    def test_a_missing_drift_is_unmeasured_not_quiet_and_not_loud(self) -> None:
        decision = decide_notification(None, muted=False)

        assert decision.notify is False
        assert decision.reason == UNMEASURED_REASON
        assert decision.reason != BELOW_REASON
        assert decision.reason != NOTIFY_REASON

    def test_a_non_finite_drift_is_unmeasured(self) -> None:
        decision = decide_notification(float("nan"), muted=False)

        assert decision.notify is False
        assert decision.reason == UNMEASURED_REASON
        assert decision.drift_score is None


# ── The mute switch: one seam, and muted wins ───────────────────────────────


class TestTheMuteRule:
    def test_muted_beats_a_drift_that_would_otherwise_fire(self) -> None:
        decision = decide_notification(0.99, muted=True)

        assert decision.notify is False
        assert decision.reason == MUTED_REASON

    def test_muted_and_unmeasured_still_reads_as_muted(self) -> None:
        assert decide_notification(None, muted=True).reason == MUTED_REASON

    def test_details_parse_tolerates_every_bad_shape(self) -> None:
        assert muted_from_details(None) is False
        assert muted_from_details({}) is False
        assert muted_from_details({"muted": True}) is True
        assert muted_from_details({"muted": False}) is False
        assert muted_from_details("nonsense") is False

    def test_read_muted_is_false_when_no_flag_is_stored(self) -> None:
        assert asyncio.run(read_muted(FakeSession(muted_details=None))) is False

    def test_read_muted_reads_the_stored_flag(self) -> None:
        session = FakeSession(muted_details={"muted": True})

        assert asyncio.run(read_muted(session)) is True

    def test_set_muted_writes_one_upsert_and_reports_the_state(self) -> None:
        session = FakeSession()

        written = asyncio.run(set_muted(session, True))

        assert written is True
        assert len(session.queries) == 1
        assert "INSERT INTO sync_state" in session.queries[0]
        assert "ON CONFLICT (source) DO UPDATE" in session.queries[0]


# ── The job: fire, stay silent, and record ──────────────────────────────────


class TestTheJobFires:
    def test_a_drift_past_the_threshold_notifies_with_the_measured_number(self) -> None:
        session = FakeSession(drift_rows=[_snapshot_row(0.42)])
        channel = FakeChannel()
        recorded: list[dict[str, Any]] = []

        payload = _run(session, channel=channel, recorder=recorded)

        assert payload["status"] == "success"
        assert payload["notified"] is True
        assert payload["reason"] == NOTIFY_REASON
        assert len(channel.calls) == 1
        subject, body = channel.calls[0]
        assert subject == "Your listening changed this week"
        assert body == "your listening changed this week: drift 0.42"
        assert "0.42" in body
        assert payload["delivery"]["status"] == "delivered"
        assert recorded[-1] is payload

    def test_the_number_in_the_message_is_the_stored_one(self) -> None:
        session = FakeSession(drift_rows=[_snapshot_row(0.155)])
        channel = FakeChannel()
        recorded: list[dict[str, Any]] = []

        payload = _run(session, channel=channel, recorder=recorded)

        assert payload["snapshot"]["drift_score"] == 0.155
        assert channel.calls[0][1] == notification_text(0.155)
        assert "drift 0.1" in channel.calls[0][1]

    def test_a_drift_at_the_threshold_notifies(self) -> None:
        session = FakeSession(drift_rows=[_snapshot_row(DRIFT_NOTIFY_THRESHOLD)])
        channel = FakeChannel()

        payload = _run(session, channel=channel)

        assert payload["notified"] is True
        assert len(channel.calls) == 1

    def test_the_job_reads_the_newest_stored_snapshot(self) -> None:
        session = FakeSession(drift_rows=[_snapshot_row(0.4)])

        _run(session, channel=FakeChannel())

        assert any("taste_snapshots" in sql for sql in session.queries)
        assert any("ORDER BY period_start DESC" in sql for sql in session.queries)

    def test_the_ledger_kind_is_the_one_the_model_declares(self) -> None:
        assert DRIFT_NOTIFY_KIND == "drift.notify"


class TestTheJobStaysSilent:
    def test_muted_never_touches_the_delivery_callable(self) -> None:
        """The accept clause: no delivery *attempt*, not a dropped message."""
        session = FakeSession(
            drift_rows=[_snapshot_row(0.99)], muted_details={"muted": True}
        )
        channel = FakeChannel()
        recorded: list[dict[str, Any]] = []

        payload = _run(session, channel=channel, recorder=recorded)

        assert channel.calls == []
        assert payload["notified"] is False
        assert payload["reason"] == MUTED_REASON
        assert payload["delivery"] is None
        assert payload["status"] == "success"
        assert recorded[-1] is payload

    def test_an_injected_mute_reader_also_suppresses_every_attempt(self) -> None:
        async def _muted(session: Any) -> bool:
            return True

        channel = FakeChannel()
        payload = _run(
            FakeSession(drift_rows=[_snapshot_row(0.8)]),
            channel=channel,
            mute_reader=_muted,
        )

        assert channel.calls == []
        assert payload["reason"] == MUTED_REASON

    def test_a_drift_below_the_threshold_is_not_delivered(self) -> None:
        channel = FakeChannel()

        payload = _run(
            FakeSession(drift_rows=[_snapshot_row(DRIFT_NOTIFY_THRESHOLD - 0.01)]),
            channel=channel,
        )

        assert channel.calls == []
        assert payload["notified"] is False
        assert payload["reason"] == BELOW_REASON
        assert payload["delivery"] is None

    def test_no_snapshot_is_unmeasured_and_not_delivered(self) -> None:
        channel = FakeChannel()

        payload = _run(FakeSession(), channel=channel)

        assert channel.calls == []
        assert payload["reason"] == UNMEASURED_REASON
        assert payload["snapshot"]["measured"] is False
        assert payload["status"] == "success"

    def test_a_null_drift_is_unmeasured_and_not_delivered(self) -> None:
        channel = FakeChannel()

        payload = _run(FakeSession(drift_rows=[_snapshot_row(None)]), channel=channel)

        assert channel.calls == []
        assert payload["reason"] == UNMEASURED_REASON
        assert payload["reason"] != BELOW_REASON


class TestTheJobRecords:
    def test_a_failed_delivery_is_an_error_the_alerting_can_see(self) -> None:
        channel = FakeChannel(status="failed", detail="HTTP 500: nope")

        payload = _run(FakeSession(drift_rows=[_snapshot_row(0.5)]), channel=channel)

        assert payload["status"] == "error"
        assert payload["notified"] is False
        assert payload["error"] == "HTTP 500: nope"
        assert channel.calls  # it *did* attempt the send

    def test_a_transport_that_raises_is_a_failed_value_not_a_crash(self) -> None:
        channel = FakeChannel(status="raise")

        payload = _run(FakeSession(drift_rows=[_snapshot_row(0.5)]), channel=channel)

        assert payload["status"] == "error"
        assert "RuntimeError" in str(payload["error"])

    def test_a_drift_past_the_threshold_with_no_channel_names_the_gap(self) -> None:
        payload = _run(
            FakeSession(drift_rows=[_snapshot_row(0.5)]),
            settings=_UnconfiguredSettings(),
        )

        assert payload["status"] == "success"
        assert payload["notified"] is False
        assert payload["reason"] == CHANNEL_UNCONFIGURED_REASON
        assert payload["delivery"]["status"] == "unconfigured"

    def test_the_message_body_states_the_number(self) -> None:
        assert notification_text(0.42) == "your listening changed this week: drift 0.42"

    def test_the_ledger_fields_mirror_a_notified_run(self) -> None:
        payload = _run(
            FakeSession(drift_rows=[_snapshot_row(0.5)]), channel=FakeChannel()
        )

        fields = learning_run_fields(payload)

        assert fields["kind"] == "drift.notify"
        assert fields["status"] == "success"
        assert fields["items_processed"] == 1
        assert fields["items_created"] == 1
        assert fields["details"] is payload

    def test_the_ledger_fields_mark_a_muted_run_as_creating_nothing(self) -> None:
        payload = _run(
            FakeSession(drift_rows=[_snapshot_row(0.5)], muted_details={"muted": True}),
            channel=FakeChannel(),
        )

        fields = learning_run_fields(payload)

        assert fields["status"] == "success"
        assert fields["items_processed"] == 1
        assert fields["items_created"] == 0

    def test_the_ledger_fields_carry_an_error_for_the_alerting(self) -> None:
        payload = _run(
            FakeSession(drift_rows=[_snapshot_row(0.5)]),
            channel=FakeChannel(status="failed", detail="HTTP 500: nope"),
        )

        fields = learning_run_fields(payload)

        assert fields["status"] == "error"
        assert fields["error"] == "HTTP 500: nope"


# ── Wiring: the name has to be in all three places to run ───────────────────


class TestTheWiring:
    def test_the_cli_accepts_the_job(self) -> None:
        args = build_parser().parse_args(["job", "drift-notify"])

        assert args.command == "job"
        assert args.name == "drift-notify"

    def test_the_scheduler_routes_it(self) -> None:
        from spotify_ai.services.learning_scheduler import LearningScheduler

        source = inspect.getsource(LearningScheduler.run_job)
        assert '"drift-notify": self._job_drift_notify' in source
        assert hasattr(LearningScheduler, "_job_drift_notify")

    def test_the_cloud_scheduler_entry_is_weekly(self) -> None:
        script = (
            Path(__file__).resolve().parent.parent / "deploy" / "gcp" / "jobs.sh"
        ).read_text()
        entry = next(
            line
            for line in script.splitlines()
            if line.strip().startswith('"drift-notify:')
        )
        cron = entry.split('"')[1].split(":")[1]
        assert cron == "0 8 * * 1"
        assert "roadmap G-5" in entry
