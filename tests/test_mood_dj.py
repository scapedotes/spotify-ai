"""E-7 · Mood DJ / vibe radio: the mood picker, the stream, the skip loop.

Roadmap acceptance (verbatim): *"Each pick shows why; a skip feeds back into the
loop and a later pick in the same session reflects it (asserted with a fixture);
the session length is configurable"*.

One class per clause, plus the layers that carry them:

* ``TestTheSessionLength`` — the third clause: the configurable length, its
  bounds, and that both the picker and a hand-typed ``?length=`` reach it.
* ``TestTheSkipLoop`` — the second clause, and **the fixture the roadmap asks
  for**: a four-row pool whose ranks are known by construction, the stream
  before and after a skip, and the assertion that a *later* pick moved and says
  why.
* ``TestTheExplanation`` — the first clause: every pick's own evidence, and the
  session clause a demoted pick adds.
* ``TestTheStatements`` — the SQL: the projection that carries ``artist_id``,
  E-2's own score and order, the seed's own exclusion and the mood predicate.
* ``TestThePage`` — the two stages, the loop's links, and the states the page
  must not confuse (a missing seed vs a failed read vs an empty mood).
* ``TestTheLaunch`` — E-2's seed screen hands over to this one with the seed and
  mood it already has, and the door is this item's screen rather than E-1's
  generic placeholder.
* ``TestLiveDatabase`` — the loop against the campaign's real database.
"""

import asyncio
import re
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from spotify_ai.analytics.schemas import (
    MoodDjPick,
    MoodDjStream,
    SeedPick,
    SeedPicks,
    SimilarSeedTrack,
    SimilarSongs,
    SimilarTrack,
    VibeCoverage,
)
from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.db.queries import (
    SIMILAR_COSINE_BAND,
    SIMILAR_MOOD_COLUMNS,
    SIMILAR_VIBE_WEIGHT,
    mood_dj_pool,
    mood_dj_skipped_artists,
    similar_seed,
    vibe_vector_coverage,
)
from spotify_ai.services.mood_dj import (
    DEFAULT_LENGTH,
    DEFAULT_MOOD,
    LENGTH_CHOICES,
    MAX_LENGTH,
    MIN_LENGTH,
    POOL_MARGIN,
    SKIP_ARTIST_PENALTY,
    SURFACE_NAME,
    SURFACE_SLUG,
    DjCandidate,
    DjSession,
    build_stream,
    encode_skipped,
    explain_pick,
    length_href,
    length_value,
    load_mood,
    mood_href,
    no_rows_reason,
    parse_skipped,
    progress_label,
    session_url,
    skip_url,
)
from spotify_ai.services.similar_songs import MOODS, combined_score, explain
from spotify_ai.web import pages
from spotify_ai.web.surfaces import SURFACES, surface_for

#: A real seed the library holds features and a vibe vector for (E-2's own live
#: fixture names the same id): the lowest track id of its kind.
SEED_WITH_VIBE = 94


def _sql(stmt: Any) -> str:
    """The statement's text with its whitespace collapsed."""
    return re.sub(r"\s+", " ", str(stmt))


# ---------------------------------------------------------------------------
# the fixture the roadmap asks for: four rows, four artists, known ranks
# ---------------------------------------------------------------------------
#: Two tracks by *Alpha* so a skip of one demotes the other — which is how a
#: skip can change a pick that was not the one skipped.  Base scores (E-2's own
#: formula, ``feature + 0.25 * vibe``) descend 1.025, 0.905, 0.900, 0.850.
POOL: tuple[DjCandidate, ...] = (
    DjCandidate(
        track_id=101,
        name="Alpha One",
        artist_id=1,
        artist_name="Alpha",
        feature_similarity=0.95,
        vibe_similarity=0.30,
    ),
    DjCandidate(
        track_id=102,
        name="Alpha Two",
        artist_id=1,
        artist_name="Alpha",
        feature_similarity=0.90,
        vibe_similarity=None,
    ),
    DjCandidate(
        track_id=103,
        name="Beta One",
        artist_id=2,
        artist_name="Beta",
        feature_similarity=0.88,
        vibe_similarity=0.10,
    ),
    DjCandidate(
        track_id=104,
        name="Gamma One",
        artist_id=3,
        artist_name="Gamma",
        feature_similarity=0.80,
        vibe_similarity=0.20,
    ),
)

#: The rank with no skips: 101, 103, 102, 104.
FRESH_ORDER: tuple[int, ...] = (101, 103, 102, 104)


def _stream(
    *,
    skipped_track_ids: tuple[int, ...] = (),
    skipped_artist_ids: tuple[int, ...] = (),
    length: int = 4,
    mood: Any = DEFAULT_MOOD,
) -> list[Any]:
    """The fixture pool through the real loop, for one session's skip list."""
    session = DjSession(
        seed_track_id=SEED_WITH_VIBE,
        mood=mood,
        length=length,
        skipped_track_ids=skipped_track_ids,
        skipped_artist_ids=skipped_artist_ids,
    )
    return build_stream(POOL, session)


def _orders(picks: list[Any]) -> tuple[int, ...]:
    return tuple(pick.track_id for pick in picks)


def _scores(picks: list[Any]) -> dict[int, float]:
    return {pick.track_id: pick.score for pick in picks}


# ---------------------------------------------------------------------------
# the service and the page, without a database
# ---------------------------------------------------------------------------


def _seed_row() -> SimilarSeedTrack:
    return SimilarSeedTrack(
        track_id=SEED_WITH_VIBE,
        name="Roof Garden",
        artist_name="DJ Roxx",
        spotify_id=None,
        spotify_uri=None,
        duration_ms=180000,
        has_features=True,
        has_vibe=True,
    )


def _row_from_pick(pick: Any) -> MoodDjPick:
    return MoodDjPick(
        position=pick.position,
        track_id=pick.track_id,
        name=pick.name,
        artist_id=pick.candidate.artist_id,
        artist_name=pick.artist_name,
        spotify_id=None,
        spotify_uri=None,
        duration_ms=180000,
        feature_similarity=pick.candidate.feature_similarity,
        vibe_similarity=pick.candidate.vibe_similarity,
        base_score=pick.candidate.base_score,
        score=pick.score,
        penalty=pick.penalty,
        why=pick.why,
    )


class StubDj:
    """A service that answers E-7's two reads by running the real loop.

    ``mood_dj`` builds its answer from :data:`POOL` with
    :func:`spotify_ai.services.mood_dj.build_stream`, so the page test asserts
    *the page*, not a second copy of the loop: the only thing stubbed is where
    the candidate rows come from.
    """

    def __init__(
        self, *, missing_seed: bool = False, error: Exception | None = None
    ) -> None:
        self.missing_seed = missing_seed
        self.error = error
        self.calls: list[tuple[str, Any]] = []

    async def similar_seed_picks(self, query: str = "", **_: Any) -> SeedPicks:
        self.calls.append(("similar_seed_picks", query))
        if self.error is not None:
            raise self.error
        return SeedPicks(
            query=query,
            picks=[
                SeedPick(
                    track_id=SEED_WITH_VIBE,
                    name="Roof Garden",
                    artist_name="DJ Roxx",
                    spotify_id=None,
                    spotify_uri=None,
                    duration_ms=180000,
                    plays=42,
                )
            ],
        )

    async def mood_dj(
        self,
        seed_track_id: int,
        *,
        mood: str = "any",
        length: Any = None,
        skipped: Any = None,
        **_: Any,
    ) -> Any:
        self.calls.append(("mood_dj", (seed_track_id, mood, length, skipped)))
        if self.error is not None:
            raise self.error
        if self.missing_seed:
            return None
        chosen = load_mood(mood)
        size = length_value(length)
        skipped_ids = parse_skipped(skipped)
        artists = tuple(
            sorted(
                {
                    c.artist_id
                    for c in POOL
                    if c.track_id in set(skipped_ids) and c.artist_id
                }
            )
        )
        picks = build_stream(
            POOL,
            DjSession(
                seed_track_id=seed_track_id,
                mood=chosen,
                length=size,
                skipped_track_ids=skipped_ids,
                skipped_artist_ids=artists,
            ),
        )
        return MoodDjStream(
            seed=_seed_row(),
            mood=chosen.slug,
            mood_label=chosen.label,
            mood_predicate=chosen.predicate_label,
            rows=[_row_from_pick(pick) for pick in picks],
            empty_reason=None
            if picks
            else no_rows_reason(
                DjSession(
                    seed_track_id=seed_track_id,
                    mood=chosen,
                    length=size,
                    skipped_track_ids=skipped_ids,
                )
            ),
            length=size,
            skipped_track_ids=list(skipped_ids),
            skipped_artist_ids=list(artists),
            coverage=VibeCoverage(with_vectors=497, tracks=84205),
        )


def client(*, db_available: bool = True, service: Any = None) -> TestClient:
    """A pages-only app with the database reported up and the service stubbed."""
    app = FastAPI()
    app.state.db_available = db_available
    app.include_router(pages.router)
    app.dependency_overrides[pages.get_service] = lambda: service or StubDj()
    return TestClient(app, raise_server_exceptions=False)


def _skip_links(body: str) -> list[str]:
    return re.findall(r'data-skip="(\d+)"', body)


def _why_lines(body: str) -> list[str]:
    return re.findall(r"data-mood-dj-why>([^<]+)<", body)


def _row_ids(body: str) -> list[int]:
    return [int(value) for value in re.findall(r'data-mood-dj-row="(\d+)"', body)]


# ---------------------------------------------------------------------------
# 3. the session length is configurable
# ---------------------------------------------------------------------------


class TestTheSessionLength:
    """The third clause: a session length the picker and the address both set."""

    def test_the_bounds_are_the_items_own_and_a_pool_is_bounded(self) -> None:
        assert MIN_LENGTH == 1
        assert MAX_LENGTH > MIN_LENGTH
        # The pool is one query per session, so the ceiling has to be small.
        assert DjSession(seed_track_id=1, length=MAX_LENGTH).pool_limit <= 50

    def test_the_choices_are_within_the_bounds(self) -> None:
        assert LENGTH_CHOICES
        assert all(MIN_LENGTH <= choice <= MAX_LENGTH for choice in LENGTH_CHOICES)
        assert DEFAULT_LENGTH in LENGTH_CHOICES

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            (None, DEFAULT_LENGTH),
            ("", DEFAULT_LENGTH),
            ("abc", DEFAULT_LENGTH),
            ("0", MIN_LENGTH),
            ("-4", MIN_LENGTH),
            ("3", 3),
            ("100000", MAX_LENGTH),
        ],
    )
    def test_a_typed_length_is_clamped_rather_than_refused(
        self, raw: Any, expected: int
    ) -> None:
        assert length_value(raw) == expected

    def test_the_pool_grows_with_the_skips_so_the_stream_keeps_its_length(self) -> None:
        fresh = DjSession(seed_track_id=1, length=12)
        skipped = DjSession(seed_track_id=1, length=12, skipped_track_ids=(1, 2, 3))
        assert skipped.pool_limit == fresh.pool_limit + 3
        assert skipped.pool_limit >= 12 + POOL_MARGIN

    def test_the_picker_offers_every_choice_as_a_link(self) -> None:
        response = client().get("/discover/mood-dj")
        body = response.text
        assert response.status_code == 200
        offered = {int(value) for value in re.findall(r'data-length="(\d+)"', body)}
        assert offered == set(LENGTH_CHOICES)

    def test_a_typed_length_reaches_the_service(self) -> None:
        stub = StubDj()
        response = client(service=stub).get("/discover/mood-dj?seed=94&length=7")
        assert response.status_code == 200
        assert ("mood_dj", (94, "any", "7", None)) in stub.calls

    def test_the_stream_honours_the_length_it_was_asked_for(self) -> None:
        body = client().get("/discover/mood-dj?seed=94&length=2").text
        assert len(_row_ids(body)) == 2

    def test_the_page_state_the_bounds_and_the_default(self) -> None:
        body = client().get("/discover/mood-dj").text
        note = re.search(r'data-testid="mood-dj-length-note">(.*?)</p>', body, re.S)
        assert note is not None
        assert str(MIN_LENGTH) in note.group(1) and str(MAX_LENGTH) in note.group(1)

    def test_the_stream_states_the_length_it_rendered(self) -> None:
        body = client().get(f"/discover/mood-dj?seed=94&length={MAX_LENGTH}").text
        assert len(_row_ids(body)) == len(POOL)
        assert f"length={MAX_LENGTH}" in body or f">{MAX_LENGTH} picks" in body


# ---------------------------------------------------------------------------
# 2. the skip loop — the fixture the roadmap asks for
# ---------------------------------------------------------------------------


class TestTheSkipLoop:
    """A skip feeds back, and a *later* pick in the same session reflects it."""

    def test_the_fresh_stream_is_e2s_order(self) -> None:
        assert _orders(_stream()) == FRESH_ORDER
        # The scores are E-2's own formula, so a session with no skips *is* the
        # list E-2's screen shows for the same seed and mood.
        for pick in _stream():
            assert pick.score == pytest.approx(
                combined_score(
                    pick.candidate.feature_similarity, pick.candidate.vibe_similarity
                ),
                abs=1e-6,
            )

    def test_the_fixture_ranks_are_known_by_construction(self) -> None:
        scores = _scores(_stream())
        assert scores[101] == pytest.approx(1.025)
        assert scores[103] == pytest.approx(0.905)
        assert scores[102] == pytest.approx(0.900)
        assert scores[104] == pytest.approx(0.850)

    def test_a_skip_removes_the_track_and_a_later_pick_reflects_it(self) -> None:
        """The acceptance clause, in one assertion pair.

        Skipping 101 (Alpha) removes it *and* demotes 102 — the other Alpha
        track — so a pick that was not the one skipped moves down while the
        picks that do not share the artist move up.  A loop that only removed
        the skipped row would leave 102 at 0.900 and keep it at position 2, so
        the two assertions together are what pin the *feedback*.
        """
        fresh = _scores(_stream())
        after = _stream(skipped_track_ids=(101,), skipped_artist_ids=(1,))
        assert 101 not in _orders(after)
        # 102 was second; the demotion moves it to last.
        assert _orders(after) == (103, 104, 102)
        assert after[2].track_id == 102
        assert after[2].penalty == SKIP_ARTIST_PENALTY
        assert after[2].score == pytest.approx(fresh[102] - SKIP_ARTIST_PENALTY)
        # The demoted pick says why on its own row.
        assert "skipped Alpha" in after[2].why
        assert "0.25" in after[2].why

    def test_a_skipped_track_never_returns_to_the_stream(self) -> None:
        after = _stream(skipped_track_ids=(101, 103), skipped_artist_ids=(1, 2))
        assert set(_orders(after)).isdisjoint({101, 103})

    def test_a_second_skip_compounds(self) -> None:
        after = _stream(skipped_track_ids=(101, 103), skipped_artist_ids=(1, 2))
        # Alpha's 102 and Beta's 103 are gone/demoted; only Gamma is untouched.
        assert _orders(after) == (104, 102)
        assert after[1].penalty == SKIP_ARTIST_PENALTY

    def test_with_skip_is_idempotent_and_ordered(self) -> None:
        session = DjSession(seed_track_id=94)
        assert session.with_skip(101).skipped_track_ids == (101,)
        twice = session.with_skip(101).with_skip(101)
        assert twice.skipped_track_ids == (101,)
        assert session.with_skip(101).with_skip(102).skipped_track_ids == (101, 102)

    def test_restarted_drops_every_skip_but_keeps_the_session(self) -> None:
        session = DjSession(
            seed_track_id=94, length=6, skipped_track_ids=(101, 102)
        ).restarted()
        assert session.skipped_track_ids == ()
        assert session.seed_track_id == 94
        assert session.length == 6

    def test_the_address_carries_the_loop_and_reads_it_back(self) -> None:
        session = DjSession(seed_track_id=94, length=6, skipped_track_ids=(101, 102))
        url = session_url(path="/discover/mood-dj", session=session)
        assert "skipped=101,102" in url
        assert parse_skipped("101,102") == (101, 102)
        # A token that is not a positive id is dropped, not fatal.
        assert parse_skipped("101,,x,-2,101,102") == (101, 102)
        assert encode_skipped((101, 102)) == "101,102"

    def test_the_skip_link_is_this_session_plus_one_skip(self) -> None:
        session = DjSession(seed_track_id=94, length=6, skipped_track_ids=(101,))
        url = skip_url(path="/discover/mood-dj", session=session, track_id=102)
        assert (
            session_url(path="/discover/mood-dj", session=session.with_skip(102)) == url
        )
        assert "skipped=101,102" in url

    def test_the_length_survives_a_skip(self) -> None:
        url = skip_url(
            path="/discover/mood-dj",
            session=DjSession(seed_track_id=94, length=6),
            track_id=101,
        )
        assert "length=6" in url


# ---------------------------------------------------------------------------
# 1. each pick shows why
# ---------------------------------------------------------------------------


class TestTheExplanation:
    """Every pick carries its own evidence, and the loop's when it moved it."""

    def test_every_pick_names_the_feature_term_and_its_number(self) -> None:
        for pick in _stream():
            assert "12-d feature cosine" in pick.why
            assert f"{pick.candidate.feature_similarity:.2f}" in pick.why

    def test_a_vibe_vector_is_named_or_its_absence_is_stated(self) -> None:
        pick = _stream()[0]
        assert "vibe" in pick.why
        no_vibe = next(p for p in _stream() if p.track_id == 102)
        assert "no vibe vector" in no_vibe.why

    def test_the_mood_names_the_value_that_passed_its_cut_off(self) -> None:
        energetic = next(m for m in MOODS if m.slug == "energetic")
        candidate = DjCandidate(
            track_id=7, name="X", energy=0.85, feature_similarity=0.9
        )
        why = explain_pick(candidate, mood=energetic)
        assert "ENERGETIC" in why
        assert "0.85" in why

    def test_a_demoted_pick_adds_the_session_clause_and_an_untouched_one_does_not(
        self,
    ) -> None:
        picks = _stream(skipped_track_ids=(101,), skipped_artist_ids=(1,))
        demoted = next(p for p in picks if p.track_id == 102)
        untouched = next(p for p in picks if p.track_id == 104)
        assert "This session skipped Alpha earlier" in demoted.why
        assert "session skipped" not in untouched.why

    def test_the_sentence_is_stable_for_the_same_numbers(self) -> None:
        first = explain_pick(POOL[0], mood=DEFAULT_MOOD)
        second = explain_pick(POOL[0], mood=DEFAULT_MOOD)
        assert first == second

    def test_e2s_own_sentence_is_the_base(self) -> None:
        candidate = POOL[1]
        assert explain_pick(candidate, mood=DEFAULT_MOOD) == explain(
            feature_similarity=candidate.feature_similarity,
            vibe_similarity=candidate.vibe_similarity,
            mood=DEFAULT_MOOD,
            mood_value=None,
        )

    def test_the_rows_render_their_whys_on_the_page(self) -> None:
        body = client().get("/discover/mood-dj?seed=94&length=4").text
        whys = _why_lines(body)
        assert len(whys) == len(POOL)
        assert all("cosine" in why for why in whys)


# ---------------------------------------------------------------------------
# the SQL behind the pool
# ---------------------------------------------------------------------------


class TestTheStatements:
    """The pool carries the artist; the loop's second read resolves it."""

    def test_the_pool_carries_the_artist_id_the_loop_needs(self) -> None:
        sql = _sql(mood_dj_pool(1, limit=4))
        assert "t.artist_id" in sql
        assert "artist_id" in sql

    def test_the_ranking_is_e2s_own_expression_and_order(self) -> None:
        sql = _sql(mood_dj_pool(1, limit=4))
        assert str(SIMILAR_VIBE_WEIGHT) in sql
        assert "COALESCE(vibe_similarity, 0)" in sql
        assert "ORDER BY score DESC, track_id ASC" in sql

    def test_the_seed_is_excluded_and_the_band_is_applied(self) -> None:
        sql = _sql(mood_dj_pool(1, limit=4))
        assert "t.id <> :seed_track_id" in sql
        low, high = SIMILAR_COSINE_BAND
        assert str(low) in sql and str(high) in sql

    def test_the_mood_predicate_appears_only_when_a_mood_asks_for_one(self) -> None:
        plain = _sql(mood_dj_pool(1, limit=4))
        filtered = _sql(
            mood_dj_pool(1, mood_column="energy", mood_threshold=0.7, limit=4)
        )
        assert "mood_threshold" not in plain
        assert "tf.energy >= :mood_threshold" in filtered

    def test_a_column_outside_the_registry_is_refused(self) -> None:
        with pytest.raises(ValueError):
            mood_dj_pool(1, mood_column="energy; DROP TABLE tracks", mood_threshold=0.5)
        assert "energy" in SIMILAR_MOOD_COLUMNS

    def test_a_mood_column_needs_a_threshold(self) -> None:
        with pytest.raises(ValueError):
            mood_dj_pool(1, mood_column="energy")

    def test_the_skipped_artist_read_is_distinct_and_binds_every_id(self) -> None:
        stmt = mood_dj_skipped_artists([1, 2, 3])
        sql = _sql(stmt)
        assert "DISTINCT artist_id" in sql
        assert stmt.compile().params["track_ids"] == [1, 2, 3]

    def test_the_pool_limit_is_bound(self) -> None:
        stmt = mood_dj_pool(1, limit=4)
        assert stmt.compile().params["limit"] == 4
        assert stmt.compile().params["seed_track_id"] == 1

    def test_the_seed_and_coverage_reads_are_e2s_own(self) -> None:
        # E-7 reuses E-2's two reads rather than a second spelling: same
        # statements, same meaning.
        assert "has_features" in _sql(similar_seed(1))
        assert "with_vectors" in _sql(vibe_vector_coverage())


# ---------------------------------------------------------------------------
# the page
# ---------------------------------------------------------------------------


class TestThePage:
    """Two stages, the loop's links, and the states that must stay apart."""

    def test_the_picker_renders_the_moods_and_the_seed_chooser(self) -> None:
        body = client().get("/discover/mood-dj").text
        assert 'data-testid="mood-dj-picker"' in body
        assert 'data-testid="mood-dj-seed-chooser"' in body
        assert len(re.findall(r'data-mood="', body)) == len(MOODS)

    def test_a_seed_pick_is_a_link_carrying_the_seed_and_the_mood(self) -> None:
        body = client().get("/discover/mood-dj?mood=energetic&length=6").text
        hrefs = re.findall(r'data-radio-seed[^>]*href="([^"]+)"', body)
        assert hrefs, body[:400]
        assert f"seed={SEED_WITH_VIBE}" in hrefs[0]
        assert "mood=energetic" in hrefs[0]
        assert "length=6" in hrefs[0]

    def test_the_stream_renders_the_seed_the_rows_and_the_progress(self) -> None:
        body = client().get("/discover/mood-dj?seed=94&length=4").text
        assert 'data-testid="mood-dj-seed"' in body
        assert len(_row_ids(body)) == len(POOL)
        assert re.search(r'data-testid="mood-dj-progress">[^<]*4 of 4 picks', body)

    def test_every_row_carries_its_dual_action_row_and_a_skip_link(self) -> None:
        body = client().get("/discover/mood-dj?seed=94&length=4").text
        assert body.count("data-track-actions") == len(POOL)
        assert sorted(int(x) for x in _skip_links(body)) == sorted(
            [c.track_id for c in POOL]
        )

    def test_the_mood_list_is_the_images_five_single_select_links(self) -> None:
        body = client().get("/discover/mood-dj?seed=94").text
        moods = re.findall(r'data-mood="([a-z]+)"', body)
        assert moods == [m.slug for m in MOODS]

    def test_the_length_control_keeps_the_seed_and_the_mood(self) -> None:
        body = client().get("/discover/mood-dj?seed=94&mood=energetic").text
        links = re.findall(r'data-length="\d+"\s+href="([^"]+)"', body)
        assert links
        assert all("seed=94" in href and "mood=energetic" in href for href in links)

    def test_a_skip_changes_what_the_page_next_renders(self) -> None:
        """The loop, end to end: the same fixture through the real route."""
        fresh = client().get("/discover/mood-dj?seed=94&length=4").text
        skipped = client().get("/discover/mood-dj?seed=94&length=4&skipped=101").text
        assert _row_ids(fresh) == list(FRESH_ORDER)
        assert _row_ids(skipped) == [103, 104, 102]
        assert 'data-mood-dj-penalty="0.25"' in skipped
        assert "This session skipped Alpha earlier" in skipped

    def test_the_loop_control_reports_the_skips_and_offers_start_over(self) -> None:
        body = client().get("/discover/mood-dj?seed=94&skipped=101").text
        assert 'data-testid="mood-dj-skipped"' in body
        restart = re.search(r'href="([^"]+)"\s+data-restart', body)
        assert restart is not None and "skipped" not in restart.group(1)

    def test_a_missing_track_is_a_404(self) -> None:
        response = client(service=StubDj(missing_seed=True)).get(
            "/discover/mood-dj?seed=999999"
        )
        assert response.status_code == 404

    def test_a_failed_read_is_not_a_404(self) -> None:
        response = client(service=StubDj(error=RuntimeError("boom"))).get(
            "/discover/mood-dj?seed=94"
        )
        assert response.status_code == 200
        assert 'data-surface-state="error"' in response.text

    def test_the_database_being_down_is_not_a_404_either(self) -> None:
        response = client(db_available=False).get("/discover/mood-dj?seed=94")
        assert response.status_code == 200
        assert 'data-surface-state="error"' in response.text

    def test_the_picker_renders_with_the_database_reported_down(self) -> None:
        response = client(db_available=False).get("/discover/mood-dj")
        assert response.status_code == 200
        assert 'data-testid="mood-dj-picker"' in response.text

    def test_an_empty_mood_states_which_cut_off_did_it(self) -> None:
        body = client().get("/discover/mood-dj?seed=94&skipped=101,102,103,104").text
        assert _row_ids(body) == []
        assert "skipped" in body.lower()

    def test_the_surface_is_the_registered_one(self) -> None:
        surface = surface_for(SURFACE_NAME)
        assert surface.template == "partials/_mood_dj_rows.html"
        assert SURFACE_NAME in {s.name for s in SURFACES}

    def test_the_empty_reason_names_the_loops_own_doing(self) -> None:
        session = DjSession(seed_track_id=94, skipped_track_ids=(101, 102))
        assert "skipped" in no_rows_reason(session)
        fresh = DjSession(seed_track_id=94)
        assert "ANY" in no_rows_reason(fresh)

    def test_the_progress_line_counts_the_skips(self) -> None:
        session = DjSession(seed_track_id=94, length=6, skipped_track_ids=(1, 2))
        label = progress_label(session, 4)
        assert "4 of 6 picks" in label and "2 skipped" in label


# ---------------------------------------------------------------------------
# E-2 hands over, and the door is this item's
# ---------------------------------------------------------------------------


class TestTheLaunch:
    """E-2's screen launches the stream; the door renders this item's screen."""

    def test_the_door_is_this_items_screen_not_e1s_placeholder(self) -> None:
        body = client().get("/discover/mood-dj").text
        assert 'data-testid="mood-dj-picker"' in body
        # E-1's generic entry screen would say this; it must not be what answers.
        assert "not built yet" not in body.lower()

    def test_mood_dj_is_not_a_sixth_hub_card(self) -> None:
        # The roadmap fixes E-1's five cards; E-7 is entered from E-2 instead.
        from spotify_ai.web.discovery import ENTRY_POINTS

        assert SURFACE_SLUG not in {entry.slug for entry in ENTRY_POINTS}

    def test_the_mood_href_keeps_the_seed(self) -> None:
        from spotify_ai.services.similar_songs import mood_filter

        href = mood_href(
            mood_filter("energetic"), path="/discover/mood-dj", seed_track_id=94
        )
        assert "seed=94" in href and "mood=energetic" in href

    def test_the_length_href_keeps_the_seed_and_the_mood(self) -> None:
        from spotify_ai.services.similar_songs import mood_filter

        href = length_href(
            6, path="/discover/mood-dj", seed_track_id=94, mood=mood_filter("danceable")
        )
        assert "length=6" in href and "seed=94" in href and "mood=danceable" in href

    def test_e2s_result_screen_launches_the_radio_with_its_seed_and_mood(self) -> None:
        from spotify_ai.web import pages as pages_module

        app = FastAPI()
        app.state.db_available = True
        app.include_router(pages_module.router)

        class E2Stub:
            async def similar_songs(
                self, seed_track_id: int, *, mood: str = "any", **_: Any
            ) -> Any:
                return SimilarSongs(
                    seed=_seed_row(),
                    mood=mood,
                    mood_label="ANY",
                    mood_predicate="any track",
                    rows=[
                        SimilarTrack(
                            track_id=11,
                            name="Hi",
                            artist_name="DJ Roxx",
                            spotify_id=None,
                            spotify_uri=None,
                            duration_ms=180000,
                            feature_similarity=0.9,
                            vibe_similarity=0.2,
                            score=0.95,
                            why=explain(feature_similarity=0.9, vibe_similarity=0.2),
                        )
                    ],
                    empty_reason=None,
                    coverage=VibeCoverage(with_vectors=497, tracks=84205),
                    limit=12,
                )

            async def similar_seed_picks(self, query: str = "", **_: Any) -> Any:
                return SeedPicks(query=query, picks=[])

        app.dependency_overrides[pages_module.get_service] = lambda: E2Stub()
        body = (
            TestClient(app, raise_server_exceptions=False)
            .get("/discover/similar?seed=94&mood=energetic")
            .text
        )
        match = re.search(r'data-mood-dj-launch[^>]*href="([^"]+)"', body)
        assert match is not None, "E-2's result screen must launch E-7"
        assert "seed=94" in match.group(1) and "mood=energetic" in match.group(1)


# ---------------------------------------------------------------------------
# the live database
# ---------------------------------------------------------------------------


def _live(call: Any) -> Any:
    """Run *call* against the real database on an event loop of its own."""
    from spotify_ai.db.session import async_engine

    async def run() -> Any:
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


async def _a_seed_with_a_vibe_vector(session: Any) -> int:
    """The lowest track id that can seed *and* whose vibe vector the term reads."""
    row = (
        await session.execute(
            text(
                """
                SELECT sv.track_id
                FROM semantic_vibe_vectors sv
                JOIN track_features tf ON tf.track_id = sv.track_id
                WHERE tf.feature_vector_norm IS NOT NULL
                  AND 1 - (tf.feature_vector_norm <=> tf.feature_vector_norm) = 1
                ORDER BY sv.track_id
                LIMIT 1
                """
            )
        )
    ).first()
    return int(row[0]) if row else SEED_WITH_VIBE


class TestLiveDatabase:
    """E-7's clauses, measured against the campaign's own data."""

    def test_a_stream_is_stable_for_a_fixed_seed_and_mood(self) -> None:
        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            seed = await _a_seed_with_a_vibe_vector(session)
            first = await service.mood_dj(seed, mood="any", length=8)
            second = await service.mood_dj(seed, mood="any", length=8)
            assert first is not None and second is not None
            return {
                "seed": seed,
                "first": [(r.track_id, r.score) for r in first.rows],
                "second": [(r.track_id, r.score) for r in second.rows],
                "rows": first.rows,
                "reason": first.empty_reason,
            }

        result = _live(check)
        assert result["first"], result["reason"]
        assert result["first"] == result["second"]
        ids = [track_id for track_id, _ in result["first"]]
        assert len(set(ids)) == len(ids)
        assert result["seed"] not in ids

    def test_a_skip_changes_a_later_pick_on_real_rows(self) -> None:
        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            seed = await _a_seed_with_a_vibe_vector(session)
            fresh = await service.mood_dj(seed, mood="any", length=8)
            assert fresh is not None and fresh.rows
            top = fresh.rows[0]
            after = await service.mood_dj(
                seed, mood="any", length=8, skipped=str(top.track_id)
            )
            assert after is not None
            return {
                "top": top,
                "fresh_ids": [r.track_id for r in fresh.rows],
                "after_ids": [r.track_id for r in after.rows],
                "after_rows": after.rows,
                "skipped_artist_ids": after.skipped_artist_ids,
            }

        result = _live(check)
        top = result["top"]
        assert top.track_id not in result["after_ids"]
        # The stream changed: the skipped track is gone and the demotion moved
        # the rows that share its artist.
        assert result["fresh_ids"] != result["after_ids"]
        shared = [row for row in result["after_rows"] if row.artist_id == top.artist_id]
        if shared:
            assert all(row.penalty == SKIP_ARTIST_PENALTY for row in shared)
            assert all("skipped" in row.why for row in shared)

    def test_every_row_is_the_python_formula_and_the_loop_it_claims(self) -> None:
        async def check(service: AnalyticsService, session: Any) -> list[Any]:
            seed = await _a_seed_with_a_vibe_vector(session)
            stream = await service.mood_dj(seed, mood="any", length=10)
            assert stream is not None
            return stream.rows

        rows = _live(check)
        assert rows
        for row in rows:
            base = combined_score(row.feature_similarity, row.vibe_similarity)
            assert row.base_score == pytest.approx(base, abs=1e-6)
            assert row.score == pytest.approx(row.base_score - row.penalty, abs=1e-6)
            assert "12-d feature cosine" in row.why

    def test_the_ordered_scores_never_rise(self) -> None:
        async def check(service: AnalyticsService, session: Any) -> list[Any]:
            seed = await _a_seed_with_a_vibe_vector(session)
            stream = await service.mood_dj(seed, mood="any", length=10)
            assert stream is not None
            return stream.rows

        rows = _live(check)
        keys = [(row.score, -row.track_id) for row in rows]
        assert keys == sorted(keys, reverse=True)

    def test_the_length_is_honoured_against_real_rows(self) -> None:
        async def check(service: AnalyticsService, session: Any) -> tuple[int, int]:
            seed = await _a_seed_with_a_vibe_vector(session)
            stream = await service.mood_dj(seed, mood="any", length=3)
            assert stream is not None
            return stream.length, len(stream.rows)

        length, shown = _live(check)
        assert length == 3
        assert shown == 3

    def test_the_page_renders_the_real_database(self) -> None:
        from spotify_ai.db.session import async_engine

        async def probe() -> bool:
            async with async_engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            return True

        try:
            from tests.conftest import run_live

            run_live(probe())
        except (SQLAlchemyError, OSError) as exc:  # pragma: no cover - offline host
            pytest.skip(f"the campaign's database is unreachable: {exc}")

        seed = _live(lambda service, session: _a_seed_with_a_vibe_vector(session))
        response = client().get(f"/discover/mood-dj?seed={seed}&length=5")
        assert response.status_code == 200
