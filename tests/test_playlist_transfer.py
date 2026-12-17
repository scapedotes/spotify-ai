"""Duplicate / transfer / export — the copy, the file, and the bucket (D-8).

Roadmap acceptance (verbatim): *"A copy in-app is a new row set with a provenance
link to its source; export produces a real file validated by parsing it back;
exports land in the bucket from v2's P0-5, not /tmp"*.

One class per clause, and one for the surface that reaches them:

* ``TestTheExportFormats`` — the three renderers and **their three readers**.
  This is the clause "validated by parsing it back" taken literally: every format
  is rendered, read back with its own stdlib module (``csv``, line-by-line,
  ``json``), and compared row for row — including the rows that make escaping and
  quoting matter (a comma, a quote, a newline, a missing duration, a membership
  whose track is gone).
* ``TestTheWriterStoresItInTheBucket`` — the writer's target.  The bucket is
  **not reachable from this worktree** (``GCP_STORAGE_BUCKET`` is empty, so
  ``CloudStorageFacade()`` cannot be built), so what is proven here is the path
  the writer takes: the key is under ``exports/playlists/…``, the upload goes
  through the storage client and nowhere else, the artefact that lands there is
  read back and parsed, and an unconfigured bucket is **refused** rather than
  written to a temporary directory.
* ``TestTheCopyRules`` — the preview-first rules: the free name, the renumbered
  rows, and a preview that reports ``writes is False``.
* ``TestTheStoreAgainstARealTable`` — the acceptance clause against a **scratch
  schema inside a rolled-back transaction** on the campaign's own database: the
  copy is a new ``user_playlists`` row, a new set of ``playlist_tracks`` rows, and
  a ``studio.playlist_copies`` row linking it to its source.  Nothing persists:
  migration 016 is never applied here.
* ``TestTheMigration`` — read only: 016 is additive and idempotent, and its
  columns, foreign keys and check constraint are the ORM model's own.
* ``TestTheRoutes`` — the copy page writes nothing, the POST is the write, the
  export route stores and hands over a real file, and a bad format is a 400.
* ``TestTheTransferSurface`` / ``TestTheDeferral`` — the page's markup, and the
  honest half: the Spotify transfer is D-9's and is not offered, and no module
  here makes a mutating Spotify call.
"""

import csv
import io
import json
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.db import playlist_copies
from spotify_ai.db.models import (
    COPY_OP_SHAPE,
    COPY_OPS,
    STUDIO_SCHEMA,
    Album,
    Artist,
    PlaylistCopy,
    PlaylistTrack,
    Track,
    UserPlaylist,
)
from spotify_ai.db.session import get_db
from spotify_ai.playlist_studio import exports as export_rules
from spotify_ai.playlist_studio import transfer
from spotify_ai.playlist_studio.edits import EDIT_OPS
from spotify_ai.playlist_studio.exports import (
    CSV_COLUMNS,
    EXPORT_FORMATS,
    ExportError,
    ExportRow,
    ExportVerificationError,
    parse_export,
    renumber,
    render_export,
    verify_export,
)
from spotify_ai.services.playlist_export import (
    ExportStorageError,
    export_playlist,
)
from spotify_ai.web import pages
from tests.conftest import run_live

ROOT = Path(__file__).resolve().parent.parent
MIGRATION = ROOT / "migrations" / "016_playlist_copies.sql"
ROLLBACK = ROOT / "migrations" / "016_playlist_copies_rollback.sql"
WRITER_SOURCE = ROOT / "src" / "spotify_ai" / "services" / "playlist_export.py"
STORE_SOURCE = ROOT / "src" / "spotify_ai" / "db" / "playlist_copies.py"
TRANSFER_SOURCE = ROOT / "src" / "spotify_ai" / "playlist_studio" / "transfer.py"
EXPORTS_SOURCE = ROOT / "src" / "spotify_ai" / "playlist_studio" / "exports.py"
TEMPLATE = ROOT / "src" / "spotify_ai" / "web" / "templates" / "playlist_transfer.html"

#: The stamp every deterministic assertion is built with.
STAMP = datetime(2026, 9, 29, 12, 0, 0, tzinfo=UTC)

#: Rows that make each format's escaping matter: an ordinary row, a row whose
#: names carry the CSV delimiters and an M3U line break, a row with no measured
#: duration, and a membership whose track is gone (no URI, no track id).
TRICKY_ROWS: tuple[ExportRow, ...] = (
    ExportRow(
        position=1,
        artist="Radiohead",
        title="Weird Fishes",
        duration_ms=213000,
        spotify_uri="spotify:track:a",
        track_id=100,
    ),
    ExportRow(
        position=2,
        artist='Comma, Quote "And"',
        title="Line one\nLine two",
        duration_ms=None,
        spotify_uri="spotify:track:b",
        track_id=101,
    ),
    ExportRow(
        position=3,
        artist="Unmeasured",
        title="No duration",
        duration_ms=None,
        spotify_uri="spotify:track:c",
        track_id=102,
    ),
    ExportRow(
        position=4,
        artist="(unknown)",
        title="(unknown)",
        duration_ms=None,
        spotify_uri="",
        track_id=None,
    ),
)


# ---------------------------------------------------------------------------
# The three formats, and their three readers
# ---------------------------------------------------------------------------


class TestTheExportFormats:
    """Every renderer has a reader, and the reader is what validates the file."""

    @pytest.mark.parametrize("fmt", EXPORT_FORMATS)
    def test_a_rendered_export_parses_back_to_the_rows_it_was_built_from(
        self, fmt: str
    ) -> None:
        text_out = render_export(
            fmt,
            TRICKY_ROWS,
            playlist_id=7,
            playlist_name="Focus & Flow",
            exported_at=STAMP,
        )
        assert verify_export(fmt, text_out.encode("utf-8"), TRICKY_ROWS) == len(
            TRICKY_ROWS
        )

    @pytest.mark.parametrize("fmt", EXPORT_FORMATS)
    def test_verification_refuses_a_file_that_lost_a_row(self, fmt: str) -> None:
        text_out = render_export(
            fmt,
            TRICKY_ROWS,
            playlist_id=7,
            playlist_name="Focus",
            exported_at=STAMP,
        )
        with pytest.raises(ExportVerificationError, match="expected 3"):
            verify_export(fmt, text_out.encode("utf-8"), TRICKY_ROWS[:3])

    def test_csv_is_read_back_with_the_stdlib_csv_module(self) -> None:
        text_out = export_rules.render_csv(TRICKY_ROWS)
        parsed = list(csv.DictReader(io.StringIO(text_out)))
        assert tuple(parsed[0]) == CSV_COLUMNS
        assert len(parsed) == len(TRICKY_ROWS)
        # The quote, the comma and the newline survive because csv escaped them.
        assert parsed[1]["artist"] == 'Comma, Quote "And"'
        assert parsed[1]["title"] == "Line one\nLine two"
        assert parsed[1]["duration_ms"] == ""
        assert parse_export("csv", text_out)[1].duration_ms is None

    def test_csv_refuses_a_header_whose_columns_moved(self) -> None:
        moved = "artist,position,title,duration_ms,spotify_uri,track_id\nA,1,T,,,\n"
        with pytest.raises(ExportError, match="CSV header"):
            parse_export("csv", moved)

    def test_m3u_is_read_back_line_by_line(self) -> None:
        text_out = export_rules.render_m3u(TRICKY_ROWS)
        lines = text_out.splitlines()
        assert lines[0] == "#EXTM3U"
        assert lines.count("#EXTM3U") == 1
        locations = [line for line in lines if line and not line.startswith("#")]
        assert locations == [row.spotify_uri or row.label for row in TRICKY_ROWS]
        parsed = parse_export("m3u", text_out)
        assert [row.spotify_uri for row in parsed] == [
            "spotify:track:a",
            "spotify:track:b",
            "spotify:track:c",
            "",
        ]
        assert parsed[0].duration_ms == 213000
        assert parsed[1].duration_ms is None

    def test_m3u_keeps_every_row_on_one_line(self) -> None:
        """A line-based format has no way to carry a title's newline."""
        text_out = export_rules.render_m3u(TRICKY_ROWS)
        assert len(text_out.splitlines()) == 1 + 2 * len(TRICKY_ROWS)
        assert "Line one Line two" in text_out
        assert "Line one\nLine two" not in text_out

    def test_m3u_carries_whole_seconds_because_that_is_the_format(self) -> None:
        """Found against the live library: 158,173 ms is spelled ``158``.

        The first real export of a real playlist failed verification on exactly
        this — a duration that is not a whole number of seconds cannot be spelled
        in ``#EXTINF``, so the comparison is made at the format's precision.
        """
        rows = (
            ExportRow(
                position=1,
                artist="A",
                title="T",
                duration_ms=158173,
                spotify_uri="spotify:track:x",
                track_id=1,
            ),
        )
        text_out = export_rules.render_m3u(rows)
        assert "#EXTINF:158,A - T" in text_out
        assert verify_export("m3u", text_out, rows) == 1
        assert parse_export("m3u", text_out)[0].duration_ms == 158000

    def test_json_is_read_back_with_the_stdlib_json_module(self) -> None:
        text_out = export_rules.render_json(
            TRICKY_ROWS,
            playlist_id=7,
            playlist_name="Focus",
            exported_at=STAMP,
        )
        payload = json.loads(text_out)
        assert payload["playlist"] == {"id": 7, "name": "Focus", "rows": 4}
        assert payload["format"] == "json"
        assert payload["tracks"][3]["spotify_uri"] == ""
        assert payload["tracks"][3]["track_id"] is None
        assert parse_export("json", text_out)[1].title == "Line one\nLine two"

    def test_json_refuses_text_that_is_not_json(self) -> None:
        with pytest.raises(ExportError, match="not valid JSON"):
            parse_export("json", "{not json")

    def test_an_unknown_format_is_named_with_the_three_that_exist(self) -> None:
        with pytest.raises(ExportError, match="csv, m3u, json"):
            export_rules.format_def("pdf")
        assert export_rules.is_export_format("csv")
        assert not export_rules.is_export_format("pdf")

    def test_the_formats_carry_a_media_type_and_an_extension(self) -> None:
        assert {
            fmt: export_rules.format_def(fmt).extension for fmt in EXPORT_FORMATS
        } == {
            "csv": "csv",
            "m3u": "m3u",
            "json": "json",
        }
        assert export_rules.format_def("csv").media_type.startswith("text/csv")

    def test_renumber_makes_a_copy_s_positions_its_own(self) -> None:
        sparse = (
            ExportRow(position=5, artist="A", title="T"),
            ExportRow(position=9, artist="B", title="U"),
        )
        assert [row.position for row in renumber(sparse)] == [1, 2]
        assert [row.title for row in renumber(sparse)] == ["T", "U"]

    def test_the_key_is_a_folder_per_playlist_under_the_exports_prefix(self) -> None:
        key = export_rules.export_key(
            "csv",
            playlist_id=42,
            playlist_name="Focus & Flow",
            exported_at=STAMP,
        )
        assert key == "exports/playlists/42/focus-flow_20260929T120000.csv"
        assert key.startswith(export_rules.EXPORT_KEY_PREFIX + "/")
        assert export_rules.EXPORT_KEY_PREFIX.startswith("exports/")

    def test_a_hostile_name_never_reaches_the_key(self) -> None:
        key = export_rules.export_key(
            "json",
            playlist_id=1,
            playlist_name="../../etc/passwd",
            exported_at=STAMP,
        )
        assert key == "exports/playlists/1/etc-passwd_20260929T120000.json"
        assert ".." not in key


# ---------------------------------------------------------------------------
# The writer: the bucket, and never a temporary directory
# ---------------------------------------------------------------------------


class FakeStorage:
    """An in-memory bucket: it stores the bytes and hands them back.

    ``download_fileobj`` is implemented on purpose, so the writer's read-back is a
    genuine round trip through storage rather than a re-read of what it rendered.
    """

    _provider = "google"

    def __init__(self, bucket: str = "campaign-exports", *, sign: bool = True) -> None:
        self._bucket = bucket
        self.objects: dict[str, bytes] = {}
        self.uploads: list[str] = []
        self._sign = sign

    def upload_fileobj(self, file_obj: Any, key: str) -> None:
        self.uploads.append(key)
        self.objects[key] = file_obj.getvalue()

    def download_fileobj(self, key: str) -> io.BytesIO:
        return io.BytesIO(self.objects[key])

    def signed_download_url(self, key: str, ttl_minutes: int = 15) -> str:
        if not self._sign:
            raise RuntimeError("credentials cannot sign")
        return f"https://storage.example/{self._bucket}/{key}"


class TestTheWriterStoresItInTheBucket:
    """The target path, the upload, and the read-back that proves the file."""

    @pytest.mark.parametrize("fmt", EXPORT_FORMATS)
    def test_the_stored_object_parses_back_to_the_rows(self, fmt: str) -> None:
        storage = FakeStorage()
        result = export_playlist(
            storage,
            playlist_id=7,
            playlist_name="Focus & Flow",
            rows=list(TRICKY_ROWS),
            fmt=fmt,
            exported_at=STAMP,
        )
        assert result.read_back == "storage"
        assert result.key in storage.objects
        stored = storage.objects[result.key]
        assert verify_export(fmt, stored, TRICKY_ROWS) == len(TRICKY_ROWS)
        assert result.rows == len(TRICKY_ROWS)
        assert result.bytes == len(stored)
        assert result.bucket == "campaign-exports"
        assert result.provider == "google"

    def test_the_key_lands_under_the_exports_prefix_p0_5_configured(self) -> None:
        storage = FakeStorage()
        result = export_playlist(
            storage,
            playlist_id=7,
            playlist_name="Focus",
            rows=list(TRICKY_ROWS),
            fmt="csv",
            exported_at=STAMP,
        )
        assert result.key == "exports/playlists/7/focus_20260929T120000.csv"
        assert storage.uploads == [result.key]

    def test_an_unconfigured_bucket_is_refused_before_anything_is_uploaded(
        self,
    ) -> None:
        storage = FakeStorage(bucket="")
        with pytest.raises(ExportStorageError, match="no export bucket is configured"):
            export_playlist(
                storage,
                playlist_id=1,
                playlist_name="Focus",
                rows=list(TRICKY_ROWS),
                fmt="csv",
            )
        assert storage.uploads == []

    def test_the_real_settings_have_no_bucket_here_so_the_writer_refuses(self) -> None:
        """The worktree's own answer: refuse, never fall back to a temp path."""
        from spotify_ai.config.settings import Settings

        storage = FakeStorage(bucket=Settings().gcp_storage_bucket)
        with pytest.raises(ExportStorageError):
            export_playlist(
                storage,
                playlist_id=1,
                playlist_name="Focus",
                rows=list(TRICKY_ROWS),
                fmt="m3u",
            )

    def test_an_upload_the_bucket_refuses_becomes_a_stated_error(self) -> None:
        class Refusing(FakeStorage):
            def upload_fileobj(self, file_obj: Any, key: str) -> None:
                raise RuntimeError("403 bucket does not exist")

        with pytest.raises(ExportStorageError, match="refused the upload"):
            export_playlist(
                Refusing(),
                playlist_id=1,
                playlist_name="Focus",
                rows=list(TRICKY_ROWS),
                fmt="csv",
            )

    def test_without_a_read_back_it_parses_the_bytes_it_uploaded(self) -> None:
        class NoDownload(FakeStorage):
            def download_fileobj(self, key: str) -> Any:
                raise NotImplementedError("not implemented by this provider")

        storage = NoDownload()
        result = export_playlist(
            storage,
            playlist_id=1,
            playlist_name="Focus",
            rows=list(TRICKY_ROWS),
            fmt="csv",
            exported_at=STAMP,
        )
        assert result.read_back == "uploaded-bytes"
        assert verify_export("csv", result.content, TRICKY_ROWS) == len(TRICKY_ROWS)

    def test_a_signed_url_is_returned_when_the_credentials_can_sign(self) -> None:
        result = export_playlist(
            FakeStorage(),
            playlist_id=1,
            playlist_name="Focus",
            rows=list(TRICKY_ROWS),
            fmt="json",
            exported_at=STAMP,
        )
        assert result.signed_url and result.signed_url.endswith(result.key)

    def test_an_unsignable_bucket_returns_the_bytes_instead(self) -> None:
        result = export_playlist(
            FakeStorage(sign=False),
            playlist_id=1,
            playlist_name="Focus",
            rows=list(TRICKY_ROWS),
            fmt="json",
            exported_at=STAMP,
        )
        assert result.signed_url is None
        assert result.content and result.stored

    def test_the_writer_never_names_a_temporary_directory(self) -> None:
        """KI-005 was exports having nowhere to go; a temp path is the bug, not the fix.

        The acceptance quotes ``/tmp``, so that word is in the module's prose;
        what must not be there is any machinery that *uses* a temporary file —
        and the only byte buffer is the one handed to storage.
        """
        source = WRITER_SOURCE.read_text(encoding="utf-8")
        for forbidden in (
            "import tempfile",
            "tempfile.",
            "mkstemp",
            "NamedTemporaryFile",
            "TemporaryDirectory",
            "gettempdir",
        ):
            assert forbidden not in source, forbidden
        # No file is opened at all: the bytes go to storage from memory.
        assert "open(" not in source
        assert "BytesIO" in source


# ---------------------------------------------------------------------------
# The copy's own rules (no database)
# ---------------------------------------------------------------------------


class TestTheCopyRules:
    """The name, the renumbering, and a preview that writes nothing."""

    def test_the_first_free_name_wins_and_the_next_ones_count(self) -> None:
        assert transfer.copy_name("Focus", []) == "Focus (copy)"
        assert transfer.copy_name("Focus", ["focus (copy)"]) == "Focus (copy) 2"
        assert (
            transfer.copy_name("Focus", ["Focus (copy)", "Focus (copy) 2"])
            == "Focus (copy) 3"
        )

    def test_the_name_comparison_ignores_case_and_surrounding_space(self) -> None:
        assert transfer.copy_name("Focus", ["  FOCUS (COPY)  "]) == "Focus (copy) 2"

    def test_a_preview_reports_that_it_writes_nothing(self) -> None:
        preview = transfer.copy_preview(
            source_playlist_id=7,
            source_name="Focus",
            rows=TRICKY_ROWS,
            existing_names=[],
        )
        assert preview.writes is False
        assert preview.rows == len(TRICKY_ROWS)
        assert preview.target_name == "Focus (copy)"
        assert [row.position for row in preview.sample] == [1, 2, 3, 4]
        assert any("Nothing is written" in line for line in preview.statements)
        assert any(
            "records the playlist it was copied from" in line
            for line in preview.statements
        )

    def test_the_sample_is_bounded_and_says_it_was(self) -> None:
        preview = transfer.copy_preview(
            source_playlist_id=7,
            source_name="Focus",
            rows=TRICKY_ROWS,
            existing_names=[],
            sample_limit=2,
        )
        assert len(preview.sample) == 2
        assert preview.rows == 4
        assert preview.sample_truncated is True

    def test_an_empty_playlist_previews_as_an_empty_copy(self) -> None:
        preview = transfer.copy_preview(
            source_playlist_id=2,
            source_name="Empty",
            rows=(),
            existing_names=[],
        )
        assert preview.rows == 0
        assert preview.sample == ()
        assert preview.sample_truncated is False

    def test_the_spotify_transfer_is_not_offered_and_says_why(self) -> None:
        offered, note = transfer.spotify_transfer_state(
            measured=True, enabled=False, reason="playlist-modify-private is absent"
        )
        assert offered is False
        assert "playlist-modify-private is absent" in note
        assert "D-9" in note

        unmeasured_offered, unmeasured_note = transfer.spotify_transfer_state(
            measured=False, enabled=False
        )
        assert unmeasured_offered is False
        assert "D-9" in unmeasured_note

    def test_the_copy_ops_vocabulary_is_this_item_s_plus_d5_s(self) -> None:
        """Every editing operation is classified: it produces a copy, or it cannot.

        ``normalize`` (D-11) reorders a playlist in place and never produces a new
        row set, so no copy can carry it as provenance — and ``COPY_OPS`` is also a
        CHECK constraint in migration 016, so admitting it there would mean a
        migration.  The exclusion is asserted to be *live*, not stale: a name that
        is no longer an editing op would be a silent loosening of this ratchet.
        """
        cannot_produce_a_copy = {"normalize"}
        assert cannot_produce_a_copy <= set(EDIT_OPS)
        assert set(COPY_OPS) == {
            "copy",
            *(op for op in EDIT_OPS if op not in cannot_produce_a_copy),
        }
        assert transfer.COPY_OP == "copy"


# ---------------------------------------------------------------------------
# The store, against a real table in a rolled-back transaction
# ---------------------------------------------------------------------------

#: The scratch playlists.  Their ids are deliberately far above the sequence's
#: first value: the store *inserts* ``user_playlists`` rows, and a scratch
#: sequence that started where the seeded ids live would collide with them.
LIVE_PLAYLIST_ID = 9001
EMPTY_PLAYLIST_ID = 9002


@pytest.fixture
def copy_tables(live_engine: Any) -> Any:
    """A scratch schema with the real ORM tables, rolled back after the test.

    The DDL is the **ORM's own** (``Artist``/``Album``/``Track``/
    ``UserPlaylist``/``PlaylistTrack``, then ``PlaylistCopy``) rather than
    hand-rolled, because the store *writes* through the ORM and a scratch table
    missing one mapped column would fail for a reason that is not the store's.
    Everything runs on one connection inside one transaction that is rolled back
    at teardown, so neither the schema nor a row persists — and migration 016 is
    never applied here.
    """

    state: dict[str, Any] = {}

    async def setup() -> None:
        conn = await live_engine.connect()
        transaction = await conn.begin()
        schema = f"studio_scratch_{uuid.uuid4().hex[:8]}"
        state.update(conn=conn, transaction=transaction, schema=schema)
        await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        await conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
        for table in (
            Artist.__table__,
            Album.__table__,
            Track.__table__,
            UserPlaylist.__table__,
            PlaylistTrack.__table__,
        ):
            await conn.run_sync(table.create)
        # ``studio.playlist_copies`` is built **here** and not adopted from migration
        # 016 (the fixture's contract: this test never depends on the migration
        # having run).  The migrated table is dropped inside this transaction and
        # rebuilt from the model, so the copy table's own foreign keys resolve
        # inside the scratch schema — a table that already existed would carry
        # ``REFERENCES public.user_playlists`` and the store's inserts would fail
        # for a reason that is not the store's.  The drop is rolled back with
        # everything else.
        await conn.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{STUDIO_SCHEMA}"'))
        await conn.execute(
            text(f'DROP TABLE IF EXISTS "{STUDIO_SCHEMA}".playlist_copies')
        )
        await conn.run_sync(PlaylistCopy.__table__.create)

        await conn.execute(
            text(
                "INSERT INTO artists (id, spotify_uri, name, genres)"
                " VALUES (1, 'spotify:artist:1', 'Alpha', '[]'::json)"
            )
        )
        await conn.execute(
            text(
                "INSERT INTO albums (id, spotify_uri, name)"
                " VALUES (1, 'spotify:album:1', 'Alpha Album')"
            )
        )
        for track_id, uri, title in (
            (100, "spotify:track:100", "Track One"),
            (101, "spotify:track:101", "Track Two"),
        ):
            await conn.execute(
                text(
                    "INSERT INTO tracks (id, spotify_uri, name, artist_id, album_id,"
                    " duration_ms) VALUES (:id, :uri, :title, 1, 1, 213000)"
                ),
                {"id": track_id, "uri": uri, "title": title},
            )
        await conn.execute(
            text(
                "INSERT INTO user_playlists (id, name, track_count)"
                " VALUES (:id, 'Scratch Playlist', 3), (:empty, 'Empty', 0)"
            ),
            {"id": LIVE_PLAYLIST_ID, "empty": EMPTY_PLAYLIST_ID},
        )
        for position, track_id in ((1, 100), (2, 101), (3, None)):
            await conn.execute(
                text(
                    "INSERT INTO playlist_tracks (playlist_id, track_id, position)"
                    " VALUES (:p, :t, :pos)"
                ),
                {"p": LIVE_PLAYLIST_ID, "t": track_id, "pos": position},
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


class TestTheStoreAgainstARealTable:
    """The acceptance clause: a new row set, and its link back to the source."""

    def test_the_read_carries_the_playlist_s_own_length_and_its_rows(
        self, copy_tables: Any
    ) -> None:
        async def check(session: AsyncSession) -> playlist_copies.CopySource:
            return await playlist_copies.copy_source(session, LIVE_PLAYLIST_ID)

        source = copy_tables(check)
        assert source.name == "Scratch Playlist"
        assert source.rows_total == 3
        assert source.rows_read == 3
        assert source.truncated is False
        assert [row.position for row in source.rows] == [1, 2, 3]
        assert [row.spotify_uri for row in source.rows] == [
            "spotify:track:100",
            "spotify:track:101",
            "",
        ]

    def test_a_playlist_that_is_not_there_is_not_an_empty_one(
        self, copy_tables: Any
    ) -> None:
        async def check(session: AsyncSession) -> None:
            with pytest.raises(playlist_copies.CopySourceMissing):
                await playlist_copies.copy_source(session, 999999)

        copy_tables(check)

    def test_an_empty_playlist_reads_as_an_empty_source(self, copy_tables: Any) -> None:
        async def check(session: AsyncSession) -> playlist_copies.CopySource:
            return await playlist_copies.copy_source(session, EMPTY_PLAYLIST_ID)

        source = copy_tables(check)
        assert source.rows_total == 0
        assert source.rows == ()
        assert source.truncated is False

    def test_a_copy_is_a_new_row_set_with_a_provenance_link(
        self, copy_tables: Any
    ) -> None:
        async def check(session: AsyncSession) -> tuple[int, Any, int]:
            source = await playlist_copies.copy_source(session, LIVE_PLAYLIST_ID)
            new_id = await playlist_copies.create_copy(
                session,
                source_playlist_id=LIVE_PLAYLIST_ID,
                name="Scratch Playlist (copy)",
                rows=source.rows,
            )
            assert new_id != LIVE_PLAYLIST_ID
            provenance = await playlist_copies.copy_provenance(session, new_id)
            rows = await playlist_copies.copied_row_count(session, new_id)
            return new_id, provenance, rows

        new_id, provenance, rows = copy_tables(check)
        assert rows == 3
        assert provenance is not None
        assert provenance.copy_playlist_id == new_id
        assert provenance.source_playlist_id == LIVE_PLAYLIST_ID
        assert provenance.op == "copy"
        assert provenance.copied_rows == 3

    def test_the_copy_s_rows_are_the_source_s_in_order(self, copy_tables: Any) -> None:
        async def check(session: AsyncSession) -> list[Any]:
            source = await playlist_copies.copy_source(session, LIVE_PLAYLIST_ID)
            new_id = await playlist_copies.create_copy(
                session,
                source_playlist_id=LIVE_PLAYLIST_ID,
                name="Copy",
                rows=source.rows,
            )
            result = await session.execute(
                text(
                    "SELECT position, track_id FROM playlist_tracks"
                    " WHERE playlist_id = :p ORDER BY position"
                ),
                {"p": new_id},
            )
            return list(result.all())

        copied = copy_tables(check)
        assert [(int(p), t) for p, t in copied] == [(1, 100), (2, 101), (3, None)]

    def test_a_copy_with_no_provenance_is_detectable(self, copy_tables: Any) -> None:
        async def check(session: AsyncSession) -> tuple[bool, bool]:
            linked = await playlist_copies.create_copy(
                session,
                source_playlist_id=LIVE_PLAYLIST_ID,
                name="Linked",
                rows=(ExportRow(position=1, artist="A", title="T", track_id=100),),
            )
            orphan = await playlist_copies.create_copy(
                session,
                source_playlist_id=None,
                name="No source",
                rows=(ExportRow(position=1, artist="A", title="T", track_id=100),),
            )
            return (
                await playlist_copies.has_provenance(session, linked),
                await playlist_copies.has_provenance(session, orphan),
            )

        linked_has, orphan_has = copy_tables(check)
        assert linked_has is True
        # A copy with no source still carries its row — and it says so, which is
        # what makes the acceptance checkable rather than assumed.
        assert orphan_has is True

    def test_the_copies_of_a_source_are_listed(self, copy_tables: Any) -> None:
        async def check(session: AsyncSession) -> tuple[int, ...]:
            first = await playlist_copies.create_copy(
                session,
                source_playlist_id=LIVE_PLAYLIST_ID,
                name="First",
                rows=(),
            )
            second = await playlist_copies.create_copy(
                session,
                source_playlist_id=LIVE_PLAYLIST_ID,
                name="Second",
                rows=(),
            )
            assert first != second
            return await playlist_copies.copies_of(session, LIVE_PLAYLIST_ID)

        copies = copy_tables(check)
        assert len(copies) == 2

    def test_an_unknown_operation_is_refused(self, copy_tables: Any) -> None:
        async def check(session: AsyncSession) -> None:
            with pytest.raises(ValueError, match="unknown copy operation"):
                await playlist_copies.create_copy(
                    session,
                    source_playlist_id=LIVE_PLAYLIST_ID,
                    name="Bad op",
                    rows=(),
                    op="delete",
                )

        copy_tables(check)

    def test_a_missing_source_is_refused_rather_than_linked_to_nothing(
        self, copy_tables: Any
    ) -> None:
        async def check(session: AsyncSession) -> None:
            with pytest.raises(playlist_copies.CopySourceMissing):
                await playlist_copies.create_copy(
                    session,
                    source_playlist_id=999999,
                    name="Ghost",
                    rows=(),
                )

        copy_tables(check)

    def test_the_existing_names_are_all_of_them(self, copy_tables: Any) -> None:
        async def check(session: AsyncSession) -> list[str]:
            return await playlist_copies.existing_names(session)

        names = copy_tables(check)
        assert sorted(names) == ["Empty", "Scratch Playlist"]

    def test_the_copy_name_avoids_a_clash_the_database_would_not_notice(
        self, copy_tables: Any
    ) -> None:
        async def check(session: AsyncSession) -> str:
            names = await playlist_copies.existing_names(session)
            return transfer.copy_name("Scratch Playlist", names)

        assert copy_tables(check) == "Scratch Playlist (copy)"


# ---------------------------------------------------------------------------
# The migration (read only)
# ---------------------------------------------------------------------------


def _migration_sql() -> str:
    return MIGRATION.read_text(encoding="utf-8")


def _table_body(sql: str) -> str:
    return sql.split("studio.playlist_copies (", 1)[1].split("\n);", 1)[0]


class TestTheMigration:
    """016 is additive and idempotent, and it matches the ORM model (D-8)."""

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
        assert "CREATE SCHEMA IF NOT EXISTS studio;" in sql
        assert "CREATE TABLE IF NOT EXISTS studio.playlist_copies" in sql

    def test_it_creates_exactly_the_columns_the_model_declares(self) -> None:
        declared = {
            match.group(1).lower()
            for match in re.finditer(
                r"(?m)^\s*([a-z_]+)\s+(?:INTEGER|VARCHAR|TIMESTAMPTZ)\b",
                _table_body(_migration_sql()),
            )
        }
        assert declared == {column.name for column in PlaylistCopy.__table__.columns}

    def test_the_foreign_keys_are_the_model_s_own_targets(self) -> None:
        sql = re.sub(r"\s+", " ", _migration_sql())
        for column in PlaylistCopy.__table__.columns:
            for key in column.foreign_keys:
                target = key.target_fullname
                assert f"REFERENCES {target.replace('.', ' (')}" in sql, target

    def test_the_check_constraint_is_the_model_s_own_shape(self) -> None:
        sql = re.sub(r"\s+", "", _migration_sql())
        shape = re.sub(r"\s+", "", COPY_OP_SHAPE)
        assert shape in sql
        assert "ck_playlist_copies_op" in sql

    def test_the_rollback_drops_what_the_migration_created(self) -> None:
        rollback = ROLLBACK.read_text(encoding="utf-8")
        assert "DROP TABLE IF EXISTS studio.playlist_copies;" in rollback
        assert "DROP SCHEMA IF EXISTS studio;" in rollback

    def test_the_model_puts_the_table_outside_public(self) -> None:
        """The drift guard and ``env_check`` hash ``public`` only (016's header)."""
        assert PlaylistCopy.__table__.schema == STUDIO_SCHEMA == "studio"


# ---------------------------------------------------------------------------
# The routes (store stubbed, no database)
# ---------------------------------------------------------------------------


class _Session:
    """A session stub that records the commits the routes ask for."""

    def __init__(self) -> None:
        self.commits = 0

    async def commit(self) -> None:
        self.commits += 1

    async def rollback(self) -> None:
        return None


def _client(
    monkeypatch: pytest.MonkeyPatch, *, db_available: bool = True
) -> TestClient:
    app = FastAPI()
    app.state.db_available = db_available
    app.include_router(pages.router)
    app.dependency_overrides[get_db] = lambda: _Session()
    return TestClient(app, raise_server_exceptions=False, follow_redirects=False)


def _stub_source(
    monkeypatch: pytest.MonkeyPatch,
    *,
    name: str = "Scratch Playlist",
    rows: tuple[ExportRow, ...] = TRICKY_ROWS,
    rows_total: int | None = None,
    missing: bool = False,
    provenance: Any = None,
    calls: list[str] | None = None,
) -> None:
    """Stand in for the store's reads, recording that the route asked for them."""

    async def copy_source(db: Any, playlist_id: int, limit: int = 5000) -> Any:
        if calls is not None:
            calls.append("copy_source")
        if missing:
            raise playlist_copies.CopySourceMissing(
                f"no playlist with id {playlist_id}"
            )
        return playlist_copies.CopySource(
            playlist_id=playlist_id,
            name=name,
            rows_total=len(rows) if rows_total is None else rows_total,
            rows=rows,
        )

    async def playlist_names(db: Any) -> list[str]:
        if calls is not None:
            calls.append("playlist_names")
        return []

    async def copy_provenance(db: Any, playlist_id: int) -> Any:
        if calls is not None:
            calls.append("copy_provenance")
        return provenance

    monkeypatch.setattr(pages, "copy_source", copy_source)
    monkeypatch.setattr(pages, "playlist_names", playlist_names)
    monkeypatch.setattr(pages, "copy_provenance", copy_provenance)


class TestTheRoutes:
    """The copy page writes nothing; the POST is the write; the export stores."""

    @pytest.mark.parametrize(
        ("path", "method"),
        [
            ("/playlist/{playlist_id}/copy", "GET"),
            ("/playlist/{playlist_id}/copy", "POST"),
            ("/playlist/{playlist_id}/export", "GET"),
        ],
    )
    def test_the_d8_routes_are_pages_not_api_endpoints(
        self, path: str, method: str
    ) -> None:
        route = next(
            route
            for route in pages.router.routes
            if getattr(route, "path", None) == path and method in route.methods
        )
        assert route.include_in_schema is False

    def test_the_preview_page_shows_the_copy_and_writes_nothing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[str] = []
        _stub_source(monkeypatch, calls=calls)

        async def never(*args: Any, **kwargs: Any) -> int:
            raise AssertionError("the preview must not write")

        monkeypatch.setattr(pages, "create_copy", never)
        client = _client(monkeypatch)
        response = client.get(f"/playlist/{LIVE_PLAYLIST_ID}/copy")
        assert response.status_code == 200
        assert "Scratch Playlist (copy)" in response.text
        assert "Nothing is written until this preview is confirmed." in response.text
        assert "create_copy" not in calls
        assert calls == ["copy_source", "playlist_names", "copy_provenance"]

    def test_the_preview_page_shows_a_copy_s_own_provenance(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The link the acceptance asks for is readable in the app, not only stored."""
        _stub_source(
            monkeypatch,
            provenance=playlist_copies.CopyProvenance(
                copy_playlist_id=LIVE_PLAYLIST_ID,
                source_playlist_id=77,
                op="copy",
                copied_rows=4,
                created_at=STAMP,
            ),
        )
        client = _client(monkeypatch)
        response = client.get(f"/playlist/{LIVE_PLAYLIST_ID}/copy")
        assert response.status_code == 200
        assert 'data-testid="transfer-provenance"' in response.text
        assert "copied from playlist 77" in response.text

    def test_a_failed_provenance_read_does_not_break_the_page(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_source(monkeypatch)

        async def broken(db: Any, playlist_id: int) -> Any:
            raise RuntimeError("column does not exist")

        monkeypatch.setattr(pages, "copy_provenance", broken)
        client = _client(monkeypatch)
        response = client.get(f"/playlist/{LIVE_PLAYLIST_ID}/copy")
        assert response.status_code == 200
        assert 'data-testid="transfer-provenance"' not in response.text
        assert "Scratch Playlist (copy)" in response.text

    def test_the_preview_page_404s_for_a_playlist_that_is_not_there(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_source(monkeypatch, missing=True)
        client = _client(monkeypatch)
        response = client.get("/playlist/999999/copy")
        assert response.status_code == 404
        assert "No such playlist" in response.text

    def test_the_confirm_post_writes_the_copy_and_redirects_to_it(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_source(monkeypatch)
        seen: dict[str, Any] = {}

        async def create_copy(db: Any, **kwargs: Any) -> int:
            seen.update(kwargs)
            return 4242

        monkeypatch.setattr(pages, "create_copy", create_copy)
        monkeypatch.setattr(
            pages, "invalidate_on_write", lambda reason: {"reason": reason}
        )
        client = _client(monkeypatch)
        response = client.post(f"/playlist/{LIVE_PLAYLIST_ID}/copy")
        assert response.status_code == 303
        assert (
            response.headers["location"]
            == f"/playlist/4242?copied_from={LIVE_PLAYLIST_ID}"
        )
        assert seen["source_playlist_id"] == LIVE_PLAYLIST_ID
        assert seen["name"] == "Scratch Playlist (copy)"
        assert len(seen["rows"]) == len(TRICKY_ROWS)

    def test_the_confirm_post_refuses_a_truncated_source(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_source(monkeypatch, rows_total=9000)

        async def never(*args: Any, **kwargs: Any) -> int:
            raise AssertionError("a partial copy must not be written")

        monkeypatch.setattr(pages, "create_copy", never)
        client = _client(monkeypatch)
        response = client.post(f"/playlist/{LIVE_PLAYLIST_ID}/copy")
        assert response.status_code == 409
        assert "not a copy of it" in response.json()["detail"]

    @pytest.mark.parametrize("fmt", EXPORT_FORMATS)
    def test_the_export_route_stores_a_real_file_and_redirects_to_it(
        self, monkeypatch: pytest.MonkeyPatch, fmt: str
    ) -> None:
        _stub_source(monkeypatch)
        storage = FakeStorage()
        monkeypatch.setattr(pages, "_export_storage", lambda: storage)
        client = _client(monkeypatch)
        response = client.get(f"/playlist/{LIVE_PLAYLIST_ID}/export?format={fmt}")
        assert response.status_code == 303
        key = next(iter(storage.objects))
        assert response.headers["location"].endswith(key)
        # The stored artefact is the file, and it parses back to the rows.
        assert verify_export(fmt, storage.objects[key], TRICKY_ROWS) == len(TRICKY_ROWS)

    def test_the_export_route_serves_the_bytes_when_it_cannot_sign(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_source(monkeypatch)
        monkeypatch.setattr(pages, "_export_storage", lambda: FakeStorage(sign=False))
        client = _client(monkeypatch)
        response = client.get(f"/playlist/{LIVE_PLAYLIST_ID}/export?format=csv")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/csv")
        assert "attachment" in response.headers["content-disposition"]
        assert response.headers["x-export-read-back"] == "storage"
        assert parse_export("csv", response.text)[0].title == "Weird Fishes"

    def test_the_export_route_reports_a_bucket_that_is_not_there(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_source(monkeypatch)

        def no_bucket() -> Any:
            raise ExportStorageError(
                "the export bucket is not reachable from this instance"
            )

        monkeypatch.setattr(pages, "_export_storage", no_bucket)
        client = _client(monkeypatch)
        response = client.get(f"/playlist/{LIVE_PLAYLIST_ID}/export?format=csv")
        assert response.status_code == 503
        assert "bucket" in response.json()["detail"]

    def test_the_export_route_refuses_a_source_it_could_not_read_whole(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An export of part of a playlist is not an export of it."""
        _stub_source(monkeypatch, rows_total=99999)
        storage = FakeStorage()
        monkeypatch.setattr(pages, "_export_storage", lambda: storage)
        client = _client(monkeypatch)
        response = client.get(f"/playlist/{LIVE_PLAYLIST_ID}/export?format=csv")
        assert response.status_code == 409
        assert "no file was written" in response.json()["detail"]
        assert storage.objects == {}

    def test_the_export_route_names_the_formats_it_has(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_source(monkeypatch)
        client = _client(monkeypatch)
        response = client.get(f"/playlist/{LIVE_PLAYLIST_ID}/export?format=pdf")
        assert response.status_code == 400
        assert "csv, m3u, json" in response.json()["detail"]

    def test_the_export_route_404s_for_a_playlist_that_is_not_there(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_source(monkeypatch, missing=True)
        client = _client(monkeypatch)
        assert client.get("/playlist/999999/export?format=csv").status_code == 404


# ---------------------------------------------------------------------------
# The surface, and the honest half
# ---------------------------------------------------------------------------


class TestTheTransferSurface:
    """The page is part of the web tree and offers the two affordances."""

    def test_the_template_is_part_of_the_web_tree(self) -> None:
        assert TEMPLATE.is_file()

    def test_the_playlist_page_links_the_transfer_surface(self) -> None:
        playlist_template = (
            ROOT / "src" / "spotify_ai" / "web" / "templates" / "playlist.html"
        ).read_text(encoding="utf-8")
        assert "/copy" in playlist_template
        assert "playlist-transfer-link" in playlist_template

    def test_the_template_offers_the_three_exports_and_the_copy_confirm(self) -> None:
        markup = TEMPLATE.read_text(encoding="utf-8")
        for fmt in EXPORT_FORMATS:
            assert f'/export?format={fmt}"' in markup
        assert 'action="/playlist/{{ playlist_id }}/copy"' in markup
        assert 'method="post"' in markup
        assert 'data-testid="transfer-spotify-state"' in markup


class TestTheDeferral:
    """The Spotify half is D-9's: stated, not stubbed, and never called here."""

    def test_no_module_here_makes_a_mutating_spotify_call(self) -> None:
        for path in (TRANSFER_SOURCE, EXPORTS_SOURCE, STORE_SOURCE, WRITER_SOURCE):
            source = path.read_text(encoding="utf-8")
            assert "spotify_service" not in source
            assert "create_playlist" not in source
            assert "requests.post" not in source
            assert "httpx" not in source

    def test_the_note_names_d9_and_the_scope_check(self) -> None:
        note = transfer.D9_WRITE_BACK_NOTE
        assert "D-9" in note
        assert "A-11" in note
        assert "export" in note
