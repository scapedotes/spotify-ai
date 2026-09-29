"""G-3 · Setlist Creator: a pasted setlist, as a playlist.

Roadmap acceptance (verbatim): *"A pasted setlist produces a playlist whose row
count equals the parsed track count (asserted); unmatched entries are listed
rather than dropped; if a setlist API is added, its source is recorded per row"*.

One class per clause, plus the layers that carry them:

* ``TestTheParse`` — the paste: what is a song line and what is the format.
* ``TestTheNormalisation`` — the keys both sides are compared by, and the
  *prefix* property the SQL filter is built on (asserted without a database).
* ``TestTheMatch`` — the three tiers, the deterministic pick among releases, and
  the ambiguous line that is left unmatched rather than guessed.
* ``TestThePlaylist`` — the acceptance itself: the row count equals the parsed
  count and cannot not; the unmatched lines are the playlist's own rows.
* ``TestTheProvenance`` — the per-row source, and the registry a future API adds
  itself to.
* ``TestTheStatement`` — the bound parameters and the escaping of the one query.
* ``TestThePage`` — the route, offline and with a stub session, no database.
* ``TestLiveDatabase`` — the acceptance measured on the campaign's own store:
  real catalogue rows, real unmatched lines, one read-only transaction.
"""

import asyncio

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from spotify_ai.db.queries import setlist_catalogue_candidates
from spotify_ai.db.session import async_engine, get_db
from spotify_ai.services import setlist_creator as sc
from spotify_ai.web import setlist_routes

PASTE = """
1. The Cure - Plainsong
2. The Cure - Pictures of You
3. The Cure - Lovesong
[Encore]
The Cure - Just Like Heaven
Gorillaz\tClint Eastwood
Gorillaz | Feel Good Inc.
Notarealartist - Nonexistent Song
Untitled Mystery Track
"""


# ---------------------------------------------------------------------------
# A stub session, so the page can be tested without a database
# ---------------------------------------------------------------------------


class _StubResult:
    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    def all(self) -> list[dict]:
        return list(self._rows)


class _StubSession:
    """The two methods ``build_from_paste`` uses, and nothing else."""

    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows
        self.statements: list[object] = []

    async def execute(self, statement: object) -> _StubResult:
        self.statements.append(statement)
        return _StubResult(self.rows)


def _row(track_id: int, artist: str, title: str, **extra: object) -> dict:
    return {
        "track_id": track_id,
        "artist": artist,
        "title": title,
        "duration_ms": extra.get("duration_ms", 200000),
        "spotify_uri": extra.get("spotify_uri", f"spotify:track:{track_id}"),
    }


# ---------------------------------------------------------------------------
# The paste
# ---------------------------------------------------------------------------


class TestTheParse:
    def test_every_song_line_becomes_one_entry_in_order(self) -> None:
        entries = sc.parse_setlist(PASTE)
        assert [entry.title for entry in entries] == [
            "Plainsong",
            "Pictures of You",
            "Lovesong",
            "Just Like Heaven",
            "Clint Eastwood",
            "Feel Good Inc.",
            "Nonexistent Song",
            "Untitled Mystery Track",
        ]
        assert [entry.position for entry in entries] == list(range(1, 9))

    def test_a_leading_list_number_is_not_part_of_the_title(self) -> None:
        entries = sc.parse_setlist("1. The Cure - Plainsong\n2) Gorillaz - DARE")
        assert [(e.artist, e.title) for e in entries] == [
            ("The Cure", "Plainsong"),
            ("Gorillaz", "DARE"),
        ]

    def test_a_section_marker_is_not_a_song(self) -> None:
        # ``[Encore]`` and a bare ``Encore:`` are the setlist's structure, not
        # its songs, and neither may become a row of the playlist.
        entries = sc.parse_setlist("[Encore]\nEncore:\nSet 2\nGorillaz - DARE")
        assert [entry.title for entry in entries] == ["DARE"]

    @pytest.mark.parametrize(
        "line",
        [
            "The Cure - Just Like Heaven",
            "The Cure – Just Like Heaven",
            "The Cure — Just Like Heaven",
            "The Cure | Just Like Heaven",
            "The Cure\tJust Like Heaven",
        ],
    )
    def test_every_separator_a_paste_carries_is_read(self, line: str) -> None:
        (entry,) = sc.parse_setlist(line)
        assert (entry.artist, entry.title) == ("The Cure", "Just Like Heaven")

    def test_the_first_separator_wins_so_a_title_keeps_its_own_dash(self) -> None:
        (entry,) = sc.parse_setlist("The Cure - Lovesong - Reprise")
        assert entry.title == "Lovesong - Reprise"

    def test_a_line_with_no_separator_is_all_title(self) -> None:
        (entry,) = sc.parse_setlist("Untitled Mystery Track")
        assert entry.artist == ""
        assert entry.title == "Untitled Mystery Track"

    def test_blank_lines_are_not_songs(self) -> None:
        assert sc.parse_setlist("\n\n   \n\n") == ()

    def test_a_rule_of_dashes_is_not_a_song(self) -> None:
        assert [e.title for e in sc.parse_setlist("---\n***\nGorillaz - DARE")] == [
            "DARE"
        ]

    def test_the_paste_is_capped_and_says_how_the_cap_bites(self) -> None:
        text = "\n".join(f"Artist {index} - Song {index}" for index in range(5))
        entries = sc.parse_setlist(text, limit=3)
        assert len(entries) == 3
        assert "longer than 200" in sc.truncated_reason(3)


# ---------------------------------------------------------------------------
# The keys both sides are compared by
# ---------------------------------------------------------------------------


class TestTheNormalisation:
    def test_case_and_spacing_and_typographic_quotes_fold_together(self) -> None:
        assert sc.normalize_name("  The   CURE ") == "the cure"
        assert sc.normalize_name("Don\u2019t Stop") == sc.normalize_name("Don't Stop")

    @pytest.mark.parametrize(
        ("pasted", "catalogue"),
        [
            ("Feel Good Inc. (Live)", "Feel Good Inc."),
            ("Plainsong - Remastered", "Plainsong"),
            ("Pictures of You (Live) [Remastered]", "Pictures Of You"),
            ("Song feat. Guest", "Song"),
            ("Song (feat. Guest)", "Song"),
            ("Song - Live Version", "Song"),
            ("Song [Bonus Track]", "Song"),
        ],
    )
    def test_a_stripped_title_is_a_prefix_of_the_catalogue_name(
        self, pasted: str, catalogue: str
    ) -> None:
        """The property the SQL filter is built on, asserted without a database.

        ``strip_decorations`` removes only a title's **suffix**, so the stripped
        form is a prefix of the name — which is what makes
        ``lower(btrim(name)) LIKE 'stripped%'`` a superset of the loose tier.
        """
        stripped = sc.strip_decorations(pasted).lower()
        assert catalogue.lower().startswith(stripped)
        assert sc.normalize_title(catalogue) == sc.normalize_title(pasted)

    def test_the_loose_key_ignores_a_title_decorations(self) -> None:
        assert sc.normalize_title("Feel Good Inc. (Live)") == sc.normalize_title(
            "Feel Good Inc."
        )


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------


def _catalogue() -> tuple[sc.CatalogueTrack, ...]:
    return tuple(
        sc.catalogue_from_rows(
            [
                _row(1, "The Cure", "Just Like Heaven"),
                _row(2, "The Cure", "Just Like Heaven (Live)"),
                _row(6, "The Cure", "Just Like Heaven"),
                _row(3, "Gorillaz", "Feel Good Inc."),
                _row(4, "Gorillaz", "Feel Good Inc. (Live)"),
                _row(7, "Some Cover Band", "Feel Good Inc."),
                _row(5, "Gorillaz", "DARE"),
            ]
        )
    )


class TestTheMatch:
    def test_an_exact_title_and_artist_matches(self) -> None:
        entries = sc.parse_setlist("Gorillaz - DARE")
        matches = sc.match_entries(entries, _catalogue())
        assert matches[1].kind == sc.MATCH_EXACT
        assert matches[1].track.track_id == 5

    def test_a_title_decorated_on_the_line_still_matches_loosely(self) -> None:
        # ``(Live at Glastonbury)`` is on the pasted line only; the catalogue
        # holds ``Feel Good Inc.`` and ``Feel Good Inc. (Live)``.
        entries = sc.parse_setlist("Gorillaz - Feel Good Inc. (Live at Glastonbury)")
        matches = sc.match_entries(entries, _catalogue())
        assert matches[1].kind == sc.MATCH_LOOSE
        # All the catalogue names sharing the loose key are candidates; the
        # lowest id is kept so the choice is repeatable.
        assert matches[1].track.track_id == 3

    def test_the_exact_tier_wins_over_the_loose_one(self) -> None:
        entries = sc.parse_setlist("The Cure - Just Like Heaven")
        matches = sc.match_entries(entries, _catalogue())
        assert matches[1].kind == sc.MATCH_EXACT
        assert matches[1].track.track_id == 1

    def test_several_releases_resolve_to_the_lowest_id_and_state_the_count(
        self,
    ) -> None:
        entries = sc.parse_setlist("The Cure - Just Like Heaven")
        matches = sc.match_entries(entries, _catalogue())
        assert matches[1].candidates == 2
        playlist = sc.build_playlist(entries, matches)
        assert playlist.rows[0].track_id == 1
        assert "2 catalogue rows carry it" in playlist.rows[0].why

    def test_a_title_only_line_matches_when_exactly_one_track_carries_it(self) -> None:
        entries = sc.parse_setlist("DARE")
        matches = sc.match_entries(entries, _catalogue())
        assert matches[1].kind == sc.MATCH_TITLE
        assert matches[1].track.track_id == 5

    def test_a_title_only_line_with_two_carriers_is_left_unmatched(self) -> None:
        entries = sc.parse_setlist("Feel Good Inc.")
        assert sc.match_entries(entries, _catalogue()) == {}

    def test_a_line_the_catalogue_does_not_hold_matches_nothing(self) -> None:
        entries = sc.parse_setlist("Notarealartist - Nonexistent Song")
        assert sc.match_entries(entries, _catalogue()) == {}

    def test_a_blank_catalogue_row_is_not_a_match(self) -> None:
        assert sc.catalogue_from_rows([_row(1, "A", "")]) == ()


# ---------------------------------------------------------------------------
# The acceptance: the playlist
# ---------------------------------------------------------------------------


class TestThePlaylist:
    def test_the_row_count_equals_the_parsed_count(self) -> None:
        entries = sc.parse_setlist(PASTE)
        matches = sc.match_entries(entries, _catalogue())
        playlist = sc.build_playlist(entries, matches)
        assert playlist.parsed_count == len(entries) == 8
        assert playlist.row_count == playlist.parsed_count
        assert playlist.verify_complete() == 8

    def test_the_invariant_is_checked_and_raises(self) -> None:
        entries = sc.parse_setlist(PASTE)
        playlist = sc.build_playlist(entries, {})
        object.__setattr__(playlist, "parsed_count", playlist.parsed_count + 1)
        with pytest.raises(sc.SetlistInvariantError):
            playlist.verify_complete()

    def test_unmatched_lines_are_rows_of_the_playlist_not_a_side_list(self) -> None:
        entries = sc.parse_setlist(PASTE)
        matches = sc.match_entries(entries, _catalogue())
        playlist = sc.build_playlist(entries, matches)
        unmatched = playlist.unmatched
        assert len(unmatched) == 6
        assert len(playlist.matched_rows) == 2
        # Every unmatched row is *in* the playlist, at its own position.
        rows_by_position = {row.position: row for row in playlist.rows}
        for row in unmatched:
            assert rows_by_position[row.position] is row
            assert row.match == sc.MATCH_NONE
            assert row.track_id is None
            assert row.entry.label in row.pasted_label
        assert playlist.unmatched_count == 6
        assert len(playlist.matched_rows) + playlist.unmatched_count == 8

    def test_the_rows_are_the_studio_s_own_row_shape(self) -> None:
        entries = sc.parse_setlist("Gorillaz - DARE")
        playlist = sc.build_playlist(entries, sc.match_entries(entries, _catalogue()))
        (row,) = playlist.as_export_rows()
        assert row.position == 1
        assert row.track_id == 5
        assert row.artist == "Gorillaz"
        assert row.title == "DARE"

    def test_an_empty_paste_is_an_empty_playlist_that_still_holds(self) -> None:
        playlist = sc.build_playlist((), {})
        assert playlist.row_count == playlist.parsed_count == 0
        assert playlist.rows == ()
        assert sc.empty_reason()


# ---------------------------------------------------------------------------
# Per-row provenance
# ---------------------------------------------------------------------------


class TestTheProvenance:
    def test_every_row_records_its_source(self) -> None:
        entries = sc.parse_setlist("Gorillaz - DARE")
        assert all(entry.source == sc.SOURCE_PASTE for entry in entries)
        playlist = sc.build_playlist(entries, sc.match_entries(entries, _catalogue()))
        assert playlist.sources == (sc.SOURCE_PASTE,)
        assert all(row.source == sc.SOURCE_PASTE for row in playlist.rows)

    def test_the_source_registry_holds_the_one_source_that_exists(self) -> None:
        assert sc.SETLIST_SOURCES == (sc.SOURCE_PASTE,)

    def test_an_unknown_source_is_refused_rather_than_recorded(self) -> None:
        with pytest.raises(sc.SetlistError):
            sc.parse_setlist("Gorillaz - DARE", source="setlist.fm")

    def test_a_row_can_carry_a_future_api_source_without_a_schema_change(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The registry accepts a second source, and every row keeps its own name.
        monkeypatch.setattr(sc, "SETLIST_SOURCES", (*sc.SETLIST_SOURCES, "setlist.fm"))
        entries = sc.parse_setlist("Gorillaz - DARE", source="setlist.fm")
        assert entries[0].source == "setlist.fm"
        playlist = sc.build_playlist(entries, {})
        assert playlist.sources == ("setlist.fm",)


# ---------------------------------------------------------------------------
# The one statement
# ---------------------------------------------------------------------------


class TestTheStatement:
    def test_the_statement_binds_exactly_the_three_lists(self) -> None:
        statement = setlist_catalogue_candidates(["a"], ["b"], ["c"])
        assert set(statement._bindparams) == {
            "artist_keys",
            "title_keys",
            "title_prefixes",
        }

    def test_wildcards_in_a_pasted_title_mean_themselves(self) -> None:
        statement = setlist_catalogue_candidates([], [], ["50%_off"])
        assert statement._bindparams["title_prefixes"].value == ["50\\%\\_off%"]

    def test_the_filter_is_equality_and_prefix_never_an_anywhere_match(self) -> None:
        sql = str(setlist_catalogue_candidates([], [], []))
        assert "lower(btrim(a.name)) = ANY(:artist_keys)" in sql
        assert "lower(btrim(t.name)) = ANY(:title_keys)" in sql
        assert "lower(btrim(t.name)) LIKE ANY(:title_prefixes)" in sql

    def test_the_query_keys_are_deduplicated_and_sorted(self) -> None:
        entries = sc.parse_setlist(
            "The Cure - Lovesong\nThe Cure - Lovesong\nThe Cure - Plainsong"
        )
        artists, titles, prefixes = sc.catalogue_query_keys(entries)
        assert artists == ["the cure"]
        assert titles == ["lovesong", "plainsong"]
        assert prefixes == ["lovesong", "plainsong"]

    def test_a_plain_apostrophe_also_sends_the_typographic_spelling(self) -> None:
        """The statement compares raw ``lower(btrim(name))`` and cannot fold.

        Sending only the folded key made a tag written ``Don’t`` invisible to a
        paste written ``Don't`` — the catalogue *held* the track and G-3's rule
        says it must not read as missing.
        """
        entries = sc.parse_setlist("Chromeo - Don't Turn The Lights On")
        artists, titles, prefixes = sc.catalogue_query_keys(entries)
        assert artists == ["chromeo"]
        # The folded key, then one spelling per apostrophe the fold knows about,
        # in the order ``_distinct`` sorts them by codepoint: ' ` ´ ‘ ’.
        assert titles == [
            "don't turn the lights on",
            "don`t turn the lights on",
            "don´t turn the lights on",
            "don‘t turn the lights on",
            "don\u2019t turn the lights on",
        ]
        assert prefixes == titles

    def test_every_apostrophe_the_fold_knows_is_also_sent_to_the_database(self) -> None:
        """Coverage, not just the U+2019 case: any character the fold maps to ``'``."""
        folded = {chr(code) for code in sc._APOSTROPHES}
        entries = sc.parse_setlist("Chromeo - Don't Turn The Lights On")
        _, titles, _ = sc.catalogue_query_keys(entries)
        sent = {char for title in titles for char in title if char in folded | {"'"}}
        assert sent == folded | {"'"}


# ---------------------------------------------------------------------------
# The page
# ---------------------------------------------------------------------------


def _app(*, db_available: bool, session: object | None = None) -> FastAPI:
    app = FastAPI()
    app.include_router(setlist_routes.router)
    app.state.db_available = db_available
    if session is not None:
        app.dependency_overrides[get_db] = lambda: session
    return app


class TestThePage:
    def test_the_form_renders_and_says_the_source_is_the_paste(self) -> None:
        with TestClient(_app(db_available=False)) as client:
            response = client.get(sc.PATH)
        assert response.status_code == 200
        assert 'data-testid="setlist-form"' in response.text
        assert sc.PASTE_ONLY_STATEMENT in response.text
        assert 'name="text"' in response.text

    def test_the_form_renders_with_the_database_offline(self) -> None:
        with TestClient(_app(db_available=False)) as client:
            response = client.get(sc.PATH)
        assert response.status_code == 200
        assert "setlist-text" in response.text

    def test_a_paste_renders_a_playlist_one_row_per_line(self) -> None:
        rows = [
            _row(1, "The Cure", "Just Like Heaven"),
            _row(2, "Gorillaz", "DARE"),
        ]
        session = _StubSession(rows)
        app = _app(db_available=True, session=session)
        with TestClient(app) as client:
            response = client.post(sc.PATH, data={"text": PASTE, "name": "Round 1"})
        assert response.status_code == 200
        assert 'data-testid="setlist-parsed">8<' in response.text
        assert 'data-testid="setlist-rows">8<' in response.text
        assert response.text.count("data-setlist-row=") == 8
        assert "Round 1" in response.text
        assert len(session.statements) == 1

    def test_the_unmatched_lines_are_listed_on_the_page(self) -> None:
        session = _StubSession([_row(2, "Gorillaz", "DARE")])
        with TestClient(_app(db_available=True, session=session)) as client:
            response = client.post(sc.PATH, data={"text": PASTE})
        assert 'data-testid="setlist-unmatched-list"' in response.text
        assert "Nonexistent Song" in response.text
        assert 'data-setlist-unmatched-row="7"' in response.text
        assert 'data-setlist-unmatched-row="8"' in response.text

    def test_a_paste_that_named_no_song_renders_the_nothing_parsed_state(self) -> None:
        session = _StubSession([])
        with TestClient(_app(db_available=True, session=session)) as client:
            response = client.post(sc.PATH, data={"text": "Encore:\n\n---\nSet 2\n"})
        assert response.status_code == 200
        assert 'data-testid="setlist-nothing-parsed"' in response.text

    def test_a_failed_read_renders_the_degraded_state_not_a_404(self) -> None:
        class _Boom(_StubSession):
            async def execute(self, statement: object) -> _StubResult:
                raise RuntimeError("database went away")

        with TestClient(_app(db_available=True, session=_Boom([]))) as client:
            response = client.post(sc.PATH, data={"text": PASTE})
        assert response.status_code == 200
        assert 'data-testid="setlist-degraded"' in response.text

    def test_the_source_is_recorded_on_every_rendered_row(self) -> None:
        session = _StubSession([_row(2, "Gorillaz", "DARE")])
        with TestClient(_app(db_available=True, session=session)) as client:
            response = client.post(sc.PATH, data={"text": "Gorillaz - DARE"})
        assert 'data-setlist-source="paste"' in response.text


# ---------------------------------------------------------------------------
# The acceptance on the campaign's own store
# ---------------------------------------------------------------------------


class TestLiveDatabase:
    """Read-only, against the campaign's proxy. Nothing is written."""

    def _build(self, text: str) -> sc.SetlistPlaylist:
        async def run() -> sc.SetlistPlaylist:
            engine = create_async_engine(async_engine.url, poolclass=NullPool)
            try:
                async with AsyncSession(engine) as session:
                    return await sc.build_from_paste(session, text, name="Live")
            finally:
                await engine.dispose()

        return asyncio.run(run())

    def test_a_real_setlist_builds_a_playlist_as_long_as_the_paste(self) -> None:
        paste = (
            "The Cure - Plainsong\n"
            "The Cure - Pictures of You\n"
            "Gorillaz - Clint Eastwood\n"
            "Gorillaz - Feel Good Inc. (Live)\n"
        )
        playlist = self._build(paste)
        assert playlist.parsed_count == 4
        assert playlist.row_count == 4
        assert playlist.verify_complete() == 4
        # Real catalogue rows resolved, with real track ids and uris.
        assert len(playlist.matched_rows) == 4, [row.why for row in playlist.unmatched]
        for row in playlist.matched_rows:
            assert row.track_id is not None
            assert row.spotify_uri.startswith("spotify:track:")

    def test_a_line_the_catalogue_lacks_is_listed_and_kept(self) -> None:
        paste = "Gorillaz - DARE\nTotally Invented Band - No Such Song At All\n"
        playlist = self._build(paste)
        assert playlist.parsed_count == playlist.row_count == 2
        assert playlist.unmatched_count == 1
        (unmatched,) = playlist.unmatched
        assert unmatched.entry.artist == "Totally Invented Band"
        assert unmatched.track_id is None
        assert "No Such Song At All" in unmatched.why

    def test_every_row_states_its_source_on_real_rows(self) -> None:
        playlist = self._build("Gorillaz - DARE\nGorillaz - On Melancholy Hill\n")
        assert playlist.sources == (sc.SOURCE_PASTE,)
        assert {row.source for row in playlist.rows} == {sc.SOURCE_PASTE}

    def test_a_title_the_catalogue_holds_on_several_albums_says_how_many(self) -> None:
        playlist = self._build("The Cure - Just Like Heaven\n")
        (row,) = playlist.rows
        assert row.matched
        assert row.track_id is not None
        assert row.candidates >= 1
        if row.candidates > 1:
            assert "catalogue rows carry it" in row.why
        else:
            assert "one catalogue row carries it" in row.why

    def test_a_title_only_line_with_a_plain_apostrophe_is_not_reported_missing(
        self,
    ) -> None:
        """The statement's own contract, against the live catalogue.

        This library holds the same title spelled two ways: five rows tagged with
        U+0027 and one with U+2019 (track 520).  The statement's title branch
        compares the *key list* against the tag's raw ``lower(btrim(name))``, so
        the folded key alone reached the five and silently missed 520 — and for a
        line that names no artist the title branch is the only way in.  The
        shipped key list must reach all of them.
        """
        entries = sc.parse_setlist("Don't Turn The Lights On")
        _, keys, _ = sc.catalogue_query_keys(entries)

        async def run(bound_titles: list[str]) -> set[int]:
            engine = create_async_engine(async_engine.url, poolclass=NullPool)
            try:
                async with AsyncSession(engine) as session:
                    result = await session.execute(
                        setlist_catalogue_candidates([], bound_titles, [])
                    )
                    return {int(row[0]) for row in result.all()}
            finally:
                await engine.dispose()

        pre_fix = asyncio.run(run(["don't turn the lights on"]))
        assert 520 not in pre_fix, "the folded key alone must not reach the tagged row"
        shipped = asyncio.run(run(keys))
        assert 520 in shipped, "the shipped key list must reach the tagged row"
        assert pre_fix <= shipped, "every spelling widens the candidate superset"

    def test_a_named_artist_still_resolves_the_same_tagged_title(self) -> None:
        """The artist branch alone fetched this row, so pin it as unchanged.

        Both spellings of the paste must resolve to the *same* track: this is the
        case that masked the title-branch gap, and it must not regress.
        """
        straight = self._build("Chromeo - Don't Turn The Lights On")
        typographic = self._build("Chromeo - Don\u2019t Turn The Lights On")
        (row,) = straight.rows
        assert row.matched, row.why
        (tagged,) = typographic.rows
        assert tagged.matched, tagged.why
        assert row.track_id == tagged.track_id
