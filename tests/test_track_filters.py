"""Filters — BPM range, genre, mood, popularity, release decade, release year (D-4).

D-4's acceptance criteria, and where each half of each one is proved here:

1. **"Each filter is a URL parameter and composable with the others."**
   :class:`TestTheVocabulary` resolves every parameter out of a query-string
   mapping, and :class:`TestTheLibraryPage` drives the real route against a stub
   service so the *page* — not the test — is what turns the URL into the filter set
   the service is handed, one parameter at a time.
   :class:`TestTheChips` then asserts composition at the level a reader meets it:
   every chip's ``href`` carries the whole filter state, with only its own group's
   keys replaced.  :class:`TestLiveIntersection` composes two filters against the
   real database.

2. **"The result count updates as filters change."**
   :class:`TestTheLibraryPage` renders three states of one page — no filter, one
   filter, two — and asserts the subtitle, the chips and the cards follow the
   service's count for each.  :class:`TestLiveCounts` reads the real database:
   every filter narrows the set, the composite narrows it further, and the count
   the page states is the number of cards it drew.

3. **"A test asserts two filters intersect rather than union."**
   :class:`TestLiveIntersection` derives the two single-filter result sets with
   hand-written SQL, intersects them in Python, and asserts that what the
   application produces equals that intersection — and that the intersection is
   strictly smaller than the union, so the assertion fails if the predicates were
   ever OR-ed.  :class:`TestThePredicatesIntersect` pins the fragment's own shape
   offline.

**The release filters are stated, not simulated.**  The schema holds no release
date on ``tracks``, ``albums`` or anywhere else (measured against the live
``information_schema``: :class:`TestLiveReleaseIsAbsent`), so ``decade`` and
``year`` are URL parameters that resolve into ``unavailable`` rather than into a
predicate; the predicate is written and gated behind
``db.queries.RELEASE_DATE_COLUMN_AVAILABLE``, the page says so in words, and the
count it shows is the count of the filters that could be applied.

The live classes are marked ``live`` and need the database; every other class is
hermetic — no database, no network.
"""

import asyncio
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from spotify_ai.analytics import filters as flt
from spotify_ai.analytics.filters import (
    FILTER_PARAMS,
    TrackFilters,
    option_groups,
    resolve_track_filters,
)
from spotify_ai.analytics.schemas import (
    LibraryCounts,
    LibraryGrid,
    LibraryPlaylist,
    PlaylistDetail,
    PlaylistTrackRow,
)
from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.db import queries
from spotify_ai.db.queries import MOOD_QUADRANTS
from spotify_ai.db.session import get_db
from spotify_ai.web import pages

WEB_DIR = Path(__file__).resolve().parents[1] / "src" / "spotify_ai" / "web"
FILTER_PARTIAL = WEB_DIR / "templates" / "partials" / "_track_filters.html"
LIBRARY_SHEET = WEB_DIR / "templates" / "partials" / "_library_sheet.html"

#: The card and chip markers every count in this module counts.
CARD = 'data-testid="library-card"'
CHIP = 'class="track-filters-option"'


@pytest.fixture(autouse=True)
def _leave_the_telemetry_counters_as_found() -> Any:
    """Put the process-wide telemetry back after every test in this module.

    The live tests here run the library's and a playlist's own reads, which take
    most of a second each, so ``db.slow_queries_count`` would rise above the zero
    baseline ``tests/test_analytics_service.py::TestTelemetryRecording`` asserts on
    and ``recent_events`` would fill with "Slow DB Query" entries.  The same
    fixture, for the same reason, as ``tests/test_library_grid.py``.
    """
    from spotify_ai.analytics.telemetry import global_telemetry

    before = (
        global_telemetry.db.total_queries,
        global_telemetry.db.total_duration_ms,
        global_telemetry.db.slow_queries_count,
        list(global_telemetry.recent_events),
    )
    yield
    global_telemetry.db.total_queries = before[0]
    global_telemetry.db.total_duration_ms = before[1]
    global_telemetry.db.slow_queries_count = before[2]
    global_telemetry.recent_events[:] = before[3]


# ---------------------------------------------------------------------------
# The vocabulary (no database)
# ---------------------------------------------------------------------------


class TestTheVocabulary:
    """Each filter is a URL parameter, resolved or reported — never guessed."""

    def test_the_seven_parameters_are_the_six_filters(self) -> None:
        assert FILTER_PARAMS == (
            "bpm_min",
            "bpm_max",
            "genre",
            "mood",
            "popularity_min",
            "decade",
            "year",
        )
        assert flt.RELEASE_PARAMS == ("decade", "year")
        assert set(FILTER_PARAMS) == set(flt.FILTER_LABELS)

    @pytest.mark.parametrize(
        ("params", "expected"),
        [
            ({"bpm_min": "100"}, TrackFilters(bpm_min=100.0)),
            ({"bpm_max": "149"}, TrackFilters(bpm_max=149.0)),
            ({"genre": "jazz rap"}, TrackFilters(genre="jazz rap")),
            ({"mood": "Chill"}, TrackFilters(mood="Chill")),
            ({"popularity_min": "60"}, TrackFilters(popularity_min=60)),
        ],
    )
    def test_each_filter_resolves_out_of_the_query_string(
        self, params: dict[str, str], expected: TrackFilters
    ) -> None:
        resolved = resolve_track_filters(params)
        assert resolved.applied == expected
        assert resolved.is_active
        assert resolved.dropped == ()

    def test_a_mood_is_matched_against_the_databases_own_quadrants(self) -> None:
        """``?mood=chill`` is the ``Chill`` quadrant, not a second vocabulary."""
        assert resolve_track_filters({"mood": "chill"}).applied.mood == "Chill"
        assert resolve_track_filters({"mood": "HAPPY"}).applied.mood == "Happy"
        assert set(MOOD_QUADRANTS) == {"Happy", "Angry", "Sad", "Chill"}

    def test_a_decade_may_be_written_either_way(self) -> None:
        assert resolve_track_filters({"decade": "1990s"}).requested["decade"] == "1990"
        assert resolve_track_filters({"decade": "1990"}).requested["decade"] == "1990"

    def test_a_value_the_vocabulary_cannot_use_falls_back_and_is_named(self) -> None:
        """The D-1 discipline: resolve to nothing, and *say* which value was dropped."""
        resolved = resolve_track_filters(
            {"mood": "Ecstatic", "bpm_min": "fast", "popularity_min": "120"}
        )
        assert not resolved.is_active
        assert set(resolved.dropped) == {"mood", "bpm_min", "popularity_min"}
        assert "Ecstatic" in resolved.requested["mood"]

    def test_a_reversed_bpm_pair_is_swapped_and_said_so(self) -> None:
        """Not an empty result: a typo must not read as "nothing matches"."""
        resolved = resolve_track_filters({"bpm_min": "150", "bpm_max": "120"})
        assert resolved.applied.bpm_min == 120.0
        assert resolved.applied.bpm_max == 150.0
        assert resolved.range_swapped is True
        assert resolved.requested["bpm_min"] == "120"
        assert resolved.requested["bpm_max"] == "150"

    def test_a_bpm_outside_the_plausible_range_is_dropped(self) -> None:
        resolved = resolve_track_filters({"bpm_min": "4000"})
        assert resolved.applied.bpm_min is None
        assert resolved.dropped == ("bpm_min",)
        assert not resolved.is_active

    def test_the_release_filters_are_unavailable_rather_than_dropped(self) -> None:
        """A valid value whose column is missing is not a bad value (hard rule 5).

        ``dropped`` means "the vocabulary could not use what you typed";
        ``unavailable`` means "the value is fine, this database cannot apply it".
        The page states the second, and the count shows it excluded nothing.
        """
        resolved = resolve_track_filters({"year": "1994", "decade": "1990s"})
        assert resolved.unavailable == ("decade", "year")
        assert resolved.dropped == ()
        assert not resolved.is_active
        assert resolved.applied.year is None
        assert resolved.applied.decade is None
        # ...and the values are remembered, so the form can show what was asked for.
        assert resolved.requested["year"] == "1994"
        assert resolved.requested["decade"] == "1990"

    def test_an_unusable_release_value_is_dropped_not_called_unavailable(self) -> None:
        resolved = resolve_track_filters({"year": "nineteen-ninety-four"})
        assert resolved.dropped == ("year",)
        assert resolved.unavailable == ("year",)

    def test_the_release_filters_become_applicable_with_the_column(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The flag is the only switch: flip it and the same URL filters for real."""
        monkeypatch.setattr(queries, "RELEASE_DATE_COLUMN_AVAILABLE", True)
        resolved = resolve_track_filters({"year": "1994", "decade": "1990"})
        assert resolved.unavailable == ()
        assert resolved.applied.year == 1994
        assert resolved.applied.decade == 1990
        assert resolved.is_active

    def test_the_labels_name_the_applied_set_for_a_reader(self) -> None:
        resolved = resolve_track_filters(
            {"bpm_min": "120", "bpm_max": "149", "genre": "jazz rap", "mood": "Angry"}
        )
        assert resolved.labels() == (
            "120–149 BPM",
            "genre jazz rap",
            "Angry mood",
        )


# ---------------------------------------------------------------------------
# The chips (no database)
# ---------------------------------------------------------------------------


class TestTheChips:
    """One vocabulary, one place that decides what a chip means."""

    def test_every_group_carries_an_any_chip_and_a_legend(self) -> None:
        groups = option_groups(resolve_track_filters({}))
        assert [group.name for group in groups] == [
            "bpm",
            "genre",
            "mood",
            "popularity",
            "released",
        ]
        for group in groups:
            assert group.legend
            assert group.options[0].label == "Any"
            assert group.options[0].active is True

    def test_a_chip_keeps_the_other_filters_and_replaces_only_its_own(self) -> None:
        """This is what makes the filters composable in the URL (acceptance 1)."""
        resolved = resolve_track_filters(
            {"bpm_min": "120", "bpm_max": "149", "genre": "jazz rap"}
        )
        groups = {group.name: group for group in option_groups(resolved)}
        mood = next(o for o in groups["mood"].options if o.label == "Angry")
        assert mood.params == {
            "bpm_min": "120",
            "bpm_max": "149",
            "genre": "jazz rap",
            "mood": "Angry",
        }
        # A new tempo keeps the genre and the mood, and drops the old pair:
        bpm = next(o for o in groups["bpm"].options if o.label == "Under 90")
        assert bpm.params == {"genre": "jazz rap", "bpm_max": "90"}
        # "Any" clears one group and nothing else:
        assert groups["genre"].options[0].params == {
            "bpm_min": "120",
            "bpm_max": "149",
        }

    def test_the_genre_chips_are_the_tags_the_surface_hands_it(self) -> None:
        groups = {
            g.name: g
            for g in option_groups(
                resolve_track_filters({}), genre_tags=["hip hop", "post-punk"]
            )
        }
        labels = [o.label for o in groups["genre"].options]
        assert labels == ["Any", "hip hop", "post-punk"]
        assert groups["genre"].options[1].params == {"genre": "hip hop"}

    def test_the_release_chips_are_rendered_and_marked_unavailable(self) -> None:
        """A filter the roadmap asks for is a URL parameter either way."""
        groups = {g.name: g for g in option_groups(resolve_track_filters({}))}
        released = groups["released"]
        assert released.unavailable is True
        nineties = next(o for o in released.options if o.label == "1990s")
        assert nineties.unavailable is True
        assert nineties.params == {"decade": "1990"}

    def test_the_partial_renders_the_chips_as_links(self) -> None:
        """No JavaScript and no POST: a chip is an ``<a href>``, as D-1's are."""
        text_ = FILTER_PARTIAL.read_text()
        assert '<a class="track-filters-option" href="{{ option.href }}"' in text_
        assert "<script" not in text_.lower()
        assert 'aria-disabled="true"' in text_


# ---------------------------------------------------------------------------
# The pages, against a stub service (no database)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FixtureTrack:
    """One membership row with the columns D-4's predicates read."""

    playlist_id: int
    name: str
    tempo: float | None = None
    genre: str | None = None
    energy: float | None = None
    valence: float | None = None
    popularity: int | None = None


#: Four playlists built so that two filters have a proper, non-trivial overlap:
#: ``jazz rap`` has 2 tracks, 120–149 BPM has 2, and exactly 1 is in both.
FIXTURE: tuple[FixtureTrack, ...] = (
    FixtureTrack(
        1,
        "fast jazz",
        tempo=130.0,
        genre="jazz rap",
        energy=0.8,
        valence=0.8,
        popularity=70,
    ),
    FixtureTrack(
        1,
        "slow jazz",
        tempo=90.0,
        genre="jazz rap",
        energy=0.2,
        valence=0.2,
        popularity=20,
    ),
    FixtureTrack(
        2,
        "fast rock",
        tempo=140.0,
        genre="post-punk",
        energy=0.9,
        valence=0.2,
        popularity=40,
    ),
    FixtureTrack(2, "no features", genre="post-punk"),
    FixtureTrack(3, "unknown everything"),
    FixtureTrack(4, "slow loud", tempo=80.0, energy=0.7, valence=0.7, popularity=95),
)


def _quadrant(track: FixtureTrack) -> str | None:
    """The same cut the SQL makes: 0.5 on both axes, and no pair means no mood."""
    if track.energy is None or track.valence is None:
        return None
    if track.valence >= 0.5 and track.energy >= 0.5:
        return "Happy"
    if track.valence < 0.5 and track.energy >= 0.5:
        return "Angry"
    if track.valence < 0.5 and track.energy < 0.5:
        return "Sad"
    return "Chill"


def _matches(track: FixtureTrack, filters: TrackFilters | None) -> bool:
    """The D-4 predicates in Python — the stub's narrative of the SQL fragment.

    Written to *fail closed* exactly as the statement does: a track with no tempo
    is in no BPM range, one with no energy/valence has no quadrant, one whose
    artist carries no popularity is not "popular", and one with no genre tag
    matches no genre.  The SQL half of each of those is asserted in
    ``tests/test_queries_property.py`` and again against the real database below.
    """
    if filters is None or not filters.is_active:
        return True
    if filters.bpm_min is not None and (
        track.tempo is None or track.tempo < filters.bpm_min
    ):
        return False
    if filters.bpm_max is not None and (
        track.tempo is None or track.tempo > filters.bpm_max
    ):
        return False
    if filters.genre is not None and track.genre != filters.genre:
        return False
    if filters.mood is not None and _quadrant(track) != filters.mood:
        return False
    if filters.popularity_min is not None and (
        track.popularity is None or track.popularity < filters.popularity_min
    ):
        return False
    return True


class StubFiltering:
    """A service whose library is :data:`FIXTURE`, filtered the way the SQL would."""

    def __init__(self, rows: tuple[FixtureTrack, ...] = FIXTURE) -> None:
        self.rows = rows
        self.calls: list[dict[str, Any]] = []
        self.counts: list[LibraryCounts] = []

    # -- the two reads the library page makes -------------------------------

    def matching_playlists(self, filters: TrackFilters | None) -> list[int]:
        return sorted({row.playlist_id for row in self.rows if _matches(row, filters)})

    async def library_grid(
        self,
        *,
        sort: str = "custom",
        ownership: str = "all",
        query: str | None = None,
        filters: TrackFilters | None = None,
    ) -> LibraryGrid:
        record: dict[str, Any] = {"sort": sort, "ownership": ownership, "query": query}
        if filters is not None:
            record["filters"] = filters
        self.calls.append(record)
        ids = self.matching_playlists(filters)
        cards = [
            LibraryPlaylist(
                id=playlist_id,
                name=f"Playlist {playlist_id}",
                ownership="owned" if playlist_id % 2 else "followed",
            )
            for playlist_id in ids
        ]
        if ownership != "all":
            cards = [card for card in cards if card.ownership == ownership]
        counts = LibraryCounts(
            total=len(ids),
            owned=len([i for i in ids if i % 2]),
            followed=len([i for i in ids if not i % 2]),
        )
        self.counts.append(counts)
        return LibraryGrid(
            cards=cards, counts=counts, sort=sort, filter=ownership, query=query or ""
        )

    async def library_counts(
        self, query: str | None = None, filters: TrackFilters | None = None
    ) -> LibraryCounts:
        ids = self.matching_playlists(filters)
        return LibraryCounts(
            total=len(ids),
            owned=len([i for i in ids if i % 2]),
            followed=len([i for i in ids if not i % 2]),
        )

    async def genre_tags(self, limit: int = 8) -> list[str]:
        return sorted({row.genre for row in self.rows if row.genre})[:limit]

    # -- the playlist read --------------------------------------------------

    async def playlist_detail(
        self,
        playlist_id: int,
        limit: int = 50,
        cursor: str | None = None,
        filters: TrackFilters | None = None,
    ) -> PlaylistDetail | None:
        if playlist_id not in {row.playlist_id for row in self.rows}:
            return None
        rows = [row for row in self.rows if row.playlist_id == playlist_id]
        matched = [row for row in rows if _matches(row, filters)]
        applied = filters if filters is not None and filters.is_active else None
        page = matched[:limit]
        return PlaylistDetail(
            id=playlist_id,
            name=f"Playlist {playlist_id}",
            ownership="owned",
            track_count=len(rows),
            total_duration_ms=0,
            limit=limit,
            filtered_count=len(matched) if applied else None,
            rows=[
                PlaylistTrackRow(
                    playlist_track_id=index,
                    position=index,
                    track_id=index,
                    name=row.name,
                    artist_name="An artist",
                    added_at=None,
                    added_at_label=None,
                    added_by=None,
                    spotify_id=None,
                    spotify_uri=None,
                )
                for index, row in enumerate(page, start=1)
            ],
            next_cursor="page-2" if len(matched) > len(page) else None,
        )


def build_client(service: Any) -> TestClient:
    """Minimal app carrying only the pages router, with the service stubbed."""
    app = FastAPI()
    app.state.db_available = True
    app.include_router(pages.router)
    app.dependency_overrides[pages.get_service] = lambda: service
    return TestClient(app, raise_server_exceptions=False)


def _filtered(stub: StubFiltering) -> Any:
    """The filter set the last library request handed the service, or ``None``.

    ``Any`` rather than ``TrackFilters | None`` because the stub records what it
    was handed, and the parameter it was handed is untyped at the call site; the
    assertions below compare against a real :class:`TrackFilters`, which is where
    the type is actually pinned.
    """
    for call in reversed(stub.calls):
        if call.get("filters") is not None:
            filters: Any = call["filters"]
            return filters
    return None


class TestTheLibraryPage:
    """The route, the URL and the count — with no database."""

    @pytest.mark.parametrize(
        ("query", "expected"),
        [
            ("bpm_min=120&bpm_max=149", TrackFilters(bpm_min=120.0, bpm_max=149.0)),
            ("genre=jazz+rap", TrackFilters(genre="jazz rap")),
            ("mood=happy", TrackFilters(mood="Happy")),
            ("popularity_min=60", TrackFilters(popularity_min=60)),
        ],
    )
    def test_each_parameter_reaches_the_service_as_that_filter(
        self, query: str, expected: TrackFilters
    ) -> None:
        stub = StubFiltering()
        build_client(stub).get(f"/library?{query}")
        assert _filtered(stub) == expected

    def test_no_filter_reaches_the_service_at_all(self) -> None:
        """The unfiltered call is D-1's call, unchanged — no empty filter set."""
        stub = StubFiltering()
        build_client(stub).get("/library")
        assert stub.calls and all("filters" not in call for call in stub.calls)

    def test_the_count_follows_the_filters(self) -> None:
        """Three states of one page: the numbers below are the whole criterion."""
        stub = StubFiltering()
        client = build_client(stub)
        states = {
            "": stub.matching_playlists(None),
            "genre=jazz+rap": stub.matching_playlists(TrackFilters(genre="jazz rap")),
            "bpm_min=120&bpm_max=149": stub.matching_playlists(
                TrackFilters(bpm_min=120.0, bpm_max=149.0)
            ),
            "genre=jazz+rap&bpm_min=120&bpm_max=149": stub.matching_playlists(
                TrackFilters(bpm_min=120.0, bpm_max=149.0, genre="jazz rap")
            ),
        }
        counts = {}
        for query, expected_ids in states.items():
            body = client.get(f"/library?{query}" if query else "/library").text
            counts[query] = body.count(CARD)
            assert counts[query] == len(expected_ids), query
        # The sets are nested the way the filters compose, and the middle two are
        # strictly smaller than the whole — a union would have been larger.
        assert counts[""] == 4
        assert counts["genre=jazz+rap"] == 1
        assert counts["bpm_min=120&bpm_max=149"] == 2
        assert counts["genre=jazz+rap&bpm_min=120&bpm_max=149"] == 1

    def test_the_subtitle_states_the_count_and_the_applied_filters(self) -> None:
        stub = StubFiltering()
        body = build_client(stub).get("/library?genre=jazz+rap&mood=Happy").text
        subtitle = re.search(r'data-testid="library-subtitle">(.*?)</p>', body, re.S)
        assert subtitle is not None
        text_ = re.sub(r"\s+", " ", subtitle.group(1))
        assert "1 playlist" in text_
        assert "filtered by genre jazz rap, Happy mood" in text_

    def test_every_chip_href_composes_with_the_others(self) -> None:
        stub = StubFiltering()
        body = build_client(stub).get("/library?bpm_min=120&bpm_max=149").text
        hrefs = re.findall(r'class="track-filters-option" href="([^"]+)"', body)
        assert hrefs
        for href in hrefs:
            # Every chip keeps the surface's own state...
            assert "sort=custom" in href and "filter=all" in href
        # ...and every chip outside the tempo group adds to the tempo rather than
        # starting a new filter state from scratch:
        for marker in ("mood=", "genre=", "popularity_min=", "decade="):
            href = next(h for h in hrefs if marker in h)
            assert "bpm_min=120" in href and "bpm_max=149" in href, href
        # A tempo chip replaces the pair it belongs to, and nothing else:
        under_ninety = next(h for h in hrefs if "bpm_max=90" in h)
        assert "bpm_min" not in under_ninety
        assert "mood=" not in under_ninety

    def test_the_d1_sheets_own_links_carry_the_filters(self) -> None:
        """Choosing a sort must not silently drop the filters just set."""
        stub = StubFiltering()
        body = build_client(stub).get("/library?genre=jazz+rap").text
        sort_links = re.findall(r'class="library-sheet-option"\s+href="([^"]+)"', body)
        assert sort_links
        for href in sort_links:
            assert "genre=jazz+rap" in href, href
        assert "filters=filters_params" in LIBRARY_SHEET.read_text()

    def test_the_search_form_keeps_the_filters(self) -> None:
        stub = StubFiltering()
        body = build_client(stub).get("/library?genre=jazz+rap&mood=Happy").text
        form = re.search(r'<form class="library-search".*?</form>', body, re.S)
        assert form is not None
        assert 'name="genre" value="jazz rap"' in form.group(0)
        assert 'name="mood" value="Happy"' in form.group(0)

    def test_an_unknown_value_is_stated_and_filters_nothing(self) -> None:
        stub = StubFiltering()
        body = build_client(stub).get("/library?mood=Ecstatic").text
        assert 'data-testid="track-filters-fallback"' in body
        assert "Ecstatic" in body
        assert body.count(CARD) == 4, "a dropped value must not narrow the grid"
        assert _filtered(stub) is None

    def test_a_release_filter_is_stated_as_unavailable_and_excludes_nothing(
        self,
    ) -> None:
        stub = StubFiltering()
        body = build_client(stub).get("/library?year=1994&decade=1990s").text
        assert 'data-testid="track-filters-unavailable"' in body
        note = re.search(
            r'data-testid="track-filters-unavailable">(.*?)</p>', body, re.S
        )
        assert note is not None
        plain = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", note.group(1)))
        assert "Release decade" in plain and "Release year" in plain
        assert "nothing was excluded" in plain
        assert "RELEASE_DATE_COLUMN_AVAILABLE" in plain
        assert body.count(CARD) == 4
        assert _filtered(stub) is None

    def test_a_reversed_range_is_swapped_and_said_so_on_the_page(self) -> None:
        stub = StubFiltering()
        body = build_client(stub).get("/library?bpm_min=150&bpm_max=120").text
        assert 'data-testid="track-filters-swapped"' in body
        assert _filtered(stub) == TrackFilters(bpm_min=120.0, bpm_max=150.0)

    def test_the_form_submits_to_the_same_surface_with_the_base_params(self) -> None:
        stub = StubFiltering()
        body = build_client(stub).get("/library?sort=name&q=play").text
        form = re.search(r'<form class="track-filters-form".*?</form>', body, re.S)
        assert form is not None
        markup = form.group(0)
        assert 'action="/library"' in markup
        assert 'name="sort" value="name"' in markup
        assert 'name="q" value="play"' in markup
        for name in FILTER_PARAMS:
            assert f'name="{name}"' in markup, name


class TestThePlaylistPage:
    """The playlist half: the same filters, applied to a playlist's own tracks."""

    def test_the_header_states_how_many_tracks_match(self) -> None:
        stub = StubFiltering()
        body = build_client(stub).get("/playlist/1?genre=jazz+rap").text
        count = re.search(r'data-testid="playlist-filtered-count">([^<]*)<', body)
        assert count is not None
        assert count.group(1).strip() == "2 of 2 tracks match"

    def test_without_a_filter_the_page_keeps_d2s_markup(self) -> None:
        stub = StubFiltering()
        body = build_client(stub).get("/playlist/1").text
        assert 'data-testid="playlist-filtered-count"' not in body
        assert "The filter could not be read" not in body

    def test_the_load_more_link_carries_the_filters(self) -> None:
        """A second page must be the next page of the *filtered* list."""
        stub = StubFiltering()
        body = build_client(stub).get("/playlist/2?limit=1").text
        assert "/playlist/2/rows?" in body
        with_filter = (
            build_client(stub)
            .get("/playlist/2/rows?limit=1&cursor=page-2&genre=post-punk")
            .text
        )
        assert "genre=post-punk" in with_filter, "the cursor keeps the filter"
        without = build_client(stub).get("/playlist/2/rows?limit=1").text
        assert "genre=" not in re.search(r'hx-get="([^"]+)"', without).group(1)

    def test_an_empty_filtered_page_says_which_it_is(self) -> None:
        stub = StubFiltering()
        body = build_client(stub).get("/playlist/1?genre=post-punk").text
        assert "No tracks match these filters" in body
        assert "genre post-punk" in body

    def test_a_missing_playlist_is_still_a_404(self) -> None:
        stub = StubFiltering()
        assert build_client(stub).get("/playlist/99?genre=jazz+rap").status_code == 404


class TestThePredicatesIntersect:
    """The offline half of "intersect, never union"."""

    def test_the_fragment_is_a_conjunction(self) -> None:
        filters = resolve_track_filters(
            {"bpm_min": "120", "bpm_max": "149", "genre": "jazz rap", "mood": "Angry"}
        ).applied
        fragment = queries.track_filter_sql(filters)
        # Four filters, so at least three joins between clauses — a clause may hold
        # its own ANDs (the mood filter guards its NULLs that way) — and never an OR.
        assert fragment.where.count(" AND ") >= 3
        assert " OR " not in fragment.where.upper()
        assert "NOT IN" not in fragment.where.upper()
        assert fragment.params["bpm_min"] == 120.0
        assert fragment.params["mood"] == "Angry"

    def test_two_filters_are_two_predicates_on_one_row(self) -> None:
        """Both predicates read the *same* track, which is what intersection means."""
        fragment = queries.track_filter_sql(
            resolve_track_filters({"bpm_min": "120", "genre": "jazz rap"}).applied
        )
        assert "tf.tempo >= :bpm_min" in fragment.where
        assert "genre_tag.tag" in fragment.where
        assert "JOIN" not in fragment.where, "a filter must not add a second row source"


# ---------------------------------------------------------------------------
# Against the real database
# ---------------------------------------------------------------------------


def _live(call: Callable[[AnalyticsService, Any], Awaitable[Any]]) -> Any:
    """Run *call* against the real database on an event loop of its own.

    The same pattern ``tests/test_library_grid.py`` uses: a throwaway engine with
    no pool, because a connection belongs to the loop that opened it.
    """

    async def run() -> Any:
        from spotify_ai.db.session import async_engine

        engine = create_async_engine(async_engine.url, poolclass=NullPool)
        try:
            async with AsyncSession(engine) as session:
                return await call(AnalyticsService(session), session)
        finally:
            await engine.dispose()

    try:
        return asyncio.run(run())
    except (SQLAlchemyError, OSError) as exc:
        pytest.skip(f"the campaign's database is unreachable: {exc}")


def _live_app_client() -> TestClient:
    """A client whose service is bound to the real database, per request."""
    from spotify_ai.db.session import async_engine

    app = FastAPI()
    app.state.db_available = True
    app.include_router(pages.router)

    async def _service() -> Any:
        engine = create_async_engine(async_engine.url, poolclass=NullPool)
        try:
            async with AsyncSession(engine) as session:
                yield AnalyticsService(session)
        finally:
            await engine.dispose()

    app.dependency_overrides[pages.get_service] = _service
    app.dependency_overrides[get_db] = _service
    return TestClient(app, raise_server_exceptions=False)


def _filters(**params: str) -> TrackFilters:
    return resolve_track_filters(params).applied


#: The two filters the live intersection is proved with: a tempo band and a tag
#: that both exist in quantity in this dataset (measured 2026-09-28).
_BPM = {"bpm_min": "120", "bpm_max": "149"}
_GENRE = {"genre": "hip hop"}


async def _playlist_track_ids(
    session: AsyncSession, playlist_id: int, **params: str
) -> set[int]:
    """The playlist's matching row ids, from hand-written SQL — not the builder.

    Written out here on purpose: the assertion below compares the *application's*
    answer to this one, and a derivation that called the code under test would
    prove nothing.
    """
    clauses = []
    if "bpm_min" in params:
        clauses.append(f"tf.tempo >= {params['bpm_min']}")
    if "bpm_max" in params:
        clauses.append(f"tf.tempo <= {params['bpm_max']}")
    if "genre" in params:
        clauses.append(
            "EXISTS (SELECT 1 FROM jsonb_array_elements_text("
            f"COALESCE(a.genres, '[]'::jsonb)) AS tag(t) WHERE lower(tag.t) = lower('{params['genre']}'))"
        )
    where = " AND ".join(clauses) if clauses else "TRUE"
    # The features join only when a predicate reads it: an inner join to
    # ``track_features`` would drop the membership rows of tracks whose features
    # were never measured, which is not what a genre filter means.
    features = (
        "JOIN track_features tf ON tf.track_id = t.id"
        if any(key.startswith("bpm") for key in params)
        else ""
    )
    rows = (
        await session.execute(
            text(
                f"""
                SELECT pt.id
                FROM playlist_tracks pt
                JOIN tracks t ON t.id = pt.track_id
                {features}
                LEFT JOIN artists a ON a.id = t.artist_id
                WHERE pt.playlist_id = :playlist_id AND {where}
                """
            ),
            {"playlist_id": playlist_id},
        )
    ).scalars()
    return set(rows)


async def _library_playlist_ids(session: AsyncSession, **params: str) -> set[int]:
    """The playlists containing a matching track, from hand-written SQL."""
    clauses = []
    if "bpm_min" in params:
        clauses.append(f"tf.tempo >= {params['bpm_min']}")
    if "bpm_max" in params:
        clauses.append(f"tf.tempo <= {params['bpm_max']}")
    if "genre" in params:
        clauses.append(
            "EXISTS (SELECT 1 FROM jsonb_array_elements_text("
            f"COALESCE(a.genres, '[]'::jsonb)) AS tag(t) WHERE lower(tag.t) = lower('{params['genre']}'))"
        )
    where = " AND ".join(clauses) if clauses else "TRUE"
    rows = (
        await session.execute(
            text(
                f"""
                SELECT DISTINCT pt.playlist_id
                FROM playlist_tracks pt
                JOIN tracks t ON t.id = pt.track_id
                LEFT JOIN track_features tf ON tf.track_id = t.id
                LEFT JOIN artists a ON a.id = t.artist_id
                WHERE {where}
                """
            )
        )
    ).scalars()
    return set(rows)


async def _biggest_playlist(session: AsyncSession) -> int:
    value = await session.execute(
        text(
            """
            SELECT pt.playlist_id
            FROM playlist_tracks pt
            JOIN tracks t ON t.id = pt.track_id
            GROUP BY pt.playlist_id
            ORDER BY count(*) DESC
            LIMIT 1
            """
        )
    )
    return int(value.scalar_one())


@pytest.mark.live
class TestLiveCounts:
    """Each filter narrows the set, and the count the page states is that count."""

    def test_every_filter_narrows_a_playlist_and_the_couple_narrows_more(self) -> None:
        async def check(service: AnalyticsService, session: AsyncSession) -> dict:
            playlist_id = await _biggest_playlist(session)
            whole = await service.playlist_detail(playlist_id, limit=1)
            assert whole is not None
            counts: dict[str, int] = {}
            for label, params in (
                ("bpm", _BPM),
                ("genre", _GENRE),
                ("both", {**_BPM, **_GENRE}),
            ):
                detail = await service.playlist_detail(
                    playlist_id, limit=1, filters=_filters(**params)
                )
                assert detail is not None
                assert detail.filtered_count is not None
                counts[label] = detail.filtered_count
                # The count the header states is the count an independent query
                # returns: the same rows, derived without the builder.
                independent = await _playlist_track_ids(session, playlist_id, **params)
                assert counts[label] == len(independent), label
            assert 0 < counts["both"] < counts["bpm"]
            assert 0 < counts["both"] < counts["genre"]
            assert counts["bpm"] < whole.track_count
            assert counts["genre"] < whole.track_count
            return {"playlist_id": playlist_id, **counts}

        result = _live(check)
        assert result["both"] > 0, "the fixture playlist must actually intersect"

    def test_the_library_counts_narrow_with_each_filter(self) -> None:
        async def check(service: AnalyticsService, _: AsyncSession) -> dict:
            whole = await service.library_counts()
            one = await service.library_counts(filters=_filters(**_BPM))
            two = await service.library_counts(filters=_filters(**{**_BPM, **_GENRE}))
            assert 0 < two.total < one.total < whole.total
            assert two.total <= one.total
            grid = await service.library_grid(filters=_filters(**{**_BPM, **_GENRE}))
            # The grid and its counts are the same statement's answer.
            assert len(grid.cards) == two.total
            assert grid.counts.total == two.total
            return {"total": whole.total, "bpm": one.total, "both": two.total}

        result = _live(check)
        assert result["both"] > 0


@pytest.mark.live
class TestLiveIntersection:
    """D-4's third criterion, against the real data."""

    def test_two_filters_intersect_rather_than_union(self) -> None:
        async def check(service: AnalyticsService, session: AsyncSession) -> dict:
            playlist_id = await _biggest_playlist(session)
            bpm_ids = await _playlist_track_ids(session, playlist_id, **_BPM)
            genre_ids = await _playlist_track_ids(session, playlist_id, **_GENRE)
            intersection = bpm_ids & genre_ids
            union = bpm_ids | genre_ids

            detail = await service.playlist_detail(
                playlist_id, limit=1, filters=_filters(**{**_BPM, **_GENRE})
            )
            assert detail is not None
            assert detail.filtered_count == len(intersection)
            # The assertion can only fail if the predicates stopped intersecting:
            # a union would report `len(union)`, and the two differ here.
            assert len(intersection) < len(union)
            return {
                "bpm": len(bpm_ids),
                "genre": len(genre_ids),
                "intersection": len(intersection),
                "union": len(union),
                "played": detail.filtered_count,
            }

        result = _live(check)
        assert result["played"] == result["intersection"]
        assert result["intersection"] < result["union"]

    def test_the_library_grid_intersects_too(self) -> None:
        """The shelf is the playlists with *one* row satisfying every predicate.

        The library holds playlists, so the intersection is over the membership
        rows: a playlist qualifies when a single row satisfies both predicates.
        ``bpm_playlists & genre_playlists`` would be a *weaker* claim — it also
        counts a playlist whose tempo lives on one track and whose tag lives on
        another — so the derivation below is the conjunction itself, written out
        by hand, and the teeth around it are that the shelf is a strict subset of
        each single filter's answer and strictly smaller than their union.
        """

        async def check(service: AnalyticsService, session: AsyncSession) -> dict:
            bpm_ids = await _library_playlist_ids(session, **_BPM)
            genre_ids = await _library_playlist_ids(session, **_GENRE)
            both_ids = await _library_playlist_ids(session, **{**_BPM, **_GENRE})
            grid = await service.library_grid(filters=_filters(**{**_BPM, **_GENRE}))
            cards = {card.id for card in grid.cards}
            assert cards == both_ids, "the shelf must be the conjunction, row for row"
            assert cards < bpm_ids and cards < genre_ids
            assert len(cards) < len(bpm_ids | genre_ids)
            return {
                "bpm": len(bpm_ids),
                "genre": len(genre_ids),
                "both": len(both_ids),
                "union": len(bpm_ids | genre_ids),
            }

        result = _live(check)
        assert result["both"] > 0


@pytest.mark.live
class TestLivePages:
    """What a reader sees, rendered from the real database."""

    def test_the_library_page_draws_the_matching_playlists(self) -> None:
        client = _live_app_client()

        async def expected(service: AnalyticsService, _: Any) -> int:
            counts = await service.library_counts(
                filters=_filters(**{**_BPM, **_GENRE})
            )
            return counts.total

        total = _live(expected)
        query = "&".join(
            f"{k}={v.replace(' ', '+')}" for k, v in {**_BPM, **_GENRE}.items()
        )
        body = client.get(f"/library?{query}").text
        assert body.count(CARD) == total
        assert total > 0
        assert 'data-testid="track-filters-state"' in body

    def test_the_playlist_page_states_the_match_count_it_rendered(self) -> None:
        client = _live_app_client()

        async def biggest(service: AnalyticsService, session: AsyncSession) -> int:
            return await _biggest_playlist(session)

        playlist_id = _live(biggest)
        query = "&".join(f"{k}={v.replace(' ', '+')}" for k, v in _BPM.items())
        body = client.get(f"/playlist/{playlist_id}?{query}").text
        count = re.search(r'data-testid="playlist-filtered-count">([^<]*)<', body)
        assert count is not None, "a filtered playlist page states its count"
        assert re.search(r"\d[\d,]* of [\d,]+ tracks? match", count.group(1).strip())
        # And the rows the page drew are that many, up to one page.
        drawn = body.count("data-playlist-row")
        stated = int(re.sub(r"[^\d]", "", count.group(1).split(" of ")[0]))
        assert drawn == min(stated, 50)

    def test_a_release_filter_on_the_page_states_the_missing_column(self) -> None:
        client = _live_app_client()
        assert queries.RELEASE_DATE_COLUMN_AVAILABLE is False
        body = client.get("/library?year=1994").text
        assert 'data-testid="track-filters-unavailable"' in body
        assert "No table holds a release date" in body

        async def whole(service: AnalyticsService, _: Any) -> int:
            counts = await service.library_counts()
            return counts.total

        assert body.count(CARD) == _live(whole)


@pytest.mark.live
class TestLiveReleaseIsAbsent:
    """The blocker, measured rather than asserted from memory."""

    def test_no_table_holds_a_release_date_so_the_flag_is_off(self) -> None:
        async def check(_: AnalyticsService, session: AsyncSession) -> list[str]:
            rows = (
                await session.execute(
                    text(
                        """
                        SELECT table_name || '.' || column_name
                        FROM information_schema.columns
                        WHERE table_schema = 'public'
                          AND (column_name ILIKE '%release%' OR column_name ILIKE '%year%')
                        """
                    )
                )
            ).scalars()
            return sorted(rows)

        found = _live(check)
        assert found == [], (
            "a release column appeared — flip RELEASE_DATE_COLUMN_AVAILABLE and the "
            f"release filters start working: {found}"
        )
        assert flt.unavailable_params() == ("decade", "year")
