"""F-4 · the lyrics cache, against a real table in a rolled-back transaction.

The roadmap's clause is *"cached in our own table"* and *"the cache records
``provider`` and ``fetched_at``"*, and both are asserted here against the real
PostgreSQL schema — a claim about a cache that has only ever been a MagicMock is
not a claim about storage:

* a fetched lyric is written and read back **with its provider and its
  ``fetched_at``**, and with the text the provider sent;
* an answer that is *not* a lyric — ``not_found``, ``rate_limited`` (with its
  ``Retry-After``), ``error`` — is stored too, and stays distinguishable from
  the three other answers, because "LRCLIB has no lyric" must not be confused
  with "we were not allowed to ask";
* a re-fetch replaces the row rather than appending a revision (one fact per
  track);
* a translation is stored line for line and is dropped with its lyric.

The DDL is the **ORM's own** tables, built in a throw-away schema inside one
transaction that is rolled back at teardown: neither a row nor the schema
persists, and migration 017 is never applied here (``017_lyrics_cache.sql`` and
the model are held together by the check-constraint vocabulary test in
``tests/test_lyrics_lrclib.py``).
"""

import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.db import lyrics_cache
from spotify_ai.db.models import (
    LYRICS_SCHEMA,
    Album,
    Artist,
    Track,
    TrackLyrics,
    TrackLyricsTranslation,
)
from spotify_ai.db.session import get_db
from spotify_ai.lyrics.lrclib import LrclibClient, LrclibLookup, LyricPayload
from spotify_ai.lyrics.pane import build_pane
from spotify_ai.lyrics.service import LyricsPaneService
from spotify_ai.web.lyrics_routes import get_pane_service
from spotify_ai.web.lyrics_routes import router as lyrics_router
from tests.conftest import run_live

TRACK_ID = 11213

PLAIN = "Is this the real life?\nIs this just fantasy?\n"
SYNCED = "[00:12.00] Is this the real life?\n[00:17.12] Is this just fantasy?\n"


def _found(**overrides: Any) -> LyricPayload:
    values: dict[str, Any] = {
        "status": "found",
        "provider_id": "3396226",
        "match_kind": "exact",
        # Stripped, as the client's own parsing leaves a provider payload.
        "plain_lyrics": PLAIN.strip(),
        "synced_lyrics": SYNCED.strip(),
    }
    values.update(overrides)
    return LyricPayload(**values)


@pytest.fixture
def lyrics_tables(live_engine: Any) -> Any:
    """A scratch schema with the real ORM lyric tables, rolled back after use."""
    state: dict[str, Any] = {}

    async def setup() -> None:
        conn = await live_engine.connect()
        transaction = await conn.begin()
        schema = f"lyrics_scratch_{uuid.uuid4().hex[:8]}"
        state.update(conn=conn, transaction=transaction, schema=schema)
        await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        await conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
        # The lyric table's foreign key points at ``tracks``, so the catalogue's
        # own tables it needs are the ORM's, not hand-rolled.
        for table in (Artist.__table__, Album.__table__, Track.__table__):
            await conn.run_sync(table.create)
        await conn.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{LYRICS_SCHEMA}"'))
        # ``checkfirst`` keeps this honest either way: on a database where
        # migration 017 has already run the tables are the migrated ones (the
        # migration and the model are held together by the shared status/
        # match-kind vocabulary asserted in ``tests/test_lyrics_lrclib.py``),
        # and on one where it has not, the model's own DDL builds them.
        await conn.run_sync(TrackLyrics.__table__.create, checkfirst=True)
        await conn.run_sync(TrackLyricsTranslation.__table__.create, checkfirst=True)

        await conn.execute(
            text(
                "INSERT INTO artists (id, spotify_uri, name, genres)"
                " VALUES (1, 'spotify:artist:1', 'Queen', '[]'::json)"
            )
        )
        await conn.execute(
            text(
                "INSERT INTO tracks (id, spotify_uri, name, artist_id, duration_ms)"
                " VALUES (:id, 'spotify:track:11213', 'Bohemian Rhapsody', 1, 354000)"
            ),
            {"id": TRACK_ID},
        )

    run_live(setup())

    async def use_async(call: Any) -> Any:
        session = AsyncSession(bind=state["conn"], expire_on_commit=False)
        try:
            return await call(session)
        finally:
            await session.close()

    def use(call: Any) -> Any:
        """Run ``call(session)`` on the scratch connection's own loop."""
        return run_live(use_async(call))

    yield use

    async def teardown() -> None:
        await state["transaction"].rollback()
        await state["conn"].close()

    run_live(teardown())


class TestTheCacheRecordsProviderAndFetchedAt:
    """The acceptance clause, against the real table."""

    def test_a_fetched_lyric_is_stored_with_its_provider_and_its_time(
        self, lyrics_tables: Any
    ) -> None:
        async def check(session: AsyncSession) -> Any:
            await lyrics_cache.write_lyrics(session, TRACK_ID, _found())
            return await lyrics_cache.read_lyrics(session, TRACK_ID)

        record = lyrics_tables(check)

        assert record is not None
        assert record.provider == "lrclib"
        assert record.fetched_at is not None
        assert record.fetched_at.tzinfo is not None, "timestamptz, not a naive time"
        assert abs((datetime.now(UTC) - record.fetched_at).total_seconds()) < 300
        assert record.provider_id == "3396226"
        assert record.match_kind == "exact"
        assert record.plain_lyrics == PLAIN.strip()
        assert record.synced_lyrics == SYNCED.strip()
        assert record.has_synced
        assert record.fetch_status == "found"

    def test_a_missing_row_is_none_and_not_an_empty_lyric(
        self, lyrics_tables: Any
    ) -> None:
        """ "Never asked" and "asked and it has none" are different answers."""
        assert (
            lyrics_tables(lambda session: lyrics_cache.read_lyrics(session, 999))
            is None
        )

    def test_a_not_found_answer_is_cached_under_its_own_status(
        self, lyrics_tables: Any
    ) -> None:
        async def check(session: AsyncSession) -> Any:
            await lyrics_cache.write_lyrics(
                session,
                TRACK_ID,
                LyricPayload(
                    status="not_found", match_kind="search", detail="HTTP 404"
                ),
            )
            return await lyrics_cache.read_lyrics(session, TRACK_ID)

        record = lyrics_tables(check)

        assert record is not None
        assert record.fetch_status == "not_found"
        assert record.provider == "lrclib"
        assert record.plain_lyrics is None
        assert record.detail == "HTTP 404"
        # The pane renders the provider's absence, not an error.
        pane = build_pane(TRACK_ID, "synced", record)
        assert pane.empty and pane.status == "not_found"

    def test_a_rate_limited_answer_keeps_the_retry_after(
        self, lyrics_tables: Any
    ) -> None:
        async def check(session: AsyncSession) -> Any:
            await lyrics_cache.write_lyrics(
                session,
                TRACK_ID,
                LyricPayload(
                    status="rate_limited",
                    retry_after_seconds=3600,
                    detail="429 with Retry-After: 3600s",
                ),
            )
            return await lyrics_cache.read_lyrics(session, TRACK_ID)

        record = lyrics_tables(check)

        assert record is not None
        assert record.fetch_status == "rate_limited"
        assert record.retry_after_seconds == 3600
        pane = build_pane(TRACK_ID, "synced", record)
        assert "3600 seconds" in pane.empty_reason

    def test_an_errored_lookup_is_cached_apart_from_a_missing_lyric(
        self, lyrics_tables: Any
    ) -> None:
        async def check(session: AsyncSession) -> Any:
            await lyrics_cache.write_lyrics(
                session,
                TRACK_ID,
                LyricPayload(status="error", detail="ConnectError"),
            )
            return await lyrics_cache.read_lyrics(session, TRACK_ID)

        record = lyrics_tables(check)

        assert record is not None
        assert record.fetch_status == "error"
        assert record.detail == "ConnectError"
        assert record.fetch_status != "not_found"

    def test_re_fetching_replaces_the_row_rather_than_appending_one(
        self, lyrics_tables: Any
    ) -> None:
        async def check(session: AsyncSession) -> Any:
            await lyrics_cache.write_lyrics(session, TRACK_ID, _found())
            await lyrics_cache.write_lyrics(
                session,
                TRACK_ID,
                _found(
                    status="not_found",
                    plain_lyrics=None,
                    synced_lyrics=None,
                    match_kind="search",
                ),
            )
            rows = await session.execute(
                text("SELECT count(*) FROM lyrics.track_lyrics WHERE track_id = :id"),
                {"id": TRACK_ID},
            )
            return rows.scalar_one(), await lyrics_cache.read_lyrics(session, TRACK_ID)

        count, record = lyrics_tables(check)

        assert count == 1, "one track, one cached lyric"
        assert record is not None
        assert record.fetch_status == "not_found"
        assert record.plain_lyrics is None, "the newer answer replaced the older"
        assert record.match_kind == "search"


class TestTheFixtureTrackRendersFromTheRealCache:
    """The acceptance clause end to end: cache → pane → rendered page.

    The lyric is written into the real table, the real
    :class:`LyricsPaneService` reads it back, and the real route renders it over
    an ASGI transport on the same event loop as the scratch connection.  Nothing
    in the chain is a stand-in except the provider client, which the read path
    must not touch at all.
    """

    def test_a_cached_fixture_lyric_renders_on_the_pane(
        self, lyrics_tables: Any
    ) -> None:
        class _NoCalls(LrclibClient):
            """A provider client that proves the read path never calls one."""

            def __init__(self) -> None:
                super().__init__()
                self.calls = 0

            async def fetch(self, lookup: LrclibLookup) -> LyricPayload:
                self.calls += 1
                raise AssertionError("a pane read must not call the provider")

        async def check(session: AsyncSession) -> tuple[Any, int]:
            await lyrics_cache.write_lyrics(session, TRACK_ID, _found())
            provider = _NoCalls()
            app = FastAPI()
            app.state.db_available = True
            app.include_router(lyrics_router)
            service = LyricsPaneService(client=provider)
            app.dependency_overrides[get_db] = lambda: session
            app.dependency_overrides[get_pane_service] = lambda: service
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.get(f"/track/{TRACK_ID}/lyrics")
            return response, provider.calls

        response, provider_calls = lyrics_tables(check)

        assert response.status_code == 200
        body = response.text
        assert "Is this the real life?" in body
        assert "Is this just fantasy?" in body
        assert 'data-lyrics-second="12.00"' in body
        assert 'data-lyrics-provider="lrclib"' in body
        assert "data-lyrics-fetched-at=" in body
        assert provider_calls == 0, "reading the pane is a cache read"


class TestTheTranslationCache:
    """Line for line, keyed on (track, language), dropped with its lyric."""

    def test_a_translation_round_trips_line_for_line(self, lyrics_tables: Any) -> None:
        lines = ("Ist das das echte Leben?", "Ist das nur Fantasie?")

        async def check(session: AsyncSession) -> Any:
            await lyrics_cache.write_lyrics(session, TRACK_ID, _found())
            await lyrics_cache.write_translation(
                session, TRACK_ID, "de", lines, "llm:test-model", mode="synced"
            )
            return await lyrics_cache.read_translation(session, TRACK_ID, "de")

        record = lyrics_tables(check)

        assert record is not None
        assert record.lang == "de"
        assert record.lines == lines
        assert record.provider == "llm:test-model"
        assert record.mode == "synced"
        assert record.created_at is not None

    def test_the_stored_translation_renders_on_the_pane(
        self, lyrics_tables: Any
    ) -> None:
        async def check(session: AsyncSession) -> Any:
            await lyrics_cache.write_lyrics(session, TRACK_ID, _found())
            await lyrics_cache.write_translation(
                session,
                TRACK_ID,
                "de",
                ("Ist das das echte Leben?", "Ist das nur Fantasie?"),
                "llm:test-model",
                mode="synced",
            )
            return await lyrics_cache.read_lyrics(session, TRACK_ID), (
                await lyrics_cache.read_translation(session, TRACK_ID, "de")
            )

        record, translation = lyrics_tables(check)
        pane = build_pane(TRACK_ID, "synced", record, translation)

        assert pane.translated
        assert pane.lines[0].translated == "Ist das das echte Leben?"

    def test_a_second_translation_replaces_the_first(self, lyrics_tables: Any) -> None:
        async def check(session: AsyncSession) -> Any:
            await lyrics_cache.write_lyrics(session, TRACK_ID, _found())
            await lyrics_cache.write_translation(
                session, TRACK_ID, "de", ("alt", "alt2"), "llm:one", mode="synced"
            )
            await lyrics_cache.write_translation(
                session, TRACK_ID, "de", ("neu", "neu2"), "llm:two", mode="synced"
            )
            return await lyrics_cache.read_translation(session, TRACK_ID, "de")

        record = lyrics_tables(check)

        assert record is not None
        assert record.lines == ("neu", "neu2")
        assert record.provider == "llm:two"

    def test_dropping_the_lyric_drops_its_translations(
        self, lyrics_tables: Any
    ) -> None:
        async def check(session: AsyncSession) -> Any:
            await lyrics_cache.write_lyrics(session, TRACK_ID, _found())
            await lyrics_cache.write_translation(
                session, TRACK_ID, "de", ("x",), "llm:one", mode="plain"
            )
            await lyrics_cache.write_translation(
                session, TRACK_ID, "fr", ("y",), "llm:one", mode="plain"
            )
            await lyrics_cache.drop_lyrics(session, TRACK_ID)
            return (
                await lyrics_cache.read_lyrics(session, TRACK_ID),
                await lyrics_cache.read_translation(session, TRACK_ID, "de"),
                await lyrics_cache.read_translation(session, TRACK_ID, "fr"),
            )

        lyric, german, french = lyrics_tables(check)

        assert lyric is None
        assert german is None and french is None, "the cascade took them"
