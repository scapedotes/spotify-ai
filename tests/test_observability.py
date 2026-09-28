"""Roadmap I-13 — structured logs, ``/metrics``, and one traced chat path.

The acceptance criterion this module asserts, in the code that satisfies it
rather than in prose:

    A single request is traceable by correlation id across web → query → LLM;
    ``/metrics`` exposes request counts and latencies

* the registry renders the Prometheus text format, with cumulative buckets and
  a cardinality ceiling (a route template, never a raw path, becomes a label);
* the middleware counts, times, traces and logs every request — including the
  ones that fail and the ones no route matched;
* the chain is one trace: the ``http.request`` span the middleware records, the
  ``chat.turn`` span the chat route opens, the ``db.query`` span a real SQL
  statement produces and the ``llm.invoke`` span a real (stubbed-transport) LLM
  call produces all carry the same id, and ``GET /api/system/trace/{id}`` groups
  them by stage;
* ``LOG_FORMAT=json`` writes one JSON object per line with the id on it, and the
  text default changes nothing about an existing handler.

Everything here is offline: the LLM transport is stubbed at ``_invoke_proxy`` /
``_stream_inner``, and the SQL statements run against an in-memory SQLite engine
— the instrumentation is engine-agnostic, which is why that is enough to prove
it.
"""

import json
import logging
from collections.abc import AsyncGenerator, Generator, Iterator
from typing import Any

import anyio
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from spotify_ai.ai.client import LLMClient
from spotify_ai.api.errors import add_correlation_middleware
from spotify_ai.config.settings import Settings
from spotify_ai.observability import (
    MetricsRegistry,
    SpanRecorder,
    add_request_observability,
    configure_structured_logging,
    log_event,
    span,
)
from spotify_ai.observability.instruments import (
    chat_turn_span,
    instrument_engine,
    llm_span,
)
from spotify_ai.observability.logging import (
    LOG_FORMAT_ENV,
    JsonLogFormatter,
    structured_logging_enabled,
)
from spotify_ai.observability.metrics import (
    CHAT_TURNS_TOTAL,
    CHAT_TURN_DURATION_SECONDS,
    COUNTER,
    DB_QUERIES_TOTAL,
    DB_QUERY_DURATION_SECONDS,
    HTTP_REQUEST_DURATION_SECONDS,
    HTTP_REQUESTS_TOTAL,
    LATENCY_BUCKETS,
    LLM_CALL_DURATION_SECONDS,
    LLM_CALLS_TOTAL,
    SERIES_DROPPED_TOTAL,
    global_metrics,
)
from spotify_ai.observability.routes import router as observability_router
from spotify_ai.observability.tracing import (
    STATUS_CANCELLED,
    STATUS_DEADLINE,
    STATUS_ERROR,
    global_traces,
    record_span,
)

REQUEST_LOGGER = "spotify_ai.observability.requests"
INSTRUMENT_LOGGER = "spotify_ai.observability.instruments"


@pytest.fixture(autouse=True)
def clean_observability() -> Iterator[None]:
    """Every test starts and ends with an empty registry and an empty ring.

    Both are process-wide singletons — that is the point of them — so a test
    that asserted on another test's leftovers would be asserting nonsense.
    """
    global_metrics.reset()
    global_traces.clear()
    yield
    global_metrics.reset()
    global_traces.clear()


@pytest.fixture
def restore_root_logging() -> Iterator[None]:
    """Put the root logger back as it was: level, handlers, formatters, filters."""
    root = logging.getLogger()
    saved_level = root.level
    saved_handlers = list(root.handlers)
    saved_state = [
        (handler, handler.formatter, list(handler.filters))
        for handler in saved_handlers
    ]
    yield
    root.setLevel(saved_level)
    for handler in list(root.handlers):
        if handler not in saved_handlers:
            root.removeHandler(handler)
    for handler, formatter, filters in saved_state:
        handler.setFormatter(formatter)
        handler.filters = filters


def _observable_app(*, correlation: bool = True) -> FastAPI:
    """An app carrying only the observability layer and its router."""
    app = FastAPI()
    if correlation:
        add_correlation_middleware(app)
    add_request_observability(app)
    app.include_router(observability_router)
    return app


def _status_app() -> FastAPI:
    """The app the endpoint tests use: one good route and one that raises."""

    async def ok() -> dict[str, str]:
        return {"status": "ok"}

    async def boom() -> dict[str, str]:
        raise RuntimeError("kaboom")

    app = _observable_app()
    app.get("/probe")(ok)
    app.get("/boom")(boom)
    return app


# =====================================================================
# 1. The registry: counts and latencies, in the format a scraper reads
# =====================================================================


class TestMetricsRegistry:
    """The numbers, before any transport is involved."""

    def test_a_counter_counts_per_label_set(self) -> None:
        registry = MetricsRegistry()
        for _ in range(3):
            registry.increment("demo_total", labels={"status": "200"})
        registry.increment("demo_total", labels={"status": "500"})
        assert registry.counter_value("demo_total", {"status": "200"}) == 3
        assert registry.counter_value("demo_total", {"status": "500"}) == 1

    def test_render_is_prometheus_text_with_help_and_type(self) -> None:
        registry = MetricsRegistry()
        registry.increment("demo_total", labels={"a": "b"}, amount=4)
        rendered = registry.render()
        assert "# HELP demo_total " in rendered
        assert "# TYPE demo_total counter" in rendered
        assert 'demo_total{a="b"} 4' in rendered
        assert rendered.endswith("\n")

    def test_render_labels_a_histogram_as_one(self) -> None:
        registry = MetricsRegistry()
        registry.observe("demo_seconds", 0.03, labels={"op": "SELECT"})
        rendered = registry.render()
        assert "# TYPE demo_seconds histogram" in rendered
        assert 'demo_seconds_count{op="SELECT"} 1' in rendered
        assert 'demo_seconds_sum{op="SELECT"} 0.03' in rendered

    def test_histogram_buckets_are_cumulative_and_end_at_inf(self) -> None:
        registry = MetricsRegistry()
        registry.observe("demo_seconds", 0.003)  # ≤ 0.005
        registry.observe("demo_seconds", 0.2)  # ≤ 0.25
        registry.observe("demo_seconds", 60.0)  # past the last bound
        buckets = registry.bucket_counts("demo_seconds")
        assert len(buckets) == len(LATENCY_BUCKETS) + 1
        assert buckets[0] == 1  # le=0.005
        assert buckets[1] == 1  # le=0.01 — the 0.2 fell into a later bucket
        assert buckets[LATENCY_BUCKETS.index(0.25)] == 2
        assert buckets[-1] == 3  # +Inf counts everything
        assert registry.histogram_count("demo_seconds") == 3
        assert registry.histogram_sum("demo_seconds") == pytest.approx(60.203)

    def test_label_values_are_escaped(self) -> None:
        registry = MetricsRegistry()
        registry.increment("demo_total", labels={"quote": 'a"b\\c\nd'})
        assert 'demo_total{quote="a\\"b\\\\c\\nd"} 1' in registry.render()

    def test_the_same_labels_in_another_order_are_the_same_series(self) -> None:
        registry = MetricsRegistry()
        registry.increment("demo_total", labels={"method": "GET", "route": "/x"})
        registry.increment("demo_total", labels={"route": "/x", "method": "GET"})
        assert (
            registry.counter_value("demo_total", {"route": "/x", "method": "GET"}) == 2
        )

    def test_a_missing_label_reads_as_unknown_not_as_nothing(self) -> None:
        registry = MetricsRegistry()
        registry.increment("demo_total", labels={"model": None})
        assert 'demo_total{model="unknown"} 1' in registry.render()

    def test_cardinality_ceiling_drops_and_counts_the_dropped_series(self) -> None:
        registry = MetricsRegistry(max_series_per_metric=3)
        for index in range(5):
            registry.increment("demo_total", labels={"path": f"/p/{index}"})
        snapshot = registry.snapshot()["counters"]["demo_total"]
        assert len(snapshot) == 3
        assert (
            registry.counter_value(SERIES_DROPPED_TOTAL, {"metric": "demo_total"}) == 2
        )

    def test_reset_keeps_the_declarations(self) -> None:
        registry = MetricsRegistry()
        registry.declare("demo_total", COUNTER, "a demo counter")
        registry.increment("demo_total")
        registry.reset()
        assert registry.counter_value("demo_total") == 0
        assert "# HELP demo_total a demo counter" in registry.render()

    def test_every_family_the_app_publishes_exists_before_the_first_request(
        self,
    ) -> None:
        rendered = global_metrics.render()
        for name in (
            HTTP_REQUESTS_TOTAL,
            HTTP_REQUEST_DURATION_SECONDS,
            LLM_CALLS_TOTAL,
            DB_QUERIES_TOTAL,
            CHAT_TURNS_TOTAL,
            SERIES_DROPPED_TOTAL,
        ):
            assert f"# TYPE {name} " in rendered, f"{name} is not declared"

    def test_an_observation_declares_its_own_histogram(self) -> None:
        registry = MetricsRegistry()
        registry.observe("invented_seconds", 0.01)
        assert "# TYPE invented_seconds histogram" in registry.render()


# =====================================================================
# 2. `/metrics` — request counts and latencies, over HTTP
# =====================================================================


class TestMetricsEndpoint:
    """What a scrape sees."""

    @pytest.fixture
    def client(self) -> TestClient:
        return TestClient(_status_app())

    def test_metrics_is_served_as_prometheus_text(self, client: TestClient) -> None:
        response = client.get("/metrics")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/plain")
        assert "version=0.0.4" in response.headers["content-type"]
        assert "# TYPE spotify_http_requests_total counter" in response.text

    def test_a_request_is_counted_with_its_route_template(
        self, client: TestClient
    ) -> None:
        client.get("/probe")
        scrape = client.get("/metrics").text
        assert (
            'spotify_http_requests_total{method="GET",route="/probe",status="200"} 1'
            in scrape
        )

    def test_a_request_is_timed(self, client: TestClient) -> None:
        client.get("/probe")
        assert (
            global_metrics.histogram_count(
                HTTP_REQUEST_DURATION_SECONDS, {"method": "GET", "route": "/probe"}
            )
            == 1
        )
        scrape = client.get("/metrics").text
        assert (
            'spotify_http_request_duration_seconds_bucket{method="GET",route="/probe",le="+Inf"} 1'
            in scrape
        )
        assert (
            'spotify_http_request_duration_seconds_count{method="GET",route="/probe"} 1'
            in scrape
        )

    def test_a_path_parameter_never_becomes_a_label(self) -> None:
        async def item(item_id: str) -> dict[str, str]:
            return {"item_id": item_id}

        app = _observable_app()
        app.get("/api/things/{item_id}")(item)
        client = TestClient(app)
        client.get("/api/things/alpha")
        client.get("/api/things/beta")
        scrape = client.get("/metrics").text
        assert 'route="/api/things/{item_id}"' in scrape
        assert "alpha" not in scrape
        assert "beta" not in scrape
        assert (
            'spotify_http_requests_total{method="GET",route="/api/things/{item_id}",status="200"} 2'
            in scrape
        )

    def test_a_path_no_route_matched_shares_one_series(
        self, client: TestClient
    ) -> None:
        client.get("/nowhere/at/all")
        client.get("/also/nowhere")
        scrape = client.get("/metrics").text
        assert 'route="<unmatched>",status="404"} 2' in scrape
        assert "nowhere" not in scrape

    def test_a_failed_request_is_counted_as_500(self, client: TestClient) -> None:
        with pytest.raises(RuntimeError):
            client.get("/boom")
        assert (
            global_metrics.counter_value(
                HTTP_REQUESTS_TOTAL,
                {"method": "GET", "route": "/boom", "status": "500"},
            )
            == 1
        )
        failed = [
            item for item in global_traces.recent() if item.name == "http.request"
        ]
        assert failed and failed[-1].status == STATUS_ERROR

    def test_a_streamed_response_is_marked_as_one(self) -> None:
        from sse_starlette.sse import EventSourceResponse

        async def stream() -> AsyncGenerator[dict[str, str]]:
            yield {"data": "one"}

        async def endpoint(session_id: str) -> EventSourceResponse:
            return EventSourceResponse(stream())

        app = _observable_app()
        app.get("/api/stream/{session_id}")(endpoint)
        TestClient(app).get("/api/stream/s-1")
        recorded = [
            item for item in global_traces.recent() if item.name == "http.request"
        ]
        assert recorded[-1].attributes["stream"] is True
        assert recorded[-1].attributes["route"] == "/api/stream/{session_id}"


# =====================================================================
# 3. The trace: one id, from the response header to the recorded spans
# =====================================================================


class TestRequestTrace:
    """``/api/system/trace/{id}`` answers what the request actually did."""

    @pytest.fixture
    def client(self) -> TestClient:
        return TestClient(_status_app())

    def test_the_response_carries_the_id_the_span_carries(
        self, client: TestClient
    ) -> None:
        response = client.get("/probe")
        correlation_id = response.headers["x-correlation-id"]
        assert correlation_id
        trace = global_traces.trace(correlation_id)
        assert trace is not None
        assert trace["complete"] is True
        assert trace["stages"]["web"][0]["attributes"]["route"] == "/probe"
        assert trace["stages"]["web"][0]["status"] == "ok"

    def test_an_inbound_id_is_honoured_end_to_end(self, client: TestClient) -> None:
        response = client.get(
            "/probe", headers={"X-Correlation-ID": "caller-supplied-1"}
        )
        assert response.headers["x-correlation-id"] == "caller-supplied-1"
        assert global_traces.trace("caller-supplied-1") is not None

    def test_a_span_is_recorded_even_without_the_correlation_layer(self) -> None:
        async def ok() -> dict[str, str]:
            return {"status": "ok"}

        app = _observable_app(correlation=False)
        app.get("/probe")(ok)
        TestClient(app).get("/probe")
        recorded = [
            item for item in global_traces.recent() if item.name == "http.request"
        ]
        assert recorded, "the request span must not depend on I-5 being installed"
        assert recorded[-1].correlation_id == "-"

    def test_traces_lists_the_newest_request_ids(self, client: TestClient) -> None:
        first = client.get("/probe").headers["x-correlation-id"]
        second = client.get("/probe").headers["x-correlation-id"]
        listed = client.get("/api/system/traces?limit=10").json()
        assert listed["count"] >= 2
        assert listed["correlation_ids"][:2] == [second, first]

    def test_trace_by_id_returns_the_spans(self, client: TestClient) -> None:
        correlation_id = client.get("/probe").headers["x-correlation-id"]
        body = client.get(f"/api/system/trace/{correlation_id}").json()
        assert body["correlation_id"] == correlation_id
        assert body["found"] is True
        assert [item["name"] for item in body["spans"]] == ["http.request"]
        assert body["spans"][0]["duration_ms"] > 0

    def test_trace_by_unknown_id_is_a_404(self, client: TestClient) -> None:
        response = client.get("/api/system/trace/does-not-exist")
        assert response.status_code == 404
        assert "no spans recorded" in response.json()["detail"]

    def test_the_ring_is_bounded(self) -> None:
        recorder = SpanRecorder(max_spans=3)
        for index in range(5):
            recorder.record(
                record_span(
                    "http.request", correlation_id=f"cid-{index}", duration_ms=1
                )
            )
        assert len(recorder) == 3
        assert recorder.spans_for("cid-0") == []
        assert recorder.spans_for("cid-4")

    def test_stages_appear_in_request_order(self) -> None:
        recorder = SpanRecorder()
        recorder.record(record_span("http.request", correlation_id="c", duration_ms=5))
        recorder.record(record_span("chat.turn", correlation_id="c", duration_ms=4))
        recorder.record(record_span("db.query", correlation_id="c", duration_ms=1))
        recorder.record(record_span("llm.invoke", correlation_id="c", duration_ms=2))
        trace = recorder.trace("c")
        assert trace is not None
        assert list(trace["stages"]) == ["web", "chat", "query", "llm"]


# =====================================================================
# 4. The chat path: web → query → LLM under one id
# =====================================================================


@pytest.fixture
def sqlite_engine(tmp_path: Any) -> Iterator[Any]:
    """A real, file-backed engine, so the instrumentation is exercised for real.

    File-backed and thread-tolerant on purpose: ``sqlite://`` would give every
    connection its own empty database, and the sync engine really does run on a
    worker thread.
    """
    engine = create_engine(
        f"sqlite:///{tmp_path / 'observability.sqlite'}",
        connect_args={"check_same_thread": False},
    )
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE tracks (id INTEGER)"))
    instrument_engine(engine)
    yield engine
    engine.dispose()


def _proxied_settings() -> Settings:
    """Settings that resolve the chat rail to the proxy, deterministically."""
    return Settings().model_copy(
        update={"llm_provider": "proxy", "proxy_model": "test-model"}
    )


@pytest.fixture
def proxied_llm_client(monkeypatch: pytest.MonkeyPatch) -> Iterator[LLMClient]:
    """An LLM client whose transport is stubbed but whose ``invoke`` is real.

    The point is *not* to test the LLM client: it is to prove the span, counter
    and histogram come from the client's own method, on the rail it actually
    used, so a handler added tomorrow is instrumented for free.
    """

    async def fake_proxy(self: LLMClient, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"content": [{"type": "text", "text": "the answer"}]}

    monkeypatch.setattr(LLMClient, "_invoke_proxy", fake_proxy)
    yield LLMClient(settings=_proxied_settings(), rail="chat")


@pytest.fixture
def streaming_llm_client(monkeypatch: pytest.MonkeyPatch) -> Iterator[LLMClient]:
    """The same trick for ``stream``: real wrapper, stubbed provider."""

    async def fake_stream(
        self: LLMClient, *args: Any, **kwargs: Any
    ) -> AsyncGenerator[str]:
        yield "a"
        yield "b"

    monkeypatch.setattr(LLMClient, "_stream_inner", fake_stream)
    yield LLMClient(settings=_proxied_settings(), rail="chat")


class TestChatPathIsTraced:
    """The acceptance criterion, asserted against the real code paths."""

    @staticmethod
    def _chain_app(engine: Any, client: LLMClient) -> FastAPI:
        """A chat-shaped route: a turn, a real query, a real model call."""
        from spotify_ai.observability.correlation import ensure_correlation_id

        app = _observable_app()

        async def chat_probe() -> dict[str, str]:
            correlation_id = ensure_correlation_id()
            with chat_turn_span(
                correlation_id=correlation_id, session_id="probe", question="what?"
            ) as turn:
                turn.set_attribute("intent", "query_db")

                def run_query() -> None:
                    with engine.connect() as connection:
                        connection.execute(text("SELECT 1 FROM tracks LIMIT 1"))

                # A worker thread: the id has to survive that too, because the
                # sync engine really does run one.
                await anyio.to_thread.run_sync(run_query)
                answer = await client.invoke(
                    "system", [{"role": "user", "content": "what?"}]
                )
                return {"answer": answer, "correlation_id": correlation_id}

        app.get("/api/chat/probe")(chat_probe)
        return app

    def test_one_request_is_traceable_across_web_query_and_llm(
        self, sqlite_engine: Any, proxied_llm_client: LLMClient
    ) -> None:
        client = TestClient(self._chain_app(sqlite_engine, proxied_llm_client))
        response = client.get("/api/chat/probe")
        assert response.status_code == 200

        correlation_id = response.headers["x-correlation-id"]
        assert response.json()["correlation_id"] == correlation_id

        trace = global_traces.trace(correlation_id)
        assert trace is not None, "the request must be traceable by its id"
        assert [item["name"] for item in trace["spans"]] == [
            "http.request",
            "chat.turn",
            "db.query",
            "llm.invoke",
        ]
        assert list(trace["stages"]) == ["web", "chat", "query", "llm"]
        assert {item["correlation_id"] for item in trace["spans"]} == {correlation_id}

        by_name = {item["name"]: item for item in trace["spans"]}
        turn_id = by_name["chat.turn"]["span_id"]
        assert by_name["http.request"]["parent_id"] is None
        assert by_name["chat.turn"]["parent_id"] == by_name["http.request"]["span_id"]
        assert by_name["db.query"]["parent_id"] == turn_id
        assert by_name["llm.invoke"]["parent_id"] == turn_id
        assert by_name["chat.turn"]["attributes"]["intent"] == "query_db"
        assert by_name["db.query"]["attributes"]["statement"].startswith("SELECT")

    def test_the_chain_moves_the_counters_and_the_histograms(
        self, sqlite_engine: Any, proxied_llm_client: LLMClient
    ) -> None:
        client = TestClient(self._chain_app(sqlite_engine, proxied_llm_client))
        client.get("/api/chat/probe")

        assert (
            global_metrics.counter_value(
                HTTP_REQUESTS_TOTAL,
                {"method": "GET", "route": "/api/chat/probe", "status": "200"},
            )
            == 1
        )
        assert (
            global_metrics.histogram_count(
                HTTP_REQUEST_DURATION_SECONDS,
                {"method": "GET", "route": "/api/chat/probe"},
            )
            == 1
        )
        assert (
            global_metrics.counter_value(
                DB_QUERIES_TOTAL, {"operation": "SELECT", "outcome": "ok"}
            )
            >= 1
        )
        assert (
            global_metrics.histogram_count(
                DB_QUERY_DURATION_SECONDS, {"operation": "SELECT"}
            )
            >= 1
        )
        llm_series = global_metrics.snapshot()["counters"][LLM_CALLS_TOTAL]
        assert len(llm_series) == 1, llm_series
        labels, value = next(iter(llm_series.items()))
        assert 'rail="chat"' in labels
        assert 'provider="proxy"' in labels
        assert 'model="test-model"' in labels
        assert 'outcome="ok"' in labels
        assert value == 1
        assert (
            global_metrics.histogram_count(
                CHAT_TURN_DURATION_SECONDS, {"outcome": "ok"}
            )
            == 1
        )

    def test_the_metrics_text_of_that_chain_is_scrapeable(
        self, sqlite_engine: Any, proxied_llm_client: LLMClient
    ) -> None:
        client = TestClient(self._chain_app(sqlite_engine, proxied_llm_client))
        client.get("/api/chat/probe")
        scrape = client.get("/metrics").text
        assert (
            'spotify_llm_calls_total{model="test-model",outcome="ok",provider="proxy",rail="chat"} 1'
            in scrape
        )
        assert 'spotify_chat_turns_total{outcome="ok"} 1' in scrape
        assert (
            'spotify_http_requests_total{method="GET",route="/api/chat/probe",status="200"} 1'
            in scrape
        )

    def test_the_real_chat_route_opens_a_turn_span(self) -> None:
        """The wiring in ``ai/routes.py``, with the chat services mocked.

        The chat store is mocked too: this test is about the trace, and a real
        ``ChatStore.append_turn`` would leave pooled database connections behind
        that belong to this test's (soon to be closed) event loop.
        """
        from unittest.mock import AsyncMock, MagicMock, patch

        from spotify_ai.ai.handlers import HandlerResult, Intent, IntentResult
        from spotify_ai.api.main import create_app

        with (
            patch("spotify_ai.ai.routes.LLMClient"),
            patch("spotify_ai.ai.routes.EmbeddingService"),
            patch("spotify_ai.ai.routes.MemoryStore"),
            patch("spotify_ai.ai.routes.MemoryExtractor"),
            patch("spotify_ai.ai.routes.MemoryInjector"),
            patch("spotify_ai.ai.routes.NaturalLanguageQueryEngine"),
            patch("spotify_ai.ai.routes.HybridRecommender"),
            patch("spotify_ai.ai.routes.Router"),
            patch(
                "spotify_ai.services.chat_store.ChatStore.ensure_session",
                new=AsyncMock(),
            ),
            patch(
                "spotify_ai.services.chat_store.ChatStore.append_turn",
                new=AsyncMock(),
            ),
        ):
            from spotify_ai.ai.routes import create_chat_services

            services = create_chat_services()

            intent_result = IntentResult(
                intent=Intent.QUERY_DB,
                confidence=0.9,
                params={"question": "top tracks"},
            )
            handler_result = HandlerResult(
                intent=Intent.QUERY_DB, context={}, answer="Here are your top tracks."
            )
            services.router = MagicMock()
            services.router.route = AsyncMock(
                return_value=(intent_result, handler_result)
            )
            services.router.post_process = None
            services.memory_injector = MagicMock()
            services.memory_injector.inject = AsyncMock(return_value=[])
            services.memory_extractor = MagicMock()
            services.memory_extractor.extract = AsyncMock()

            app = create_app()
            app.state.chat_services = services
            client = TestClient(app)

            response = client.post(
                "/api/chat/query",
                json={"question": "top tracks", "session_id": "sse-trace"},
            )
        assert response.status_code == 200
        assert '"done"' in response.text
        correlation_id = response.headers["x-correlation-id"]

        trace = global_traces.trace(correlation_id)
        assert trace is not None
        names = [item["name"] for item in trace["spans"]]
        assert "http.request" in names
        assert "chat.turn" in names, names
        turn = next(item for item in trace["spans"] if item["name"] == "chat.turn")
        assert turn["status"] == "ok"
        assert turn["attributes"]["intent"] == "query_db"
        assert turn["attributes"]["session_id"] == "sse-trace"
        assert turn["parent_id"] == next(
            item["span_id"] for item in trace["spans"] if item["name"] == "http.request"
        )
        assert "chat" in trace["stages"]
        assert global_metrics.counter_value(CHAT_TURNS_TOTAL, {"outcome": "ok"}) == 1


# =====================================================================
# 5. The spans a chat turn can end with — honestly named
# =====================================================================


class TestSpanOutcomes:
    """The statuses a turn records, including the ones the route catches."""

    def test_a_clean_turn_is_ok(self) -> None:
        with chat_turn_span(correlation_id="cid", session_id="s", question="q"):
            pass
        (turn,) = [item for item in global_traces.recent() if item.name == "chat.turn"]
        assert turn.status == "ok"
        assert global_metrics.counter_value(CHAT_TURNS_TOTAL, {"outcome": "ok"}) == 1

    def test_a_caught_failure_is_reported_through_the_handle(self) -> None:
        with chat_turn_span(correlation_id="cid", session_id="s", question="q") as turn:
            turn.set_status(STATUS_ERROR)
            turn.set_attribute("error", "RuntimeError")
        (turn_span,) = [
            item for item in global_traces.recent() if item.name == "chat.turn"
        ]
        assert turn_span.status == STATUS_ERROR
        assert turn_span.attributes["error"] == "RuntimeError"
        assert global_metrics.counter_value(CHAT_TURNS_TOTAL, {"outcome": "error"}) == 1

    def test_a_deadline_is_not_recorded_as_a_clean_run(self) -> None:
        with chat_turn_span(correlation_id="cid", session_id="s", question="q") as turn:
            turn.set_status(STATUS_DEADLINE)
        (turn_span,) = [
            item for item in global_traces.recent() if item.name == "chat.turn"
        ]
        assert turn_span.status == STATUS_DEADLINE
        assert (
            global_metrics.counter_value(CHAT_TURNS_TOTAL, {"outcome": "deadline"}) == 1
        )

    def test_an_exception_leaves_the_turn_as_an_error(self) -> None:
        with pytest.raises(RuntimeError):
            with chat_turn_span(correlation_id="cid", session_id="s", question="q"):
                raise RuntimeError("boom")
        (turn_span,) = [
            item for item in global_traces.recent() if item.name == "chat.turn"
        ]
        assert turn_span.status == STATUS_ERROR

    def test_a_client_that_walks_away_is_cancelled_not_failed(self) -> None:
        def stream() -> Generator[None, None, None]:
            with chat_turn_span(correlation_id="cid", session_id="s", question="q"):
                yield
                yield

        generator = stream()
        next(generator)
        generator.close()  # what a client abort does to the generator
        (turn_span,) = [
            item for item in global_traces.recent() if item.name == "chat.turn"
        ]
        assert turn_span.status == STATUS_CANCELLED
        assert (
            global_metrics.counter_value(CHAT_TURNS_TOTAL, {"outcome": "cancelled"})
            == 1
        )


# =====================================================================
# 6. Structured logs
# =====================================================================


class TestStructuredLogs:
    """One line per event, the id on every line."""

    def test_json_formatter_writes_one_object_with_the_id(self) -> None:
        record = logging.LogRecord(
            "demo", logging.INFO, __file__, 12, "http.request", None, None
        )
        setattr(record, "correlation_id", "cid-123")
        setattr(record, "obs", {"method": "GET", "status": 200, "duration_ms": 1.5})
        payload = json.loads(JsonLogFormatter().format(record))
        assert payload["event"] == "http.request"
        assert payload["level"] == "INFO"
        assert payload["logger"] == "demo"
        assert payload["correlation_id"] == "cid-123"
        assert payload["method"] == "GET"
        assert payload["status"] == 200
        assert payload["duration_ms"] == 1.5

    def test_log_event_carries_named_fields(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        logger = logging.getLogger("demo.structured")
        with caplog.at_level(logging.INFO, logger="demo.structured"):
            log_event(logger, logging.INFO, "thing.happened", count=3, name="x")
        (record,) = [item for item in caplog.records if item.name == "demo.structured"]
        assert record.getMessage() == "thing.happened"
        assert getattr(record, "obs") == {"count": 3, "name": "x"}
        assert getattr(record, "correlation_id") == "-"

    def test_log_event_stamps_the_id_in_flight(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        logger = logging.getLogger("demo.structured")
        with caplog.at_level(logging.INFO, logger="demo.structured"):
            with span("chat.turn", correlation_id="cid-in-flight"):
                log_event(logger, logging.INFO, "chat.turn", outcome="ok")
        (record,) = [item for item in caplog.records if item.name == "demo.structured"]
        assert getattr(record, "correlation_id") == "cid-in-flight"

    def test_the_request_line_names_the_request(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        client = TestClient(_status_app())
        with caplog.at_level(logging.INFO, logger=REQUEST_LOGGER):
            correlation_id = client.get("/probe").headers["x-correlation-id"]
        (record,) = [item for item in caplog.records if item.name == REQUEST_LOGGER]
        assert record.getMessage() == "http.request"
        assert getattr(record, "correlation_id") == correlation_id
        fields = getattr(record, "obs")
        assert fields["route"] == "/probe"
        assert fields["status"] == 200
        assert fields["duration_ms"] >= 0

    def test_the_chat_turn_line_names_the_turn(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.INFO, logger=INSTRUMENT_LOGGER):
            with chat_turn_span(
                correlation_id="cid-turn", session_id="s-1", question="q"
            ) as turn:
                turn.set_attribute("intent", "query_db")
        (record,) = [
            item for item in caplog.records if item.getMessage() == "chat.turn"
        ]
        assert getattr(record, "correlation_id") == "cid-turn"
        fields = getattr(record, "obs")
        assert fields["session_id"] == "s-1"
        assert fields["outcome"] == "ok"
        assert fields["intent"] == "query_db"
        assert fields["duration_ms"] >= 0

    def test_json_mode_replaces_existing_formatters(
        self, restore_root_logging: None
    ) -> None:
        root = logging.getLogger()
        root.addHandler(logging.StreamHandler())
        configure_structured_logging(mode="json")
        assert all(
            isinstance(handler.formatter, JsonLogFormatter) for handler in root.handlers
        )
        assert all(
            any(isinstance(item, logging.Filter) for item in handler.filters)
            for handler in root.handlers
        ), "the correlation filter is what makes %(correlation_id)s format"

    def test_text_mode_leaves_an_existing_formatter_alone(
        self, restore_root_logging: None
    ) -> None:
        root = logging.getLogger()
        handler = logging.StreamHandler()
        existing = logging.Formatter("EXISTING: %(message)s")
        handler.setFormatter(existing)
        root.addHandler(handler)
        configure_structured_logging(mode="text")
        assert handler.formatter is existing

    def test_configuring_twice_does_not_stack_handlers(
        self, restore_root_logging: None
    ) -> None:
        root = logging.getLogger()
        before = len(root.handlers)
        configure_structured_logging(mode="json")
        configure_structured_logging(mode="json")
        assert len(root.handlers) == max(before, 1)

    def test_text_mode_gives_a_formatter_less_handler_the_id(
        self, restore_root_logging: None
    ) -> None:
        root = logging.getLogger()
        handler = logging.StreamHandler()
        root.addHandler(handler)
        assert handler.formatter is None
        configure_structured_logging(mode="text")
        assert handler.formatter is not None
        assert "%(correlation_id)s" in handler.formatter._fmt

    def test_json_mode_writes_one_parseable_line_per_event(
        self, restore_root_logging: None, caplog: pytest.LogCaptureFixture
    ) -> None:
        root = logging.getLogger()
        configure_structured_logging(mode="json", level=logging.INFO)
        with caplog.at_level(logging.INFO, logger="demo.wire"):
            log_event(logging.getLogger("demo.wire"), logging.INFO, "wire.event", n=1)
        (record,) = [item for item in caplog.records if item.name == "demo.wire"]
        formatter = root.handlers[-1].formatter
        assert isinstance(formatter, JsonLogFormatter)
        payload = json.loads(formatter.format(record))
        assert payload["event"] == "wire.event"
        assert payload["n"] == 1
        assert payload["correlation_id"] == "-"

    def test_log_format_env_selects_json(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(LOG_FORMAT_ENV, "JSON")
        assert structured_logging_enabled() is True
        monkeypatch.setenv(LOG_FORMAT_ENV, "text")
        assert structured_logging_enabled() is False

    def test_the_root_level_defaults_to_info_so_the_request_line_survives(
        self, restore_root_logging: None
    ) -> None:
        # Python's library default is WARNING, which would drop every INFO event
        # this item exists to emit — the request line included.
        root = logging.getLogger()
        root.setLevel(logging.WARNING)
        configure_structured_logging(mode="text")
        assert root.level == logging.INFO

    def test_a_deliberate_level_is_not_overridden(
        self, restore_root_logging: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LOG_LEVEL", "ERROR")
        configure_structured_logging(mode="text")
        assert logging.getLogger().level == logging.ERROR


# =====================================================================
# 7. The instruments themselves
# =====================================================================


class TestInstruments:
    """Database statements, LLM calls, and the counters behind each."""

    def test_instrument_engine_times_statements_and_is_idempotent(
        self, sqlite_engine: Any
    ) -> None:
        assert instrument_engine(sqlite_engine) is False, (
            "a second call must be a no-op"
        )
        with sqlite_engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        assert (
            global_metrics.counter_value(
                DB_QUERIES_TOTAL, {"operation": "SELECT", "outcome": "ok"}
            )
            == 1
        )
        assert (
            global_metrics.histogram_count(
                DB_QUERY_DURATION_SECONDS, {"operation": "SELECT"}
            )
            == 1
        )
        (query_span,) = [
            item for item in global_traces.recent() if item.name == "db.query"
        ]
        assert query_span.attributes["operation"] == "SELECT"

    def test_a_failed_statement_is_counted_as_an_error(
        self, sqlite_engine: Any
    ) -> None:
        assert instrument_engine(sqlite_engine) is False
        with sqlite_engine.connect() as connection, pytest.raises(Exception):
            connection.execute(text("SELECT * FROM no_such_table"))
        assert (
            global_metrics.counter_value(
                DB_QUERIES_TOTAL, {"operation": "SELECT", "outcome": "error"}
            )
            == 1
        )

    def test_every_statement_in_a_request_shares_its_id(
        self, sqlite_engine: Any
    ) -> None:
        with span("http.request", correlation_id="cid-db"):
            with sqlite_engine.connect() as connection:
                connection.execute(text("SELECT 1"))
                connection.execute(text("SELECT 2"))
        queries = [
            item
            for item in global_traces.spans_for("cid-db")
            if item.name == "db.query"
        ]
        assert len(queries) == 2
        assert all(item.correlation_id == "cid-db" for item in queries)
        assert (
            global_metrics.histogram_count(
                DB_QUERY_DURATION_SECONDS, {"operation": "SELECT"}
            )
            == 2
        )

    def test_llm_span_counts_a_call_on_its_rail(
        self, proxied_llm_client: LLMClient
    ) -> None:
        with llm_span(proxied_llm_client, operation="invoke"):
            pass
        assert (
            global_metrics.counter_value(
                LLM_CALLS_TOTAL,
                {
                    "rail": "chat",
                    "provider": "proxy",
                    "model": "test-model",
                    "outcome": "ok",
                },
            )
            == 1
        )
        assert (
            global_metrics.histogram_count(
                LLM_CALL_DURATION_SECONDS,
                {"rail": "chat", "provider": "proxy", "model": "test-model"},
            )
            == 1
        )

    def test_a_broken_rail_still_records_a_call(self) -> None:
        class Exploding:
            rail = "chat"

            @property
            def _rail_provider(self) -> str:
                raise RuntimeError("rail config is broken")

        with llm_span(Exploding(), operation="invoke"):
            pass
        assert (
            global_metrics.counter_value(
                LLM_CALLS_TOTAL,
                {
                    "rail": "chat",
                    "provider": "unknown",
                    "model": "unknown",
                    "outcome": "ok",
                },
            )
            == 1
        )

    def test_a_failed_llm_call_is_counted_as_an_error(
        self, proxied_llm_client: LLMClient
    ) -> None:
        with pytest.raises(RuntimeError):
            with llm_span(proxied_llm_client):
                raise RuntimeError("provider said no")
        assert (
            global_metrics.counter_value(
                LLM_CALLS_TOTAL,
                {
                    "rail": "chat",
                    "provider": "proxy",
                    "model": "test-model",
                    "outcome": "error",
                },
            )
            == 1
        )

    def test_an_llm_span_nests_under_the_turn(
        self, proxied_llm_client: LLMClient
    ) -> None:
        with span("chat.turn", correlation_id="cid-llm"):
            with llm_span(proxied_llm_client):
                pass
        recorded = global_traces.spans_for("cid-llm")
        (llm_recorded,) = [item for item in recorded if item.name == "llm.invoke"]
        turn = next(item for item in recorded if item.name == "chat.turn")
        assert llm_recorded.attributes["rail"] == "chat"
        assert llm_recorded.parent_id == turn.span_id

    def test_a_finished_stream_records_its_chunk_count(
        self, streaming_llm_client: LLMClient
    ) -> None:
        assert anyio.run(_collect_stream, streaming_llm_client) == ["a", "b"]
        (streamed,) = [
            item for item in global_traces.recent() if item.name == "llm.stream"
        ]
        assert streamed.attributes["chunks"] == 2
        assert streamed.status == "ok"

    def test_an_abandoned_stream_is_cancelled(
        self, streaming_llm_client: LLMClient
    ) -> None:
        assert anyio.run(_abandon_stream, streaming_llm_client) == "a"
        assert (
            global_metrics.counter_value(
                LLM_CALLS_TOTAL,
                {
                    "rail": "chat",
                    "provider": "proxy",
                    "model": "test-model",
                    "outcome": "cancelled",
                },
            )
            == 1
        )
        (streamed,) = [
            item for item in global_traces.recent() if item.name == "llm.stream"
        ]
        assert streamed.status == STATUS_CANCELLED


async def _collect_stream(client: LLMClient) -> list[str]:
    return [chunk async for chunk in client.stream("system", [{"role": "user"}])]


async def _abandon_stream(client: LLMClient) -> str:
    generator = client.stream("system", [{"role": "user"}])
    first = await anext(generator)
    await generator.aclose()  # the caller stopped consuming
    return first


# =====================================================================
# 8. Where `/metrics` sits in the deployment — stated, not assumed
# =====================================================================


class TestMetricsBehindTheSessionGate:
    """The gate I-13 does *not* widen, and the way in that already exists."""

    def _gated_client(self, monkeypatch: pytest.MonkeyPatch, **env: str) -> TestClient:
        monkeypatch.setenv("SESSION_SECRET", "session-secret-for-tests")
        monkeypatch.setenv("SESSION_PASSWORD", "correct horse battery staple")
        monkeypatch.setenv("API_KEY", "")
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        from spotify_ai.api.main import create_app

        return TestClient(create_app(), base_url="https://testserver")

    def test_metrics_is_behind_the_gate_like_every_other_page(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client = self._gated_client(monkeypatch)
        response = client.get("/metrics", follow_redirects=False)
        assert response.status_code in (302, 303)
        assert response.headers["location"].startswith("/signin")

    def test_metrics_answers_to_a_valid_api_key(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client = self._gated_client(monkeypatch, API_KEY="metrics-key")
        response = client.get(
            "/metrics",
            headers={"X-API-Key": "metrics-key"},
            follow_redirects=False,
        )
        assert response.status_code == 200
        assert "# TYPE spotify_http_requests_total counter" in response.text
