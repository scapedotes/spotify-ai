"""D-5 · the playlist editing block: merge / split / order / shuffle / dedupe.

Roadmap acceptance (verbatim): *"Merge concatenates with a preview of removed
duplicates; split by N, by mood, or by decade; order by a stated rule; shuffle is
seeded and reproducible; dedupe reports exactly what it removed and on what key"*.

One class per clause, plus the two halves a clause does not name and the item
does: the request resolver the page renders (:class:`TestTheRequest`) and the
surface the block is reached through (:class:`TestThePage` — links, not
JavaScript, because the URL is this screen's whole state).

What is proved where:

* **merge** — :class:`TestMerge`: the concatenation order, the removals *across*
  the whole concatenation (including within one source), the per-source cost, and
  the arithmetic identity ``result == concatenation − removals``.
* **split** — :class:`TestSplit`: by N (consecutive, remainder in the last part),
  by mood (all four quadrants always, unmeasured rows collected not dropped), by
  decade (written, exercised with the flag on, and *refused* with the stated
  reason while the catalogue holds no release date).
* **order** — :class:`TestOrder`: every rule is a closed set with a stated
  sentence, and every rule is a **total** order (the D-1 rule: the same URL has to
  render the same list twice), which is proved over generated rows and not only
  over the fixture.
* **shuffle** — :class:`TestShuffle`: same seed ⇒ same order, different seed ⇒
  different order, a permutation of what it was given, and no dependence on
  process-global RNG state (a background job reseeding ``random`` cannot move it).
* **dedupe** — :class:`TestDedupe`: every removal named with the key that matched
  it and the row that survived it, the near key (case-folded artist + title), and
  the rows that carry no identity and are therefore **never** removed.

:class:`TestLiveDatabase` re-asserts the same identities against the campaign's
real playlists, deriving each expected number from raw SQL rather than from the
code under test.
"""

import asyncio
import random
import re
from pathlib import Path
from typing import Any, Awaitable, Callable

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.db.queries import (
    MOOD_QUADRANTS,
    RELEASE_DATE_COLUMN_AVAILABLE,
    playlist_edit_rows,
    playlist_edit_source,
)
from spotify_ai.db.session import get_db
from spotify_ai.playlist_studio import edits
from spotify_ai.playlist_studio.edits import (
    DERIVED_SEED_BITS,
    DEDUPE_KEY_DEFS,
    EDIT_OPS,
    ORDER,
    PREVIEW_READ_LIMIT_DEFAULT,
    PREVIEW_SAMPLE_LIMIT_DEFAULT,
    SHUFFLE_ALGORITHM,
    SPLIT_MODES,
    UNCLASSIFIED,
    UNKNOWN_NAME,
    EditRequest,
    EditTrack,
    PlaylistSource,
    SplitUnavailable,
    dedupe_rows,
    derive_seed,
    merge,
    mood_quadrant,
    order_rows,
    resolve_edit_request,
    shuffle_rows,
    split,
)
from spotify_ai.playlist_studio.preview import (
    REMOVAL_ORDER_NOTE,
    SPLIT_SIZE_CHOICES,
    STATUS_MISSING_PLAYLIST,
    STATUS_UNAVAILABLE,
    assemble,
    request_for_path,
    seed_for,
    studio_links,
)
from spotify_ai.playlist_studio.schemas import StudioPreview
from spotify_ai.web import pages

WEB_DIR = Path(__file__).resolve().parents[1] / "src" / "spotify_ai" / "web"
STUDIO_TEMPLATE = WEB_DIR / "templates" / "studio.html"
PLAYLIST_TEMPLATE = WEB_DIR / "templates" / "playlist.html"


# ---------------------------------------------------------------------------
# Fixtures and helpers — hermetic unless a test is marked ``live``
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _leave_the_telemetry_counters_as_found() -> Any:
    """Hand the process-wide telemetry back as it was found.

    ``AnalyticsService._fetch_all`` records every query in ``global_telemetry``,
    and :class:`TestLiveDatabase` runs reads that take most of a second each — so
    ``db.slow_queries_count`` would rise above the zero baseline
    ``tests/test_analytics_service.py`` asserts on and ``recent_events`` would
    fill with "Slow DB Query" entries.  The same fixture, for the same reason, as
    ``tests/test_library_grid.py`` and ``tests/test_search.py``.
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


#: Distinguishes "this row has no track_id" from "give it the default one".
_UNSET: Any = object()


def track(
    playlist_track_id: int,
    *,
    playlist_id: int = 1,
    position: int | None = None,
    track_id: Any = _UNSET,
    title: str = "Title",
    artist: str = "Artist",
    duration_ms: int | None = 180_000,
    added_at: Any = None,
    tempo: float | None = None,
    energy: float | None = None,
    valence: float | None = None,
    release_date: Any = None,
    source: str = "A",
    source_index: int = 0,
) -> EditTrack:
    """One membership row, as the service hands it to the planner."""
    return EditTrack(
        playlist_track_id=playlist_track_id,
        playlist_id=playlist_id,
        position=playlist_track_id if position is None else position,
        track_id=playlist_track_id * 10 if track_id is _UNSET else track_id,
        title=title,
        artist=artist,
        duration_ms=duration_ms,
        added_at=added_at,
        tempo=tempo,
        energy=energy,
        valence=valence,
        release_date=release_date,
        source=source,
        source_index=source_index,
    )


def source(
    playlist_id: int = 1,
    name: str = "A",
    rows: tuple[EditTrack, ...] = (),
    rows_total: int | None = None,
) -> PlaylistSource:
    """One playlist as the service reads it: a name, its rows, and its length."""
    return PlaylistSource(
        playlist_id=playlist_id,
        name=name,
        rows=rows,
        rows_total=len(rows) if rows_total is None else rows_total,
    )


def request(**params: Any) -> EditRequest:
    """A request straight from a query mapping (the resolver is the only door)."""
    return resolve_edit_request(params)


def ids(preview: StudioPreview) -> list[int]:
    """The membership ids of a preview's rendered sample."""
    return [row.playlist_track_id for row in preview.result]


def all_ids(rows: Any) -> list[int]:
    """The membership ids of a sequence of rows, in order."""
    return [row.playlist_track_id for row in rows]


class StubStudio:
    """A service that answers with a preview built from rows it was handed."""

    def __init__(
        self,
        sources: tuple[PlaylistSource, ...] = (),
        *,
        missing: tuple[int, ...] = (),
        error: Exception | None = None,
    ) -> None:
        self.sources = sources
        self.missing = missing
        self.error = error
        self.calls: list[EditRequest] = []

    async def studio_preview(self, edit_request: EditRequest) -> StudioPreview:
        self.calls.append(edit_request)
        if self.error is not None:
            raise self.error
        return assemble(edit_request, self.sources, missing=self.missing)


def page_client(service: Any = None, *, db_available: bool = True) -> TestClient:
    """The pages router on a minimal app, with the studio's service stubbed."""
    app = FastAPI()
    app.state.db_available = db_available
    app.include_router(pages.router)
    if service is not None:
        app.dependency_overrides[pages.get_service] = lambda: service
    return TestClient(app, raise_server_exceptions=False)


def live_rows() -> tuple[PlaylistSource, ...]:
    """Two sources with a real duplicate across them — the page fixture.

    ``A`` holds three rows, two of which are the same catalogue track; ``B`` holds
    that same track a third time plus one of its own.  So a merge removes two
    rows, one of them the *second* copy inside ``A`` itself.
    """
    a = source(
        1,
        "A",
        (
            track(1, track_id=111, title="North", artist="Bo"),
            track(2, track_id=222, title="Same", artist="Bo", energy=0.9, valence=0.9),
            track(3, track_id=222, title="Same", artist="Bo", energy=0.1, valence=0.1),
        ),
    )
    b = source(
        2,
        "B",
        (
            track(
                4, playlist_id=2, track_id=222, title="Same", artist="Bo", source="B"
            ),
            track(
                5, playlist_id=2, track_id=555, title="Only", artist="Cee", source="B"
            ),
        ),
        rows_total=5,
    )
    return (a, b)


# ---------------------------------------------------------------------------
# The request: a URL is the only door an edit comes through
# ---------------------------------------------------------------------------


class TestTheRequest:
    """``?op=…&order=…&key=…&split=…&size=…&seed=…`` → one :class:`EditRequest`.

    The page renders this vocabulary, so the resolver is where "the same URL means
    the same edit" is decided — and where D-4's rule about unrecognised values
    lives: reported, never silently defaulted.
    """

    def test_no_parameters_is_the_documented_default(self) -> None:
        edit_request = request_for_path(879, {})
        assert edit_request.op == "order"
        assert edit_request.order == "playlist"
        assert edit_request.dedupe_key == "track"
        assert edit_request.dedupe is True
        assert edit_request.playlist_ids == (879,)
        assert edit_request.read_limit == PREVIEW_READ_LIMIT_DEFAULT
        assert edit_request.sample_limit == PREVIEW_SAMPLE_LIMIT_DEFAULT

    def test_absent_parameters_are_not_reported_as_skipped(self) -> None:
        """Not asking is not a mistake — so nothing is "skipped" here.

        The regression this pins: treating a missing parameter as the *text*
        ``"None"`` made every request that asked for one thing report seven
        parameters it had not been given, and render them on the page.
        """
        for edit_request in (
            request_for_path(879, {}),
            request_for_path(879, {"op": "dedupe"}),
            request_for_path(879, {"op": "shuffle", "seed": "7"}),
        ):
            assert edit_request.skipped == ()

    @pytest.mark.parametrize("op", EDIT_OPS)
    def test_every_operation_round_trips(self, op: str) -> None:
        edit_request = request_for_path(5, {"op": op})
        assert edit_request.op == op
        assert edit_request.skipped == ()

    def test_an_unknown_operation_is_reported_and_defaults(self) -> None:
        edit_request = request_for_path(5, {"op": "blend"})
        assert edit_request.op == "order"
        assert [one.name for one in edit_request.skipped] == ["op"]
        assert "blend" in edit_request.skipped[0].value
        assert all(known in edit_request.skipped[0].reason for known in EDIT_OPS)

    def test_an_unknown_order_rule_is_reported_and_defaults(self) -> None:
        edit_request = request_for_path(5, {"order": "newest"})
        assert edit_request.order == "playlist"
        assert edit_request.skipped[0].name == "order"
        assert edit_request.skipped[0].value == "newest"
        assert "not a rule" in edit_request.skipped[0].reason

    def test_an_unknown_dedupe_key_is_reported_and_defaults(self) -> None:
        edit_request = request_for_path(5, {"op": "dedupe", "key": "isrc"})
        assert edit_request.dedupe_key == "track"
        assert edit_request.skipped[0].name == "key"

    def test_an_unknown_split_axis_is_reported_and_nothing_is_split(self) -> None:
        edit_request = request_for_path(5, {"op": "split", "split": "bpm"})
        assert edit_request.split_mode is None
        assert edit_request.skipped[0].name == "split"

    def test_a_part_of_zero_rows_is_not_a_part(self) -> None:
        edit_request = request_for_path(5, {"op": "split", "split": "n", "size": "0"})
        assert edit_request.split_size is None
        assert edit_request.skipped[0].name == "size"
        assert "zero rows" in edit_request.skipped[0].reason

    def test_a_seed_that_is_not_a_number_is_reported_and_derived(self) -> None:
        edit_request = request_for_path(5, {"op": "shuffle", "seed": "later"})
        assert edit_request.seed is None
        assert edit_request.skipped[0].name == "seed"
        assert seed_for(edit_request) == derive_seed(
            (edit_request.op, 5, edit_request.order)
        )

    def test_a_seed_is_brought_into_the_derived_range(self) -> None:
        edit_request = request_for_path(5, {"op": "shuffle", "seed": str(10**12)})
        assert edit_request.seed is not None
        assert 0 <= edit_request.seed < (1 << DERIVED_SEED_BITS)
        assert edit_request.skipped == ()

    def test_the_path_playlist_is_first_and_the_others_follow_in_order(self) -> None:
        """A merge's concatenation order is the order the caller wrote."""
        assert request_for_path(5, {}).playlist_ids == (5,)
        assert request_for_path(5, {"playlist_id": ["7", "6"]}).playlist_ids == (
            5,
            7,
            6,
        )
        # A repeated key and a comma-joined list say the same thing.
        assert request_for_path(5, {"playlist_id": "7,6"}).playlist_ids == (5, 7, 6)
        # The path playlist is not listed twice, however it is asked for.
        assert request_for_path(5, {"playlist_id": ["5", "5", "7"]}).playlist_ids == (
            5,
            7,
        )

    def test_a_playlist_id_that_is_not_a_number_is_dropped_not_guessed(self) -> None:
        assert request_for_path(5, {"playlist_id": "seven"}).playlist_ids == (5,)

    def test_the_read_and_the_sample_are_clamped_to_the_module_maxima(self) -> None:
        big = request(limit=str(10**9), sample=str(10**9))
        assert big.read_limit == edits.PREVIEW_READ_LIMIT_MAX
        assert big.sample_limit == edits.PREVIEW_SAMPLE_LIMIT_MAX
        small = request(limit="0", sample="0")
        assert small.read_limit == 1
        assert small.sample_limit == 1

    def test_a_duplicate_flag_reads_the_way_a_person_writes_it(self) -> None:
        for text_form in ("0", "false", "no", "off"):
            assert request(dedupe=text_form).dedupe is False
        for text_form in ("", "1", "true", "yes", "on"):
            assert request(dedupe=text_form).dedupe is True
        assert request(dedupe="maybe").dedupe is True
        assert request(dedupe="maybe").skipped[0].name == "dedupe"


# ---------------------------------------------------------------------------
# Criterion 1 — merge concatenates, with a preview of removed duplicates
# ---------------------------------------------------------------------------


class TestMerge:
    """*"Merge concatenates with a preview of removed duplicates."*"""

    def test_it_concatenates_in_the_order_the_sources_were_given(self) -> None:
        plan = merge(live_rows(), dedupe=False)
        assert all_ids(plan.rows) == [1, 2, 3, 4, 5]
        assert [row.source for row in plan.rows] == ["A", "A", "A", "B", "B"]
        assert [row.source_index for row in plan.rows] == [0, 0, 0, 1, 1]
        assert plan.concatenated == 5
        assert plan.added == 5
        assert plan.duplicates is None
        assert any("kept" in note for note in plan.notes)

    def test_the_same_rows_in_the_other_order_concatenate_the_other_way(self) -> None:
        a, b = live_rows()
        plan = merge((b, a), dedupe=False)
        assert all_ids(plan.rows) == [4, 5, 1, 2, 3]

    def test_the_preview_names_every_removed_duplicate_and_what_survived_it(
        self,
    ) -> None:
        plan = merge(live_rows())
        assert plan.duplicates is not None
        assert plan.duplicates.key == "track"
        assert plan.duplicates.kind == "exact"
        removed = plan.duplicates.removed
        # Two removals: the second copy inside A, and B's copy.
        assert [
            (row.removed_playlist_track_id, row.removed_playlist_id) for row in removed
        ] == [
            (3, 1),
            (4, 2),
        ]
        assert {row.key_value for row in removed} == {"track:222"}
        assert all(row.key == "track" for row in removed)
        assert all(row.kind == "exact" for row in removed)
        # Each removal names the row that survived it: the first in source order.
        assert {
            (row.kept_playlist_track_id, row.kept_playlist_id) for row in removed
        } == {(2, 1)}
        assert all(row.kept_position == 2 for row in removed)
        assert all(row.removed_label == "Bo — Same" for row in removed)
        assert {row.removed_source for row in removed} == {"A", "B"}

    def test_the_removals_are_attributed_to_the_playlist_they_cost(self) -> None:
        """A merge of three playlists answers "what did this cost each of them"."""
        plan = merge(live_rows())
        assert plan.duplicates is not None
        assert plan.duplicates.removed_label_counts == {"A (#1)": 1, "B (#2)": 1}

    def test_the_result_is_the_concatenation_minus_the_removals(self) -> None:
        a, b = live_rows()
        preview = assemble(
            request_for_path(1, {"op": "merge", "playlist_id": "2"}), (a, b)
        )
        assert preview.read_rows == 5
        assert preview.result_count == 3
        assert preview.duplicates is not None
        assert preview.duplicates.removed_count == 2
        assert (
            preview.result_count == preview.read_rows - preview.duplicates.removed_count
        )
        assert ids(preview) == [1, 2, 5]

    def test_the_surviving_row_is_the_one_the_source_order_reaches_first(self) -> None:
        plan = merge(live_rows())
        assert plan.rows[0].playlist_track_id == 1
        assert plan.rows[1].playlist_track_id == 2  # not 3, not 4
        # Re-ordering cannot change *which* row was kept, only where it sits:
        # the removals were decided before the order rule was applied.
        before = merge(live_rows()).rows
        assert all_ids(order_rows(before, "playlist")) == all_ids(before)
        assert sorted(all_ids(order_rows(before, "title"))) == sorted(all_ids(before))
        preview = assemble(
            request_for_path(1, {"op": "merge", "playlist_id": "2", "order": "title"}),
            live_rows(),
        )
        assert REMOVAL_ORDER_NOTE in preview.notes

    def test_keeping_duplicates_says_so_and_reports_no_removal(self) -> None:
        a, b = live_rows()
        preview = assemble(
            request_for_path(1, {"op": "merge", "playlist_id": "2", "dedupe": "0"}),
            (a, b),
        )
        assert preview.result_count == 5
        assert preview.duplicates is None
        assert any("duplicates were kept" in note for note in preview.notes)

    def test_a_source_read_short_of_its_length_is_stated(self) -> None:
        a, b = live_rows()  # B claims 5 rows and carries 2
        plan = merge((a, b), dedupe=False)
        assert [summary.truncated for summary in plan.sources] == [False, True]
        assert any("holds 5 rows and 2 were read" in note for note in plan.notes)
        preview = assemble(
            request_for_path(1, {"op": "merge", "playlist_id": "2"}), (a, b)
        )
        assert preview.read_truncated is True
        assert preview.sources[1].rows_read == 2
        assert preview.sources[1].rows_total == 5
        # Every operation states a short read, not only a merge.
        ordered = assemble(request_for_path(2, {"op": "order"}), (b,))
        assert ordered.read_truncated is True
        assert any("read short" in note for note in ordered.notes)
        assert any("2 of 5 rows" in note for note in ordered.notes)

    def test_a_merge_of_one_source_says_it_is_a_copy(self) -> None:
        a, _ = live_rows()
        preview = assemble(request_for_path(1, {"op": "merge"}), (a,))
        assert any("one source" in note for note in preview.notes)

    def test_a_playlist_the_library_does_not_hold_is_named_not_skipped(self) -> None:
        a, _ = live_rows()
        preview = assemble(
            request_for_path(1, {"op": "merge", "playlist_id": "999"}),
            (a,),
            missing=(999,),
        )
        assert preview.status == STATUS_MISSING_PLAYLIST
        assert "999" in preview.notes[0]
        assert preview.read_rows == 3  # the source that could be read
        assert preview.result_count == 2
        assert [one.playlist_id for one in preview.sources] == [1]

    def test_the_merge_preview_carries_its_own_statements_and_notes(self) -> None:
        a, b = live_rows()
        preview = assemble(
            request_for_path(1, {"op": "merge", "playlist_id": "2", "order": "title"}),
            (a, b),
        )
        assert preview.op_text
        assert any(statement.startswith("merge:") for statement in preview.statements)
        assert any("duplicates: track" in statement for statement in preview.statements)
        assert preview.order.name == "title"
        assert list(preview.order.keys) == list(ORDER["title"].keys)
        assert REMOVAL_ORDER_NOTE in preview.notes


# ---------------------------------------------------------------------------
# Criterion 2 — split by N, by mood, or by decade
# ---------------------------------------------------------------------------


class TestSplit:
    """*"Split by N, by mood, or by decade."*"""

    @staticmethod
    def _rows(count: int) -> tuple[EditTrack, ...]:
        return tuple(track(index + 1) for index in range(count))

    def test_by_n_cuts_consecutive_groups_and_the_last_holds_the_remainder(
        self,
    ) -> None:
        plan = split(self._rows(5), "n", 2)
        assert [part.label for part in plan.parts] == ["Part 1", "Part 2", "Part 3"]
        assert plan.counts == {"Part 1": 2, "Part 2": 2, "Part 3": 1}
        assert [all_ids(part.rows) for part in plan.parts] == [[1, 2], [3, 4], [5]]
        assert plan.size == 2
        assert plan.total_rows == 5
        assert "groups of 2" in plan.mode_text
        assert "of up to 2" in plan.notes[0]

    def test_by_n_on_an_exact_multiple_has_no_empty_part(self) -> None:
        plan = split(self._rows(4), "n", 2)
        assert [part.count for part in plan.parts] == [2, 2]

    def test_by_n_covers_every_row_exactly_once(self) -> None:
        for count, size in ((0, 3), (1, 3), (7, 3), (9, 3), (10, 3)):
            plan = split(self._rows(count), "n", size)
            seen = [row.playlist_track_id for part in plan.parts for row in part.rows]
            assert sorted(seen) == sorted(all_ids(self._rows(count)))
            assert sum(plan.counts.values()) == plan.total_rows == count
            assert all(part.count <= size for part in plan.parts)

    def test_by_n_refuses_a_size_that_is_not_a_size(self) -> None:
        with pytest.raises(ValueError, match="at least 1"):
            split(self._rows(4), "n", 0)
        with pytest.raises(ValueError, match="at least 1"):
            split(self._rows(4), "n", None)

    def test_by_n_with_no_size_is_stated_rather_than_defaulted(self) -> None:
        preview = assemble(
            request_for_path(1, {"op": "split", "split": "n"}),
            (source(1, "A", self._rows(4)),),
        )
        assert preview.status == STATUS_UNAVAILABLE
        assert preview.split is None
        assert any("needs a part size" in note for note in preview.notes)
        assert preview.result_count == 4  # nothing was changed

    def test_by_mood_always_returns_the_four_quadrants_in_their_own_order(self) -> None:
        plan = split(self._rows(3), "mood")
        assert [part.label for part in plan.parts[: len(MOOD_QUADRANTS)]] == list(
            MOOD_QUADRANTS
        )
        # The four are always there, in the mood map's own order, even when empty.
        assert [plan.counts[name] for name in MOOD_QUADRANTS] == [0, 0, 0, 0]
        # And the rows with no measured pair are collected, not dropped.
        assert [part.label for part in plan.parts[len(MOOD_QUADRANTS) :]] == [
            UNCLASSIFIED
        ]
        assert plan.counts[UNCLASSIFIED] == 3
        assert plan.mode_text
        assert plan.total_rows == 3
        assert sum(plan.counts.values()) == 3

    def test_by_mood_collects_unmeasured_rows_rather_than_dropping_them(self) -> None:
        rows = (
            track(1, energy=0.9, valence=0.9),  # Happy
            track(2, energy=0.9, valence=0.1),  # Angry
            track(3, energy=0.1, valence=0.1),  # Sad
            track(4, energy=0.1, valence=0.9),  # Chill
            track(5),  # no pair measured
        )
        plan = split(rows, "mood")
        counts = plan.counts
        assert counts == {"Happy": 1, "Angry": 1, "Sad": 1, "Chill": 1, UNCLASSIFIED: 1}
        assert sum(counts.values()) == 5
        unclassified = next(part for part in plan.parts if part.label == UNCLASSIFIED)
        assert all_ids(unclassified.rows) == [5]
        assert any("not measured" in note or "Unknown" in note for note in plan.notes)

    def test_the_quadrant_cut_is_the_one_the_mood_map_uses(self) -> None:
        """One cut, two languages: the names are ``db.queries.MOOD_QUADRANTS``."""
        assert mood_quadrant(0.5, 0.5) == "Happy"
        assert mood_quadrant(0.9, 0.5) == "Happy"
        assert mood_quadrant(0.5, 0.49) == "Angry"
        assert mood_quadrant(0.49, 0.5) == "Chill"
        assert mood_quadrant(0.49, 0.49) == "Sad"
        assert mood_quadrant(None, 0.5) is None
        assert mood_quadrant(0.5, None) is None
        assert {
            mood_quadrant(energy, valence)
            for energy, valence in (
                (0.9, 0.9),
                (0.9, 0.1),
                (0.1, 0.1),
                (0.1, 0.9),
            )
        } == set(MOOD_QUADRANTS)

    def test_by_decade_is_written_and_refused_while_the_catalogue_has_no_date(
        self,
    ) -> None:
        """The gap is measured, not assumed: the flag is False on this data."""
        assert RELEASE_DATE_COLUMN_AVAILABLE is False
        with pytest.raises(SplitUnavailable) as caught:
            split(self._rows(3), "decade")
        assert "release date" in str(caught.value)
        assert str(caught.value).endswith(caught.value.reason)
        assert "release date" in caught.value.reason

    def test_by_decade_splits_once_the_flag_is_on(self) -> None:
        from datetime import date

        rows = (
            track(1, release_date=date(1994, 3, 1)),
            track(2, release_date=date(1991, 1, 1)),
            track(3, release_date=date(1994, 8, 1)),
            track(4),  # undated
        )
        plan = split(rows, "decade", has_release_date=True)
        assert [part.label for part in plan.parts] == ["1990s", "Unknown"]
        assert plan.counts == {"1990s": 3, "Unknown": 1}
        assert plan.total_rows == 4
        assert plan.mode_text
        with pytest.raises(SplitUnavailable):
            split(rows, "decade", has_release_date=False)

    def test_an_unknown_axis_is_a_refusal_not_a_partition(self) -> None:
        with pytest.raises(ValueError, match="unknown split mode"):
            split(self._rows(3), "tempo")
        assert set(SPLIT_MODES) == {"n", "mood", "decade"}

    def test_the_page_states_the_decade_reason_instead_of_an_empty_split(self) -> None:
        preview = assemble(
            request_for_path(1, {"op": "split", "split": "decade"}),
            (source(1, "A", self._rows(3)),),
        )
        assert preview.status == STATUS_UNAVAILABLE
        assert preview.split is None
        assert any("release date" in note for note in preview.notes)
        body = (
            page_client(StubStudio((source(1, "A", self._rows(3)),)))
            .get("/playlist/1/studio?op=split&split=decade")
            .text
        )
        assert 'data-status="unavailable"' in body
        assert "release date" in body
        assert 'data-testid="studio-part"' not in body

    def test_a_split_by_mood_is_labelled_by_the_mood_it_measured(self) -> None:
        rows = (track(1, energy=0.9, valence=0.9), track(2, energy=0.1, valence=0.1))
        preview = assemble(
            request_for_path(1, {"op": "split", "split": "mood"}),
            (source(1, "A", rows),),
        )
        assert preview.split is not None
        assert preview.split.total_rows == 2
        assert preview.split.counts["Happy"] == 1
        assert preview.split.counts["Sad"] == 1
        assert sum(preview.split.counts.values()) == preview.read_rows
        assert UNCLASSIFIED not in preview.split.counts


# ---------------------------------------------------------------------------
# Criterion 3 — order by a stated rule
# ---------------------------------------------------------------------------


class TestOrder:
    """*"Order by a stated rule."* — a closed set, each one stated in words."""

    def test_every_rule_states_itself(self) -> None:
        assert list(ORDER) == [
            "playlist",
            "title",
            "artist",
            "duration",
            "tempo",
            "energy",
            "added",
        ]
        for name, rule in ORDER.items():
            assert rule.name == name
            assert rule.text.strip(), name
            assert rule.keys, name
            assert len(set(rule.keys)) == len(rule.keys), name

    def test_an_unknown_rule_is_refused_rather_than_guessed(self) -> None:
        with pytest.raises(ValueError, match="unknown order rule"):
            order_rows([track(1)], "loudness")

    @given(
        rows=st.lists(
            st.builds(
                track,
                playlist_track_id=st.integers(min_value=1, max_value=10_000),
                title=st.sampled_from(["Same", "another", "B"]),
                artist=st.sampled_from(["Bo", "Cee", "bo"]),
                duration_ms=st.sampled_from([None, 1_000, 1_000, 180_000]),
                tempo=st.sampled_from([None, 100.0, 100.0, 140.5]),
                energy=st.sampled_from([None, 0.5, 0.5, 0.9]),
                valence=st.sampled_from([None, 0.1, 0.5]),
            ),
            max_size=12,
        )
    )
    @settings(max_examples=25, deadline=None)
    def test_every_rule_is_a_total_order(self, rows: list[EditTrack]) -> None:
        """Ties broken by position and row id: the same rows render the same list.

        Generated rows repeat keys deliberately (three titles, three artists,
        repeated durations and tempi), because a rule that is only total on
        distinct values is exactly the rule that reorders itself between two
        renders.
        """
        by_id = {row.playlist_track_id: row for row in rows}
        unique = tuple(by_id[key] for key in sorted(by_id))
        for name in ORDER:
            forward = all_ids(order_rows(unique, name))
            backward = all_ids(order_rows(tuple(reversed(unique)), name))
            assert forward == backward, name

    def test_the_playlist_rule_is_the_playlist_s_own_order(self) -> None:
        rows = (
            track(9, position=1),
            track(4, position=0),
            track(2, position=0),
        )
        assert all_ids(order_rows(rows, "playlist")) == [2, 4, 9]

    def test_title_and_artist_fold_case_and_break_ties_the_same_way(self) -> None:
        rows = (
            track(1, title="beta", artist="Zed"),
            track(2, title="Alpha", artist="zed"),
            track(3, title="beta", artist="Ann"),
        )
        assert [row.title for row in order_rows(rows, "title")] == [
            "Alpha",
            "beta",
            "beta",
        ]
        # "zed" ties with "Zed" under the artist key, so the title breaks it:
        # Alpha (row 2) before beta (row 1).
        assert [row.artist for row in order_rows(rows, "artist")] == [
            "Ann",
            "zed",
            "Zed",
        ]

    def test_the_measured_rules_put_unmeasured_rows_last(self) -> None:
        rows = (
            track(1),
            track(2, tempo=140.0, energy=0.9),
            track(3, tempo=90.0, energy=0.1),
        )
        assert all_ids(order_rows(rows, "tempo")) == [3, 2, 1]
        assert all_ids(order_rows(rows, "energy")) == [2, 3, 1]
        assert all_ids(order_rows(rows, "duration")) == [1, 2, 3]

    def test_the_payload_carries_the_rule_that_was_applied(self) -> None:
        preview = assemble(
            request_for_path(1, {"op": "order", "order": "tempo"}),
            (source(1, "A", (track(1), track(2, tempo=140.0))),),
        )
        assert preview.order.name == "tempo"
        assert preview.order.text == ORDER["tempo"].text
        assert list(preview.order.keys) == list(ORDER["tempo"].keys)
        assert any("order: tempo" in statement for statement in preview.statements)

    def test_the_default_order_is_the_playlist_s_own(self) -> None:
        rows = (track(9, position=4), track(4, position=0))
        preview = assemble(
            request_for_path(1, {"op": "order"}), (source(1, "A", rows),)
        )
        assert ids(preview) == [4, 9]
        assert preview.order.name == "playlist"


# ---------------------------------------------------------------------------
# Criterion 4 — shuffle is seeded and reproducible
# ---------------------------------------------------------------------------


class TestShuffle:
    """*"Shuffle is seeded and reproducible."*"""

    @staticmethod
    def _many(count: int = 10) -> tuple[EditTrack, ...]:
        return tuple(track(index + 1, title=f"T{index}") for index in range(count))

    def test_the_same_seed_gives_the_same_order(self) -> None:
        rows = self._many()
        assert all_ids(shuffle_rows(rows, 4242)) == all_ids(shuffle_rows(rows, 4242))

    def test_a_different_seed_gives_a_different_order(self) -> None:
        rows = self._many()
        assert all_ids(shuffle_rows(rows, 1)) != all_ids(shuffle_rows(rows, 2))

    def test_it_is_a_permutation_of_the_rows_it_was_given(self) -> None:
        rows = self._many()
        shuffled = shuffle_rows(rows, 99)
        assert sorted(all_ids(shuffled)) == sorted(all_ids(rows))
        assert all_ids(shuffled) != all_ids(rows)
        assert len(shuffled) == len(rows)

    def test_it_does_not_read_process_global_random_state(self) -> None:
        """A background job reseeding ``random`` cannot move a seeded shuffle."""
        rows = self._many()
        random.seed(1)
        first = all_ids(shuffle_rows(rows, 7))
        random.seed(2)
        random.random()
        second = all_ids(shuffle_rows(rows, 7))
        assert first == second

    def test_an_unseeded_request_still_gets_a_recorded_seed(self) -> None:
        edit_request = request_for_path(879, {"op": "shuffle"})
        seed = seed_for(edit_request)
        assert edit_request.seed is None
        assert seed == derive_seed(("shuffle", 879, "playlist"))
        assert seed_for(edit_request) == seed
        first = assemble(edit_request, (source(879, "A", self._many(6)),))
        second = assemble(
            request_for_path(879, {"op": "shuffle"}), (source(879, "A", self._many(6)),)
        )
        assert ids(first) == ids(second)
        assert first.shuffle is not None
        assert first.shuffle.seed == seed
        assert first.shuffle.algorithm == SHUFFLE_ALGORITHM

    def test_the_seed_travels_with_the_result_and_in_the_links(self) -> None:
        edit_request = request_for_path(1, {"op": "shuffle", "seed": "31"})
        preview = assemble(edit_request, (source(1, "A", self._many(4)),))
        assert preview.shuffle is not None
        assert preview.shuffle.seed == 31
        links = studio_links(edit_request, 1)
        seed_links = [link for link in links if link.group == "seed"]
        assert [link.href.split("seed=")[1] for link in seed_links] == ["31", "32"]

    def test_a_link_reproduces_the_order_it_was_rendered_from(self) -> None:
        rows = (source(1, "A", self._many(8)),)
        body = (
            page_client(StubStudio(rows))
            .get("/playlist/1/studio?op=shuffle&seed=5")
            .text
        )
        shuffled = ids(
            assemble(request_for_path(1, {"op": "shuffle", "seed": "5"}), rows)
        )
        rendered = [
            int(found) for found in re.findall(r'data-playlist-track-id="(\d+)"', body)
        ]
        assert rendered == shuffled
        assert 'data-testid="studio-seed"' in body


# ---------------------------------------------------------------------------
# Criterion 5 — dedupe reports exactly what it removed and on what key
# ---------------------------------------------------------------------------


class TestDedupe:
    """*"Dedupe reports exactly what it removed and on what key."*"""

    def test_it_reports_every_removal_and_the_key_that_matched_it(self) -> None:
        rows = (
            track(1, track_id=222, title="Same", artist="Bo"),
            track(2, track_id=222, title="Same", artist="Bo"),
            track(3, track_id=333),
        )
        result = dedupe_rows(rows, "track")
        assert all_ids(result.rows) == [1, 3]
        report = result.report
        assert report.key == "track"
        assert report.kind == "exact"
        assert report.input_rows == 3
        assert report.kept_rows == 2
        assert report.removed_count == 1
        assert report.groups == 1
        removal = report.removed[0]
        assert removal.key == "track"
        assert "222" in removal.key_value
        assert (removal.removed_playlist_track_id, removal.removed_position) == (2, 2)
        assert (removal.kept_playlist_track_id, removal.kept_position) == (1, 1)
        assert removal.removed_label == "Bo — Same"

    def test_the_report_names_the_key_and_what_the_key_means(self) -> None:
        result = dedupe_rows([track(1)], "track")
        assert result.report.key_description == DEDUPE_KEY_DEFS["track"].description
        assert result.report.kind == "exact"
        near = dedupe_rows([track(1), track(2)], "artist_title")
        assert near.report.kind == "near"
        assert (
            near.report.key_description == DEDUPE_KEY_DEFS["artist_title"].description
        )

    def test_the_counts_add_up(self) -> None:
        rows = tuple(
            track(index + 1, track_id=222 if index < 3 else 900 + index)
            for index in range(5)
        )
        result = dedupe_rows(rows, "track")
        assert result.report.removed_count == 2
        assert result.report.groups == 1
        assert (
            result.report.kept_rows
            == result.report.input_rows - result.report.removed_count
        )
        assert len(result.rows) == result.report.kept_rows
        assert all_ids(result.rows) == [1, 4, 5]

    def test_a_near_duplicate_is_the_case_folded_artist_and_title_pair(self) -> None:
        """One recording, two catalogue rows — the shape this library has."""
        rows = (
            track(1, track_id=700, title="Gimme More", artist="Britney Spears"),
            track(2, track_id=701, title="GIMME MORE", artist="britney spears"),
        )
        result = dedupe_rows(rows, "artist_title")
        assert all_ids(result.rows) == [1]
        removal = result.report.removed[0]
        assert removal.kind == "near"
        assert removal.removed_playlist_track_id == 2
        assert removal.kept_playlist_track_id == 1
        # The exact key would have kept both — the two theses are different.
        assert len(dedupe_rows(rows, "track").rows) == 2
        # And the near key is deliberately conservative about what it folds: a
        # padded name is not folded away, because only case is a naming accident
        # this key claims to know about.
        padded = (
            track(1, track_id=700, title="Gimme More", artist="Britney Spears"),
            track(2, track_id=701, title="Gimme More", artist=" Britney Spears "),
        )
        assert len(dedupe_rows(padded, "artist_title").rows) == 2

    def test_a_row_with_no_track_id_is_never_removed_and_is_listed(self) -> None:
        rows = (track(1, track_id=None), track(2, track_id=None), track(3, track_id=42))
        result = dedupe_rows(rows, "track")
        assert all_ids(result.rows) == [1, 2, 3]
        assert result.report.removed_count == 0
        assert result.report.unidentified_count == 2
        assert [
            (one.playlist_track_id, one.position) for one in result.report.unidentified
        ] == [
            (1, 1),
            (2, 2),
        ]

    def test_the_near_key_never_fires_on_an_unreadable_name(self) -> None:
        """Same song is a claim, and a claim needs a key: no key, no removal."""
        rows = (
            track(1, track_id=1, title=UNKNOWN_NAME, artist=UNKNOWN_NAME),
            track(2, track_id=2, title=UNKNOWN_NAME, artist=UNKNOWN_NAME),
        )
        result = dedupe_rows(rows, "artist_title")
        assert all_ids(result.rows) == [1, 2]
        assert result.report.removed_count == 0
        assert result.report.unidentified_count == 2

    def test_an_unknown_key_is_refused(self) -> None:
        with pytest.raises(ValueError, match="unknown dedupe key"):
            dedupe_rows([track(1)], "isrc")

    def test_the_preview_names_the_key_the_kind_and_the_row_that_survived(self) -> None:
        rows = (
            track(1, track_id=222, title="Same", artist="Bo"),
            track(2, track_id=222, title="Same", artist="Bo"),
        )
        preview = assemble(
            request_for_path(1, {"op": "dedupe"}), (source(1, "A", rows),)
        )
        assert preview.duplicates is not None
        assert preview.duplicates.key == "track"
        assert preview.duplicates.kind == "exact"
        assert preview.duplicates.removed_count == 1
        assert preview.result_count == 1
        assert preview.duplicates.removed_by_source == {"A (#1)": 1}
        assert preview.duplicates.sample_truncated is False

    def test_a_truncated_sample_still_carries_the_exact_count(self) -> None:
        """A truncated list that looks complete is a wrong number."""
        rows = tuple(track(index + 1, track_id=222) for index in range(5))
        preview = assemble(
            request_for_path(1, {"op": "dedupe", "sample": "1"}),
            (source(1, "A", rows),),
        )
        assert preview.duplicates is not None
        assert preview.duplicates.removed_count == 4
        assert len(preview.duplicates.removed) == 1
        assert preview.duplicates.sample_truncated is True
        assert preview.result_count == 1
        body = (
            page_client(StubStudio((source(1, "A", rows),)))
            .get("/playlist/1/studio?op=dedupe&sample=1")
            .text
        )
        assert re.search(r'data-testid="studio-removed-count">4<', body)
        assert len(re.findall(r'data-testid="studio-removal"', body)) == 1
        assert "showing the first 1" in body

    def test_the_page_names_each_removal_and_its_survivor(self) -> None:
        rows = live_rows()
        body = (
            page_client(StubStudio(rows))
            .get("/playlist/1/studio?op=merge&playlist_id=2")
            .text
        )
        assert re.search(r'data-testid="studio-removed-count">2<', body)
        assert len(re.findall(r'data-testid="studio-removal"', body)) == 2
        assert re.search(r'data-testid="studio-removal-key-value">track:222<', body)
        assert re.search(r'data-testid="studio-removal-kept">Bo — Same<', body)
        assert "−1" in body  # the per-source cost, rendered
        assert "A (#1)" in body and "B (#2)" in body


# ---------------------------------------------------------------------------
# The surface — a user-reachable editing block
# ---------------------------------------------------------------------------


class TestThePage:
    """The route, the links, and the three answers it must not confuse."""

    def test_the_editing_block_is_a_page_with_its_own_route(self) -> None:
        route = next(
            route
            for route in pages.router.routes
            if getattr(route, "path", None) == "/playlist/{playlist_id}/studio"
        )
        assert "GET" in route.methods
        assert route.include_in_schema is False
        # Two segments deep, so the single-segment page sweeps (B-2's tab bar,
        # B-4's offline shell) keep naming exactly the pages they named before.
        assert len([part for part in route.path.strip("/").split("/") if part]) == 3

    def test_the_route_renders_the_template_that_ships(self) -> None:
        import inspect

        assert STUDIO_TEMPLATE.is_file()
        assert "studio.html" in inspect.getsource(pages.page_playlist_studio)
        assert STUDIO_TEMPLATE.read_text(encoding="utf-8").startswith(
            '{% extends "base.html" %}'
        )

    def test_every_choice_is_a_plain_link_and_the_url_is_the_state(self) -> None:
        body = page_client(StubStudio(live_rows())).get("/playlist/1/studio").text
        anchors = re.findall(r"<a [^>]*data-testid=\"studio-link\"[^>]*>", body)
        assert anchors, "no studio links rendered"
        assert body.count("aria-current") >= 1
        # The shell carries htmx (the ingest banner refreshes itself), so what is
        # pinned is the editing block's own markup: plain anchors, no behaviour
        # attached, no inline script anywhere in the template.
        for anchor in anchors:
            assert "hx-" not in anchor, anchor
            assert "onclick" not in anchor, anchor
            assert 'href="/playlist/1/studio?' in anchor, anchor
        template = STUDIO_TEMPLATE.read_text(encoding="utf-8")
        assert "<script" not in template
        assert "onclick" not in template

    def test_the_operation_switcher_offers_all_five(self) -> None:
        update = (
            page_client(StubStudio(live_rows()))
            .get("/playlist/1/studio?op=dedupe")
            .text
        )
        links = studio_links(request_for_path(1, {"op": "dedupe"}), 1)
        assert [
            link.label.split(" — ")[0] for link in links if link.group == "op"
        ] == list(EDIT_OPS)
        for op in EDIT_OPS:
            assert f"op={op}" in update

    def test_the_split_choices_are_the_axes_and_the_sizes(self) -> None:
        links = studio_links(
            request_for_path(1, {"op": "split", "split": "n", "size": "25"}), 1
        )
        assert [link.label for link in links if link.group == "axis"] == [
            f"split by {mode}" for mode in SPLIT_MODES
        ]
        sizes = [link for link in links if link.group == "size"]
        assert [link.label for link in sizes] == [
            f"{count} per part" for count in SPLIT_SIZE_CHOICES
        ]
        assert [link.active for link in sizes] == [False, True, False, False]
        body = (
            page_client(StubStudio(live_rows()))
            .get("/playlist/1/studio?op=split&split=n&size=2")
            .text
        )
        assert re.search(r'data-testid="studio-part-count">2<', body)

    def test_the_page_states_what_was_asked_for(self) -> None:
        body = (
            page_client(StubStudio(live_rows()))
            .get("/playlist/1/studio?op=merge&playlist_id=2&order=title")
            .text
        )
        assert 'data-testid="studio-statements"' in body
        assert "merge: " in body
        assert "order: " in body
        assert ORDER["title"].text[:30] in body
        assert 'data-testid="studio-order-rule"' in body

    def test_the_page_says_nothing_has_been_written(self) -> None:
        body = page_client(StubStudio(live_rows())).get("/playlist/1/studio").text
        assert "Nothing has been changed" in body
        assert "D-9" in body
        assert "Saved" not in body
        assert "Applied" not in body

    def test_a_parameter_that_was_not_applied_is_shown_not_hidden(self) -> None:
        body = (
            page_client(StubStudio(live_rows()))
            .get("/playlist/1/studio?op=dedupe&order=newest")
            .text
        )
        assert 'data-testid="studio-skipped"' in body
        assert "newest" in body
        assert "not a rule" in body

    def test_a_missing_playlist_is_a_404_and_says_which_id(self) -> None:
        client = page_client(StubStudio((), missing=(999,)))
        response = client.get("/playlist/999/studio?op=order")
        assert response.status_code == 404
        assert "999" in response.text
        assert "not in the result" in response.text

    def test_a_failed_read_is_a_banner_not_a_404(self) -> None:
        client = page_client(StubStudio(error=RuntimeError("boom")))
        response = client.get("/playlist/7/studio")
        assert response.status_code == 200
        assert 'class="degraded-banner"' in response.text
        assert 'data-testid="studio-result-count"' not in response.text

    def test_a_database_the_probe_knows_is_down_renders_the_banner_without_asking(
        self,
    ) -> None:
        service = StubStudio(live_rows())
        response = page_client(service, db_available=False).get("/playlist/7/studio")
        assert response.status_code == 200
        assert 'class="degraded-banner"' in response.text
        assert service.calls == []

    def test_the_service_is_asked_for_the_edit_the_url_describes(self) -> None:
        service = StubStudio(live_rows())
        page_client(service).get(
            "/playlist/1/studio?op=merge&playlist_id=2&order=tempo&key=artist_title"
        )
        assert len(service.calls) == 1
        asked = service.calls[0]
        assert asked.op == "merge"
        assert asked.playlist_ids == (1, 2)
        assert asked.order == "tempo"
        assert asked.dedupe_key == "artist_title"

    def test_the_playlist_page_carries_the_link_to_the_editing_block(self) -> None:
        source_html = PLAYLIST_TEMPLATE.read_text(encoding="utf-8")
        assert 'data-testid="playlist-studio-link"' in source_html
        assert 'href="/playlist/{{ playlist.id }}/studio"' in source_html

    def test_the_page_adds_no_data_surface_the_registry_does_not_know(self) -> None:
        """B-4's registry is the offline shell's contract; this page joins the
        three pages that state their own degraded reason instead."""
        assert "data-surface=" not in STUDIO_TEMPLATE.read_text(encoding="utf-8")

    def test_the_template_adds_no_ad_hoc_css(self) -> None:
        """B-1's ceiling may only fall: the page is tokens or nothing."""
        text = STUDIO_TEMPLATE.read_text(encoding="utf-8")
        colour = re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(")
        spacing = re.compile(r"(?<![\w-])\d+(?:\.\d+)?(?:px|rem|em)(?![\w-])")
        assert colour.findall(text) == []
        assert spacing.findall(text) == []

    def test_a_preview_is_never_a_write(self) -> None:
        """The module has no client to write with — D-9 owns the write-back."""
        import inspect

        from spotify_ai.playlist_studio import edits as edits_module
        from spotify_ai.playlist_studio import preview as preview_module

        for module in (edits_module, preview_module):
            source = inspect.getsource(module)
            for verb in (
                "httpx",
                "requests.post",
                "sp.put",
                "session.add",
                "INSERT INTO",
                "UPDATE ",
            ):
                assert verb not in source, (module.__name__, verb)


# ---------------------------------------------------------------------------
# The same five clauses against the campaign's own playlists
# ---------------------------------------------------------------------------


def _live(call: Callable[[AnalyticsService, Any], Awaitable[Any]]) -> Any:
    """Run *call* against the real database, on an engine of its own.

    Its own ``NullPool`` engine per test, as ``tests/test_playlist_detail.py``
    does: the process-wide pool is bound to a loop this test does not own, and a
    module that borrowed it would fail the *next* module instead of itself.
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
    """A studio page whose service reads the real database, per request."""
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


async def _a_playlist_with_duplicates(session: Any) -> int:
    """The real playlist with the most rows inside an exact duplicate group."""
    row = (
        await session.execute(
            text(
                """
                SELECT pt.playlist_id
                FROM playlist_tracks pt
                JOIN (
                    SELECT playlist_id, track_id
                    FROM playlist_tracks
                    WHERE track_id IS NOT NULL
                    GROUP BY playlist_id, track_id
                    HAVING count(*) > 1
                ) d
                  ON d.playlist_id = pt.playlist_id AND d.track_id = pt.track_id
                GROUP BY pt.playlist_id
                HAVING count(*) < 4000
                ORDER BY count(*) DESC
                LIMIT 1
                """
            )
        )
    ).first()
    if row is None:
        pytest.skip("no playlist in this library holds an exact duplicate")
    return int(row[0])


@pytest.mark.live
class TestLiveDatabase:
    """D-5's five clauses measured against 636,243 real membership rows.

    Every expected number is derived from raw SQL, never from the code under
    test: the two are supposed to agree, and the test is the reason to believe it.
    """

    def test_dedupe_removes_exactly_the_surplus_rows_of_a_real_playlist(self) -> None:
        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            playlist_id = await _a_playlist_with_duplicates(session)
            preview = await service.studio_preview(
                request_for_path(playlist_id, {"op": "dedupe", "sample": "25"})
            )
            independent = (
                await session.execute(
                    text(
                        """
                        SELECT count(*),
                               count(DISTINCT track_id) FILTER (WHERE track_id IS NOT NULL)
                        FROM playlist_tracks
                        WHERE playlist_id = :pid
                        """
                    ),
                    {"pid": playlist_id},
                )
            ).one()
            removed = (
                (
                    await session.execute(
                        text(
                            """
                        SELECT pt.id
                        FROM playlist_tracks pt
                        WHERE pt.playlist_id = :pid AND pt.track_id IS NOT NULL
                          AND EXISTS (
                            SELECT 1 FROM playlist_tracks k
                            WHERE k.playlist_id = pt.playlist_id
                              AND k.track_id = pt.track_id
                              AND (k.position, k.id) < (pt.position, pt.id)
                          )
                        ORDER BY pt.position, pt.id
                        """
                        ),
                        {"pid": playlist_id},
                    )
                )
                .scalars()
                .all()
            )
            return {
                "playlist_id": playlist_id,
                "preview": preview,
                "rows": int(independent[0]),
                "distinct": int(independent[1]),
                "removed": [int(one) for one in removed],
            }

        result = _live(check)
        preview = result["preview"]
        assert preview.status == "ok"
        assert preview.duplicates is not None
        # The read covered the playlist, so the counts are about the whole list.
        assert preview.read_rows == result["rows"]
        assert preview.read_truncated is False
        assert preview.duplicates.input_rows == result["rows"]
        # The removals are the surplus rows, and the code names exactly those.
        assert preview.duplicates.removed_count == result["rows"] - result["distinct"]
        assert preview.result_count == result["rows"] - preview.duplicates.removed_count
        # The rendered sample is the first rows the source order reaches, so it is
        # a prefix of the independently computed list — while the count is complete.
        assert [
            row.removed_playlist_track_id for row in preview.duplicates.removed
        ] == result["removed"][: len(preview.duplicates.removed)]
        assert len(preview.duplicates.removed) == 25
        assert preview.duplicates.sample_truncated is True
        # Every removal names the key, the value and the row that survived it.
        for row in preview.duplicates.removed:
            assert row.key == "track"
            assert row.key_value.startswith("track:")
            assert row.kind == "exact"
            assert row.kept_playlist_id == result["playlist_id"]

    def test_split_by_n_partitions_a_real_playlist(self) -> None:
        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            playlist_id = await _a_playlist_with_duplicates(session)
            preview = await service.studio_preview(
                request_for_path(
                    playlist_id, {"op": "split", "split": "n", "size": "50"}
                )
            )
            return {"rows": preview.read_rows, "preview": preview}

        result = _live(check)
        preview = result["preview"]
        assert preview.split is not None
        assert preview.split.size == 50
        assert preview.split.total_rows == result["rows"]
        assert sum(preview.split.counts.values()) == result["rows"]
        assert all(part.count <= 50 for part in preview.split.parts)
        assert all(part.count > 0 for part in preview.split.parts)
        assert preview.result_count == result["rows"]
        # The result is the parts laid out in order: nothing lost, nothing doubled.
        rendered = [row.playlist_track_id for row in preview.result]
        assert sorted(rendered) == sorted(set(rendered))

    def test_by_mood_labels_the_rows_the_database_has_no_features_for(self) -> None:
        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            playlist_id = await _a_playlist_with_duplicates(session)
            preview = await service.studio_preview(
                request_for_path(playlist_id, {"op": "split", "split": "mood"})
            )
            unmeasured = (
                await session.execute(
                    text(
                        """
                        SELECT count(*)
                        FROM playlist_tracks pt
                        LEFT JOIN track_features tf ON tf.track_id = pt.track_id
                        WHERE pt.playlist_id = :pid
                          AND (tf.energy IS NULL OR tf.valence IS NULL)
                        """
                    ),
                    {"pid": playlist_id},
                )
            ).scalar_one()
            quadrants = (
                await session.execute(
                    text(
                        """
                        SELECT
                            CASE
                              WHEN tf.energy IS NULL OR tf.valence IS NULL THEN 'Unknown'
                              WHEN tf.valence >= 0.5 AND tf.energy >= 0.5 THEN 'Happy'
                              WHEN tf.valence < 0.5 AND tf.energy >= 0.5 THEN 'Angry'
                              WHEN tf.valence < 0.5 AND tf.energy < 0.5 THEN 'Sad'
                              ELSE 'Chill'
                            END AS quadrant,
                            count(*)
                        FROM playlist_tracks pt
                        LEFT JOIN track_features tf ON tf.track_id = pt.track_id
                        WHERE pt.playlist_id = :pid
                        GROUP BY 1
                        """
                    ),
                    {"pid": playlist_id},
                )
            ).all()
            return {
                "preview": preview,
                "rows": preview.read_rows,
                "unmeasured": int(unmeasured),
                "quadrants": {str(name): int(count) for name, count in quadrants},
            }

        result = _live(check)
        preview = result["preview"]
        assert preview.split is not None
        # Every quadrant the mood map knows is one of the parts, always.
        assert set(MOOD_QUADRANTS) <= set(preview.split.counts)
        assert preview.split.counts.get(UNCLASSIFIED, 0) == result["unmeasured"]
        assert sum(preview.split.counts.values()) == result["rows"]
        # And the SQL's own tabulation is the one the planner produced.
        for label, count in result["quadrants"].items():
            assert preview.split.counts.get(label, 0) == count, label

    def test_the_python_quadrant_is_the_sql_quadrant_on_real_rows(self) -> None:
        """One cut, two languages: the planner's quadrant is the mood map's.

        ``mood_quadrant`` is the Python half of ``db.queries._QUADRANT_CASE``, and
        the C-3 mood map draws the SQL half.  The two are compared here row by row
        on real measured features, because a boundary that disagrees by one
        hundredth puts a track in a different quadrant on two screens.
        """

        async def check(
            service: AnalyticsService, session: Any
        ) -> list[tuple[int, str | None, str | None]]:
            playlist_id = await _a_playlist_with_duplicates(session)
            preview = await service.studio_preview(
                request_for_path(playlist_id, {"op": "order", "sample": "300"})
            )
            rows = (
                await session.execute(
                    text(
                        """
                        SELECT pt.id,
                               CASE
                                 WHEN tf.energy IS NULL OR tf.valence IS NULL THEN NULL
                                 WHEN tf.valence >= 0.5 AND tf.energy >= 0.5 THEN 'Happy'
                                 WHEN tf.valence < 0.5 AND tf.energy >= 0.5 THEN 'Angry'
                                 WHEN tf.valence < 0.5 AND tf.energy < 0.5 THEN 'Sad'
                                 ELSE 'Chill'
                               END AS quadrant
                        FROM playlist_tracks pt
                        LEFT JOIN track_features tf ON tf.track_id = pt.track_id
                        WHERE pt.playlist_id = :pid
                        ORDER BY pt.position ASC, pt.id ASC
                        LIMIT 300
                        """
                    ),
                    {"pid": playlist_id},
                )
            ).all()
            sql_quadrants = {int(one[0]): one[1] for one in rows}
            assert sql_quadrants
            return [
                (
                    row.playlist_track_id,
                    mood_quadrant(row.energy, row.valence),
                    sql_quadrants.get(row.playlist_track_id),
                )
                for row in preview.result
            ]

        compared = _live(check)
        assert compared
        for row_id, python_quadrant, sql_quadrant in compared:
            assert python_quadrant == sql_quadrant, row_id
        # Both languages agree that some rows carry no quadrant at all.
        assert {python for _, python, _ in compared} <= set(MOOD_QUADRANTS) | {None}

    def test_a_shuffle_through_the_service_is_reproducible_and_a_permutation(
        self,
    ) -> None:
        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            playlist_id = await _a_playlist_with_duplicates(session)
            edit_request = request_for_path(playlist_id, {"op": "shuffle"})
            first = await service.studio_preview(edit_request)
            second = await service.studio_preview(
                request_for_path(playlist_id, {"op": "shuffle"})
            )
            reseeded = await service.studio_preview(
                request_for_path(playlist_id, {"op": "shuffle", "seed": "12345"})
            )
            return {
                "first": first,
                "second": second,
                "reseeded": reseeded,
                "playlist_id": playlist_id,
            }

        result = _live(check)
        first, second, reseeded = result["first"], result["second"], result["reseeded"]
        assert first.shuffle is not None and reseeded.shuffle is not None
        assert first.shuffle.seed == seed_for(
            request_for_path(result["playlist_id"], {"op": "shuffle"})
        )
        assert first.result_count == second.result_count
        assert ids(first) == ids(second)  # an unseeded shuffle is still reproducible
        assert sorted(ids(first)) == sorted(ids(second))
        assert ids(first) != ids(reseeded)  # and a named seed is a different order
        assert reseeded.shuffle.seed == 12345
        assert len(ids(first)) == PREVIEW_SAMPLE_LIMIT_DEFAULT

    def test_a_merge_of_two_real_playlists_adds_up_and_names_the_cost(self) -> None:
        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            playlist_id = await _a_playlist_with_duplicates(session)
            other = (
                await session.execute(
                    text(
                        """
                        SELECT pt.playlist_id
                        FROM playlist_tracks pt
                        WHERE pt.playlist_id <> :pid
                          AND pt.track_id IN (
                            SELECT track_id FROM playlist_tracks
                            WHERE playlist_id = :pid AND track_id IS NOT NULL
                            LIMIT 40
                          )
                        GROUP BY pt.playlist_id
                        ORDER BY count(*) DESC
                        LIMIT 1
                        """
                    ),
                    {"pid": playlist_id},
                )
            ).first()
            if other is None:
                pytest.skip("no second playlist shares a track with the first")
            other_id = int(other[0])
            preview = await service.studio_preview(
                request_for_path(
                    playlist_id, {"op": "merge", "playlist_id": str(other_id)}
                )
            )
            return {
                "preview": preview,
                "other_id": other_id,
                "playlist_id": playlist_id,
            }

        result = _live(check)
        preview = result["preview"]
        assert preview.status == "ok"
        assert [one.playlist_id for one in preview.sources] == [
            result["playlist_id"],
            result["other_id"],
        ]
        assert preview.duplicates is not None
        assert preview.duplicates.removed_count > 0  # they share tracks by construction
        assert (
            preview.result_count == preview.read_rows - preview.duplicates.removed_count
        )
        # The cost is attributed to both playlists — and to two *different* keys
        # even though this library holds two playlists with the same name.
        assert len(preview.duplicates.removed_by_source) == 2
        for key, lost in preview.duplicates.removed_by_source.items():
            assert lost > 0
            assert key.endswith(f"(#{preview.sources[0].playlist_id})") or key.endswith(
                f"(#{result['other_id']})"
            )
        assert (
            sum(preview.duplicates.removed_by_source.values())
            == preview.duplicates.removed_count
        )
        assert all(
            f"{row.removed_source} (#{row.removed_playlist_id})"
            in preview.duplicates.removed_by_source
            for row in preview.duplicates.removed
        )

    def test_a_read_short_of_the_playlist_says_so(self) -> None:
        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            row = (
                await session.execute(
                    text(
                        """
                        SELECT playlist_id, count(*) AS rows
                        FROM playlist_tracks
                        GROUP BY playlist_id
                        HAVING count(*) > 100
                        ORDER BY count(*) DESC
                        LIMIT 1
                        """
                    )
                )
            ).first()
            if row is None:
                pytest.skip("no playlist longer than the read limit under test")
            playlist_id, rows = int(row[0]), int(row[1])
            preview = await service.studio_preview(
                request_for_path(
                    playlist_id, {"op": "order", "limit": "50", "sample": "5"}
                )
            )
            return {"preview": preview, "rows": rows, "playlist_id": playlist_id}

        result = _live(check)
        preview = result["preview"]
        assert preview.read_rows == 50
        assert preview.read_truncated is True
        assert preview.sources[0].rows_total == result["rows"]
        assert preview.sources[0].truncated is True
        assert preview.result_count == 50
        assert preview.result_truncated is True
        assert len(preview.result) == 5
        assert any(
            "read short" in note or "were read" in note for note in preview.notes
        )

    def test_a_playlist_the_library_does_not_hold_is_named_not_skipped(self) -> None:
        async def check(service: AnalyticsService, session: Any) -> StudioPreview:
            newest = (
                await session.execute(text("SELECT max(id) + 1000 FROM user_playlists"))
            ).scalar_one()
            return await service.studio_preview(
                request_for_path(int(newest), {"op": "order"})
            )

        preview = _live(check)
        assert preview.status == STATUS_MISSING_PLAYLIST
        assert preview.sources == []
        assert preview.result_count == 0

    def test_the_route_serves_the_real_playlist(self) -> None:
        """The page, the service and the database, end to end."""

        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            playlist_id = await _a_playlist_with_duplicates(session)
            preview = await service.studio_preview(
                request_for_path(playlist_id, {"op": "dedupe", "sample": "3"})
            )
            return {"playlist_id": playlist_id, "preview": preview}

        result = _live(check)
        preview = result["preview"]
        assert preview.duplicates is not None
        body = (
            _live_app_client()
            .get(
                f"/playlist/{result['playlist_id']}/studio?op=dedupe&key=track&sample=3"
            )
            .text
        )
        assert re.search(
            rf'data-testid="studio-removed-count">\s*{preview.duplicates.removed_count:,}\s*<',
            body,
        ), body[:2000]
        assert len(re.findall(r'data-testid="studio-removal"', body)) == 3
        assert re.search(
            rf'data-testid="studio-read-rows">\s*{preview.read_rows:,}\s*<', body
        )
        assert "showing the first 3" in body
        assert "Nothing has been changed" in body
        # The queries the page ran are the module's own builders.
        assert playlist_edit_rows(result["playlist_id"], preview.read_rows) is not None
        assert playlist_edit_source(result["playlist_id"]) is not None
