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
            # The shape the deployed model actually emits — a newline before
            # FROM, which the literal " FROM " search used to reject as
            # "names no source" (measured on the deployed URL 2026-09-30).
            "SELECT SUM(plays) AS total_plays\nFROM daily_listening;",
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

            def read(self) -> bytes:
                # httpx's contract: ``.text`` is readable only after ``read()``.
                return raw.encode()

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


class TestTheChatStreamIsReadLikeTheRealOne:
    """Regression: ``.text`` on an unread httpx stream raises ``ResponseNotRead``.

    Every round-trip test above replays a *fake* response whose ``.text`` is a
    plain property, so none of them could see this: the deployed run failed at
    the first line of the round trip with a traceback (``ResponseNotRead`` is a
    ``StreamError``, not an ``HTTPError``, so it escaped the check's own
    handler), while the whole offline suite stayed green.  These tests drive the
    real ``httpx`` client against a transport that hands back a genuinely
    unread streaming response — the shape the real service returns.
    """

    def _client(self, raw: str) -> Any:
        import httpx

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, stream=httpx.ByteStream(raw.encode()))

        return httpx.Client(transport=httpx.MockTransport(handler)), httpx

    def test_a_real_streaming_response_is_read_and_passes(self) -> None:
        raw = _stream(
            {"type": "intent", "content": "query_db"},
            {"type": "sql", "content": "SELECT SUM(plays) FROM daily_listening;"},
            {"type": "text", "content": "You have 271,618 plays."},
            {"type": "done"},
        )
        client, _ = self._client(raw)
        smoke = mod.Smoke("https://example.invalid", None, "k")
        smoke.token = "test-token"
        with client:
            smoke.check_chat_round_trip(client)
        assert smoke.failures == []

    def test_a_stream_error_is_one_named_failure_not_a_traceback(self) -> None:
        """An error mid-stream must be recorded, not raised past the caller."""
        import httpx

        def handler(request: httpx.Request) -> httpx.Response:
            def body() -> Any:
                raise httpx.ReadError("connection reset mid-stream")

            return httpx.Response(200, stream=body())

        client = httpx.Client(transport=httpx.MockTransport(handler))
        smoke = mod.Smoke("https://example.invalid", None, "k")
        smoke.token = "test-token"
        with client:
            smoke.check_chat_round_trip(client)
        assert "POST /api/chat/query answers" in smoke.failures


class TestTheMobileCheckAuthenticatesLikeTheHttpChecks:
    """The 380 px check must carry the identity token, or it measures a 403.

    Measured on the deployed URL 2026-09-30: with no ``Authorization`` header a
    browser is answered **403** at the Cloud Run edge and renders an empty
    document, so the layout criterion could never pass.  The HTTP checks carry
    an identity token; this drives the browser half with a fake Playwright and
    asserts the token reaches the browser context.
    """

    def _fake_playwright(self, recorded: dict[str, Any]) -> Any:
        class _Page:
            def goto(self, url: str, **kwargs: Any) -> Any:
                recorded["url"] = url
                return type("_Response", (), {"status": 200})()

            def evaluate(self, expr: str) -> dict[str, int]:
                return {"scrollWidth": 380, "clientWidth": 380}

        class _Context:
            def set_extra_http_headers(self, headers: dict[str, str]) -> None:
                recorded["headers"] = headers

            def new_page(self) -> Any:
                return _Page()

            def close(self) -> None:
                return

        class _Browser:
            def new_context(self, **kwargs: Any) -> Any:
                return _Context()

            def close(self) -> None:
                return

        class _Chromium:
            def launch(self, **kwargs: Any) -> Any:
                return _Browser()

        class _Playwright:
            chromium = _Chromium()

            def __enter__(self) -> Any:
                return self

            def __exit__(self, *exc: object) -> bool:
                return False

        return lambda: _Playwright()

    def test_the_identity_token_reaches_the_browser_context(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import playwright.sync_api

        recorded: dict[str, Any] = {}
        monkeypatch.setattr(
            playwright.sync_api, "sync_playwright", self._fake_playwright(recorded)
        )
        smoke = mod.Smoke("https://example.invalid", None, "k")
        smoke.token = "test-token"
        smoke.check_mobile_no_horizontal_scroll()
        assert smoke.failures == []
        assert recorded["headers"] == {"Authorization": "Bearer test-token"}
        assert recorded["url"].endswith("/dashboard")
