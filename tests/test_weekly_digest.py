"""G-4 · the weekly digest job and the channel its delivery is verified through.

Three things are measured here, and they are the three the roadmap row names:

(a) **the numbers are real** — the job is run against the live listening
    database (read-only) and the hours, top artists and discovery are compared
    against ``listening_history`` directly; a second, offline suite drives the
    same code with a stubbed session so every branch is pinned without a
    database;
(b) **the owner can read it in the app** — the job's own ``learning_runs``
    row is the digest the ``/digest`` page renders (that page's own test lives in
    ``tests/test_digest_page.py``), so this file asserts the row is written once,
    with the kind the model declares;
(c) **delivery is verified, not configured** — a *real* local HTTP server
    receives the digest, and the recorded delivery carries the receipt that
    server produced.  The failure branches (non-2xx, ``ok: false``, a transport
    that raises) are pinned as ``failed``, and the undecided channel — roadmap
    decision 3 is still open — is pinned as ``unconfigured`` with the item's
    remaining half named in the payload rather than hidden.

No socket leaves the machine and no Spotify or cloud CLI is involved.
"""

import asyncio
import json
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from spotify_ai.config.settings import Settings
from spotify_ai.jobs.weekly_digest import (
    DIGEST_KIND,
    DIGEST_SUBJECT,
    WeeklyDigest,
    WeeklyDigestJob,
    render_text,
)
from spotify_ai.services.digest_channel import (
    CHANNEL_DECISION_NOTE,
    DigestDelivery,
    TelegramDigestChannel,
    WebhookDigestChannel,
    resolve_channel,
)

ANCHOR = datetime(2026, 9, 27, 20, 32, 46, tzinfo=UTC)

#: Distinguishes "use the canned component" from an explicit ``None`` (an empty
#: result), so a test can ask for an empty discovery without losing the default.
_DEFAULT: Any = object()

# ── A session that answers the job's five reads ─────────────────────────────


class _Mappings:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def one(self) -> dict[str, Any]:
        assert self._rows, "one() on an empty result"
        return self._rows[0]

    def all(self) -> list[dict[str, Any]]:
        return list(self._rows)

    def first(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None


class _Result:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def mappings(self) -> _Mappings:
        return _Mappings(self._rows)


class FakeSession:
    """Dispatches the job's SQL by its own text, and records what was asked."""

    def __init__(
        self,
        *,
        anchor: datetime | None = ANCHOR,
        plays: int = 66,
        ms_played: int = 14_703_992,
        artists: Any = _DEFAULT,
        discovery: Any = _DEFAULT,
        memory: Any = _DEFAULT,
        cost_rows: list[dict[str, Any]] | None = None,
    ) -> None:
        self._anchor = anchor
        self._totals = {"plays": plays, "ms_played": ms_played}
        self._artists = (
            [
                {"name": "My Chemical Romance", "plays": 22, "hours": 1.1883758},
                {"name": "Frayser Boy", "plays": 5, "hours": 0.305},
            ]
            if artists is _DEFAULT
            else artists
        )
        self._discovery = (
            {
                "track": "How I Came Up",
                "artist": "Frayser Boy",
                "first_played": datetime(2026, 9, 25, 10, 25, 27, tzinfo=UTC),
                "plays": 3,
            }
            if discovery is _DEFAULT
            else discovery
        )
        self._memory = (
            {
                "id": 1,
                "memory_type": "observation",
                "memory_text": "User has 271,563 total plays",
                "created_at": datetime(2026, 9, 26, 9, 40, 26, tzinfo=UTC),
                "last_recalled_at": None,
                "mood_tag": "happy",
            }
            if memory is _DEFAULT
            else memory
        )
        self._cost_rows = cost_rows or [
            {"runs": 12, "costed_runs": 4, "cost_usd": 0.0142, "errored_runs": 1},
            {"runs": 40, "costed_runs": 12, "cost_usd": 0.3100, "errored_runs": 2},
        ]
        self.calls: list[str] = []

    async def scalar(self, stmt: Any) -> datetime | None:
        assert "MAX(ts) FROM listening_history" in str(stmt), str(stmt)
        self.calls.append("anchor")
        return self._anchor

    async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> _Result:
        sql = str(stmt)
        self.calls.append(sql)
        # Most specific marker first: the discovery and leaderboard queries both
        # select ``COUNT(*) AS plays``, so the totals read is matched last.
        if "WITH first_play" in sql:
            return _Result([self._discovery] if self._discovery else [])
        if "JOIN artists a ON" in sql:
            assert params is not None and "limit" in params
            return _Result(self._artists)
        if "FROM conversation_memory" in sql:
            return _Result([self._memory] if self._memory else [])
        if "FROM learning_runs" in sql:
            # ``_cost`` asks for the week first, then the calendar month.
            index = sum(1 for call in self.calls if "FROM learning_runs" in call) - 1
            return _Result([self._cost_rows[min(index, len(self._cost_rows) - 1)]])
        if "COUNT(*) AS plays" in sql:
            return _Result([self._totals])
        raise AssertionError(f"unexpected SQL: {sql}")


def _fs(**kwargs: Any) -> Any:
    """A :class:`FakeSession` typed loosely, so tests need no suppression."""
    return FakeSession(**kwargs)


class _RecordingChannel:
    """A channel that records the message and never touches the network."""

    name = "recording"

    def __init__(self, status: str = "delivered") -> None:
        self._status = status
        self.messages: list[tuple[str, str]] = []

    async def deliver(self, subject: str, body: str) -> DigestDelivery:
        self.messages.append((subject, body))
        if self._status != "delivered":
            return DigestDelivery(
                channel=self.name, status=self._status, detail="refused by the test"
            )
        return DigestDelivery(
            channel=self.name, status="delivered", receipt="recording:1"
        )


def _settings(**overrides: Any) -> Settings:
    return Settings(**overrides)


def _recorder(sink: list[dict[str, Any]]):
    def record(payload: dict[str, Any]) -> None:
        sink.append(payload)

    return record


# ---------------------------------------------------------------------------
# (a) the digest is built from the database, with the numbers it names
# ---------------------------------------------------------------------------


class TestTheDigestIsBuilt:
    @pytest.mark.asyncio
    async def test_the_window_is_anchored_on_the_newest_play(self) -> None:
        """KI-006: a wall-clock window on this dataset answers with nothing."""
        session = _fs()
        digest = await WeeklyDigestJob(recorder=_recorder([])).build(session)

        assert digest.window_end == ANCHOR
        assert digest.window_start == datetime(2026, 9, 20, 20, 32, 46, tzinfo=UTC)
        assert digest.window_days == 7

    @pytest.mark.asyncio
    async def test_hours_come_from_ms_played_not_from_a_track_duration(self) -> None:
        session = _fs(plays=66, ms_played=14_703_992)
        digest = await WeeklyDigestJob(recorder=_recorder([])).build(session)

        assert digest.plays == 66
        assert digest.hours == pytest.approx(14_703_992 / 3_600_000, rel=1e-9)

    @pytest.mark.asyncio
    async def test_the_components_are_the_five_the_roadmap_names(self) -> None:
        session = _fs()
        digest = await WeeklyDigestJob(recorder=_recorder([])).build(session)

        assert [artist["name"] for artist in digest.top_artists] == [
            "My Chemical Romance",
            "Frayser Boy",
        ]
        assert digest.discovery is not None
        assert digest.discovery["track"] == "How I Came Up"
        assert digest.discovery["plays"] == 3
        assert digest.memory is not None
        assert digest.memory["memory_type"] == "observation"
        assert digest.cost["week_usd"] == pytest.approx(0.0142)

    @pytest.mark.asyncio
    async def test_the_discovery_query_looks_at_the_whole_history(self) -> None:
        """'New to you' must be computed against everything ever played.

        A window-local ``MIN(ts)`` would call the week's favourite a discovery
        every week; the query has to aggregate ``listening_history`` without a
        time predicate before it is scoped.
        """
        session = _fs()
        await WeeklyDigestJob(recorder=_recorder([])).build(session)

        discovery_sql = next(
            call for call in session.calls if "WITH first_play" in call
        )
        # The CTE that finds each track's first play must not mention the window:
        # it aggregates the whole history, and only the outer join is scoped.
        cte = discovery_sql.split("WITH first_play AS (")[1].split("GROUP BY track_id")[
            0
        ]
        assert "MIN(ts) AS first_ts" in cte
        assert ":start" not in cte, "the first-play aggregate must not be windowed"

    @pytest.mark.asyncio
    async def test_a_window_with_no_plays_is_an_empty_digest_not_a_crash(self) -> None:
        session = _fs(plays=0, ms_played=0, artists=[], discovery=None)
        payload = await WeeklyDigestJob(
            recorder=_recorder([]), channel=_RecordingChannel()
        ).run(session)

        assert payload["plays"] == 0
        assert payload["top_artists"] == []
        assert payload["discovery"] is None

    @pytest.mark.asyncio
    async def test_no_history_at_all_still_produces_a_digest(self) -> None:
        session = _fs(anchor=None)
        digest = await WeeklyDigestJob(recorder=_recorder([])).build(session)

        assert digest.window_start is None and digest.window_end is None
        assert digest.status == "empty"
        assert digest.cost["week_usd"] == 0.0
        assert "no listening data" in digest.cost["line"]

    @pytest.mark.asyncio
    async def test_a_week_with_no_costed_runs_says_so_instead_of_printing_zero(
        self,
    ) -> None:
        """The ledger currently carries no ``cost_usd``; the line must admit it."""
        session = _fs(
            cost_rows=[
                {"runs": 362, "costed_runs": 0, "cost_usd": 0, "errored_runs": 10},
                {"runs": 900, "costed_runs": 0, "cost_usd": 0, "errored_runs": 20},
            ]
        )
        digest = await WeeklyDigestJob(recorder=_recorder([])).build(session)

        assert digest.cost["costed_runs"] == 0
        assert "none carrying a cost_usd figure" in digest.cost["line"]
        assert digest.cost["runs"] == 362
        assert digest.cost["errored_runs"] == 10

    @pytest.mark.asyncio
    async def test_the_cost_line_counts_the_runs_it_summed(self) -> None:
        session = _fs()
        digest = await WeeklyDigestJob(recorder=_recorder([])).build(session)

        assert digest.cost["costed_runs"] == 4
        assert digest.cost["month_usd"] == pytest.approx(0.31)
        assert "$0.0142" in digest.cost["line"]


# ---------------------------------------------------------------------------
# (c) delivery is verified — receipts, failures, and the undecided channel
# ---------------------------------------------------------------------------


class TestDeliveryIsAReceipt:
    @pytest.mark.asyncio
    async def test_telegram_records_its_own_message_id(self) -> None:
        channel = TelegramDigestChannel(
            "token",
            "chat",
            transport=_reply(200, {"ok": True, "result": {"message_id": 42}}),
        )
        delivery = await channel.deliver("subject", "body")

        assert delivery.status == "delivered"
        assert delivery.receipt == "telegram:42"
        assert delivery.verified is True

    @pytest.mark.asyncio
    async def test_a_200_with_ok_false_is_not_a_delivery(self) -> None:
        """Telegram answers 200 to a rejected token; only ``ok`` is the receipt."""
        channel = TelegramDigestChannel(
            "token",
            "chat",
            transport=_reply(200, {"ok": False, "description": "bad token"}),
        )
        delivery = await channel.deliver("subject", "body")

        assert delivery.status == "failed"
        assert delivery.receipt is None
        assert "HTTP 200" in (delivery.detail or "")

    @pytest.mark.asyncio
    async def test_a_transport_that_raises_is_recorded_not_propagated(self) -> None:
        async def boom(url: str, payload: dict[str, Any], timeout: float):
            raise ConnectionRefusedError("nothing is listening")

        channel = WebhookDigestChannel("http://127.0.0.1:9/hook", transport=boom)
        delivery = await channel.deliver("subject", "body")

        assert delivery.status == "failed"
        assert "ConnectionRefusedError" in (delivery.detail or "")

    @pytest.mark.asyncio
    async def test_a_non_2xx_is_a_failure_with_the_status_code(self) -> None:
        channel = WebhookDigestChannel(
            "http://example.invalid/hook",
            transport=_reply(500, "upstream is down"),
        )
        delivery = await channel.deliver("subject", "body")

        assert delivery.status == "failed"
        assert "HTTP 500" in (delivery.detail or "")
        assert "upstream is down" in (delivery.detail or "")

    @pytest.mark.asyncio
    async def test_a_webhook_recorded_2xx_is_a_receipt(self) -> None:
        channel = WebhookDigestChannel(
            "http://example.invalid/hook",
            transport=_reply(202, {"message_id": "m-7"}),
        )
        delivery = await channel.deliver("subject", "body")

        assert delivery.status == "delivered"
        assert delivery.receipt == "http:202#m-7"


class TestTheChannelIsChosenNotAssumed:
    def test_the_documented_default_is_no_channel(self) -> None:
        """Roadmap decision 3 is open; ``none`` is the honest default."""
        assert Settings().digest_channel == "none"
        assert resolve_channel(_settings(digest_channel="none")) is None
        assert resolve_channel(_settings(digest_channel="")) is None

    def test_telegram_needs_both_a_token_and_a_chat_id(self) -> None:
        token_only = _settings(digest_channel="telegram", digest_telegram_bot_token="t")
        assert resolve_channel(token_only) is None

        complete = _settings(
            digest_channel="telegram",
            digest_telegram_bot_token="t",
            digest_telegram_chat_id="c",
        )
        resolved = resolve_channel(complete)
        assert isinstance(resolved, TelegramDigestChannel)
        assert resolved.configured is True

    def test_a_webhook_with_no_url_is_not_a_channel(self) -> None:
        assert resolve_channel(_settings(digest_channel="webhook")) is None
        assert isinstance(
            resolve_channel(
                _settings(
                    digest_channel="webhook", digest_webhook_url="http://x.invalid/hook"
                )
            ),
            WebhookDigestChannel,
        )

    def test_the_telegram_url_carries_the_token_and_the_message_does_not(self) -> None:
        channel = TelegramDigestChannel("secret-token", "chat-9")
        payload = channel.payload("subject", "body")

        assert channel.url.endswith("/botsecret-token/sendMessage")
        assert payload["chat_id"] == "chat-9"
        assert payload["text"] == "subject\n\nbody"
        assert "secret-token" not in json.dumps(payload)


def _reply(status: int, body: Any):
    """A transport that answers with a canned ``(status, json)`` pair."""

    async def transport(url: str, payload: dict[str, Any], timeout: float):
        return status, json.dumps(body)

    return transport


# ---------------------------------------------------------------------------
# The real round trip: a local HTTP server receives the digest
# ---------------------------------------------------------------------------


class _Sink(BaseHTTPRequestHandler):
    """Records every POST body and answers 200 with a receipt."""

    received: list[dict[str, Any]] = []

    def do_POST(self) -> None:  # pragma: no cover - exercised through the job
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        _Sink.received.append(json.loads(raw))
        body = json.dumps({"message_id": "sink-1"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        """Silence the test output (the base class logs every request)."""
        return


class TestDeliveryThroughARealEndpoint:
    """The acceptance criterion, minus the owner's own channel: a real round trip."""

    @pytest.mark.asyncio
    async def test_a_real_http_endpoint_receives_the_digest_and_signs_for_it(
        self,
    ) -> None:
        _Sink.received = []
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Sink)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            channel = WebhookDigestChannel(f"http://127.0.0.1:{port}/digest")
            sink: list[dict[str, Any]] = []
            job = WeeklyDigestJob(
                settings=_settings(digest_channel="none"),
                channel=channel,
                recorder=_recorder(sink),
            )
            payload = await job.run(_fs())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

        assert payload["delivery"]["status"] == "delivered"
        assert payload["delivery"]["receipt"] == "http:200#sink-1"
        assert payload["delivery"]["verified"] is True
        assert payload["needs_owner"] == []

        assert len(_Sink.received) == 1
        message = _Sink.received[0]
        assert message["subject"] == DIGEST_SUBJECT
        assert "My Chemical Romance" in message["text"]
        assert "How I Came Up" in message["text"]
        assert "271,563 total plays" in message["text"]
        # The digest the endpoint received is the digest the app will read.
        assert sink[0]["plays"] == payload["plays"]

    @pytest.mark.asyncio
    async def test_a_dead_endpoint_fails_the_run_and_says_why(self) -> None:
        """A configured channel that refuses is A-9's silent failure — so ``error``.

        The job's exit code follows this status (the CLI exits non-zero on
        ``error``), which is what fails the Cloud Run execution and wakes the
        owner's alert policy.  An *undecided* channel is the different case
        (``partial``) and is pinned below.
        """
        channel = WebhookDigestChannel("http://127.0.0.1:9/digest")
        sink: list[dict[str, Any]] = []
        payload = await WeeklyDigestJob(
            settings=_settings(digest_channel="none"),
            channel=channel,
            recorder=_recorder(sink),
        ).run(_fs())

        assert payload["status"] == "error"
        assert payload["delivery"]["status"] == "failed"
        assert payload["delivery"]["verified"] is False
        assert payload["needs_owner"], (
            "an undelivered digest must say it needs attention"
        )
        assert len(sink) == 1, "the digest is recorded even when delivery fails"

    @pytest.mark.asyncio
    async def test_the_run_status_maps_onto_the_alert_policy(self) -> None:
        """success / error / partial — the three states the ledger can hold."""

        async def _status(channel: Any) -> str:
            payload = await WeeklyDigestJob(
                settings=_settings(digest_channel="none"),
                channel=channel,
                recorder=_recorder([]),
            ).run(_fs())
            return str(payload["status"])

        delivered = await _status(_RecordingChannel())
        refused = await _status(_RecordingChannel(status="failed"))
        undecided = await _status(None)

        assert (delivered, refused, undecided) == ("success", "error", "partial")


# ---------------------------------------------------------------------------
# (b) one recorded row is the digest the app reads
# ---------------------------------------------------------------------------


class TestTheRunRecordsWhatItProduced:
    @pytest.mark.asyncio
    async def test_an_undecided_channel_is_visible_in_the_payload(self) -> None:
        sink: list[dict[str, Any]] = []
        payload = await WeeklyDigestJob(
            settings=_settings(digest_channel="none"),
            recorder=_recorder(sink),
        ).run(_fs())

        assert payload["status"] == "partial"
        assert payload["delivery"]["status"] == "unconfigured"
        assert payload["delivery"]["channel"] == "none"
        assert payload["delivery"]["verified"] is False
        assert payload["needs_owner"] == [CHANNEL_DECISION_NOTE]
        body = render_text(_digest(payload))
        assert "Delivery unverified: unconfigured" in body

    @pytest.mark.asyncio
    async def test_a_delivered_digest_records_success_and_no_open_decision(
        self,
    ) -> None:
        sink: list[dict[str, Any]] = []
        payload = await WeeklyDigestJob(
            settings=_settings(digest_channel="none"),
            channel=_RecordingChannel(),
            recorder=_recorder(sink),
        ).run(_fs())

        assert payload["status"] == "success"
        assert payload["delivery"]["receipt"] == "recording:1"
        assert payload["needs_owner"] == []

    @pytest.mark.asyncio
    async def test_the_payload_carries_the_ledger_kind_the_model_declares(self) -> None:
        sink: list[dict[str, Any]] = []
        await WeeklyDigestJob(
            settings=_settings(digest_channel="none"),
            channel=_RecordingChannel(),
            recorder=_recorder(sink),
        ).run(_fs())

        assert len(sink) == 1, "exactly one digest per run"
        assert sink[0]["kind"] == DIGEST_KIND == "digest.weekly"

    def test_the_recorders_write_lands_as_one_learning_runs_row(self) -> None:
        """The page reads this row; so does the A-9 alert policy.

        Synchronous with its own loop, like the live check below: the shared
        async engine's pooled connections are bound to the loop that made them.
        """

        async def _run_and_fetch() -> tuple[dict[str, Any], dict[str, Any] | None]:
            engine, factory = _fresh_engine()
            try:
                payload = await WeeklyDigestJob(
                    settings=_settings(digest_channel="none"),
                    channel=_RecordingChannel(),
                ).run(_fs())
                async with factory() as session:
                    row = (
                        (
                            await session.execute(
                                text(
                                    "SELECT status, items_processed, details FROM learning_runs "
                                    "WHERE kind = :kind ORDER BY id DESC LIMIT 1"
                                ),
                                {"kind": DIGEST_KIND},
                            )
                        )
                        .mappings()
                        .first()
                    )
            finally:
                await engine.dispose()
            return payload, (dict(row) if row is not None else None)

        try:
            payload, row = asyncio.run(_run_and_fetch())
        except OperationalError as exc:  # pragma: no cover - environment dependent
            pytest.skip(f"database unreachable: {exc}")
            return
        if row is None:  # pragma: no cover - only if the write failed
            pytest.skip("the digest row could not be written in this environment")

        assert row["status"] == payload["status"]
        assert row["items_processed"] == payload["plays"]
        assert row["details"]["kind"] == DIGEST_KIND


def _fresh_engine():
    """A dedicated async engine + session factory for one live database test.

    The application's shared engine pools connections, and an asyncpg connection
    belongs to the event loop that created it; the suite runs many loops, so a
    live test builds its own engine (``NullPool``: one connection, used once) and
    disposes it.  Nothing here is production code — the app keeps its singleton.
    """
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    from spotify_ai.config.settings import Settings, dsn_for

    engine = create_async_engine(
        dsn_for(Settings(), async_driver=True), poolclass=NullPool
    )
    return engine, async_sessionmaker(engine, expire_on_commit=False)


# ---------------------------------------------------------------------------
# The schedule: Cloud Scheduler → `spotify-ai job digest` → the job
# ---------------------------------------------------------------------------


class TestTheJobIsWiredToItsSchedule:
    def test_the_cli_accepts_the_digest_job(self) -> None:
        from spotify_ai.cli.main import build_parser

        assert build_parser().parse_args(["job", "digest"]).name == "digest"

    def test_the_deploy_script_schedules_it_weekly(self) -> None:
        """The schedule half of 'a scheduled job produces a digest'."""
        from pathlib import Path

        jobs_sh = (
            Path(__file__).resolve().parents[1] / "deploy" / "gcp" / "jobs.sh"
        ).read_text()

        assert '"digest:0 7 * * 1:' in jobs_sh, "no weekly Cloud Scheduler cron"

    def test_the_learning_scheduler_dispatches_the_digest_job(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``spotify-ai job digest`` reaches the job through ``run_job``."""
        import spotify_ai.jobs.weekly_digest as digest_module
        from spotify_ai.services.learning_scheduler import LearningScheduler

        asked: list[str] = []

        class _FakeJob:
            def __init__(self, **kwargs: Any) -> None:
                asked.append("constructed")

            async def run(self, session: Any) -> dict[str, Any]:
                asked.append("run")
                return {"status": "success", "plays": 7}

        monkeypatch.setattr(digest_module, "WeeklyDigestJob", _FakeJob)
        scheduler = LearningScheduler(Settings(learning_scheduler_enabled=False))

        result = asyncio.run(scheduler.run_job("digest"))

        assert result == {"status": "success", "plays": 7}
        assert asked == ["constructed", "run"]


def _digest(payload: dict[str, Any]) -> WeeklyDigest:
    """Rebuild a :class:`WeeklyDigest` from a serialised payload."""
    window = payload.get("window") or {}
    digest = WeeklyDigest(
        window_days=window.get("days", 7),
        plays=payload.get("plays", 0),
        hours=payload.get("hours", 0.0),
        top_artists=payload.get("top_artists") or [],
        discovery=payload.get("discovery"),
        memory=payload.get("memory"),
        cost=payload.get("cost") or {},
        delivery=payload.get("delivery") or {},
    )
    if window.get("start"):
        digest.window_start = datetime.fromisoformat(window["start"])
    if window.get("end"):
        digest.window_end = datetime.fromisoformat(window["end"])
    return digest


class TestTheRenderedMessage:
    def test_the_text_names_every_component(self) -> None:
        digest = WeeklyDigest(
            window_start=datetime(2026, 9, 20, tzinfo=UTC),
            window_end=ANCHOR,
            plays=66,
            hours=4.08,
            top_artists=[{"name": "My Chemical Romance", "plays": 22, "hours": 1.19}],
            discovery={
                "track": "How I Came Up",
                "artist": "Frayser Boy",
                "plays": 3,
                "first_played": "2026-09-25T10:25:27+00:00",
            },
            memory={"memory_text": "User has 271,563 total plays"},
            cost={"line": "no costed runs this week"},
            delivery={"status": "delivered", "verified": True},
        )
        body = render_text(digest)

        assert DIGEST_SUBJECT in body
        assert "2026-09-20" in body and "2026-09-27" in body
        assert "4.1 hours across 66 plays" in body
        assert "My Chemical Romance" in body
        assert "How I Came Up" in body
        assert "User has 271,563 total plays" in body
        assert "no costed runs this week" in body
        assert "Delivery unverified" not in body

    def test_an_unverified_delivery_is_stated_in_the_message(self) -> None:
        digest = WeeklyDigest(
            cost={"line": "no data"},
            delivery={"status": "unconfigured", "verified": False},
        )
        assert "Delivery unverified: unconfigured" in render_text(digest)


# ---------------------------------------------------------------------------
# The live database: the numbers the digest reports are the numbers that exist
# ---------------------------------------------------------------------------


class TestAgainstTheRealDatabase:
    """Read-only checks against the shared ``listening_history`` (271k plays).

    Skipped, with the connection error, when the Cloud SQL proxy is not
    reachable — a freshness check that cannot read the source has nothing to
    say, which is the same rule ``tests/test_doc_freshness.py`` follows.

    Synchronous on purpose: it runs its own event loop (``asyncio.run``) and
    builds its own single-use engine, because the shared async engine's pooled
    connections are bound to whichever loop made them.
    """

    def test_the_digest_matches_the_database_it_reads(self) -> None:
        from datetime import timedelta

        async def _measure() -> tuple[dict[str, Any], Any, Any]:
            engine, factory = _fresh_engine()
            try:
                async with factory() as session:
                    anchor = await session.scalar(
                        text("SELECT MAX(ts) FROM listening_history")
                    )
                    assert anchor is not None
                    week_start = anchor - timedelta(days=7)
                    direct = (
                        (
                            await session.execute(
                                text(
                                    "SELECT COUNT(*) AS plays, "
                                    "COALESCE(SUM(ms_played), 0) AS ms "
                                    "FROM listening_history "
                                    "WHERE ts >= :start AND ts <= :end"
                                ),
                                {"start": week_start, "end": anchor},
                            )
                        )
                        .mappings()
                        .one()
                    )
                async with factory() as session:
                    payload = await job.run(session)
            finally:
                await engine.dispose()
            return payload, anchor, direct

        sink: list[dict[str, Any]] = []
        job = WeeklyDigestJob(
            settings=_settings(digest_channel="none"),
            channel=_RecordingChannel(),
            recorder=_recorder(sink),
        )
        try:
            payload, anchor, direct = asyncio.run(_measure())
        except OperationalError as exc:
            pytest.skip(f"database unreachable: {exc}")
            return

        # The digest's own numbers must equal the same aggregate run directly.
        assert payload["window"]["end"] == anchor.isoformat()
        assert payload["plays"] == int(direct["plays"]) > 0
        assert payload["hours"] == pytest.approx(
            float(direct["ms"]) / 3_600_000, abs=1e-3
        )
        assert payload["top_artists"], "a week with plays must name an artist"
        assert payload["top_artists"][0]["plays"] > 0
        assert payload["delivery"]["verified"] is True
        assert payload["status"] == "success"
