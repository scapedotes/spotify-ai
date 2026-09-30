"""D-11 · normalize — level a playlist's sequence by measured loudness.

Roadmap item **D-11**, image 10's *NORMALIZE TRACKS* — the one feature the
reference images show that the roadmap never carried.  What is under test:

1. the operation is offered by the studio as an ordinary link, like its siblings;
2. the plan never makes the sequence jump more than the playlist already did;
3. the target is the playlist's own median, not a constant someone picked;
4. rows without a usable measurement are kept and stated, never dropped;
5. a playlist that measures nothing says so rather than returning itself;
6. the rendered view carries the target, both step sizes and the gain sample,
   capped by the same ``sample_limit`` every other block uses.
"""

from __future__ import annotations

from spotify_ai.playlist_studio.edits import (
    EDIT_OPS,
    NORMALIZE_MIN_LUFS,
    NORMALIZE_TARGET_LUFS,
    OP_TEXT,
    EditRequest,
    EditTrack,
    PlaylistSource,
    normalize_rows,
    resolve_edit_request,
)
from spotify_ai.playlist_studio.preview import assemble, studio_links


def row(index: int, loudness: float | None) -> EditTrack:
    """One membership row, with only the field this item reads set."""
    return EditTrack(
        playlist_track_id=index,
        playlist_id=1,
        position=index,
        track_id=index * 10,
        title=f"Track {index}",
        artist="Artist",
        duration_ms=180_000,
        loudness=loudness,
    )


def request(**params: object) -> EditRequest:
    return resolve_edit_request(params)


def source(rows: tuple[EditTrack, ...], playlist_id: int = 1) -> PlaylistSource:
    return PlaylistSource(
        playlist_id=playlist_id, name="Mix", rows=rows, rows_total=len(rows)
    )


class TestTheOperationIsOffered:
    def test_normalize_is_one_of_the_studios_operations(self) -> None:
        assert "normalize" in EDIT_OPS
        assert "normalize" in OP_TEXT

    def test_the_studio_offers_it_as_a_plain_link(self) -> None:
        links = studio_links(request(op="normalize"), 1)
        op_links = [link for link in links if link.group == "op"]
        assert any("op=normalize" in link.href for link in op_links), [
            link.href for link in op_links
        ]


class TestThePlan:
    def test_it_never_makes_the_sequence_jumpier(self) -> None:
        rows = (
            row(1, -5.0),
            row(2, -20.0),
            row(3, -8.0),
            row(4, -30.0),
            row(5, -12.0),
        )
        plan = normalize_rows(rows)
        assert plan.max_step_before == 22.0
        assert plan.max_step_after is not None
        assert plan.max_step_after <= plan.max_step_before

    def test_the_target_is_the_playlists_own_median(self) -> None:
        plan = normalize_rows((row(1, -20.0), row(2, -10.0), row(3, -30.0)))
        assert plan.target == -20.0

    def test_an_even_count_median_is_the_midpoint(self) -> None:
        plan = normalize_rows((row(1, -20.0), row(2, -10.0)))
        assert plan.target == -15.0

    def test_a_named_target_wins(self) -> None:
        plan = normalize_rows((row(1, -20.0), row(2, -10.0)), target=-14.0)
        assert plan.target == -14.0

    def test_every_measured_row_is_in_the_result_exactly_once(self) -> None:
        rows = tuple(row(i, -30.0 + i) for i in range(1, 13))
        plan = normalize_rows(rows)
        assert len(plan.rows) == len(rows)
        assert sorted(r.playlist_track_id for r in plan.rows) == [
            r.playlist_track_id for r in rows
        ]

    def test_the_gains_are_the_target_minus_the_measurement(self) -> None:
        plan = normalize_rows((row(1, -20.0), row(2, -10.0), row(3, -30.0)))
        gains = {gain.row.playlist_track_id: gain.gain_db for gain in plan.gains}
        assert gains == {1: 0.0, 2: -10.0, 3: 10.0}


class TestUnmeasuredRows:
    def test_they_are_kept_at_the_end_in_their_own_order_and_stated(self) -> None:
        rows = (
            row(1, -5.0),
            row(2, None),
            row(3, -25.0),
            row(4, None),
        )
        plan = normalize_rows(rows)
        assert [r.playlist_track_id for r in plan.rows[-2:]] == [2, 4]
        assert plan.unmeasured == 2
        assert plan.measured == 2
        assert any("no usable loudness" in note for note in plan.notes)

    def test_a_silent_measurement_is_not_a_level(self) -> None:
        below = NORMALIZE_MIN_LUFS - 1
        plan = normalize_rows((row(1, -20.0), row(2, below)))
        assert plan.measured == 1
        assert plan.unmeasured == 1

    def test_a_playlist_that_measures_nothing_says_so(self) -> None:
        plan = normalize_rows((row(1, None), row(2, None)))
        assert plan.measured == 0
        assert plan.max_step_before is None and plan.max_step_after is None
        assert plan.target == NORMALIZE_TARGET_LUFS
        assert plan.notes, "an unanswerable request must say why"
        assert [r.playlist_track_id for r in plan.rows] == [1, 2]


class TestTheRenderedView:
    def test_the_preview_carries_the_target_counts_and_both_steps(self) -> None:
        rows = (row(1, -5.0), row(2, -20.0), row(3, -8.0))
        preview = assemble(request(op="normalize"), (source(rows),))
        assert preview.status == "ok"
        assert preview.normalize is not None
        view = preview.normalize
        assert view.target_lufs == -8.0
        assert view.measured_count == 3
        assert view.unmeasured_count == 0
        assert view.max_step_before == 15.0
        assert view.max_step_after is not None
        assert len(view.gains) == 3

    def test_the_gain_sample_obeys_the_sample_limit(self) -> None:
        rows = tuple(row(i, -30.0 + i) for i in range(1, 21))
        preview = assemble(
            request(op="normalize", sample=5), (source(rows),)
        )
        assert preview.normalize is not None
        assert len(preview.normalize.gains) == 5
        assert preview.normalize.measured_count == 20

    def test_the_result_is_the_normalized_order(self) -> None:
        rows = (row(1, -5.0), row(2, -20.0), row(3, -8.0))
        preview = assemble(request(op="normalize"), (source(rows),))
        assert preview.result_count == 3
        assert [r.playlist_track_id for r in preview.result] != [1, 2, 3]
