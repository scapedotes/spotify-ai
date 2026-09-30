"""G-1 · Discover Daily — the four horns of the acceptance criterion.

The roadmap's row asks for four things, and each has its own group here:

1. **A job run produces today's list** — :class:`TestToday` (offline, against an
   injected source) and :class:`TestAgainstTheLiveDatabase` (the real read, the
   real list, the real ledger row).
2. **The list is reproducible from its inputs** — :class:`TestReproducibility`:
   the same candidates and controls produce the same picks and the same
   fingerprint, from a shuffled input order too, and a changed input changes it.
   The property-based half lives in :class:`TestProperties`.
3. **Every track states why** — :class:`TestEveryTrackStatesWhy`: per-track
   sentences, per-track reason codes from the module's own vocabulary, and the
   honest absence of a vibe vector.
4. **A failed run notifies (A-9) rather than silently producing yesterday's
   copy** — :class:`TestTheFailurePathNotifies`: a failing build records a
   ``status='error'`` row carrying the greppable marker, produces no picks and
   no fingerprint, never falls back, and the headless entrypoint turns it into a
   non-zero exit; the read path refuses a date with no successful run.

The E-8 half — the fresh/familiar lanes and the per-artist cap are *E-8's*
controls, not a second implementation of them — is pinned in
:class:`TestTheControlsAreE8s`.
"""

import argparse
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from hypothesis import HealthCheck, given
from hypothesis import settings as hyp_settings
from hypothesis import strategies as st
from sqlalchemy import TextClause

from spotify_ai.jobs import discover_daily as dd
from spotify_ai.services.recommend_service import DEFAULT_DIVERSITY, DEFAULT_NOVELTY

# ---------------------------------------------------------------------------
# Fixtures: a candidate row, a source that serves them, a session that answers
# only the profile read the job does through it.
# ---------------------------------------------------------------------------


def candidate(
    track_id: int,
    *,
    feature: float = 0.9,
    vibe: float | None = None,
    played: bool = False,
    artist_id: int = 0,
    artist: str | None = None,
    name: str | None = None,
) -> dict[str, Any]:
    """One row shaped exactly as the pool SQL projects it."""
    return {
        "track_id": track_id,
        "name": name or f"Track {track_id}",
        "artist_id": artist_id,
        "artist_name": artist or f"Artist {artist_id}",
        "spotify_uri": f"spotify:track:{track_id:022d}",
        "energy": 0.72,
        "valence": 0.61,
        "danceability": 0.5,
        "instrumentalness": 0.05,
        "feature_similarity": feature,
        "vibe_similarity": vibe,
        "played_before": played,
    }


class _Result:
    """The bit of a SQLAlchemy ``Result`` the job's profile read touches."""

    def __init__(self, row: dict[str, Any] | None) -> None:
        self._row = row

    def mappings(self) -> "_Result":
        return self

    def first(self) -> dict[str, Any] | None:
        return self._row

    def one(self) -> dict[str, Any] | None:
        return self._row

    def all(self) -> list[Any]:
        return []


class FakeSession:
    """An ``AsyncSession`` stand-in that answers the taste-profile read.

    The candidate pool comes from the :class:`FakeSource`, so this only has to
    answer the one statement the job sends the session itself.
    """

    def __init__(self, profile: dict[str, Any] | None = None) -> None:
        self.profile = profile
        self.queries: list[str] = []

    async def execute(self, statement: Any, params: Any = None) -> _Result:
        self.queries.append(str(statement))
        return _Result(self.profile)


class FakeSource:
    """A :class:`dd.CandidateSource` serving a fixed pool.

    ``raises`` is what the failure-path tests use: a source that cannot read is
    exactly the "this run could not produce today's list" case.
    """

    def __init__(
        self,
        rows: list[dict[str, Any]],
        *,
        anchor: datetime | None = None,
        played_tracks: int | None = None,
        raises: BaseException | None = None,
    ) -> None:
        self.rows = rows
        self.anchor_at = anchor or ANCHOR
        self.played_tracks = played_tracks if played_tracks is not None else len(rows)
        self.raises = raises
        self.reads: list[dict[str, Any]] = []

    async def anchor(self, session: Any) -> datetime | None:
        if self.raises is not None:
            raise self.raises
        return self.anchor_at

    async def read(
        self,
        session: Any,
        *,
        window_start: datetime,
        window_end: datetime,
        limit: int,
    ) -> dd.PoolRead:
        self.reads.append(
            {"window_start": window_start, "window_end": window_end, "limit": limit}
        )
        if self.raises is not None:
            raise self.raises
        return dd.PoolRead(
            rows=tuple(self.rows),
            played_tracks=self.played_tracks,
            has_centroid=True,
        )


#: A fixed anchor: the window is anchored on the data, so a test can pin it.
ANCHOR = datetime(2026, 9, 29, 16, 4, 27, tzinfo=UTC)
#: A fixed "now": the run's list is dated to this UTC day.
NOW = datetime(2026, 9, 29, 17, 0, 0, tzinfo=UTC)


def a_pool(count: int = 40, **kwargs: Any) -> list[dict[str, Any]]:
    """A pool whose candidates differ by artist, familiarity and score.

    Twenty-three artists on purpose: the per-artist cap is 2 at the default
    diversity, so a shorter list would be truncation-by-fixture rather than the
    builder's own answer.
    """
    return [
        candidate(
            track_id=1000 + i,
            feature=0.99 - i * 0.001,
            vibe=0.4 if i % 3 == 0 else None,
            played=i % 2 == 0,
            artist_id=i % 23,
            **kwargs,
        )
        for i in range(count)
    ]


def build(
    rows: list[dict[str, Any]],
    *,
    length: int = 10,
    novelty: float | None = None,
    diversity: float | None = None,
    profile: dict[str, Any] | None = None,
    now: datetime = NOW,
    source: dd.CandidateSource | None = None,
    session: Any = None,
) -> Any:
    """Run the job's build on the shared live loop, with a fake in front."""
    import asyncio

    job = dd.DiscoverDailyJob(
        source=source or FakeSource(rows),
        window_days=14,
        length=length,
        novelty=novelty,
        diversity=diversity,
    )
    return asyncio.run(job.build(session or FakeSession(profile), now=now))


# ---------------------------------------------------------------------------
# 1 · A job run produces today's list
# ---------------------------------------------------------------------------


class TestToday:
    def test_the_list_is_dated_to_the_runs_own_utc_day(self) -> None:
        listing = build(a_pool())
        assert listing.list_date == "2026-09-29"
        assert listing.as_dict()["list_date"] == "2026-09-29"

    def test_the_list_is_not_empty_and_is_as_long_as_it_was_asked_for(self) -> None:
        listing = build(a_pool(count=60), length=12)
        assert listing.empty is False
        assert len(listing.picks) == 12
        assert [pick.position for pick in listing.picks] == list(range(1, 13))

    def test_the_window_is_anchored_on_the_newest_play(self) -> None:
        source = FakeSource(a_pool())
        build(a_pool(), source=source)
        read = source.reads[-1]
        assert read["window_end"] == ANCHOR
        assert read["window_start"] == ANCHOR - timedelta(days=14)

    def test_the_pool_is_fetched_wider_than_the_list(self) -> None:
        """The merge drops rows, so the pool has to carry more than the list."""
        source = FakeSource(a_pool(60))
        build(a_pool(60), length=10, source=source)
        assert source.reads[-1]["limit"] == dd.pool_limit(10)
        assert dd.pool_limit(10) > 10

    def test_a_history_with_no_plays_is_empty_and_not_an_error(self) -> None:
        listing = build([], source=FakeSource([], anchor=None))
        assert listing.empty is True
        assert listing.produced is True
        assert listing.as_dict()["status"] == "success"
        assert listing.picks == []

    def test_the_profile_is_read_for_the_novelty_control(self) -> None:
        session = FakeSession({"novelty_preference": 0.8})
        listing = build(a_pool(), novelty=None, session=session)
        assert listing.controls["novelty"] == 0.8
        assert listing.controls["novelty_source"] == "profile"
        assert session.queries  # the read happened


# ---------------------------------------------------------------------------
# 2 · The list is reproducible from its inputs
# ---------------------------------------------------------------------------


class TestReproducibility:
    def test_the_same_inputs_produce_the_same_list_and_the_same_fingerprint(
        self,
    ) -> None:
        first = build(a_pool(60), length=15)
        second = build(a_pool(60), length=15)
        assert first.fingerprint == second.fingerprint
        assert [p.as_dict() for p in first.picks] == [p.as_dict() for p in second.picks]

    def test_the_input_order_does_not_matter(self) -> None:
        rows = a_pool(60)
        shuffled = list(reversed(rows))
        assert build(rows).fingerprint == build(shuffled).fingerprint

    def test_a_different_window_is_a_different_list(self) -> None:
        first = dd.DiscoverDailyJob(
            source=FakeSource(a_pool(40)), window_days=14, length=10
        )
        second = dd.DiscoverDailyJob(
            source=FakeSource(a_pool(40)), window_days=30, length=10
        )
        import asyncio

        one = asyncio.run(first.build(FakeSession(), now=NOW))
        two = asyncio.run(second.build(FakeSession(), now=NOW))
        assert one.window_days != two.window_days
        assert one.fingerprint != two.fingerprint

    def test_the_recorded_inputs_are_enough_to_rebuild_the_list(self) -> None:
        """The payload carries the window and the controls, not just the picks."""
        listing = build(a_pool(40), length=8)
        payload = listing.as_dict()
        for key in (
            "list_date",
            "window_days",
            "window_start",
            "window_end",
            "length",
            "controls",
            "fingerprint",
        ):
            assert key in payload
        assert payload["window_days"] == 14
        assert payload["window_start"] and payload["window_end"]

    def test_a_changed_control_changes_the_list(self) -> None:
        low = build(a_pool(80), length=20, novelty=0.0)
        high = build(a_pool(80), length=20, novelty=1.0)
        assert low.fingerprint != high.fingerprint


# ---------------------------------------------------------------------------
# 3 · Every track states why
# ---------------------------------------------------------------------------


class TestEveryTrackStatesWhy:
    def test_every_pick_carries_its_own_sentence_and_reasons(self) -> None:
        listing = build(a_pool(60), length=15)
        assert len(listing.picks) == 15
        for pick in listing.picks:
            assert pick.why.strip().endswith(".")
            assert pick.why  # a sentence, not an empty string
            assert pick.reasons
            # The sentence is this pick's reasons, in order — not a list-level
            # boilerplate copied onto every row.
            for reason in pick.reasons:
                assert reason["detail"] in pick.why

    def test_the_sentences_are_not_all_the_same(self) -> None:
        listing = build(a_pool(60), length=15)
        whys = {pick.why for pick in listing.picks}
        assert len(whys) > 1

    def test_every_reason_code_is_in_the_vocabulary(self) -> None:
        listing = build(a_pool(60), length=20)
        for pick in listing.picks:
            for reason in pick.reasons:
                assert reason["code"] in dd.REASON_SOURCES, reason

    def test_a_vibe_vector_is_named_and_its_absence_is_stated(self) -> None:
        listing = build(a_pool(60), length=20)
        codes = {reason["code"] for pick in listing.picks for reason in pick.reasons}
        # The fixture pool has both kinds of candidate.
        assert "vibe_cosine" in codes
        assert "vibe_absent" in codes
        with_vibe = next(p for p in listing.picks if p.vibe_similarity is not None)
        without = next(p for p in listing.picks if p.vibe_similarity is None)
        assert "vibe-vector cosine" in with_vibe.why
        assert "no vibe vector yet" in without.why

    def test_a_fresh_track_says_so_and_a_known_one_says_so(self) -> None:
        listing = build(a_pool(60), length=20, novelty=0.5)
        fresh = [p for p in listing.picks if not p.played_before]
        known = [p for p in listing.picks if p.played_before]
        assert fresh and known
        assert all("never played" in p.why for p in fresh)
        assert all("played before" in p.why for p in known)

    def test_the_number_the_row_quotes_is_the_number_that_ranked_it(self) -> None:
        listing = build(a_pool(60), length=10)
        top = listing.picks[0]
        assert f"{top.feature_similarity:.2f}" in top.why

    def test_a_repeat_artist_states_its_share_of_the_cap(self) -> None:
        rows = [
            candidate(track_id=1000 + i, feature=0.99 - i * 0.001, artist_id=7)
            for i in range(6)
        ]
        listing = build(rows, length=6, diversity=0.5)
        assert len(listing.picks) == 2  # cap 2 for one artist
        assert listing.picks[1].artist_share == 2
        assert "diversity control caps an artist at 2" in listing.picks[1].why
        assert "artist_share" not in [
            reason["code"] for reason in listing.picks[0].reasons
        ]


# ---------------------------------------------------------------------------
# 4 · A failed run notifies (A-9) rather than silently producing yesterday's copy
# ---------------------------------------------------------------------------


class TestTheFailurePathNotifies:
    def _run(self, source: dd.CandidateSource, recorder: Any) -> dict[str, Any]:
        import asyncio

        job = dd.DiscoverDailyJob(
            source=source, window_days=14, length=10, recorder=recorder
        )
        return asyncio.run(job.run(FakeSession(), now=NOW))

    def test_a_failed_build_records_one_error_row(self) -> None:
        recorded: list[dict[str, Any]] = []
        payload = self._run(
            FakeSource([], raises=dd.UnrankableWindow("no feature vector")),
            recorded.append,
        )
        assert payload["status"] == "error"
        assert len(recorded) == 1
        assert recorded[0]["status"] == "error"
        assert recorded[0]["kind"] == dd.DISCOVER_KIND

    def test_the_error_row_names_the_failure_and_the_alert_marker(self) -> None:
        recorded: list[dict[str, Any]] = []
        payload = self._run(
            FakeSource([], raises=RuntimeError("the read timed out")), recorded.append
        )
        assert dd.FAILURE_MARKER in payload["error_line"]
        assert "the read timed out" in payload["error_line"]
        assert "RuntimeError" in payload["error_line"]
        assert recorded[0]["error_line"] == payload["error_line"]

    def test_a_failed_run_produces_no_list_and_no_fingerprint(self) -> None:
        payload = self._run(
            FakeSource([], raises=RuntimeError("boom")), lambda row: None
        )
        assert payload["picks"] == []
        assert payload["produced"] is False
        assert payload["fingerprint"] is None
        assert payload["stale_list_served"] is False

    def test_the_failure_is_logged_with_the_marker(self, caplog: Any) -> None:
        with caplog.at_level("WARNING"):
            self._run(FakeSource([], raises=RuntimeError("boom")), lambda row: None)
        assert dd.FAILURE_MARKER in caplog.text

    def test_a_successful_run_records_one_row_with_its_picks(self) -> None:
        recorded: list[dict[str, Any]] = []
        payload = self._run(FakeSource(a_pool(60)), recorded.append)
        assert payload["status"] == "success"
        assert len(recorded) == 1
        assert len(recorded[0]["picks"]) == 10
        assert recorded[0]["kind"] == dd.DISCOVER_KIND

    def test_the_headless_entrypoint_fails_the_execution(
        self, monkeypatch: Any
    ) -> None:
        """``status='error'`` is a non-zero exit — the other half of A-9."""
        from spotify_ai.cli.main import _handle_job

        async def _error(self: Any, name: str) -> dict[str, Any]:
            return {"status": "error", "error_line": "DISCOVER_DAILY_FAILED boom"}

        monkeypatch.setattr(
            "spotify_ai.services.learning_scheduler.LearningScheduler.run_job", _error
        )
        assert _handle_job(argparse.Namespace(name="discover")) == 1

    def test_the_headless_entrypoint_passes_a_good_run(self, monkeypatch: Any) -> None:
        from spotify_ai.cli.main import _handle_job

        async def _ok(self: Any, name: str) -> dict[str, Any]:
            return {"status": "success", "picks": []}

        monkeypatch.setattr(
            "spotify_ai.services.learning_scheduler.LearningScheduler.run_job", _ok
        )
        assert _handle_job(argparse.Namespace(name="discover")) == 0

    def test_the_read_path_keys_on_the_date_and_never_falls_back(self) -> None:
        sql = str(dd._LIST_SQL)
        assert "details ->> 'list_date' = :list_date" in sql
        assert "status = 'success'" in sql
        # A fallback would be ``ORDER BY id DESC LIMIT 1`` with no date in the
        # WHERE clause; the date is what stops yesterday's copy being served.
        assert "list_date" in sql.split("ORDER BY")[0]

    def test_no_list_for_today_says_so_rather_than_serving_yesterday(self) -> None:
        assert "does not serve the previous day's list" in dd.NO_LIST_FOR_TODAY


# ---------------------------------------------------------------------------
# E-8's controls, reused rather than forked
# ---------------------------------------------------------------------------


class TestTheControlsAreE8s:
    def test_the_defaults_are_e8s_own(self) -> None:
        plan = dd.resolve_controls(length=10)
        assert plan["novelty"] == DEFAULT_NOVELTY
        assert plan["diversity"] == DEFAULT_DIVERSITY
        assert plan["novelty_source"] == "default"
        assert plan["per_artist_cap"] == 2

    def test_the_profile_supplies_the_novelty_default(self) -> None:
        session = FakeSession({"novelty_preference": 0.9})
        listing = build(a_pool(40), novelty=None, session=session)
        assert listing.controls["novelty"] == 0.9
        assert listing.controls["novelty_source"] == "profile"

    def test_a_passed_control_beats_the_profile(self) -> None:
        session = FakeSession({"novelty_preference": 0.9})
        listing = build(a_pool(40), novelty=0.1, session=session)
        assert listing.controls["novelty"] == 0.1
        assert listing.controls["novelty_source"] == "request"

    def test_diversity_moves_the_per_artist_cap(self) -> None:
        assert dd.resolve_controls(length=10, diversity=0.0)["per_artist_cap"] == 3
        assert dd.resolve_controls(length=10, diversity=1.0)["per_artist_cap"] == 1

    def test_a_full_familiar_lane_keeps_every_fresh_track_out(self) -> None:
        """novelty 0 reserves every place for tracks you already know."""
        rows = [
            candidate(
                track_id=1000 + i,
                feature=0.99 - i * 0.001,
                played=True,
                artist_id=i,
            )
            for i in range(10)
        ] + [
            candidate(track_id=2000 + i, feature=0.5, played=False, artist_id=100 + i)
            for i in range(5)
        ]
        listing = build(rows, length=10, novelty=0.0)
        assert len(listing.picks) == 10
        assert all(pick.played_before for pick in listing.picks)

    def test_high_novelty_admits_the_fresh_lane(self) -> None:
        rows = [
            candidate(
                track_id=1000 + i,
                feature=0.99 - i * 0.001,
                played=True,
                artist_id=i,
            )
            for i in range(10)
        ] + [
            candidate(track_id=2000 + i, feature=0.5, played=False, artist_id=100 + i)
            for i in range(5)
        ]
        listing = build(rows, length=10, novelty=1.0)
        fresh = [pick for pick in listing.picks if not pick.played_before]
        assert len(fresh) == 5

    def test_the_artist_cap_is_enforced_across_the_whole_list(self) -> None:
        listing = build(a_pool(120), length=20, diversity=0.5)
        shares: dict[Any, int] = {}
        for pick in listing.picks:
            shares[pick.artist_id] = shares.get(pick.artist_id, 0) + 1
        assert max(shares.values()) <= 2


# ---------------------------------------------------------------------------
# The window, the length and the SQL's own shape
# ---------------------------------------------------------------------------


class TestTheNumbers:
    @pytest.mark.parametrize(
        ("asked", "expected"),
        [
            (None, dd.DEFAULT_LIST_LENGTH),
            (0, dd.MIN_LIST_LENGTH),
            (-4, dd.MIN_LIST_LENGTH),
            (12, 12),
            (10_000, dd.MAX_LIST_LENGTH),
        ],
    )
    def test_the_length_is_clamped_rather_than_refused(
        self, asked: int | None, expected: int
    ) -> None:
        assert dd.resolve_length(asked) == expected

    def test_the_window_is_at_least_one_day(self) -> None:
        assert dd.resolve_window_days(0) == 1
        assert dd.resolve_window_days(-3) == 1
        assert dd.resolve_window_days(30) == 30

    def test_a_naive_now_is_read_as_utc(self) -> None:
        naive = datetime(2026, 9, 29, 23, 30)  # noqa: DTZ001 — the point of the test
        assert dd.list_date_of(naive) == "2026-09-29"
        assert dd.ensure_utc(naive).tzinfo is UTC

    def test_the_pool_is_ranked_by_e2s_own_expression(self) -> None:
        sql = " ".join(str(dd._POOL_SQL).split())
        assert "feature_similarity + :vibe_weight * COALESCE(vibe_similarity, 0)" in sql
        assert "ORDER BY score DESC, track_id ASC" in sql

    def test_the_pool_leaves_out_what_the_window_already_played(self) -> None:
        sql = " ".join(str(dd._POOL_SQL).split())
        assert "t.id NOT IN (SELECT track_id FROM recent)" in sql

    def test_the_pool_drops_a_cosine_that_is_not_a_number(self) -> None:
        sql = " ".join(str(dd._POOL_SQL).split())
        assert "<> 'NaN'::float8" in sql

    def test_the_window_is_half_open_at_neither_end_but_bounded(self) -> None:
        sql = " ".join(str(dd._POOL_SQL).split())
        assert "lh.ts >= :window_start" in sql
        assert "lh.ts <= :window_end" in sql

    def test_the_statements_are_parameterised(self) -> None:
        for statement in (dd._POOL_SQL, dd._CENTROID_SQL, dd._ANCHOR_SQL, dd._LIST_SQL):
            assert isinstance(statement, TextClause)
        pool = str(dd._POOL_SQL)
        for name in (
            ":window_start",
            ":window_end",
            ":band_low",
            ":vibe_weight",
            ":limit",
        ):
            assert name in pool


# ---------------------------------------------------------------------------
# The declaration: one job, declared the way the other four are
# ---------------------------------------------------------------------------


class TestTheJobIsDeclared:
    def test_the_cli_offers_the_job(self) -> None:
        from spotify_ai.cli.main import build_parser

        parser = build_parser()
        args = parser.parse_args(["job", "discover"])
        assert args.name == "discover"
        assert args.command == "job"

    def test_the_scheduler_dispatches_the_job(self) -> None:
        from spotify_ai.services.learning_scheduler import LearningScheduler

        assert hasattr(LearningScheduler, "_job_discover")

    def test_the_schedule_is_declared_like_the_others(self) -> None:
        """Declared in the JOBS array the existing four are declared in.

        The array *is* the declaration: the script's loop turns each entry into
        ``spotify-ai job <name>`` on a Cloud Run Job plus a Scheduler trigger.
        Adding a line here is the whole deployment act, and it is the owner's to
        run — this test only proves the line is there, well-formed, and in the
        same array as the others.
        """
        from pathlib import Path
        import re

        script = Path("deploy/gcp/jobs.sh").read_text(encoding="utf-8")
        entries = re.findall(r'^\s*"([a-z-]+):([^:]+):(.+)"\s*$', script, re.MULTILINE)
        discover = [entry for entry in entries if entry[0] == "discover"]
        assert len(discover) == 1, entries
        _, cron, what = discover[0]
        assert cron == "0 6 * * *"  # daily, 06:00 Europe/Stockholm
        assert "Discover Daily" in what
        # The loop that consumes the array is untouched, so nothing beyond the
        # one array entry is added — and no gcloud call is made from a test.
        assert 'for ENTRY in "${JOBS[@]}"' in script
        assert '--args="job,${JOB}"' in script

    def test_the_settings_carry_the_lists_numbers(self) -> None:
        from spotify_ai.config.settings import Settings

        settings = Settings()
        assert settings.discover_window_days == dd.DEFAULT_WINDOW_DAYS
        assert settings.discover_list_length == dd.DEFAULT_LIST_LENGTH
        assert settings.discover_novelty is None
        assert settings.discover_diversity is None


class TestTheLedgerShowsTheListInTheApp:
    """The row the job writes is readable on the existing ``/jobs`` page.

    No new surface is added: the ledger page already renders every
    ``learning_runs`` row, so the daily list is visible in the app the moment
    its kind has a label and a one-line detail.  These tests pin both, because an
    unlabelled kind would show the raw string ``discover.daily`` and an
    unexplained row.
    """

    def test_the_kind_has_a_human_label(self) -> None:
        from spotify_ai.services import job_runs

        assert job_runs.JOB_LABELS[dd.DISCOVER_KIND] == "Discover Daily"

    def test_the_detail_names_the_day_and_the_length(self) -> None:
        from spotify_ai.services.job_runs import _detail_for

        listing = build(a_pool(40), length=8)
        detail = _detail_for(dd.DISCOVER_KIND, listing.as_dict(), None)
        assert "2026-09-29" in detail
        assert "8 track(s)" in detail
        assert "14-day window" in detail

    def test_a_failed_runs_detail_says_no_list_was_produced(self) -> None:
        from spotify_ai.services.job_runs import _detail_for

        payload = {
            "kind": dd.DISCOVER_KIND,
            "status": "error",
            "produced": False,
            "list_date": "2026-09-29",
            "picks": [],
        }
        assert _detail_for(dd.DISCOVER_KIND, payload, "boom") == "boom"
        assert _detail_for(dd.DISCOVER_KIND, payload, None) == "no list produced"


# ---------------------------------------------------------------------------
# Properties: the builder is pure, bounded and vocabulary-closed
# ---------------------------------------------------------------------------


_candidates = st.lists(
    st.builds(
        candidate,
        track_id=st.integers(min_value=1, max_value=2**31 - 1),
        feature=st.floats(min_value=-0.5, max_value=1.0, allow_nan=False),
        vibe=st.one_of(
            st.none(), st.floats(min_value=-1.0, max_value=1.0, allow_nan=False)
        ),
        played=st.booleans(),
        artist_id=st.integers(min_value=0, max_value=9),
    ),
    max_size=60,
)


class TestProperties:
    @given(rows=_candidates)
    @hyp_settings(max_examples=40, suppress_health_check=[HealthCheck.too_slow])
    def test_the_builder_is_pure_for_any_pool(self, rows: list[dict[str, Any]]) -> None:
        controls = dd.resolve_controls(length=10)
        first, un_first = dd.rank_picks(
            rows, length=10, controls=controls, window_days=14, played_tracks=99
        )
        second, un_second = dd.rank_picks(
            rows, length=10, controls=controls, window_days=14, played_tracks=99
        )
        assert [p.as_dict() for p in first] == [p.as_dict() for p in second]
        assert (un_first, un_second) == (0, 0)

    @given(rows=_candidates)
    @hyp_settings(max_examples=40, suppress_health_check=[HealthCheck.too_slow])
    def test_the_builder_is_independent_of_the_input_order(
        self, rows: list[dict[str, Any]]
    ) -> None:
        controls = dd.resolve_controls(length=10)
        forward, _ = dd.rank_picks(
            rows, length=10, controls=controls, window_days=14, played_tracks=99
        )
        backward, _ = dd.rank_picks(
            list(reversed(rows)),
            length=10,
            controls=controls,
            window_days=14,
            played_tracks=99,
        )
        assert [p.track_id for p in forward] == [p.track_id for p in backward]

    @given(
        rows=_candidates,
        length=st.integers(min_value=dd.MIN_LIST_LENGTH, max_value=dd.MAX_LIST_LENGTH),
        novelty=st.floats(min_value=0.0, max_value=1.0, allow_nan=False),
        diversity=st.floats(min_value=0.0, max_value=1.0, allow_nan=False),
    )
    @hyp_settings(max_examples=40, suppress_health_check=[HealthCheck.too_slow])
    def test_the_list_is_bounded_per_artist_and_in_length(
        self,
        rows: list[dict[str, Any]],
        length: int,
        novelty: float,
        diversity: float,
    ) -> None:
        controls = dd.resolve_controls(
            length=length, novelty=novelty, diversity=diversity
        )
        picks, _ = dd.rank_picks(
            rows, length=length, controls=controls, window_days=14, played_tracks=7
        )
        assert len(picks) <= length
        assert [p.position for p in picks] == list(range(1, len(picks) + 1))
        assert len({p.track_id for p in picks}) == len(picks)
        cap = controls["per_artist_cap"]
        shares: dict[Any, int] = {}
        for pick in picks:
            shares[pick.artist_id] = shares.get(pick.artist_id, 0) + 1
        assert max(shares.values(), default=0) <= cap

    @given(rows=_candidates)
    @hyp_settings(max_examples=40, suppress_health_check=[HealthCheck.too_slow])
    def test_every_reason_is_in_the_vocabulary_for_any_pool(
        self, rows: list[dict[str, Any]]
    ) -> None:
        controls = dd.resolve_controls(length=10)
        picks, _ = dd.rank_picks(
            rows, length=10, controls=controls, window_days=14, played_tracks=3
        )
        for pick in picks:
            assert pick.why
            assert pick.reasons
            for reason in pick.reasons:
                assert reason["code"] in dd.REASON_SOURCES

    @given(
        feature=st.floats(min_value=-1.0, max_value=1.0, allow_nan=False),
        vibe=st.one_of(
            st.none(), st.floats(min_value=-1.0, max_value=1.0, allow_nan=False)
        ),
    )
    @hyp_settings(max_examples=30)
    def test_one_candidate_ranks_the_same_whenever_it_is_ranked(
        self, feature: float, vibe: float | None
    ) -> None:
        rows = [candidate(1, feature=feature, vibe=vibe)]
        controls = dd.resolve_controls(length=5)
        first, _ = dd.rank_picks(
            rows, length=5, controls=controls, window_days=14, played_tracks=1
        )
        assert len(first) == 1
        assert first[0].feature_similarity == pytest.approx(feature)

    @given(
        rows=_candidates,
        length=st.integers(min_value=1, max_value=20),
    )
    @hyp_settings(max_examples=30, suppress_health_check=[HealthCheck.too_slow])
    def test_the_fingerprint_follows_the_picks(
        self, rows: list[dict[str, Any]], length: int
    ) -> None:
        controls = dd.resolve_controls(length=length)
        picks, _ = dd.rank_picks(
            rows, length=length, controls=controls, window_days=14, played_tracks=5
        )
        one = dd.list_fingerprint(
            list_date="2026-09-29",
            window_days=14,
            window_start="a",
            window_end="b",
            length=length,
            controls=controls,
            picks=picks,
        )
        two = dd.list_fingerprint(
            list_date="2026-09-29",
            window_days=14,
            window_start="a",
            window_end="b",
            length=length,
            controls=controls,
            picks=list(picks),
        )
        assert one == two
        assert len(one) == 64

    @given(feature=st.floats(min_value=-1.0, max_value=1.0, allow_nan=False))
    @hyp_settings(max_examples=20)
    def test_a_non_finite_similarity_is_dropped_and_counted(
        self, feature: float
    ) -> None:
        rows = [candidate(1, feature=feature), candidate(2, feature=float("nan"))]
        controls = dd.resolve_controls(length=5)
        picks, unrankable = dd.rank_picks(
            rows, length=5, controls=controls, window_days=14, played_tracks=2
        )
        assert unrankable == 1
        assert [p.track_id for p in picks] == [1]


# ---------------------------------------------------------------------------
# The real database: today's list, its whys, its ledger row
# ---------------------------------------------------------------------------


class TestAgainstTheLiveDatabase:
    """Skipped when the Cloud SQL proxy is unreachable (``live_engine``).

    The database work goes through ``run_live`` — the process-wide loop
    ``tests/conftest.py`` owns, which is the only loop the asyncpg pool may be
    used from.
    """

    def _build(self) -> Any:
        from spotify_ai.db.session import async_session_factory

        async def _run_build() -> Any:
            async with async_session_factory() as session:
                return await dd.DiscoverDailyJob().build(session)

        from tests.conftest import run_live

        return run_live(_run_build())

    def test_a_live_run_produces_todays_list_with_a_reason_per_track(
        self, live_engine: Any
    ) -> None:
        listing = self._build()
        assert listing.status == "success"
        assert listing.produced is True
        assert listing.empty is False
        assert listing.list_date == dd.list_date_of(None)
        assert len(listing.picks) == dd.DEFAULT_LIST_LENGTH
        assert listing.window_end is not None
        assert listing.played_tracks > 0
        for pick in listing.picks:
            assert pick.why.strip().endswith(".")
            assert pick.reasons
            for reason in pick.reasons:
                assert reason["code"] in dd.REASON_SOURCES

    def test_two_live_builds_from_the_same_inputs_agree(self, live_engine: Any) -> None:
        first = self._build()
        second = self._build()
        assert first.fingerprint == second.fingerprint
        assert [p.as_dict() for p in first.picks] == [p.as_dict() for p in second.picks]

    def test_a_live_run_is_readable_under_its_own_date_and_no_other(
        self, live_engine: Any
    ) -> None:
        from spotify_ai.db.session import async_session_factory
        from tests.conftest import run_live

        async def _run_and_read() -> tuple[dict[str, Any], Any, Any, Any, Any]:
            async with async_session_factory() as session:
                payload = await dd.DiscoverDailyJob().run(session)
            async with async_session_factory() as session:
                today = await dd.today_list(session)
                yesterday = await dd.latest_list(
                    session,
                    list_date=(
                        datetime.now(UTC).date() - timedelta(days=1)
                    ).isoformat(),
                )
                far_future = await dd.latest_list(session, list_date="2099-12-31")
                empty_past = await dd.latest_list(session, list_date="1970-01-01")
            return payload, today, yesterday, far_future, empty_past

        payload, today, yesterday, far_future, empty_past = run_live(_run_and_read())
        assert payload["status"] == "success"
        # The row the run just wrote is today's list, by fingerprint.
        assert today is not None
        assert today["fingerprint"] == payload["fingerprint"]
        assert today["list_date"] == payload["list_date"]
        # A date with no successful run returns nothing at all.  An unfiltered
        # "latest row" read would have answered today's row for both of these —
        # which is exactly the yesterday's-copy failure the item forbids.
        #
        # The two dates are chosen so that *no run can have claimed them*: one
        # before the app existed and one it will not reach for decades.  This test
        # originally asserted the same thing about "yesterday", which was a claim
        # about the world rather than about the code — the scheduled job is deployed
        # and writes a row every day, so yesterday is empty only on some days, and
        # the assertion failed on the others (measured 2026-09-30: it passed alone
        # and failed in a suite run for exactly that reason).  A test that goes red
        # when production works is a broken test.
        assert empty_past is None
        assert far_future is None
        # Yesterday stays as a probe, but only for what is actually true of it: if a
        # row exists it must be yesterday's own — never a copy of today's.
        assert yesterday is None or yesterday["list_date"] != today["list_date"]

    def test_a_ledger_row_is_written_for_every_run(self, live_engine: Any) -> None:
        """Two runs, two rows, and the read path answers with the newest."""
        from sqlalchemy import text
        from spotify_ai.db.session import async_session_factory
        from tests.conftest import run_live

        today = dd.list_date_of(None)

        async def _count_and_run() -> tuple[int, int, dict[str, Any] | None]:
            async with async_session_factory() as session:
                before = (
                    await session.execute(
                        text(
                            "SELECT COUNT(*) FROM learning_runs "
                            "WHERE kind = :kind AND details ->> 'list_date' = :date"
                        ),
                        {"kind": dd.DISCOVER_KIND, "date": today},
                    )
                ).scalar()
            async with async_session_factory() as session:
                await dd.DiscoverDailyJob(recorder=dd._write_learning_run).run(session)
            async with async_session_factory() as session:
                after = (
                    await session.execute(
                        text(
                            "SELECT COUNT(*) FROM learning_runs "
                            "WHERE kind = :kind AND details ->> 'list_date' = :date"
                        ),
                        {"kind": dd.DISCOVER_KIND, "date": today},
                    )
                ).scalar()
                read = await dd.today_list(session)
            return int(before or 0), int(after or 0), read

        before, after, read = run_live(_count_and_run())
        assert after == before + 1
        assert read is not None
        assert read["list_date"] == today
        assert len(read["picks"]) == dd.DEFAULT_LIST_LENGTH
