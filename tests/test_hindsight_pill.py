"""The Hindsight recall pill's contract (S4-B / roadmap A11).

Three things are asserted, each where it can actually fail:

* the client contract — ``window.HermesMemory.renderPill``/``renderPopover``,
  the payload keys, the honest no-render when there is nothing to show;
* the server side of it — ``used_memories()`` reports exactly the memories the
  injector handed the model, and reports nothing before a recall;
* the playback insight extractor — pure, one memory per session, and the model
  is only an opinion on top of it.

The JavaScript is checked statically on purpose: it is a browser file with no
build step, and the behaviour it encodes (a pill under a bubble) is Playwright's
job, not pytest's.
"""

import asyncio
import json
import re
from pathlib import Path


from spotify_ai.ai.memory import extractor
from spotify_ai.ai.memory import injector as injector_mod
from spotify_ai.ai.memory.injector import MemoryInjector

WEB = Path(__file__).resolve().parents[1] / "src" / "spotify_ai" / "web"
PILL_JS = WEB / "static" / "js" / "memory-pill.js"
PILL_HTML = WEB / "templates" / "partials" / "_memory_pill.html"
BASE = WEB / "templates" / "base.html"
MEMORY_JS = WEB / "static" / "js" / "memory.js"
MEMORY_CSS = WEB / "static" / "css" / "memory.css"


class TestTheClientContract:
    """The two functions the chat lane calls, and what they promise."""

    def test_the_pill_defines_the_two_functions_it_is_called_with(self) -> None:
        source = PILL_JS.read_text()
        assert "window.HermesMemory" in source
        assert "renderPill: renderPill" in source
        assert "renderPopover: renderPopover" in source

    def test_the_pill_is_loaded_on_every_page(self) -> None:
        base = BASE.read_text()
        assert "/static/js/memory-pill.js" in base
        assert "/static/css/memory.css" in base

    def test_a_second_include_cannot_install_twice(self) -> None:
        source = PILL_JS.read_text()
        assert 'typeof window.HermesMemory.renderPill === "function"' in source
        # The guard must come before the assignment, or it guards nothing.
        assert source.index('renderPill === "function"') < source.index(
            "renderPill: renderPill"
        )

    def test_nothing_renders_without_a_payload(self) -> None:
        source = PILL_JS.read_text()
        assert "function normalise(payload)" in source
        assert "if (!memories.length || count <= 0) return null;" in source
        # The empty case clears a stale pill rather than leaving "0 memories".
        assert "existing.remove()" in source

    def test_the_label_reads_the_contract_wording(self) -> None:
        source = PILL_JS.read_text()
        assert "Hindsight Active (" in source
        assert '"memory" : "memories"' in source

    def test_each_memory_is_truncated_to_one_hundred_and_sixty(self) -> None:
        source = PILL_JS.read_text()
        assert "var MAX_TEXT = 160;" in source
        assert source.count("truncate(memory.text, MAX_TEXT)") == 1

    def test_the_popover_carries_the_contract_testids_and_the_link(self) -> None:
        source = PILL_JS.read_text()
        assert '"data-testid", "hindsight-pill"' in source
        assert '"data-testid", "hindsight-popover"' in source
        assert "See all in /memory" in source
        assert 'all.href = "/memory"' in source

    def test_keyboard_behaviour_is_explicit(self) -> None:
        source = PILL_JS.read_text()
        assert "Escape" in source
        assert "aria-expanded" in source
        assert "anchor.focus({ preventScroll: true })" in source
        assert 'event.key === "Enter"' in source

    def test_the_popover_opens_above_when_near_the_fold(self) -> None:
        source = PILL_JS.read_text()
        assert "data-placement" in source
        assert 'above ? "above" : "below"' in source


class TestThePopoverPartial:
    """The partial is valid Jinja and carries the same node the script builds."""

    def test_it_renders_the_popover_skeleton(self) -> None:
        from jinja2 import Environment, FileSystemLoader, select_autoescape

        env = Environment(
            loader=FileSystemLoader(str(WEB / "templates")),
            autoescape=select_autoescape(["html"]),
        )
        html = env.get_template("partials/_memory_pill.html").render()
        assert 'data-testid="hindsight-popover"' in html
        assert 'id="hindsight-popover"' in html
        assert 'href="/memory"' in html
        assert "hidden" in html


class TestTheServerSideRecord:
    """``used_memories()`` is the record the pill has to be able to trust."""

    def teardown_method(self) -> None:
        injector_mod.reset_used()

    def test_nothing_is_used_before_a_recall(self) -> None:
        injector_mod.reset_used()
        assert injector_mod.used_memories() == []

    def test_note_used_keeps_the_display_shape(self) -> None:
        injector_mod.note_used(
            [
                {
                    "id": 7,
                    "memory_text": "User loves ambient",
                    "memory_type": "preference",
                    "confidence": 0.81234,
                }
            ]
        )
        assert injector_mod.used_memories() == [
            {
                "id": 7,
                "text": "User loves ambient",
                "category": "preference",
                "confidence": 0.8123,
            }
        ]

    def test_used_memories_is_a_copy(self) -> None:
        injector_mod.note_used(
            [{"id": 1, "memory_text": "x", "memory_type": "observation"}]
        )
        first = injector_mod.used_memories()
        first[0]["text"] = "tampered"
        assert injector_mod.used_memories()[0]["text"] == "x"

    def test_the_injector_records_what_it_actually_injected(self) -> None:
        from unittest.mock import AsyncMock, MagicMock

        store = MagicMock()
        store.recall_hybrid = AsyncMock(
            return_value=[
                {
                    "id": 2,
                    "memory_text": "User likes jazz",
                    "memory_type": "preference",
                },
                {
                    "id": 3,
                    "memory_text": "User skips ballads",
                    "memory_type": "observation",
                },
            ]
        )
        injector = MemoryInjector(memory_store=store)

        async def run():
            await injector.inject(
                "s1", "what do I like?", [{"role": "user", "content": "hi"}]
            )
            return injector_mod.used_memories()

        used = asyncio.run(run())
        assert [m["id"] for m in used] == [2, 3]
        assert used[0]["text"] == "User likes jazz"
        assert used[0]["category"] == "preference"
        assert set(used[0]) == {"id", "text", "category", "confidence"}

    def test_a_retired_memory_never_reaches_the_record(self) -> None:
        from unittest.mock import AsyncMock, MagicMock

        store = MagicMock()
        store.recall_hybrid = AsyncMock(
            return_value=[
                {"id": 2, "memory_text": "kept", "memory_type": "preference"},
                {"id": 9, "memory_text": "retired", "memory_type": "preference"},
            ]
        )
        injector = MemoryInjector(
            memory_store=store,
            retirement=AsyncMock(return_value={9: "2026-01-01T00:00:00"}),
        )

        async def run():
            await injector.inject("s1", "q", [{"role": "user", "content": "hi"}])
            return injector_mod.used_memories()

        used = asyncio.run(run())
        assert [m["id"] for m in used] == [2]

    def test_the_stream_reads_the_record_from_the_injector(self) -> None:
        """ai/routes.py asks the *instance*; both access paths must agree."""
        from unittest.mock import AsyncMock, MagicMock

        from spotify_ai.ai.routes import _used_memories

        store = MagicMock()
        store.recall_hybrid = AsyncMock(
            return_value=[
                {"id": 5, "memory_text": "User loves dub", "memory_type": "preference"}
            ]
        )
        injector = MemoryInjector(memory_store=store)

        async def run():
            await injector.inject("s1", "q", [{"role": "user", "content": "hi"}])
            return injector.used_memories(), await _used_memories(injector)

        direct, payload = asyncio.run(run())
        assert [m["id"] for m in direct] == [5]
        assert payload == {
            "count": 1,
            "memories": [
                {
                    "id": 5,
                    "text": "User loves dub",
                    "category": "preference",
                    "confidence": None,
                }
            ],
        }

    def test_a_turn_with_no_recall_clears_the_previous_turn(self) -> None:
        from unittest.mock import AsyncMock, MagicMock

        calls = {"n": 0}

        async def recall(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                return [{"id": 1, "memory_text": "first", "memory_type": "preference"}]
            return []

        store = MagicMock()
        store.recall_hybrid = recall
        store.recall_memories = AsyncMock(return_value=[])
        injector = MemoryInjector(memory_store=store)

        async def run():
            await injector.inject("s1", "a", [{"role": "user", "content": "one"}])
            first = injector_mod.used_memories()
            await injector.inject("s1", "b", [{"role": "user", "content": "two"}])
            return first, injector_mod.used_memories()

        first, second = asyncio.run(run())
        assert [m["id"] for m in first] == [1]
        assert second == []


def _plays(n: int, artist: str = "Beach House", genre: str = "dream pop") -> list[dict]:
    return [{"artist": artist, "name": f"track {i}", "genre": genre} for i in range(n)]


class TestPlaybackInsight:
    """One session, at most one memory, read from the plays themselves."""

    def test_a_dominant_artist_is_a_preference(self) -> None:
        memory = extractor.playback_memory(_plays(4))
        assert memory is not None
        assert memory["source"] == "playback"
        assert memory["type"] == "preference"
        assert "Beach House" in memory["content"]

    def test_at_most_one_memory_per_session(self) -> None:
        # Nine plays of one artist and a single genre both dominate; the artist
        # is the more specific claim, and only one statement is emitted.
        assert len(_plays(9)) == 9
        memory = extractor.playback_memory(_plays(9))
        assert memory is not None
        assert memory["content"].count("Beach House") == 1

    def test_two_plays_are_not_a_pattern(self) -> None:
        assert extractor.playback_memory(_plays(2)) is None

    def test_a_varied_session_says_nothing(self) -> None:
        varied = [
            {"artist": "A", "genre": "ambient"},
            {"artist": "B", "genre": "jazz"},
            {"artist": "C", "genre": "techno"},
            {"artist": "D", "genre": "folk"},
        ]
        assert extractor.playback_memory(varied) is None

    def test_an_empty_session_says_nothing(self) -> None:
        assert extractor.playback_memory([]) is None

    def test_a_dominant_genre_is_a_behavioural_pattern(self) -> None:
        plays = [
            {"artist": "A", "genre": "ambient"},
            {"artist": "B", "genre": "ambient"},
            {"artist": "C", "genre": "ambient"},
            {"artist": "D", "genre": "jazz"},
        ]
        memory = extractor.playback_memory(plays)
        assert memory is not None
        assert memory["type"] == "behavioral_pattern"
        assert "ambient" in memory["content"]

    def test_artist_names_are_counted_case_insensitively(self) -> None:
        plays = [
            {"artist": "Radiohead"},
            {"artist": "radiohead"},
            {"artist": "RADIOHEAD"},
        ]
        memory = extractor.playback_memory(plays)
        assert memory is not None
        assert memory["content"].startswith("Listened to Radiohead")

    def test_the_pure_path_needs_no_client(self) -> None:
        """``use_llm=False`` must not touch the model at all."""

        class Exploding:
            async def invoke(self, *args, **kwargs):  # pragma: no cover - must not run
                raise AssertionError("the pure path called the model")

        extractor_ = extractor.MemoryExtractor(llm=Exploding(), memory_store=object())

        async def run():
            return await extractor_.extract_playback_session(
                "s1", _plays(4), use_llm=False
            )

        assert len(asyncio.run(run())) == 1


class TestPlaybackLLMPath:
    """The model is a second opinion behind the existing client, not a need."""

    def test_a_valid_model_answer_is_used(self) -> None:
        class Fake:
            async def invoke(self, system, messages, **kwargs):
                assert "session" in system.lower()
                return json.dumps(
                    {
                        "type": "preference",
                        "content": "User is deep in a Beach House phase",
                    }
                )

        memory = asyncio.run(extractor.extract_playback_insight(Fake(), _plays(4)))
        assert memory is not None
        assert memory["content"] == "User is deep in a Beach House phase"
        assert memory["source"] == "playback"

    def test_an_unusable_answer_falls_back_to_the_plays(self) -> None:
        class Fake:
            async def invoke(self, *args, **kwargs):
                return "not json"

        memory = asyncio.run(extractor.extract_playback_insight(Fake(), _plays(4)))
        assert memory is not None
        assert "Beach House" in memory["content"]

    def test_a_failing_client_falls_back_to_the_plays(self) -> None:
        class Fake:
            async def invoke(self, *args, **kwargs):
                raise RuntimeError("upstream down")

        memory = asyncio.run(extractor.extract_playback_insight(Fake(), _plays(4)))
        assert memory is not None
        assert memory["source"] == "playback"

    def test_an_overlong_sentence_is_not_a_memory(self) -> None:
        class Fake:
            async def invoke(self, *args, **kwargs):
                return json.dumps({"type": "preference", "content": "x" * 500})

        memory = asyncio.run(extractor.extract_playback_insight(Fake(), _plays(4)))
        # Discarded rather than trimmed into a claim the model did not make.
        assert memory is not None and memory["content"] != "x" * 500

    def test_an_unknown_type_is_refused(self) -> None:
        assert (
            extractor.parse_playback_insight(
                json.dumps({"type": "vibe", "content": "something"})
            )
            is None
        )


class TestTheHindsightCardShell:
    """The page's rings and drawer are in the files that own them."""

    def test_the_rings_reuse_the_arc_mechanic(self) -> None:
        js = MEMORY_JS.read_text()
        assert "var RING_R = 28;" in js
        assert "function ring(value)" in js
        assert "function halfRing(value)" in js
        assert "hindsight-ring" in js

    def test_the_css_draws_with_a_dash_array_and_respects_reduced_motion(self) -> None:
        css = MEMORY_CSS.read_text()
        assert "stroke-dasharray: var(--dash-shell, 0)" in css
        assert "@keyframes mem-ring-draw" in css
        reduced = css[css.index("@media (prefers-reduced-motion: reduce)") :]
        assert ".mem-ring-arc" in reduced

    def test_the_page_keeps_its_pager_contract(self) -> None:
        html = (WEB / "templates" / "memory.html").read_text()
        for marker in (
            'id="memory-list"',
            'id="memory-count"',
            'id="btn-prev"',
            'id="btn-next"',
            'id="page-label"',
            "async function deleteMemory(id)",
            "async function saveMemory(id)",
        ):
            assert marker in html, marker

    def test_the_drawer_wires_every_existing_endpoint(self) -> None:
        html = (WEB / "templates" / "memory.html").read_text()
        assert "fetch('/api/memory/' + id + '/' + action, { method: 'POST' })" in html
        assert "retireMemory(id)" in html
        assert "restoreMemory(id)" in html
        assert "method: 'PATCH'" in html
        assert "method: 'DELETE'" in html
        assert 'aria-live="polite"' in html


def test_no_placeholder_comment_is_left_in_the_pill() -> None:
    source = PILL_JS.read_text()
    assert "placeholder" not in source.lower()
    assert not re.search(r"TODO|FIXME", source)
