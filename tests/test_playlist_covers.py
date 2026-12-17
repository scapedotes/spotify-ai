"""A playlist's chosen cover — the store, the picker, and the deferral (D-10).

Roadmap acceptance (verbatim): *"A cover can be chosen from candidate artwork
already in the DB; the deferral is recorded in the anti-scope section with its
reason"*.

What is asserted here, and how — one class per half of that sentence:

* ``TestWhatAnUploadMayBe`` / ``TestTheCandidateArtwork`` — the store's pure
  halves (magic-byte sniffing, the refusal codes, the deterministic album
  drawing), with no database at all.
* ``TestTheStoreAgainstARealTable`` — the reads and writes, against a **scratch
  schema inside a rolled-back transaction** on the campaign's own database.  The
  DDL is the ORM model's (``PlaylistCover.__table__``), the base tables are the
  five columns the store's statements actually read, and the transaction is rolled
  back, so nothing — not the schema, not a row — persists.  **Migration 015 is not
  applied by this file**: it is additive and read-only here, exactly as the item's
  brief requires.  ``live_engine`` turns an unreachable database into a skip.
* ``TestTheMigration`` — read only.  The migration is additive and a second apply
  is a no-op, and the columns, the foreign keys and the check constraint it
  creates are the model's own.
* ``TestThePickerWiring`` / ``TestThePickerPage`` / ``TestTheImageRoutes`` — the
  page and the routes, with the store stubbed, so the markup, the forms and the
  served bytes are pinned without a database.
* ``TestThePickerAgainstTheRealDatabase`` — the acceptance clause itself, read
  live: a real playlist's real albums are offered, and each is served as artwork.
* ``TestTheDeferral`` — the second clause: the AI-covers non-goal is recorded in
  the anti-scope section **with its reason**, and no code path here generates an
  image.
"""

import html as html_module
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from spotify_ai.db import playlist_covers
from spotify_ai.db.models import (
    COVER_SOURCE_ALBUM,
    COVER_SOURCE_SHAPE,
    COVER_SOURCE_UPLOAD,
    COVERS_SCHEMA,
    PlaylistCover,
)
from spotify_ai.db.session import get_db
from spotify_ai.web import covers as web_covers
from spotify_ai.web import pages
from tests.conftest import run_live

ROOT = Path(__file__).resolve().parent.parent
MIGRATION = ROOT / "migrations" / "015_playlist_covers.sql"
ROLLBACK = ROOT / "migrations" / "015_playlist_covers_rollback.sql"
ROADMAP = ROOT / "ROADMAP.md"
INVENTORY = ROOT / "docs" / "image-inspiration-inventory.md"
PLAYLIST_TEMPLATE = ROOT / "src" / "spotify_ai" / "web" / "templates" / "playlist.html"
PICKER_TEMPLATE = (
    ROOT / "src" / "spotify_ai" / "web" / "templates" / "playlist_cover.html"
)
STORE_SOURCE = ROOT / "src" / "spotify_ai" / "db" / "playlist_covers.py"
RENDERER_SOURCE = ROOT / "src" / "spotify_ai" / "web" / "covers.py"

#: The image byte signatures the store recognises, and one it must refuse.  Real
#: headers, then filler: only the magic bytes are ever read.
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 64
GIF = b"GIF89a" + b"0" * 64
WEBP = b"RIFF\x00\x00\x00\x00WEBP" + b"0" * 64
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
NOT_AN_IMAGE = b"just some bytes"

#: The scratch playlist's fixtures.  Playlist 1 holds album 10 twice and album 11
#: once; playlist 2 holds nothing; album 12 is in the catalogue but in neither.
LIVE_PLAYLIST_ID = 1
EMPTY_PLAYLIST_ID = 2
ALBUM_MOST = 10
ALBUM_OTHER = 11
ALBUM_NOT_HELD = 12

_PNG_MIME = "image/png"


# ---------------------------------------------------------------------------
# What an upload may be — the bytes decide, not the client (no database)
# ---------------------------------------------------------------------------


class TestWhatAnUploadMayBe:
    """``sniff_image_mime`` / ``upload_rejection``: the four raster types only."""

    @pytest.mark.parametrize(
        ("data", "expected"),
        [
            (PNG, "image/png"),
            (JPEG, "image/jpeg"),
            (GIF, "image/gif"),
            (WEBP, "image/webp"),
        ],
    )
    def test_the_four_raster_types_are_named_from_their_own_bytes(
        self, data: bytes, expected: str
    ) -> None:
        assert playlist_covers.sniff_image_mime(data) == expected
        assert expected in playlist_covers.UPLOAD_MIME_TYPES

    @pytest.mark.parametrize(
        "data",
        [
            SVG,
            NOT_AN_IMAGE,
            b"",
            b"\x89PNG",  # a truncated PNG is not a PNG
            b"RIFF\x00\x00\x00\x00WEBQ" + b"0" * 8,  # RIFF, but not WebP
        ],
    )
    def test_anything_else_is_not_an_image(self, data: bytes) -> None:
        assert playlist_covers.sniff_image_mime(data) is None

    def test_svg_is_refused_and_the_reason_is_the_serving_origin(self) -> None:
        """SVG carries script and a cover is served from *our* origin (D-10)."""
        assert playlist_covers.upload_rejection(SVG) == "not-an-image"
        assert "image/svg+xml" not in playlist_covers.UPLOAD_MIME_TYPES
        assert web_covers is not None  # the renderer draws, it never executes

    def test_the_three_refusals_are_nothing_selected_too_big_and_not_an_image(
        self,
    ) -> None:
        assert playlist_covers.upload_rejection(b"") == "empty-upload"
        oversize = NOT_AN_IMAGE + b"x" * playlist_covers.UPLOAD_MAX_BYTES
        assert playlist_covers.upload_rejection(oversize) == "too-large"
        assert playlist_covers.upload_rejection(NOT_AN_IMAGE) == "not-an-image"
        assert playlist_covers.upload_rejection(PNG) is None

    def test_the_size_limit_is_a_cover_sized_limit(self) -> None:
        """Spotify's own artwork is 640×640; the ceiling keeps a DSLR photo out."""
        assert playlist_covers.UPLOAD_MAX_BYTES == 2 * 1024 * 1024


# ---------------------------------------------------------------------------
# The candidate artwork — deterministic, and namespaced apart from a playlist
# ---------------------------------------------------------------------------


class TestTheCandidateArtwork:
    """``album_cover_svg``: the album branch of the drawing, and it is escaped."""

    def test_the_same_album_always_draws_the_same_picture(self) -> None:
        assert web_covers.album_cover_svg(11, "Blue Train") == (
            web_covers.album_cover_svg(11, "Blue Train")
        )
        assert web_covers.album_cover_svg(11, "Blue Train") != (
            web_covers.album_cover_svg(12, "Blue Train")
        )

    def test_an_album_and_a_playlist_with_the_same_id_draw_differently(self) -> None:
        """The seed is namespaced (``album:<id>:<name>``), so the two cannot collide."""
        assert web_covers.album_cover_svg(7, "Same") != web_covers.cover_svg(7, "Same")

    def test_the_album_name_is_escaped_in_the_drawing(self) -> None:
        drawing = web_covers.album_cover_svg(1, '<script>alert("x")</script>')
        assert "<script>" not in drawing
        assert "&lt;script&gt;" in drawing


# ---------------------------------------------------------------------------
# The store, against a real table in a rolled-back transaction
# ---------------------------------------------------------------------------

#: The base tables the store's statements read, and nothing else.  Built by hand
#: rather than with ``Base.metadata.create_all``: a scratch schema should not
#: have to carry the catalogue to prove one cover row.
_SCRATCH_DDL: tuple[str, ...] = (
    "CREATE TABLE user_playlists (id integer PRIMARY KEY, name text)",
    "CREATE TABLE albums (id integer PRIMARY KEY, name text)",
    "CREATE TABLE tracks (id integer PRIMARY KEY, album_id integer REFERENCES albums (id))",
    "CREATE TABLE playlist_tracks (playlist_id integer REFERENCES user_playlists (id),"
    " track_id integer REFERENCES tracks (id))",
)

_SEED: tuple[tuple[str, dict[str, Any]], ...] = (
    (
        "INSERT INTO user_playlists (id, name) VALUES (:id, :name)",
        {"id": LIVE_PLAYLIST_ID, "name": "Scratch Playlist"},
    ),
    (
        "INSERT INTO user_playlists (id, name) VALUES (:id, :name)",
        {"id": EMPTY_PLAYLIST_ID, "name": "Empty"},
    ),
    (
        "INSERT INTO albums (id, name) VALUES (:id, :name)",
        {"id": ALBUM_MOST, "name": "Alpha"},
    ),
    (
        "INSERT INTO albums (id, name) VALUES (:id, :name)",
        {"id": ALBUM_OTHER, "name": "Beta"},
    ),
    (
        "INSERT INTO albums (id, name) VALUES (:id, :name)",
        {"id": ALBUM_NOT_HELD, "name": "Gamma"},
    ),
    ("INSERT INTO tracks (id, album_id) VALUES (100, :a)", {"a": ALBUM_MOST}),
    ("INSERT INTO tracks (id, album_id) VALUES (101, :a)", {"a": ALBUM_MOST}),
    ("INSERT INTO tracks (id, album_id) VALUES (102, :a)", {"a": ALBUM_OTHER}),
    ("INSERT INTO tracks (id, album_id) VALUES (103, :a)", {"a": ALBUM_NOT_HELD}),
    (
        "INSERT INTO playlist_tracks (playlist_id, track_id) VALUES (:p, 100)",
        {"p": LIVE_PLAYLIST_ID},
    ),
    (
        "INSERT INTO playlist_tracks (playlist_id, track_id) VALUES (:p, 101)",
        {"p": LIVE_PLAYLIST_ID},
    ),
    (
        "INSERT INTO playlist_tracks (playlist_id, track_id) VALUES (:p, 102)",
        {"p": LIVE_PLAYLIST_ID},
    ),
)


@pytest.fixture
def covers_table(live_engine: Any) -> Any:
    """A scratch schema with a real ``covers.playlist_covers``, rolled back after.

    Yields an async ``use(call)`` that runs *call(session)* on a session bound to
    the one connection the scratch schema lives on.  The DDL is the ORM's own
    table (``PlaylistCover.__table__``) and the whole thing runs inside one
    transaction that is rolled back at teardown — so the ``covers`` schema, the
    table and every row are discarded, and migration 015 is never applied here.
    """

    state: dict[str, Any] = {}

    async def setup() -> None:
        conn = await live_engine.connect()
        transaction = await conn.begin()
        schema = f"covers_scratch_{uuid.uuid4().hex[:8]}"
        state.update(conn=conn, transaction=transaction, schema=schema)
        await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        await conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
        for statement in _SCRATCH_DDL:
            await conn.execute(text(statement))
        # ``covers.playlist_covers`` is built **here**, not adopted from migration
        # 015 (this fixture's contract: the test never depends on the migration
        # having run).  The migrated table is dropped inside this transaction and
        # rebuilt from the model, so the table's foreign keys resolve inside the
        # scratch schema instead of binding to ``public.user_playlists``; the drop
        # is rolled back with everything else.
        await conn.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{COVERS_SCHEMA}"'))
        await conn.execute(
            text(f'DROP TABLE IF EXISTS "{COVERS_SCHEMA}".playlist_covers')
        )
        await conn.run_sync(PlaylistCover.__table__.create)
        for statement, params in _SEED:
            await conn.execute(text(statement), params)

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


class TestTheStoreAgainstARealTable:
    """The acceptance clause, exercised against ``covers.playlist_covers``."""

    def test_the_candidates_are_the_albums_the_playlist_holds_most_first(
        self, covers_table: Any
    ) -> None:
        async def check(session: AsyncSession) -> list[Any]:
            return await playlist_covers.cover_candidates(session, LIVE_PLAYLIST_ID)

        found = covers_table(check)
        assert [(c.album_id, c.album_name, c.tracks) for c in found] == [
            (ALBUM_MOST, "Alpha", 2),
            (ALBUM_OTHER, "Beta", 1),
        ]

    def test_the_candidate_list_honours_its_limit(self, covers_table: Any) -> None:
        async def check(session: AsyncSession) -> int:
            found = await playlist_covers.cover_candidates(
                session, LIVE_PLAYLIST_ID, limit=1
            )
            return len(found)

        assert covers_table(check) == 1

    def test_a_playlist_with_no_tracks_offers_no_candidates(
        self, covers_table: Any
    ) -> None:
        """There is no artwork behind a track that resolves to no album."""

        async def check(session: AsyncSession) -> list[Any]:
            return await playlist_covers.cover_candidates(session, EMPTY_PLAYLIST_ID)

        assert covers_table(check) == []

    def test_the_two_presences_are_a_key_lookup_each(self, covers_table: Any) -> None:
        async def check(session: AsyncSession) -> tuple[Any, ...]:
            return (
                await playlist_covers.playlist_exists(session, LIVE_PLAYLIST_ID),
                await playlist_covers.playlist_exists(session, 987654),
                await playlist_covers.playlist_name(session, LIVE_PLAYLIST_ID),
                await playlist_covers.playlist_name(session, 987654),
            )

        assert covers_table(check) == (True, False, "Scratch Playlist", None)

    def test_an_album_the_playlist_does_not_hold_is_not_a_candidate(
        self, covers_table: Any
    ) -> None:
        """The acceptance's invariant, enforced rather than assumed."""

        async def check(session: AsyncSession) -> tuple[Any, ...]:
            refused = await playlist_covers.set_album_cover(
                session, LIVE_PLAYLIST_ID, ALBUM_NOT_HELD
            )
            stored = await playlist_covers.cover_choice(session, LIVE_PLAYLIST_ID)
            return (
                refused,
                stored,
                await playlist_covers.is_candidate(
                    session, LIVE_PLAYLIST_ID, ALBUM_NOT_HELD
                ),
            )

        refused, stored, candidate = covers_table(check)
        assert refused is False
        assert stored is None
        assert candidate is False

    def test_choosing_a_candidate_stores_it_and_the_choice_names_the_album(
        self, covers_table: Any
    ) -> None:
        async def check(session: AsyncSession) -> Any:
            chosen = await playlist_covers.set_album_cover(
                session, LIVE_PLAYLIST_ID, ALBUM_OTHER
            )
            assert chosen is True
            return await playlist_covers.cover_choice(session, LIVE_PLAYLIST_ID)

        choice = covers_table(check)
        assert choice is not None
        assert choice.source == COVER_SOURCE_ALBUM
        assert choice.album_id == ALBUM_OTHER
        assert choice.album_name == "Beta"
        assert choice.image_bytes is None
        assert choice.image_mime is None
        assert choice.updated_at is not None

    def test_a_second_choice_replaces_the_first_in_one_row(
        self, covers_table: Any
    ) -> None:
        async def check(session: AsyncSession) -> tuple[Any, Any, int]:
            await playlist_covers.set_album_cover(session, LIVE_PLAYLIST_ID, ALBUM_MOST)
            first = await playlist_covers.cover_choice(session, LIVE_PLAYLIST_ID)
            await playlist_covers.set_album_cover(
                session, LIVE_PLAYLIST_ID, ALBUM_OTHER
            )
            second = await playlist_covers.cover_choice(session, LIVE_PLAYLIST_ID)
            rows = await session.execute(
                text(
                    "SELECT count(*) FROM covers.playlist_covers WHERE playlist_id = :p"
                ),
                {"p": LIVE_PLAYLIST_ID},
            )
            return first, second, rows.scalar_one()

        first, second, rows = covers_table(check)
        assert first.album_id == ALBUM_MOST
        assert second.album_id == ALBUM_OTHER
        assert rows == 1
        assert second.updated_at >= first.updated_at

    def test_an_upload_is_stored_as_bytes_with_its_sniffed_type(
        self, covers_table: Any
    ) -> None:
        async def check(session: AsyncSession) -> tuple[Any, Any]:
            await playlist_covers.set_upload_cover(
                session,
                LIVE_PLAYLIST_ID,
                PNG,
                playlist_covers.sniff_image_mime(PNG) or "",
            )
            choice = await playlist_covers.cover_choice(session, LIVE_PLAYLIST_ID)
            return choice, await playlist_covers.cover_image_bytes(
                session, LIVE_PLAYLIST_ID
            )

        choice, stored = covers_table(check)
        assert choice is not None
        assert choice.source == COVER_SOURCE_UPLOAD
        assert choice.image_mime == _PNG_MIME
        assert choice.image_bytes == len(PNG)
        assert choice.album_id is None
        assert stored == (PNG, _PNG_MIME)

    def test_the_bytes_are_only_read_for_an_upload(self, covers_table: Any) -> None:
        """``cover_choice`` reports the size; only the image route pulls the column."""

        async def check(session: AsyncSession) -> Any:
            await playlist_covers.set_album_cover(session, LIVE_PLAYLIST_ID, ALBUM_MOST)
            return await playlist_covers.cover_image_bytes(session, LIVE_PLAYLIST_ID)

        assert covers_table(check) is None

    def test_resetting_deletes_the_row_and_a_second_reset_is_not_an_error(
        self, covers_table: Any
    ) -> None:
        async def check(session: AsyncSession) -> tuple[Any, ...]:
            await playlist_covers.set_album_cover(session, LIVE_PLAYLIST_ID, ALBUM_MOST)
            first = await playlist_covers.clear_cover(session, LIVE_PLAYLIST_ID)
            second = await playlist_covers.clear_cover(session, LIVE_PLAYLIST_ID)
            return (
                first,
                second,
                await playlist_covers.cover_choice(session, LIVE_PLAYLIST_ID),
            )

        first, second, after = covers_table(check)
        assert first is True
        assert second is False
        assert after is None

    def test_the_check_constraint_refuses_a_row_that_is_half_of_each_shape(
        self, covers_table: Any
    ) -> None:
        """``ck_playlist_covers_source_shape``: an album row carries no bytes."""

        async def check(session: AsyncSession) -> None:
            with pytest.raises(IntegrityError):
                await session.execute(
                    text(
                        "INSERT INTO covers.playlist_covers"
                        " (playlist_id, source, album_id, image_data, image_mime, image_bytes)"
                        " VALUES (:p, 'album', :a, :data, :mime, :size)"
                    ),
                    {
                        "p": LIVE_PLAYLIST_ID,
                        "a": ALBUM_MOST,
                        "data": PNG,
                        "mime": _PNG_MIME,
                        "size": len(PNG),
                    },
                )

        covers_table(check)


# ---------------------------------------------------------------------------
# The migration — read only, and exactly the model's shape
# ---------------------------------------------------------------------------


def _migration_sql() -> str:
    return MIGRATION.read_text(encoding="utf-8")


def _table_body(sql: str) -> str:
    return sql.split("covers.playlist_covers (", 1)[1].split("\n);", 1)[0]


class TestTheMigration:
    """015 is additive and idempotent, and it matches the ORM model (D-10)."""

    def test_the_migration_and_its_rollback_are_on_disk(self) -> None:
        assert MIGRATION.is_file()
        assert ROLLBACK.is_file()

    def test_every_create_is_guarded_so_a_second_apply_is_a_no_op(self) -> None:
        sql = _migration_sql()
        creates = re.findall(r"(?im)^\s*CREATE\s+[^\n;]*", sql)
        assert creates, "no CREATE statement in the migration"
        unguarded = [
            statement for statement in creates if "IF NOT EXISTS" not in statement
        ]
        assert unguarded == []
        assert "CREATE SCHEMA IF NOT EXISTS covers;" in sql
        assert "CREATE TABLE IF NOT EXISTS covers.playlist_covers" in sql

    def test_it_creates_exactly_the_columns_the_model_declares(self) -> None:
        declared = {
            match.group(1).lower()
            for match in re.finditer(
                r"(?m)^\s*([a-z_]+)\s+(?:INTEGER|VARCHAR|BYTEA|TIMESTAMPTZ)\b",
                _table_body(_migration_sql()),
            )
        }
        assert declared == {column.name for column in PlaylistCover.__table__.columns}

    def test_the_foreign_keys_are_the_model_s_own_targets(self) -> None:
        sql = re.sub(r"\s+", " ", _migration_sql())
        for column in PlaylistCover.__table__.columns:
            for key in column.foreign_keys:
                target = key.target_fullname
                assert f"REFERENCES {target.replace('.', ' (')})" in sql, target

    def test_the_check_constraint_is_the_model_s_own_shape(self) -> None:
        sql = re.sub(r"\s+", "", _migration_sql())
        shape = re.sub(r"\s+", "", COVER_SOURCE_SHAPE)
        assert shape in sql
        assert "ck_playlist_covers_source_shape" in sql

    def test_the_rollback_drops_what_the_migration_created(self) -> None:
        rollback = ROLLBACK.read_text(encoding="utf-8")
        assert "DROP TABLE IF EXISTS covers.playlist_covers;" in rollback
        assert "DROP SCHEMA IF EXISTS covers;" in rollback

    def test_the_model_puts_the_table_outside_public(self) -> None:
        """The drift guard and ``env_check`` hash ``public`` only (015's header)."""
        assert PlaylistCover.__table__.schema == COVERS_SCHEMA == "covers"


# ---------------------------------------------------------------------------
# The page and the routes, with the store stubbed (no database)
# ---------------------------------------------------------------------------


def _stub_reads(
    monkeypatch: pytest.MonkeyPatch,
    *,
    name: str | None = "A Playlist",
    candidates: tuple[Any, ...] = (),
    choice: Any = None,
    choice_error: Exception | None = None,
    calls: list[str] | None = None,
) -> None:
    """Stand in for the store's three reads, recording that they were asked."""

    def note(what: str) -> None:
        if calls is not None:
            calls.append(what)

    async def playlist_name(db: Any, playlist_id: int) -> str | None:
        note("playlist_name")
        return name

    async def cover_candidates(
        db: Any,
        playlist_id: int,
        limit: int = playlist_covers.COVER_CANDIDATES_LIMIT_DEFAULT,
    ) -> list[Any]:
        note("cover_candidates")
        return list(candidates)

    async def cover_choice(db: Any, playlist_id: int) -> Any:
        note("cover_choice")
        if choice_error is not None:
            raise choice_error
        return choice

    monkeypatch.setattr(playlist_covers, "playlist_name", playlist_name)
    monkeypatch.setattr(playlist_covers, "cover_candidates", cover_candidates)
    monkeypatch.setattr(playlist_covers, "cover_choice", cover_choice)


def _stub_writes(
    monkeypatch: pytest.MonkeyPatch,
    *,
    album_result: bool = True,
    album_error: Exception | None = None,
    upload_error: Exception | None = None,
    reset_error: Exception | None = None,
) -> dict[str, Any]:
    """Stand in for the store's three writes and record what they were handed."""
    seen: dict[str, Any] = {}

    async def set_album_cover(db: Any, playlist_id: int, album_id: int) -> bool:
        seen["album"] = (playlist_id, album_id)
        if album_error is not None:
            raise album_error
        return album_result

    async def set_upload_cover(
        db: Any, playlist_id: int, data: bytes, mime: str
    ) -> None:
        seen["upload"] = (playlist_id, data, mime)
        if upload_error is not None:
            raise upload_error

    async def clear_cover(db: Any, playlist_id: int) -> bool:
        seen["reset"] = playlist_id
        if reset_error is not None:
            raise reset_error
        return True

    monkeypatch.setattr(playlist_covers, "set_album_cover", set_album_cover)
    monkeypatch.setattr(playlist_covers, "set_upload_cover", set_upload_cover)
    monkeypatch.setattr(playlist_covers, "clear_cover", clear_cover)
    return seen


class _NameSession:
    """The one row ``library_cover`` reads (the playlist's name), and a rollback.

    ``library_cover`` and ``album_cover`` read one column and then hand the rest
    to the store; a stub session is enough to pin the served bytes without a
    database, which is what these hermetic route tests are for.
    """

    def __init__(self, name: str | None) -> None:
        self.name = name
        self.rolled_back = False

    async def execute(self, stmt: Any) -> Any:
        name = self.name

        class _Result:
            def scalar_one_or_none(self) -> str | None:
                return name

        return _Result()

    async def rollback(self) -> None:
        self.rolled_back = True


def _picker_client(
    monkeypatch: pytest.MonkeyPatch,
    *,
    db_available: bool = True,
    session: Any = None,
) -> TestClient:
    """A client for the picker routes with a session stub and no database."""
    app = FastAPI()
    app.state.db_available = db_available
    app.include_router(pages.router)
    app.dependency_overrides[get_db] = lambda: session
    # ``follow_redirects=False`` on purpose: the writes answer by redirecting, and
    # the assertion is about the redirect's *target*, which is the outcome code.
    return TestClient(app, raise_server_exceptions=False, follow_redirects=False)


class TestThePickerWiring:
    """The routes exist, they are pages, and a page links them."""

    @pytest.mark.parametrize(
        ("path", "method"),
        [
            ("/playlist/{playlist_id}/cover", "GET"),
            ("/playlist/{playlist_id}/cover/album", "POST"),
            ("/playlist/{playlist_id}/cover/upload", "POST"),
            ("/playlist/{playlist_id}/cover/reset", "POST"),
            ("/album/cover/{album_id}", "GET"),
        ],
    )
    def test_the_d10_routes_are_pages_not_api_endpoints(
        self, path: str, method: str
    ) -> None:
        route = next(
            route
            for route in pages.router.routes
            if getattr(route, "path", None) == path and method in route.methods
        )
        assert route.include_in_schema is False

    def test_both_templates_are_part_of_the_web_tree(self) -> None:
        assert PICKER_TEMPLATE.is_file()
        assert PLAYLIST_TEMPLATE.is_file()

    def test_the_playlist_page_links_the_picker(self) -> None:
        """D-10's surface is reached from D-2's page, not only by typing a URL."""
        source = PLAYLIST_TEMPLATE.read_text(encoding="utf-8")
        assert 'data-testid="playlist-cover-link"' in source
        assert 'href="/playlist/{{ playlist.id }}/cover"' in source
        assert "Choose cover" in source


class TestThePickerPage:
    """The rendered surface: the candidates, the forms, the outcomes."""

    def test_each_candidate_is_offered_as_a_choice(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_reads(
            monkeypatch,
            candidates=(
                playlist_covers.CoverCandidate(
                    album_id=ALBUM_MOST, album_name="Alpha", tracks=2
                ),
                playlist_covers.CoverCandidate(
                    album_id=ALBUM_OTHER, album_name="Beta", tracks=1
                ),
            ),
        )
        body = _picker_client(monkeypatch).get("/playlist/7/cover").text
        assert 'data-testid="cover-candidates"' in body
        assert body.count('data-testid="cover-candidate"') == 2
        assert f'data-album-id="{ALBUM_MOST}"' in body
        assert f'src="/album/cover/{ALBUM_OTHER}"' in body
        assert 'action="/playlist/7/cover/album"' in body
        assert f'name="album_id" value="{ALBUM_MOST}"' in body

    def test_the_candidate_count_is_stated(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_reads(
            monkeypatch,
            candidates=(
                playlist_covers.CoverCandidate(
                    album_id=ALBUM_MOST, album_name="Alpha", tracks=2
                ),
            ),
        )
        body = _picker_client(monkeypatch).get("/playlist/7/cover").text
        assert re.search(r'data-testid="cover-candidate-count">\s*1 album', body)

    def test_a_playlist_with_no_candidate_artwork_says_so(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_reads(monkeypatch, candidates=())
        body = _picker_client(monkeypatch).get("/playlist/7/cover").text
        assert "No album artwork to borrow" in body
        assert 'data-testid="cover-candidates"' not in body

    def test_the_upload_form_is_multipart_and_names_the_four_types(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_reads(monkeypatch)
        body = _picker_client(monkeypatch).get("/playlist/7/cover").text
        assert 'action="/playlist/7/cover/upload"' in body
        assert 'enctype="multipart/form-data"' in body
        assert 'type="file"' in body
        assert 'name="image"' in body
        accept = re.search(r'accept="([^"]+)"', body)
        assert accept is not None
        assert set(accept.group(1).split(",")) == set(playlist_covers.UPLOAD_MIME_TYPES)

    def test_the_reset_form_posts_to_the_reset_route(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_reads(monkeypatch)
        body = _picker_client(monkeypatch).get("/playlist/7/cover").text
        assert 'action="/playlist/7/cover/reset"' in body
        assert 'data-testid="cover-reset"' in body

    def test_the_current_cover_is_shown_through_the_grid_s_own_image_route(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_reads(monkeypatch)
        body = _picker_client(monkeypatch).get("/playlist/7/cover").text
        assert f'src="{web_covers.cover_path(7)}"' in body

    def test_a_stored_album_choice_is_named_on_the_page(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_reads(
            monkeypatch,
            choice=playlist_covers.CoverChoice(
                source=COVER_SOURCE_ALBUM,
                album_id=ALBUM_OTHER,
                album_name="Beta",
                image_mime=None,
                image_bytes=None,
                updated_at=datetime.now(UTC),
            ),
        )
        body = _picker_client(monkeypatch).get("/playlist/7/cover").text
        assert "Beta" in body
        assert "album artwork" in body

    def test_a_stored_upload_choice_reports_its_type_and_size(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_reads(
            monkeypatch,
            choice=playlist_covers.CoverChoice(
                source=COVER_SOURCE_UPLOAD,
                album_id=None,
                album_name=None,
                image_mime=_PNG_MIME,
                image_bytes=len(PNG),
                updated_at=datetime.now(UTC),
            ),
        )
        body = _picker_client(monkeypatch).get("/playlist/7/cover").text
        assert _PNG_MIME in body
        assert f"{len(PNG):,} bytes" in body

    def test_a_missing_playlist_is_a_404(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _stub_reads(monkeypatch, name=None)
        response = _picker_client(monkeypatch).get("/playlist/987654/cover")
        assert response.status_code == 404
        assert "No such playlist" in response.text

    def test_an_unreadable_store_still_offers_the_candidates(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A database whose ``covers`` schema predates 015 is this exact shape."""
        _stub_reads(
            monkeypatch,
            candidates=(
                playlist_covers.CoverCandidate(
                    album_id=ALBUM_MOST, album_name="Alpha", tracks=2
                ),
            ),
            choice_error=RuntimeError(
                'relation "covers.playlist_covers" does not exist'
            ),
        )
        response = _picker_client(monkeypatch).get("/playlist/7/cover")
        assert response.status_code == 200
        assert 'data-testid="cover-unavailable"' in response.text
        assert 'data-album-id="10"' in response.text

    def test_an_offline_database_renders_the_banner_and_asks_nothing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[str] = []
        _stub_reads(monkeypatch, calls=calls)
        response = _picker_client(monkeypatch, db_available=False).get(
            "/playlist/7/cover"
        )
        assert response.status_code == 200
        assert "Database unavailable" in response.text
        assert calls == []

    @pytest.mark.parametrize(
        "code", sorted(set(pages._COVER_ERRORS) | set(pages._COVER_NOTES))
    )
    def test_every_outcome_code_renders_its_sentence(
        self, monkeypatch: pytest.MonkeyPatch, code: str
    ) -> None:
        _stub_reads(monkeypatch)
        body = html_module.unescape(
            _picker_client(monkeypatch).get(f"/playlist/7/cover?result={code}").text
        )
        sentence = pages._COVER_ERRORS.get(code) or pages._COVER_NOTES.get(code)
        assert sentence is not None
        assert sentence in body

    def test_an_unknown_result_code_says_nothing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_reads(monkeypatch)
        body = _picker_client(monkeypatch).get("/playlist/7/cover?result=nonsense").text
        assert 'data-testid="cover-error"' not in body
        assert 'data-testid="cover-note"' not in body

    def test_no_refusal_code_the_store_can_return_lacks_a_sentence(self) -> None:
        samples = (
            b"",
            b"x" * (playlist_covers.UPLOAD_MAX_BYTES + 1),
            NOT_AN_IMAGE,
            PNG,
        )
        codes = {playlist_covers.upload_rejection(data) for data in samples}
        assert codes - {None} <= set(pages._COVER_ERRORS)
        assert {"not-candidate", "store-unavailable"} <= set(pages._COVER_ERRORS)


class TestThePickerWrites:
    """The three form POSTs: what they call, what they store, what they answer."""

    def test_choosing_a_candidate_redirects_with_the_album_outcome(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_reads(monkeypatch)
        seen = _stub_writes(monkeypatch)
        response = _picker_client(monkeypatch).post(
            "/playlist/7/cover/album", data={"album_id": str(ALBUM_MOST)}
        )
        assert response.status_code == 303
        assert response.headers["location"] == "/playlist/7/cover?result=album"
        assert seen["album"] == (7, ALBUM_MOST)

    def test_an_album_the_playlist_does_not_hold_is_refused(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_reads(monkeypatch)
        _stub_writes(monkeypatch, album_result=False)
        response = _picker_client(monkeypatch).post(
            "/playlist/7/cover/album", data={"album_id": str(ALBUM_NOT_HELD)}
        )
        assert response.headers["location"] == "/playlist/7/cover?result=not-candidate"

    def test_an_upload_stores_the_sniffed_type_not_the_client_s(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A PNG declared as ``text/plain`` is still stored as ``image/png``."""
        _stub_reads(monkeypatch)
        seen = _stub_writes(monkeypatch)
        response = _picker_client(monkeypatch).post(
            "/playlist/7/cover/upload",
            files={"image": ("cover.txt", PNG, "text/plain")},
        )
        assert response.headers["location"] == "/playlist/7/cover?result=upload"
        assert seen["upload"] == (7, PNG, _PNG_MIME)

    @pytest.mark.parametrize(
        ("filename", "data", "mime", "code"),
        [
            ("cover.txt", NOT_AN_IMAGE, "text/plain", "not-an-image"),
            ("cover.svg", SVG, "image/svg+xml", "not-an-image"),
        ],
    )
    def test_a_refused_upload_stores_nothing_and_says_why(
        self,
        monkeypatch: pytest.MonkeyPatch,
        filename: str,
        data: bytes,
        mime: str,
        code: str,
    ) -> None:
        _stub_reads(monkeypatch)
        seen = _stub_writes(monkeypatch)
        response = _picker_client(monkeypatch).post(
            "/playlist/7/cover/upload", files={"image": (filename, data, mime)}
        )
        assert response.headers["location"] == f"/playlist/7/cover?result={code}"
        assert "upload" not in seen

    def test_an_oversized_upload_is_refused_on_its_size(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A real image over the limit is refused before it is ever stored."""
        _stub_reads(monkeypatch)
        seen = _stub_writes(monkeypatch)
        oversize = PNG + b"x" * playlist_covers.UPLOAD_MAX_BYTES
        response = _picker_client(monkeypatch).post(
            "/playlist/7/cover/upload",
            files={"image": ("cover.png", oversize, _PNG_MIME)},
        )
        assert response.headers["location"] == "/playlist/7/cover?result=too-large"
        assert "upload" not in seen

    def test_an_empty_upload_is_refused(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _stub_reads(monkeypatch)
        seen = _stub_writes(monkeypatch)
        response = _picker_client(monkeypatch).post("/playlist/7/cover/upload", data={})
        assert response.headers["location"] == "/playlist/7/cover?result=empty-upload"
        assert "upload" not in seen

    def test_resetting_redirects_with_the_reset_outcome(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_reads(monkeypatch)
        seen = _stub_writes(monkeypatch)
        response = _picker_client(monkeypatch).post("/playlist/7/cover/reset")
        assert response.headers["location"] == "/playlist/7/cover?result=reset"
        assert seen["reset"] == 7

    @pytest.mark.parametrize(
        ("path", "kwargs"),
        [
            ("/playlist/7/cover/album", {"data": {"album_id": "10"}}),
            (
                "/playlist/7/cover/upload",
                {"files": {"image": ("c.png", PNG, _PNG_MIME)}},
            ),
            ("/playlist/7/cover/reset", {}),
        ],
    )
    def test_a_store_that_refuses_the_write_says_so_instead_of_500(
        self, monkeypatch: pytest.MonkeyPatch, path: str, kwargs: dict[str, Any]
    ) -> None:
        _stub_reads(monkeypatch)
        error = RuntimeError("connection reset")
        _stub_writes(
            monkeypatch, album_error=error, upload_error=error, reset_error=error
        )
        response = _picker_client(monkeypatch).post(path, **kwargs)
        assert response.status_code == 303
        assert response.headers["location"] == (
            "/playlist/7/cover?result=store-unavailable"
        )


class TestTheImageRoutes:
    """``/library/cover`` and ``/album/cover``: the stored choice, served."""

    def test_a_chosen_album_is_served_and_revalidates(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_reads(
            monkeypatch,
            choice=playlist_covers.CoverChoice(
                source=COVER_SOURCE_ALBUM,
                album_id=ALBUM_OTHER,
                album_name="Beta",
                image_mime=None,
                image_bytes=None,
                updated_at=datetime.now(UTC),
            ),
        )
        client = _picker_client(monkeypatch, session=_NameSession("A Playlist"))
        response = client.get("/library/cover/7")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("image/svg+xml")
        assert response.text == web_covers.album_cover_svg(ALBUM_OTHER, "Beta")
        assert response.headers["etag"] == web_covers.cover_etag_for(
            "album", ALBUM_OTHER, "Beta"
        )
        again = client.get(
            "/library/cover/7", headers={"if-none-match": response.headers["etag"]}
        )
        assert again.status_code == 304

    def test_an_uploaded_cover_is_served_as_its_own_bytes(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        updated_at = datetime.now(UTC)
        _stub_reads(
            monkeypatch,
            choice=playlist_covers.CoverChoice(
                source=COVER_SOURCE_UPLOAD,
                album_id=None,
                album_name=None,
                image_mime=_PNG_MIME,
                image_bytes=len(PNG),
                updated_at=updated_at,
            ),
        )

        async def cover_image_bytes(db: Any, playlist_id: int) -> tuple[bytes, str]:
            return PNG, _PNG_MIME

        monkeypatch.setattr(playlist_covers, "cover_image_bytes", cover_image_bytes)
        client = _picker_client(monkeypatch, session=_NameSession("A Playlist"))
        response = client.get("/library/cover/7")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith(_PNG_MIME)
        assert response.content == PNG
        assert response.headers["etag"] == web_covers.cover_etag_for(
            "upload", 7, updated_at, len(PNG)
        )

    def test_no_choice_still_serves_the_generated_cover(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_reads(monkeypatch, choice=None)
        client = _picker_client(monkeypatch, session=_NameSession("Late Night"))
        response = client.get("/library/cover/7")
        assert response.text == web_covers.cover_svg(7, "Late Night")
        assert response.headers["etag"] == web_covers.cover_etag(7, "Late Night")

    def test_an_unreadable_store_falls_back_to_the_generated_cover(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """This is what a database without migration 015 serves — an image, not a 500."""
        _stub_reads(monkeypatch, choice_error=RuntimeError("no covers schema"))
        client = _picker_client(monkeypatch, session=_NameSession("Late Night"))
        response = client.get("/library/cover/7")
        assert response.status_code == 200
        assert response.text == web_covers.cover_svg(7, "Late Night")

    def test_a_playlist_that_is_not_there_has_no_cover(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_reads(monkeypatch, name=None)
        response = _picker_client(monkeypatch, session=_NameSession(None)).get(
            "/library/cover/987654"
        )
        assert response.status_code == 404

    def test_an_album_s_artwork_is_served_and_revalidates(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client = _picker_client(monkeypatch, session=_NameSession("Blue Train"))
        response = client.get("/album/cover/11")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("image/svg+xml")
        assert response.text == web_covers.album_cover_svg(11, "Blue Train")
        again = client.get(
            "/album/cover/11", headers={"if-none-match": response.headers["etag"]}
        )
        assert again.status_code == 304

    def test_an_album_that_is_not_there_has_no_artwork(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        response = _picker_client(monkeypatch, session=_NameSession(None)).get(
            "/album/cover/987654"
        )
        assert response.status_code == 404


# ---------------------------------------------------------------------------
# The acceptance clause, against the campaign's own database
# ---------------------------------------------------------------------------


def _live_playlist_with_albums() -> tuple[int, int, str]:
    """A real playlist that has album candidates, and its most-held album."""
    from spotify_ai.db.session import sync_engine

    try:
        with sync_engine.connect() as conn:
            row = conn.execute(
                text(
                    """
                    SELECT pt.playlist_id, count(*) AS held
                    FROM playlist_tracks pt
                    JOIN tracks t ON t.id = pt.track_id
                    JOIN albums a ON a.id = t.album_id
                    GROUP BY pt.playlist_id
                    ORDER BY held DESC, pt.playlist_id ASC
                    LIMIT 1
                    """
                )
            ).first()
            if row is None:
                pytest.skip("no playlist in the database resolves to an album")
            playlist_id = int(row[0])
            album = conn.execute(
                text(
                    """
                    SELECT a.id, a.name, count(*) AS held
                    FROM albums a
                    JOIN tracks t ON t.album_id = a.id
                    JOIN playlist_tracks pt ON pt.track_id = t.id
                    WHERE pt.playlist_id = :pid
                    GROUP BY a.id, a.name
                    ORDER BY held DESC, a.name ASC, a.id ASC
                    LIMIT 1
                    """
                ),
                {"pid": playlist_id},
            ).first()
    except (SQLAlchemyError, OSError) as exc:  # noqa: BLE001
        pytest.skip(f"the campaign's database is unreachable: {exc!r}")
    assert album is not None
    return playlist_id, int(album[0]), str(album[1])


def _live_client() -> TestClient:
    """A client whose session and service are bound to the real database."""
    from spotify_ai.analytics.service import AnalyticsService
    from spotify_ai.db.session import async_engine

    app = FastAPI()
    app.state.db_available = True
    app.include_router(pages.router)

    async def _session() -> Any:
        engine = create_async_engine(async_engine.url, poolclass=NullPool)
        try:
            async with AsyncSession(engine) as session:
                yield session
        finally:
            await engine.dispose()

    async def _service() -> Any:
        engine = create_async_engine(async_engine.url, poolclass=NullPool)
        try:
            async with AsyncSession(engine) as session:
                yield AnalyticsService(session)
        finally:
            await engine.dispose()

    app.dependency_overrides[pages.get_service] = _service
    app.dependency_overrides[get_db] = _session
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.live
class TestThePickerAgainstTheRealDatabase:
    """A real playlist's real albums, offered and served (D-10's acceptance)."""

    def test_the_picker_offers_the_albums_the_playlist_already_holds(self) -> None:
        playlist_id, album_id, _album_name = _live_playlist_with_albums()
        body = _live_client().get(f"/playlist/{playlist_id}/cover").text
        assert 'data-testid="cover-candidates"' in body
        assert f'data-album-id="{album_id}"' in body
        assert f'action="/playlist/{playlist_id}/cover/album"' in body

    def test_the_offered_album_s_artwork_is_served(self) -> None:
        _playlist_id, album_id, album_name = _live_playlist_with_albums()
        response = _live_client().get(f"/album/cover/{album_id}")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("image/svg+xml")
        assert response.text == web_covers.album_cover_svg(album_id, album_name)

    def test_the_playlist_page_links_the_picker(self) -> None:
        playlist_id, _album_id, _album_name = _live_playlist_with_albums()
        body = _live_client().get(f"/playlist/{playlist_id}").text
        assert f'href="/playlist/{playlist_id}/cover"' in body

    def test_a_playlist_that_is_not_there_is_a_404(self) -> None:
        response = _live_client().get("/playlist/987654/cover")
        assert response.status_code == 404


# ---------------------------------------------------------------------------
# The deferral — the acceptance's second clause
# ---------------------------------------------------------------------------

#: Anything that would mean an image *generation* path exists here.  The
#: deferral is a recorded decision, so none of these may appear in the covers
#: code; a half-written call behind a flag would be the thing this forbids.
_GENERATION_MARKERS = (
    "images.generate",
    "image_generation",
    "dall-e",
    "dall·e",
    "stable-diffusion",
    "stablediffusion",
    "replicate.com",
    "runwayml",
    "midjourney",
)


class TestTheDeferral:
    """``IMG-9``'s non-goal is recorded with its reason, and is not a stub."""

    def test_the_roadmap_s_anti_scope_section_records_it_with_its_reason(self) -> None:
        roadmap = ROADMAP.read_text(encoding="utf-8")
        section = roadmap.split("## Anti-scope")[-1].split("\n## ")[0]
        entry = [line for line in section.splitlines() if "IMG-9" in line]
        assert entry, "the anti-scope section never names IMG-9"
        text = " ".join(entry).lower()
        assert "ai-generated" in text
        assert "paid image model" in text or "cosmetic" in text

    def test_the_image_inventory_records_it_and_names_d_10(self) -> None:
        inventory = INVENTORY.read_text(encoding="utf-8")
        section = inventory.split("## Anti-scope drawn from these images")[-1]
        assert "AI-generated cover images" in section
        entry = next(
            line for line in section.splitlines() if "AI-generated cover images" in line
        )
        assert "D-10" in entry or "deferred by" in entry
        assert "paid image model" in section or "cosmetic" in section

    def test_the_store_names_the_deferral_and_the_section_that_holds_it(self) -> None:
        source = STORE_SOURCE.read_text(encoding="utf-8")
        assert "Anti-scope" in source
        assert "IMG-9" in source
        assert "deferred, not stubbed" in source

    @pytest.mark.parametrize(
        "path", [STORE_SOURCE, RENDERER_SOURCE], ids=["store", "renderer"]
    )
    def test_no_image_generation_path_exists_in_the_covers_code(
        self, path: Path
    ) -> None:
        source = path.read_text(encoding="utf-8").lower()
        found = [marker for marker in _GENERATION_MARKERS if marker in source]
        assert found == [], f"{path.name} calls out for a generated image: {found}"
