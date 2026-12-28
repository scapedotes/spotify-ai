"""L2 · the welcome's suggested prompts are derived, rotated and honest.

Three claims, and this module is the evidence for each:

**(a) derived.**  Every chip is built from rows the endpoint read — recent
plays, the last 30 days' top artists and tracks, the last chat intent, the
rediscovery signal, and whether ``spotify_tokens`` holds a row.  The builder is
a pure function, so this module seeds it directly: no database, no clock, no
server.

**(b) never twice in a row.**  The server rotates the pool per call with a cheap
deterministic offset (time bucket + a per-session counter + a CRC of the
session id), and a fingerprint guard rotates once more if a rotation ever
repeated itself.  Two calls for one session must differ.

**(c) honest degradation.**  When the data cannot be read the response says so
(``degraded`` + ``explanation``) and returns generic starters flagged
``kind="fallback"`` — it never invents an artist the owner did not play.

The endpoint is exercised through a ``TestClient`` over the real router; the
database is replaced by monkeypatching the loader, because the assertion here is
about the *shape and honesty* of the answer, not about SQL.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.ai import routes as chat_routes
from spotify_ai.ai.routes import (
    FALLBACK_SUGGESTIONS,
    SuggestionFacts,
    build_insights,
    build_suggestions,
    clear_suggestion_facts_cache,
)

# ---------------------------------------------------------------------------
# Fixtures — "seeded rows", as the builder sees them
# ---------------------------------------------------------------------------


def _seeded_facts(**overrides) -> SuggestionFacts:
    """A small, real-shaped dataset: two artists, two tracks, one intent."""
    monday = datetime(2026, 11, 2, 9, 30, tzinfo=UTC)
    sunday = datetime(2026, 11, 8, 18, 5, tzinfo=UTC)
    facts = SuggestionFacts(
        plays=[
            {
                "track": "Vessel",
                "artist": "Nine Inch Nails",
                "uri": "spotify:track:abc",
                "ts": sunday,
            },
            {
                "track": "Pyramid Song",
                "artist": "Radiohead",
                "uri": "spotify:track:def",
                "ts": monday,
            },
        ],
        top_artists=[
            {"name": "Radiohead", "plays": 12},
            {"name": "Nine Inch Nails", "plays": 7},
        ],
        top_tracks=[
            {
                "name": "Pyramid Song",
                "artist": "Radiohead",
                "uri": "spotify:track:def",
                "plays": 9,
            }
        ],
        last_intent="create_playlist",
        has_token=False,
        rediscover_count=6,
        total_tracks=14,
    )
    for key, value in overrides.items():
        setattr(facts, key, value)
    return facts


def _app() -> FastAPI:
    app = FastAPI()
    app.state.db_available = True
    app.include_router(chat_routes.router)
    return app


@pytest.fixture(autouse=True)
def _fresh_rotation():
    """Each test owns the rotation memory; a previous test must not seed it."""
    chat_routes._ROTATION_COUNTER.clear()
    chat_routes._ROTATION_LAST.clear()
    clear_suggestion_facts_cache()
    yield
    chat_routes._ROTATION_COUNTER.clear()
    chat_routes._ROTATION_LAST.clear()
    clear_suggestion_facts_cache()


# ---------------------------------------------------------------------------
# (a) shape and derivation
# ---------------------------------------------------------------------------


class TestTheBuilder:
    def test_every_chip_has_the_contracted_shape(self) -> None:
        chips = build_suggestions(_seeded_facts(), surface="page", limit=4)
        assert len(chips) == 4
        for chip in chips:
            assert set(chip) >= {"label", "query", "kind", "why"}
            assert chip["label"].strip()
            assert chip["query"].strip()
            assert chip["kind"].strip()
            assert chip["why"].strip(), "a chip without why cannot be checked"

    def test_the_names_come_from_the_facts(self) -> None:
        chips = build_suggestions(_seeded_facts(), surface="page", limit=8)
        text = " ".join(chip["label"] + " " + chip["query"] for chip in chips)
        assert "Radiohead" in text
        assert "Nine Inch Nails" in text
        for invented in ("Taylor Swift", "Drake", "Beyoncé"):
            assert invented not in text

    def test_rotation_keeps_the_surface_priority(self) -> None:
        # Regression: rotating the already-sorted list let low-priority
        # feature/general chips jump ahead of context-backed ones.
        facts = _seeded_facts(
            memories=[{"text": "Loves late-night ambient", "type": "preference"}]
        )
        for offset in range(16):
            chips = build_suggestions(facts, surface="context", limit=3, offset=offset)
            assert chips, offset
            assert chips[0]["kind"] == "memory", (offset, chips[0])

    def test_a_top_artist_says_how_many_plays_produced_it(self) -> None:
        chips = build_suggestions(_seeded_facts(), surface="page", limit=8)
        artist = next(chip for chip in chips if chip["kind"] == "top_artist")
        assert "Radiohead" in artist["label"]
        assert "12 times" in artist["why"]
        assert "30 days" in artist["why"]

    def test_the_weekday_signal_names_the_day_and_the_count(self) -> None:
        chips = build_suggestions(_seeded_facts(), surface="page", limit=8)
        day = next(chip for chip in chips if chip["kind"] == "recent_play")
        assert "Sunday" in day["label"]
        assert "1 track" in day["why"]

    def test_no_token_means_read_only_chips_not_a_play_button(self) -> None:
        chips = build_suggestions(_seeded_facts(has_token=False), limit=8)
        kinds = {chip["kind"] for chip in chips}
        assert "read_only" in kinds
        assert not any(chip.get("action") for chip in chips), (
            "a page with no token cannot offer an action it cannot perform"
        )

    def test_a_token_turns_the_recent_track_into_a_real_action(self) -> None:
        chips = build_suggestions(_seeded_facts(has_token=True), limit=8)
        actions = [chip for chip in chips if chip["kind"] == "action"]
        assert actions, "a connected account should be offered the one-tap acts"
        assert any(chip["action"] == "pause" for chip in actions)
        play = next(chip for chip in actions if chip["action"] == "play_uri")
        assert "Vessel" in play["label"]
        assert play["uri"] == "spotify:track:abc"

    def test_an_empty_dataset_never_fabricates_a_name(self) -> None:
        chips = build_suggestions(SuggestionFacts(), limit=4)
        assert len(chips) == 4
        for chip in chips:
            assert chip["kind"] in {"read_only", "general"}
            assert "played" not in chip["why"]

    def test_a_short_pool_is_topped_up_to_the_limit(self) -> None:
        chips = build_suggestions(SuggestionFacts(has_token=False), limit=4)
        assert len(chips) == 4
        assert len({chip["query"] for chip in chips}) == 4

    def test_the_limit_is_respected_and_clamped(self) -> None:
        assert len(build_suggestions(_seeded_facts(), limit=2)) == 2
        assert len(build_suggestions(_seeded_facts(), limit=0)) == 1
        assert len(build_suggestions(_seeded_facts(), limit=99)) <= 8

    def test_a_long_thread_earns_conversation_chips(self) -> None:
        facts = _seeded_facts(
            turn_count=7,
            last_message=(
                "You played Radiohead 12 times in the last 30 days, with the "
                "heaviest block on Sunday evenings."
            ),
            recent_messages=[
                {"role": "user", "content": "What do I play most?"},
                {
                    "role": "assistant",
                    "content": "You played Radiohead 12 times this month.",
                },
            ],
        )
        chips = build_suggestions(facts, surface="context", limit=6)
        kinds = [chip["kind"] for chip in chips]
        assert "conversation" in kinds
        conversation = [chip for chip in chips if chip["kind"] == "conversation"]
        assert len(conversation) >= 3, "a 7-turn thread should ask deeper questions"
        assert any("Radiohead" in chip["query"] for chip in conversation)
        assert any("Summarise this thread" in chip["label"] for chip in conversation)
        for chip in conversation:
            assert "turn" in chip["why"] or "turns" in chip["why"]

    def test_the_first_turn_does_not_pretend_the_thread_is_deep(self) -> None:
        chips = build_suggestions(
            _seeded_facts(turn_count=0), surface="context", limit=6
        )
        assert not any(chip["kind"] == "conversation" for chip in chips)

    def test_surfaces_lead_with_their_own_kind(self) -> None:
        page = build_suggestions(_seeded_facts(has_token=True), surface="page", limit=1)
        sheet = build_suggestions(
            _seeded_facts(has_token=True), surface="sheet", limit=1
        )
        assert page[0]["kind"].startswith("top_")
        assert sheet[0]["kind"] == "action"


# ---------------------------------------------------------------------------
# (b) rotation
# ---------------------------------------------------------------------------


class TestRotation:
    def test_two_offsets_produce_different_lists(self) -> None:
        facts = _seeded_facts(has_token=True)
        first = build_suggestions(facts, surface="sheet", limit=4, offset=0)
        second = build_suggestions(facts, surface="sheet", limit=4, offset=1)
        assert [chip["query"] for chip in first] != [chip["query"] for chip in second]

    def test_the_front_is_a_different_chip_after_one_step(self) -> None:
        facts = _seeded_facts(has_token=True)
        first = build_suggestions(facts, surface="sheet", limit=4, offset=3)
        second = build_suggestions(facts, surface="sheet", limit=4, offset=4)
        assert first[0]["query"] != second[0]["query"]

    def test_two_endpoint_calls_for_one_session_differ(self, monkeypatch) -> None:
        async def fake_loader(session_id=None):
            return _seeded_facts(has_token=True)

        monkeypatch.setattr(chat_routes, "load_suggestion_facts", fake_loader)
        client = TestClient(_app())
        first = client.get(
            "/api/chat/suggestions", params={"surface": "sheet", "session_id": "s-1"}
        )
        second = client.get(
            "/api/chat/suggestions", params={"surface": "sheet", "session_id": "s-1"}
        )
        assert first.status_code == 200 and second.status_code == 200
        one = [chip["query"] for chip in first.json()["suggestions"]]
        two = [chip["query"] for chip in second.json()["suggestions"]]
        assert one != two, "the same session was handed the same list twice in a row"


# ---------------------------------------------------------------------------
# (c) the endpoint's contract
# ---------------------------------------------------------------------------


class TestTheEndpoint:
    def test_it_is_uncacheable(self, monkeypatch) -> None:
        async def fake_loader(session_id=None):
            return _seeded_facts()

        monkeypatch.setattr(chat_routes, "load_suggestion_facts", fake_loader)
        response = TestClient(_app()).get("/api/chat/suggestions")
        assert response.headers["cache-control"].startswith("no-store")

    def test_it_echoes_the_surface_and_limit(self, monkeypatch) -> None:
        async def fake_loader(session_id=None):
            return _seeded_facts()

        monkeypatch.setattr(chat_routes, "load_suggestion_facts", fake_loader)
        body = (
            TestClient(_app())
            .get("/api/chat/suggestions", params={"surface": "sheet", "limit": 2})
            .json()
        )
        assert body["surface"] == "sheet"
        assert body["limit"] == 2
        assert len(body["suggestions"]) == 2
        assert body["degraded"] is False
        assert body["explanation"] is None

    def test_an_unknown_surface_falls_back_to_page(self, monkeypatch) -> None:
        async def fake_loader(session_id=None):
            return _seeded_facts()

        monkeypatch.setattr(chat_routes, "load_suggestion_facts", fake_loader)
        body = (
            TestClient(_app())
            .get("/api/chat/suggestions", params={"surface": "nope"})
            .json()
        )
        assert body["surface"] == "page"

    def test_a_database_outage_degrades_honestly(self) -> None:
        app = _app()
        app.state.db_available = False
        body = TestClient(app).get("/api/chat/suggestions").json()
        assert body["degraded"] is True
        assert body["explanation"], "a degraded answer has to say why"
        assert body["suggestions"], "the welcome must still render something"
        assert all(chip["kind"] == "fallback" for chip in body["suggestions"])
        for chip in body["suggestions"]:
            assert "played" not in chip["why"].split("—")[0]

    def test_a_loader_failure_degrades_instead_of_500ing(self, monkeypatch) -> None:
        async def broken_loader(session_id=None):
            raise RuntimeError("connection reset")

        monkeypatch.setattr(chat_routes, "load_suggestion_facts", broken_loader)
        response = TestClient(_app()).get("/api/chat/suggestions")
        assert response.status_code == 200
        body = response.json()
        assert body["degraded"] is True
        assert [chip["query"] for chip in body["suggestions"]] == [
            chip["query"] for chip in FALLBACK_SUGGESTIONS[:4]
        ]

    def test_an_empty_history_is_degraded_and_says_so(self, monkeypatch) -> None:
        async def empty_loader(session_id=None):
            return SuggestionFacts()

        monkeypatch.setattr(chat_routes, "load_suggestion_facts", empty_loader)
        body = TestClient(_app()).get("/api/chat/suggestions").json()
        assert body["degraded"] is True
        assert "no listening history" in body["explanation"].lower()

    def test_a_short_llm_answer_is_topped_up_to_the_full_rail(
        self, monkeypatch
    ) -> None:
        from types import SimpleNamespace

        async def fake_loader(session_id=None):
            return _seeded_facts(has_token=True)

        class ShortLLM:
            async def invoke(self, system, messages, max_tokens=600):
                return '[{"label": "LLM pick", "query": "What next?", "why": "model"}]'

        monkeypatch.setattr(chat_routes, "load_suggestion_facts", fake_loader)
        app = _app()
        app.state.chat_services = SimpleNamespace(llm=ShortLLM())
        body = (
            TestClient(app)
            .get(
                "/api/chat/suggestions",
                params={"surface": "context", "limit": 4, "llm": True},
            )
            .json()
        )
        assert len(body["suggestions"]) == 4
        assert body["suggestions"][0]["label"] == "LLM pick"
        assert len({chip["query"] for chip in body["suggestions"]}) == 4

    def test_a_clear_persists_an_empty_thread_before_the_first_message(
        self, monkeypatch
    ) -> None:
        """Clear survives a reload even if the owner sends nothing.

        ``resolve_thread`` resumes the newest session row; an unpersisted
        thread would let the previous conversation come back.
        """
        from spotify_ai.services.chat_store import ChatStore

        persisted: list[str] = []

        async def fake_ensure(session_id, title=None, metadata=None):
            persisted.append(session_id)

        monkeypatch.setattr(ChatStore, "ensure_session", fake_ensure)
        body = TestClient(_app()).post("/api/chat/thread/new").json()
        assert body["thread_id"].startswith(body["owner_thread_id"])
        assert body["messages"] == []
        assert body["available"] is True
        assert persisted == [body["thread_id"]]

    def test_the_fallback_names_no_artist(self) -> None:
        for chip in FALLBACK_SUGGESTIONS:
            assert chip["kind"] == "fallback"
            assert "played" not in chip["why"]


class TestDynamicPerTurnContract:
    """Exclude, insights and Hindsight grounding for the per-reply rail."""

    def test_exclude_filters_deterministic_chips(self) -> None:
        facts = _seeded_facts(has_token=True)
        first = build_suggestions(facts, surface="context", limit=4, offset=0)
        excluded = "\n".join(chip["query"] for chip in first)
        second = build_suggestions(
            facts, surface="context", limit=4, offset=1, exclude=excluded
        )
        assert second, "there are still other grounded chips to offer"
        shown = {chip["query"] for chip in first}
        assert not (shown & {chip["query"] for chip in second})
        assert len(second) == 4

    def test_exclude_accepts_a_sequence(self) -> None:
        facts = _seeded_facts(has_token=True)
        first = build_suggestions(facts, surface="page", limit=3, offset=0)
        second = build_suggestions(
            facts,
            surface="page",
            limit=3,
            offset=0,
            exclude=[chip["query"] for chip in first],
        )
        assert not (
            {chip["query"] for chip in first} & {chip["query"] for chip in second}
        )

    def test_endpoint_returns_grounded_insights(self, monkeypatch) -> None:
        async def fake_loader(session_id=None):
            return _seeded_facts(
                memories=[{"text": "Loves late-night ambient", "type": "preference"}]
            )

        monkeypatch.setattr(chat_routes, "load_suggestion_facts", fake_loader)
        body = TestClient(_app()).get("/api/chat/suggestions").json()
        insights = body["insights"]
        assert 2 <= len(insights) <= 4
        for insight in insights:
            assert set(insight) >= {"text", "kind", "query"}
            assert insight["text"].strip()
        joined = " ".join(item["text"] for item in insights)
        assert "Radiohead" in joined
        assert "12 plays" in joined
        assert "late-night ambient" in joined
        for invented in ("Taylor Swift", "Drake", "Beyoncé"):
            assert invented not in joined

    def test_endpoint_exclude_never_repeats_shown_queries(self, monkeypatch) -> None:
        async def fake_loader(session_id=None):
            return _seeded_facts(has_token=True)

        monkeypatch.setattr(chat_routes, "load_suggestion_facts", fake_loader)
        client = TestClient(_app())
        first = client.get(
            "/api/chat/suggestions",
            params={"surface": "context", "limit": 4, "session_id": "s-ex"},
        ).json()
        shown = [chip["query"] for chip in first["suggestions"]]
        second = client.get(
            "/api/chat/suggestions",
            params={
                "surface": "context",
                "limit": 4,
                "session_id": "s-ex",
                "exclude": __import__("json").dumps(shown),
            },
        ).json()
        assert second["suggestions"]
        assert not (set(shown) & {chip["query"] for chip in second["suggestions"]})

    def test_hindsight_memories_feed_insights_and_chips(self, monkeypatch) -> None:
        from types import SimpleNamespace

        class FakeStore:
            async def recall_memories(self, session_id, query_text, top_k=5):
                return [
                    {
                        "memory_text": "Loves late-night slowcore without heavy drums",
                        "memory_type": "preference",
                    }
                ]

        async def fake_loader(session_id=None):
            return _seeded_facts(
                last_message="You played Radiohead 12 times this month.",
                turn_count=2,
            )

        monkeypatch.setattr(chat_routes, "load_suggestion_facts", fake_loader)
        app = _app()
        app.state.chat_services = SimpleNamespace(memory_store=FakeStore())
        body = (
            TestClient(app)
            .get("/api/chat/suggestions", params={"surface": "context", "limit": 5})
            .json()
        )
        joined = " ".join(item["text"] for item in body["insights"])
        assert "slowcore" in joined
        assert any("slowcore" in chip["query"] for chip in body["suggestions"]), (
            "Hindsight memories should be eligible for follow-up chips"
        )

    def test_suggestions_use_short_user_query_and_single_recall(
        self, monkeypatch
    ) -> None:
        from types import SimpleNamespace

        class RecordingStore:
            def __init__(self) -> None:
                self.hybrid_queries: list[str] = []
                self.recall_queries: list[str] = []

            async def recall_hybrid(self, session_id, query_text, top_k=5):
                self.hybrid_queries.append(query_text)
                return [
                    {
                        "memory_text": "Loves late-night slowcore",
                        "memory_type": "preference",
                    }
                ]

            async def recall_memories(self, session_id, query_text, top_k=5):
                self.recall_queries.append(query_text)
                return []

        store = RecordingStore()

        async def fake_loader(session_id=None):
            return _seeded_facts(
                last_message="## Very long assistant answer\n" + ("track " * 800),
                recent_messages=[
                    {"role": "user", "content": "what do I listen to most?"},
                    {
                        "role": "assistant",
                        "content": "## Very long assistant answer\n" + ("track " * 800),
                    },
                ],
                turn_count=2,
            )

        monkeypatch.setattr(chat_routes, "load_suggestion_facts", fake_loader)
        app = _app()
        app.state.chat_services = SimpleNamespace(memory_store=store)
        response = TestClient(app).get("/api/chat/suggestions")
        assert response.status_code == 200
        assert len(store.hybrid_queries) == 1
        assert len(store.hybrid_queries[0]) <= 300
        assert store.hybrid_queries[0].startswith("what do I listen to most?")
        assert store.recall_queries == []

    def test_hindsight_failure_never_breaks_the_endpoint(self, monkeypatch) -> None:
        from types import SimpleNamespace

        class BrokenStore:
            async def recall_memories(self, session_id, query_text, top_k=5):
                raise RuntimeError("hindsight down")

        async def fake_loader(session_id=None):
            return _seeded_facts(last_message="You played Radiohead 12 times.")

        monkeypatch.setattr(chat_routes, "load_suggestion_facts", fake_loader)
        app = _app()
        app.state.chat_services = SimpleNamespace(memory_store=BrokenStore())
        response = TestClient(app).get("/api/chat/suggestions")
        assert response.status_code == 200
        assert response.json()["suggestions"]

    def test_insights_are_grounded_for_an_empty_dataset(self) -> None:
        insights = build_insights(SuggestionFacts())
        assert insights
        assert all(item["kind"] == "fallback" for item in insights)
        assert "played" not in " ".join(item["text"] for item in insights).split("—")[0]
