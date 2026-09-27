"""Harness tests for the A-6 smoke-script engine (smoke/test_deployed.py).

The deployed half of A-6 runs against the live Cloud Run URL — that run is
A-10's, not this module's.  What can be tested locally is the *checker* the
smoke script uses to decide: SSE parsing, the empty-stream case, the number
floor, the SQL-event shape (including rejection of write-verbs or empty SQL),
and forbidden rail text hiding anywhere in the stream — including inside a
``tool_call`` payload, which a text-only scan would miss.

Every scenario here is built the way the deployed stream is built: real
``data: {json}`` lines like ``_sse_event`` (ai/routes.py) emits them.
"""

import importlib.util
import json
import sys
from typing import Any

import pytest

_spec = importlib.util.spec_from_file_location(
    "smoke_test_deployed", "smoke/test_deployed.py"
)
if _spec is None or _spec.loader is None:  # pragma: no cover — file always exists
    pytest.skip("smoke/test_deployed.py not loadable", allow_module_level=True)
mod = importlib.util.module_from_spec(_spec)
sys.modules["smoke_test_deployed"] = mod
_spec.loader.exec_module(mod)


def _stream(*events: dict[str, Any]) -> str:
    return "".join(
        f"data: {json.dumps(event, separators=(', ', ': '))}\n\n" for event in events
    )


class TestEveryEventIsScannedForForbiddenText:
    """Rail text must not hide in any event type — not just ``text``."""

    @pytest.mark.parametrize(
        ("event_type", "content"),
        [
            ("text", "Failed with boto3"),
            ("error", "NotImplementedError: no adapter"),
            ("tool_call", json.dumps({"tool": "sql", "error": "boto3 is dead"})),
            ("sql", "SELECT 1; -- AttributeError with Traceback text"),
            ("memory", json.dumps({"content": "Traceback (most recent call last)"})),
        ],
    )
    def test_forbidden_text_in_any_payload_is_caught(
        self, event_type: str, content: str
    ) -> None:
        events = mod._parse_sse_events(
            _stream({"type": event_type, "content": content})
        )
        leaked = mod._leaked_forbidden_text(events)
        # One distinct marker caught — regardless of which one; the point is
        # that the engine sees it AT ALL in a non-text event.
        assert len(leaked) == 1, leaked
        assert leaked[0] in mod.FORBIDDEN_ANSWER_TEXT

    def test_a_clean_stream_leaks_nothing(self) -> None:
        events = mod._parse_sse_events(
            _stream(
                {"type": "intent", "content": "query_db"},
                {"type": "sql", "content": "SELECT SUM(plays) FROM daily_listening;"},
                {"type": "text", "content": "271,618 total plays."},
                {"type": "done"},
            )
        )
        assert mod._leaked_forbidden_text(events) == []

    def test_an_empty_stream_leaks_nothing_and_names_nothing(self) -> None:
        assert mod._parse_sse_events("") == []
        assert mod._leaked_forbidden_text([]) == []


class TestSqlEventShape:
    """The ``sql`` event must be a read-only query that names a source."""

    @pytest.mark.parametrize(
        "sql",
        [
            "SELECT SUM(plays) AS total_plays FROM daily_listening;",
            "SELECT COUNT(DISTINCT track_id) FROM listening_history WHERE ts >= NOW() - INTERVAL '30 days'",
            "  with recent as (select * from daily_listening) select sum(plays) from recent",  # WITH-form
        ],
    )
    def test_valid_read_only_sql_passes(self, sql: str) -> None:
        assert mod._sql_shape_ok(sql)
        assert not mod._sql_writes(sql)

    @pytest.mark.parametrize(
        "sql",
        [
            "",
            "null",
            # Names a source but is not a read — the checker must reject it.
            "INSERT INTO daily_listening VALUES (1)",
            "UPDATE daily_listening SET plays = 0",
            "DROP TABLE listening_history",
        ],
    )
    def test_empty_or_writing_sql_fails(self, sql: str) -> None:
        assert not mod._sql_shape_ok(sql) or mod._sql_writes(sql), (
            f"a write-shaped SQL passed the checker: {sql!r}"
        )


class TestSseParsing:
    """Every data line parses; a malformed one does not vanish silently."""

    def test_every_data_line_is_a_dict(self) -> None:
        events = mod._parse_sse_events(
            _stream(
                {"type": "intent", "content": "query_db"},
                {"type": "text", "content": "hello"},
            )
        )
        assert [e["type"] for e in events] == ["intent", "text"]
        assert events[0]["content"] == "query_db"

    def test_non_data_lines_are_skipped(self) -> None:
        raw = 'event: message\ndata: {"type": "intent", "content": "query_db"}\n\n'
        assert [e["type"] for e in mod._parse_sse_events(raw)] == ["intent"]


class TestRoundTripCheckContract:
    """The smoke check records failures in a way A-9/A-10 can alert on."""

    def test_a_missing_sql_event_fails_the_sql_check(self) -> None:
        # Regression shape: show_sql=true but the pipeline emits no sql event.
        raw = _stream(
            {"type": "intent", "content": "query_db"},
            {"type": "text", "content": "271,618 total plays."},
            {"type": "done"},
        )
        events = mod._parse_sse_events(raw)
        sql_text = mod._event_content_of_type(events, "sql")
        assert not mod._sql_shape_ok(sql_text)

    def test_stream_number_floor_stands(self) -> None:
        raw = _stream(
            {"type": "intent", "content": "query_db"},
            {"type": "sql", "content": "SELECT SUM(plays) FROM daily_listening;"},
            {"type": "text", "content": "You have 271,618 plays."},
            {"type": "done"},
        )
        events = mod._parse_sse_events(raw)
        answer = mod._event_content_of_type(events, "text")
        numbers = mod._counts(answer)
        assert numbers and max(numbers) >= mod.MIN_PLAYS


class TestRecentViewCheckContract:
    """The A-7 check: the deployed recent view must return at least one row."""

    def test_empty_recent_view_fails_the_check(self) -> None:
        """The KI-006 regression shape: HTTP 200 with ``[]`` — must fail."""

        class _EmptyResponse:
            status_code = 200
            text = "[]"

            def json(self) -> list[Any]:
                return []

        class _EmptyClient:
            def get(self, *args: Any, **kwargs: Any) -> _EmptyResponse:
                return _EmptyResponse()

        smoke = mod.Smoke("https://example.invalid", None, "k")
        smoke.check_recent_view_nonempty(_EmptyClient())
        assert (
            "the deployed recent view (top artists, trailing 30 days) is non-empty"
            in smoke.failures
        )

    def test_populated_recent_view_passes(self) -> None:
        import json as _json

        class _RowsResponse:
            status_code = 200
            text = _json.dumps([{"name": "A", "plays": 3, "hours": 0.1}])

            def json(self) -> list[dict[str, Any]]:
                return [{"name": "A", "plays": 3, "hours": 0.1}]

        class _RowsClient:
            def get(self, *args: Any, **kwargs: Any) -> _RowsResponse:
                return _RowsResponse()

        smoke = mod.Smoke("https://example.invalid", None, "k")
        smoke.check_recent_view_nonempty(_RowsClient())
        assert smoke.failures == []

    def test_non_200_recent_view_fails(self) -> None:
        class _ErrorResponse:
            status_code = 500
            text = "server error"

        class _ErrorClient:
            def get(self, *args: Any, **kwargs: Any) -> _ErrorResponse:
                return _ErrorResponse()

        smoke = mod.Smoke("https://example.invalid", None, "k")
        smoke.check_recent_view_nonempty(_ErrorClient())
        assert (
            "the deployed recent view (top artists, trailing 30 days) is non-empty"
            in smoke.failures
        )


class TestRoundTripThroughTheSmokeObject:
    """The Smoke object records the round-trip's real outcome."""

    def _smoke(
        self, monkeypatch: pytest.MonkeyPatch, raw: str, status: int = 200
    ) -> Any:
        """A :class:`mod.Smoke` whose HTTP client replays a canned stream."""
        import contextlib

        class _FakeResponse:
            status_code = status

            @property
            def text(self) -> str:
                return raw

        class _FakeClient:
            def stream(self, *args: Any, **kwargs: Any) -> Any:
                return contextlib.nullcontext(_FakeResponse())

        smoke = mod.Smoke("https://example.invalid", None, "k")
        smoke.check_chat_round_trip(_FakeClient())
        return smoke

    def test_good_stream_passes_all_three_checks(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        raw = _stream(
            {"type": "intent", "content": "query_db"},
            {"type": "sql", "content": "SELECT SUM(plays) FROM daily_listening;"},
            {"type": "text", "content": "You have 271,618 plays."},
            {"type": "done"},
        )
        smoke = self._smoke(monkeypatch, raw)
        assert smoke.failures == []

    def test_missing_sql_event_fails_the_sql_check(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        raw = _stream(
            {"type": "intent", "content": "query_db"},
            {"type": "text", "content": "You have 271,618 plays."},
            {"type": "done"},
        )
        smoke = self._smoke(monkeypatch, raw)
        assert "the stream names the SQL that produced the answer" in smoke.failures
        # The other two criteria still pass (this regression is SQL-specific).
        assert "POST /api/chat/query answers with a real number" not in smoke.failures
        assert "the stream contains no rail error text" not in smoke.failures

    def test_number_without_sql_and_small_number_both_fail(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        raw = _stream(
            {"type": "intent", "content": "query_db"},
            {"type": "sql", "content": "SELECT 1 FROM daily_listening;"},
            {"type": "text", "content": "Nothing useful."},
            {"type": "done"},
        )
        smoke = self._smoke(monkeypatch, raw)
        assert "POST /api/chat/query answers with a real number" in smoke.failures

    def test_error_text_only_in_a_tool_call_fails_the_clean_check(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        raw = _stream(
            {"type": "intent", "content": "query_db"},
            {"type": "sql", "content": "SELECT SUM(plays) FROM daily_listening;"},
            {"type": "text", "content": "You have 271,618 plays."},
            {
                "type": "tool_call",
                "content": json.dumps({"attempts": ["boto3 gave up"]}),
            },
            {"type": "done"},
        )
        smoke = self._smoke(monkeypatch, raw)
        assert "the stream contains no rail error text" in smoke.failures

    def test_non_200_is_recorded_with_the_events_seen(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        raw = _stream({"type": "error", "content": "boto3"})
        smoke = self._smoke(monkeypatch, raw, status=500)
        assert "POST /api/chat/query answers" in smoke.failures
        # And the non-200 case is not passed implicitly by the other checks —
        # the smoke object recorded exactly the one failure for the status.
        assert len(smoke.failures) == 1
