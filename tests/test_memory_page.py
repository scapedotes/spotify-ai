"""The memory browser and the learning journal — one page, two filters (F-11).

What is asserted here is the acceptance, not the implementation:

* the page states the total and the last write time;
* the journal renders a dated entry per night whose paragraph cites its evidence;
* the two filters (per-type, per-day) each work, and the job audit trail is
  **linked** rather than restated;
* every owner-facing field is editable, and retiring an entry — through the route
  the phone calls — takes it out of recall, restoring it puts it back.

The page and the write routes are exercised against the live database, because
the thing being proved is that a *stored row* changes; a fake would only prove
the fake.  Each live test creates its own row and deletes it again.

Anything read from the store is read twice — before and after the page is
fetched — and asserted as a range, because other work shares this database and a
row written by somebody else in between must not read as a defect here.
"""

import asyncio
import json
import re
from collections.abc import Iterator
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select

from spotify_ai.api.ui_routes import (
    MemoryUpdate,
    retire_memory,
    restore_memory,
    update_memory,
)
from spotify_ai.db.models import ConversationMemory
from spotify_ai.db.session import get_db

#: A session id no other test's rows can share, so cleanup is exact.
_TEST_SESSION = "f-11-page-test"

#: ``<strong>52</strong> memories stored`` and ``last write 2026-09-28 03:40 UTC``.
_TOTAL_RE = re.compile(r"<strong>(\d+)</strong> memor(?:y|ies) stored")
_LAST_WRITE_RE = re.compile(r"last write\s+(\d{4}-\d{2}-\d{2} \d{2}:\d{2})\s+UTC")

#: The stylesheet that sizes the inline editor.  It is one of B-1's two token
#: files, which is why the page states no spacing of its own.
_COMPONENTS_CSS = (
    Path(__file__).resolve().parent.parent
    / "src"
    / "spotify_ai"
    / "web"
    / "static"
    / "css"
    / "components.css"
)


def _app(*, db_available: bool) -> FastAPI:
    """A minimal app carrying only the page routes, over the real session."""
    from spotify_ai.web.pages import router as pages_router

    async def _override() -> Any:
        async with _live_session() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app = FastAPI()
    app.include_router(pages_router)
    app.state.db_available = db_available
    app.dependency_overrides[get_db] = _override
    return app


@pytest.fixture()
def client() -> Iterator[TestClient]:
    with TestClient(_app(db_available=True), raise_server_exceptions=False) as c:
        yield c


@pytest.fixture()
def offline_client() -> Iterator[TestClient]:
    with TestClient(_app(db_available=False), raise_server_exceptions=False) as c:
        yield c


@asynccontextmanager
async def _live_session() -> Any:
    """A throwaway, pool-free session bound to the caller's event loop.

    An async engine is bound to the loop that opened it, and every ``asyncio.run``
    here — and every ``TestClient`` portal — is a new loop, so a pooled connection
    from the previous one surfaces as "attached to a different loop".  This is the
    pattern the neighbouring live suites use (see ``tests/test_tempo_breakdown.py``).
    """
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.pool import NullPool

    from spotify_ai.db.session import async_engine

    engine = create_async_engine(async_engine.url, poolclass=NullPool)
    try:
        async with AsyncSession(engine) as session:
            yield session
    finally:
        await engine.dispose()


def _run(coro_fn: Any) -> Any:
    """Run *coro_fn* on a fresh loop and a fresh engine, committing the result."""

    async def _main() -> Any:
        async with _live_session() as session:
            try:
                result = await coro_fn(session)
                await session.commit()
                return result
            except Exception:
                await session.rollback()
                raise

    return asyncio.run(_main())


def _facts() -> tuple[int, datetime | None]:
    """The store's own answers, read straight from ``conversation_memory``."""

    async def _main(session: Any) -> tuple[int, datetime | None]:
        total = (
            await session.execute(select(func.count()).select_from(ConversationMemory))
        ).scalar()
        newest = (
            await session.execute(select(func.max(ConversationMemory.created_at)))
        ).scalar()
        return int(total or 0), newest

    return _run(_main)


@pytest.fixture()
def memory_row() -> Iterator[int]:
    """A stored memory this test owns, removed whatever the test does."""

    async def _create(session: Any) -> int:
        row = ConversationMemory(
            session_id=_TEST_SESSION,
            memory_type="observation",
            memory_text="F-11 fixture — the app watched a lot of drums",
            sentiment_score=0.4,
            mood_tag="neutral",
        )
        session.add(row)
        await session.flush()
        return int(row.id)

    memory_id = _run(_create)
    try:
        yield memory_id
    finally:

        async def _cleanup(session: Any) -> None:
            from spotify_ai.ai.memory import lifecycle

            await lifecycle.set_retired(session, memory_id, False)
            await session.execute(
                delete(ConversationMemory).where(ConversationMemory.id == memory_id)
            )

        _run(_cleanup)


# ---------------------------------------------------------------------------
# The page
# ---------------------------------------------------------------------------


class TestMemoryPageRenders:
    """The two filters are one destination, and the page says what it holds."""

    def test_offline_renders_the_degraded_state_rather_than_a_500(
        self, offline_client: TestClient
    ) -> None:
        resp = offline_client.get("/memory")
        assert resp.status_code == 200
        assert "Database unavailable" in resp.text
        assert "counts unavailable" in resp.text

    @pytest.mark.live
    def test_states_the_total_and_the_last_write_time(self, client: TestClient) -> None:
        before_total, before_newest = _facts()
        html = client.get("/memory").text
        after_total, after_newest = _facts()

        match = _TOTAL_RE.search(html)
        assert match is not None, "the page does not state the total"
        assert before_total <= int(match.group(1)) <= after_total

        stamp = _LAST_WRITE_RE.search(html)
        assert stamp is not None, "the page does not state the last write time"
        assert before_newest is not None and after_newest is not None
        assert before_newest.strftime("%Y-%m-%d %H:%M") <= stamp.group(1)
        assert stamp.group(1) <= after_newest.strftime("%Y-%m-%d %H:%M")

    @pytest.mark.live
    def test_the_two_filters_are_tabs_on_one_page(self, client: TestClient) -> None:
        html = client.get("/memory").text
        assert 'id="view-tab-memories"' in html
        assert 'id="view-tab-journal"' in html
        assert "?view=journal" in html
        # The memories half is the one that loads its list from the API.
        assert 'id="memory-list"' in html

    @pytest.mark.live
    def test_the_type_filter_is_in_the_url(self, client: TestClient) -> None:
        html = client.get("/memory", params={"memory_type": "observation"}).text
        assert 'id="tab-observation"' in html
        # The marked tab is the requested one, and the script carries the filter.
        assert 'class="period-btn active" id="tab-observation"' in html
        assert 'let _type = "observation";' in html


class TestJournalView:
    """One dated entry per night, each paragraph citing its evidence."""

    @pytest.mark.live
    def test_a_dated_entry_per_night_with_cited_numbers(
        self, client: TestClient
    ) -> None:
        html = client.get("/memory", params={"view": "journal", "days": 7}).text
        # Seven nights, seven narratives: every night is its own entry.
        assert html.count('class="ui-journal-narrative"') == 7
        # Every narrative names the tables it counted from.
        assert "taste_profiles.version" in html
        assert "conversation_memory.created_at" in html
        assert "listening_history" in html
        # The day filter offers one link per night.
        assert html.count('id="jday-') == 7

    @pytest.mark.live
    def test_the_day_filter_marks_the_selected_night(self, client: TestClient) -> None:
        async def _watermark(session: Any) -> Any:
            from sqlalchemy import text

            return (
                await session.execute(text("SELECT max(day) FROM daily_listening"))
            ).scalar_one_or_none()

        day = _run(_watermark)
        assert day is not None
        html = client.get(
            "/memory", params={"view": "journal", "days": 7, "day": day.isoformat()}
        ).text
        assert f'id="night-{day.isoformat()}"' in html
        assert f'id="jday-{day.isoformat()}"' in html
        assert 'aria-current="true"' in html

    @pytest.mark.live
    def test_a_night_outside_the_window_is_said_aloud(self, client: TestClient) -> None:
        html = client.get(
            "/memory", params={"view": "journal", "days": 3, "day": "2020-01-01"}
        ).text
        assert "2020-01-01" in html
        assert "outside the last 3 nights" in html

    @pytest.mark.live
    def test_the_job_history_is_linked_not_restated(self, client: TestClient) -> None:
        html = client.get("/memory", params={"view": "journal"}).text
        # G-6 landed the surface F-11's journal was written to link: the jobs
        # page, not the JSON trail behind it.  The assertion names the link, not
        # just the path — the sidebar links /jobs on every page too.
        assert '<a href="/jobs"><code>learning_runs</code>' in html
        assert "linked rather than repeated" in html
        # G-6's trail is named and reached, never re-rendered here.
        assert "learning_runs" in html
        assert "items_processed" not in html


# ---------------------------------------------------------------------------
# Editing and retiring — through the routes the phone calls
# ---------------------------------------------------------------------------


class TestEditingAndRetiring:
    """The acceptance's two write-side requirements, end to end."""

    @pytest.mark.live
    def test_every_owner_facing_field_can_be_edited(self, memory_row: int) -> None:
        async def _edit(session: Any) -> Any:
            return await update_memory(
                memory_row,
                MemoryUpdate(
                    content="edited on a phone",
                    category="preference",
                    sentiment_score=0.9,
                    mood_tag="excited",
                ),
                db=session,
            )

        item = _run(_edit)
        assert item.content == "edited on a phone"
        assert item.category == "preference"
        assert item.sentiment_score == pytest.approx(0.9)
        assert item.mood_tag == "excited"

        async def _read_back(session: Any) -> tuple[str, str, str | None]:
            # Scalars, not the ORM object: it would be expired by the commit and
            # reading a field off it afterwards is a lazy refresh with no session.
            row = (
                await session.execute(
                    select(
                        ConversationMemory.memory_text,
                        ConversationMemory.memory_type,
                        ConversationMemory.mood_tag,
                    ).where(ConversationMemory.id == memory_row)
                )
            ).one()
            return row[0], row[1], row[2]

        text, category, mood = _run(_read_back)
        assert text == "edited on a phone"
        assert category == "preference"
        assert mood == "excited"

    @pytest.mark.live
    def test_a_partial_edit_does_not_blank_the_fields_it_omits(
        self, memory_row: int
    ) -> None:
        async def _edit(session: Any) -> Any:
            return await update_memory(
                memory_row, MemoryUpdate(content="only the text changed"), db=session
            )

        item = _run(_edit)
        assert item.content == "only the text changed"
        # The fixture's sentiment and mood survive a text-only save.
        assert item.sentiment_score == pytest.approx(0.4)
        assert item.mood_tag == "neutral"

    @pytest.mark.live
    def test_retiring_stops_the_memory_being_recalled(self, memory_row: int) -> None:
        """The whole point: retire through the route the phone calls, and the memory
        is gone from the context the injector would hand the model — the same
        session, so what is asserted is the stored flag, not a fixture's opinion.
        """

        async def _main(session: Any) -> tuple[str, str, str]:
            from spotify_ai.ai.memory.injector import MemoryInjector
            from spotify_ai.ai.memory.lifecycle import read_retired

            text = (
                await session.execute(
                    select(ConversationMemory.memory_text).where(
                        ConversationMemory.id == memory_row
                    )
                )
            ).scalar_one()
            recalled = {
                "id": memory_row,
                "memory_type": "observation",
                "memory_text": text,
            }

            class _Store:
                """A store that always offers the row, so the filter is what decides."""

                async def recall_memories(self, **_: Any) -> list[dict[str, Any]]:
                    return [recalled]

                async def recall_all(self, **_: Any) -> list[dict[str, Any]]:
                    return [recalled]

            async def _reader() -> dict[int, str]:
                return await read_retired(session)

            injector = MemoryInjector(memory_store=_Store(), retirement=_reader)

            async def _context() -> str:
                return json.dumps(
                    await injector.inject(
                        _TEST_SESSION,
                        "what do you remember?",
                        [{"role": "user", "content": "hi"}],
                    )
                )

            before = await _context()
            await retire_memory(memory_row, db=session)
            await session.commit()
            retired = await _context()
            await restore_memory(memory_row, db=session)
            await session.commit()
            return before, retired, await _context()

        before, retired, restored = _run(_main)
        assert "F-11 fixture" in before
        assert "F-11 fixture" not in retired
        assert "F-11 fixture" in restored

    @pytest.mark.live
    def test_the_listing_marks_a_retired_memory(self, memory_row: int) -> None:
        """The browser can see what is retired, which is what makes Restore usable."""

        async def _list_after_retire(session: Any) -> Any:
            from spotify_ai.api.ui_routes import list_memories

            await retire_memory(memory_row, db=session)
            return await list_memories(
                db=session,
                limit=200,
                offset=0,
                search="F-11 fixture",
                memory_type=None,
            )

        page = _run(_list_after_retire)
        rows = {row.id: row for row in page.memories}
        assert memory_row in rows
        assert rows[memory_row].retired is True
        assert rows[memory_row].retired_at is not None
        assert page.retired >= 1


class TestTheControlsThePhoneTaps:
    """Every owner-facing field has a control, and the controls are full-width.

    This is the markup a browser gets: the browser-side suite that proves the taps
    work end to end is ``tests/e2e/test_memory_page_playwright.py``, which needs a
    running server and is not part of the offline suite (see its module docstring).
    """

    @pytest.mark.live
    def test_every_field_has_a_control_on_the_page(self, client: TestClient) -> None:
        html = client.get("/memory").text

        for field in ("content", "category", "sentiment", "mood"):
            assert f"mem-{field}-" in html, field

        # The three writes the phone performs, and the one it already had.
        assert "saveMemory(" in html
        assert "retireMemory(" in html
        assert "restoreMemory(" in html
        assert "deleteMemory(" in html

    def test_the_editor_is_sized_for_a_thumb_by_the_stylesheet(self) -> None:
        """The full-width rule is a class, not an inline style (B-1's ratchet).

        The page template states no spacing of its own — B-1 counts a literal in a
        page as restyling debt — so what makes the form usable with a thumb is a
        rule in the token file, and that is what this asserts.
        """
        css = _COMPONENTS_CSS.read_text()
        marker = ".ui-memory-editor textarea,"
        assert marker in css
        editor_rules = css[css.index(marker) :]
        assert "width: 100%" in editor_rules
        assert "box-sizing: border-box" in editor_rules
