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
import uuid
from collections.abc import Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, text

from spotify_ai.ai.memory.provenance import (
    MemoryProvenance,
    MemorySource,
    insert_provenance,
)
from spotify_ai.api.ui_routes import (
    MemoryUpdate,
    _period_cutoff,
    list_memories,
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


# ---------------------------------------------------------------------------
# F-10 clause 3 — the date and confidence filters
# ---------------------------------------------------------------------------

#: Everything this file's F-10 tests create carries this marker in its text, so the
#: listing can be scoped to exactly those rows with ``search`` and the assertions
#: do not depend on what else the live database holds.
_F10_MARKER = "f10-filter-fixture"


class TestTheDateWindow:
    """``_period_cutoff`` is the whole date rule: named windows, one arithmetic."""

    def test_all_time_is_no_cutoff(self) -> None:
        now = datetime(2026, 9, 29, 12, 0, tzinfo=UTC)
        assert _period_cutoff(None, now=now) is None
        assert _period_cutoff("all", now=now) is None

    def test_a_named_window_subtracts_exactly_its_length(self) -> None:
        now = datetime(2026, 9, 29, 12, 0, tzinfo=UTC)
        assert _period_cutoff("7d", now=now) == now - timedelta(days=7)
        assert _period_cutoff("365d", now=now) == now - timedelta(days=365)

    def test_an_unknown_window_is_refused_rather_than_ignored(self) -> None:
        # A filter that silently widens to everything is indistinguishable from a
        # broken one, and people reach this endpoint by editing a URL.
        now = datetime(2026, 9, 29, 12, 0, tzinfo=UTC)
        with pytest.raises(HTTPException) as refused:
            _period_cutoff("last-tuesday", now=now)
        assert refused.value.status_code == 400
        assert "last-tuesday" in refused.value.detail


@pytest.fixture()
def f10_rows() -> Iterator[tuple[str, dict[str, int]]]:
    """Three owned memories: recent+trusted, old+untrusted, recent+no provenance.

    Created with F-9 provenance rows (except the third, deliberately bare) and
    removed whatever the test does, including their ``app_feedback`` rows.
    """
    marker = f"{_F10_MARKER}-{uuid.uuid4().hex[:8]}"
    created: dict[str, int] = {}

    async def _create(session: Any) -> dict[str, int]:
        now = datetime.now(UTC)
        rows = {
            "trusted": ConversationMemory(
                session_id=_TEST_SESSION,
                memory_type="preference",
                memory_text=f"{marker} recent and trusted",
                created_at=now,
            ),
            "old": ConversationMemory(
                session_id=_TEST_SESSION,
                memory_type="preference",
                memory_text=f"{marker} old and untrusted",
                created_at=now - timedelta(days=40),
            ),
            "bare": ConversationMemory(
                session_id=_TEST_SESSION,
                memory_type="preference",
                memory_text=f"{marker} recent with no provenance",
                created_at=now,
            ),
        }
        session.add_all(list(rows.values()))
        await session.flush()
        for name, confidence in (("trusted", 0.95), ("old", 0.3)):
            await insert_provenance(
                session,
                memory_id=int(rows[name].id),
                memory_type="preference",
                session_id=_TEST_SESSION,
                provenance=MemoryProvenance(
                    source=MemorySource.CHAT,
                    observed_at=now,
                    confidence=confidence,
                    rule="test.f10.filters",
                ),
            )
        return {name: int(row.id) for name, row in rows.items()}

    created = _run(_create)
    try:
        yield marker, created
    finally:

        async def _cleanup(session: Any) -> None:
            ids = list(created.values())
            await session.execute(
                text(
                    "DELETE FROM app_feedback "
                    "WHERE signal = 'remember' "
                    "AND context->>'memory_id' = ANY(:ids)"
                ),
                {"ids": [str(i) for i in ids]},
            )
            await session.execute(
                delete(ConversationMemory).where(ConversationMemory.id.in_(ids))
            )

        _run(_cleanup)


def _list(
    marker: str,
    *,
    period: str | None = None,
    min_confidence: float | None = None,
) -> Any:
    """``list_memories`` scoped to the fixture's own rows, on a fresh session."""

    async def _main(session: Any) -> Any:
        return await list_memories(
            db=session,
            limit=50,
            offset=0,
            search=marker,
            memory_type=None,
            period=period,
            min_confidence=min_confidence,
        )

    return _run(_main)


class TestTheListingFilters:
    """The acceptance's "filter by type/date/confidence", on live rows."""

    def test_without_a_filter_all_three_are_listed(
        self, f10_rows: tuple[str, dict[str, int]]
    ) -> None:
        marker, rows = f10_rows
        listing = _list(marker)
        assert {m.id for m in listing.memories} == set(rows.values())
        assert listing.total == 3

    def test_the_date_filter_drops_the_older_memory(
        self, f10_rows: tuple[str, dict[str, int]]
    ) -> None:
        marker, rows = f10_rows
        listing = _list(marker, period="7d")
        assert rows["old"] not in {m.id for m in listing.memories}
        assert rows["trusted"] in {m.id for m in listing.memories}
        # The count is the filtered count, not the store's: the number beside the
        # list must describe the list.
        assert listing.total == 2

    def test_a_wider_window_keeps_both_ages(
        self, f10_rows: tuple[str, dict[str, int]]
    ) -> None:
        marker, rows = f10_rows
        listing = _list(marker, period="365d")
        assert {m.id for m in listing.memories} == set(rows.values())

    def test_the_confidence_filter_drops_the_untrusted_memory(
        self, f10_rows: tuple[str, dict[str, int]]
    ) -> None:
        marker, rows = f10_rows
        listing = _list(marker, min_confidence=0.9)
        ids = {m.id for m in listing.memories}
        assert rows["trusted"] in ids
        assert rows["old"] not in ids
        assert listing.total == 1

    def test_a_low_threshold_keeps_the_untrusted_memory(
        self, f10_rows: tuple[str, dict[str, int]]
    ) -> None:
        marker, rows = f10_rows
        listing = _list(marker, min_confidence=0.2)
        ids = {m.id for m in listing.memories}
        assert rows["trusted"] in ids
        assert rows["old"] in ids

    def test_unknown_confidence_is_not_trust(self, f10_rows) -> None:
        """A row with no provenance does not pass a threshold, even 0.0.

        The filter asks "show me the ones I can trust"; a missing confidence is the
        absence of a judgement, and the row says so itself with ``confidence: null``
        rather than being counted as confident by default.
        """
        marker, rows = f10_rows
        listing = _list(marker, min_confidence=0.0)
        ids = {m.id for m in listing.memories}
        assert rows["bare"] not in ids
        assert rows["trusted"] in ids

    def test_the_listing_reports_each_memory_s_confidence(
        self, f10_rows: tuple[str, dict[str, int]]
    ) -> None:
        marker, rows = f10_rows
        by_id = {m.id: m for m in _list(marker).memories}
        assert by_id[rows["trusted"]].confidence == pytest.approx(0.95)
        assert by_id[rows["bare"]].confidence is None

    def test_the_page_offers_both_filters_and_keeps_the_others_in_its_links(
        self, client: TestClient
    ) -> None:
        html = client.get(
            "/memory",
            params={"view": "memories", "memory_type": "observation", "period": "7d"},
        ).text
        # The two new filters are reachable controls, not just API parameters.
        assert 'id="period-7d"' in html
        assert 'id="period-all"' in html
        assert 'id="confidence-0.7"' in html
        # And a link for one filter must not drop the others.
        assert "memory_type=observation" in html
        assert "period=7d" in html

    def test_an_unknown_window_is_refused_by_the_api(self) -> None:
        """The listing refuses an unknown window instead of widening to everything.

        Asserted on the route itself rather than through the page's test app, which
        mounts only the page router: this is a hand-edited URL reaching the API, and
        a filter that quietly showed *everything* would be indistinguishable from a
        working one.
        """

        async def _main(session: Any) -> Any:
            return await list_memories(
                db=session,
                limit=50,
                offset=0,
                search=None,
                memory_type=None,
                period="last-tuesday",
                min_confidence=None,
            )

        with pytest.raises(HTTPException) as refused:
            _run(_main)
        assert refused.value.status_code == 400
        assert "last-tuesday" in refused.value.detail


# ---------------------------------------------------------------------------
# Lane S3 — the read-only card feed
# ---------------------------------------------------------------------------

#: Everything between the page's own <script> blocks: the cards, the ⋯ menu and
#: the editor are assembled in the browser from the API's rows, so the server's
#: own markup proves no form control is in the page on load.
_SCRIPT_RE = re.compile(r"<script\b.*?</script>", re.IGNORECASE | re.DOTALL)

#: The concatenation bug this lane kills — a sentiment such as ``0.50`` reading
#: as ``0.502026-11-09 23:57:28`` because the row's two spans were joined with
#: no separator and the date was a raw ``datetime``.
_GLUED_STAMP_RE = re.compile(r"\d\.\d{2}20\d{2}-\d{2}-\d{2}")


class TestTheReadOnlyCardFeed:
    """The memory cards are read-only markup; the editor exists on demand only.

    Unlike the journal, the feed is client-rendered, so what this asserts about
    the *server's* HTML is the absence of everything that used to always show:
    a textarea, a sentiment input, and five stacked buttons per row.
    """

    @pytest.mark.live
    def test_no_form_control_or_editor_ships_in_the_markup(
        self, client: TestClient
    ) -> None:
        html = client.get("/memory").text
        markup = _SCRIPT_RE.sub("", html)

        # The page shell's own composer/controls stay; what must be absent is
        # everything the memory editor used to render per row.
        assert "ui-memory-editor" not in markup
        assert "mem-menu-btn" not in markup
        assert "mem-content-" not in markup
        assert "mem-sentiment-" not in markup
        assert ">Save<" not in markup
        assert ">Retire<" not in markup
        # The bare "Sentiment (0-1)" label outside an editor is gone with them.
        assert "Sentiment (0" not in markup

    @pytest.mark.live
    def test_no_sentiment_fuses_with_a_date(self, client: TestClient) -> None:
        html = client.get("/memory").text
        glued = _GLUED_STAMP_RE.search(html)
        assert glued is None, glued.group() if glued else ""

    def test_the_pills_the_pager_and_the_states_are_on_the_page(
        self, client: TestClient
    ) -> None:
        html = client.get("/memory").text

        # The five type pills, including the retired view and its badge count.
        for pill in (
            "tab-any",
            "tab-behavioral_pattern",
            "tab-observation",
            "tab-preference",
            "tab-retired",
        ):
            assert f'id="{pill}"' in html, pill
        assert "Observations" in html
        assert "Preferences" in html

        # The pager and the states the script fills.  The three states render
        # from data, so the page ships their containers, not their copies.
        assert 'id="memory-search"' in html
        assert 'id="memory-list"' in html
        assert 'id="btn-prev"' in html
        assert 'id="btn-next"' in html
        assert 'id="page-label"' in html

    def test_the_page_loads_its_card_feed_script(self, client: TestClient) -> None:
        html = client.get("/memory").text
        assert '<script src="/static/js/memory.js"></script>' in html
