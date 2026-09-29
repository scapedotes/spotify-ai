"""E-8 — the v2 recommendation controls, "don't show me again" and the evidence.

Three claims, one class each:

* **the controls move the set** — :meth:`RecommendService.control_plan` is checked
  as a function, and then ``for_you`` is driven end to end with the taste engine
  stubbed, so the assertion is about the returned track ids rather than about the
  knob's arithmetic;
* **"don't show me again" removes the track from that session and later ones** —
  the session ledger covers the list in front of the listener, the durable
  ``app_feedback`` row covers every later one (proved twice: a live,
  rolled-back transaction against ``app_feedback`` shows the exclusion query
  honours a signal older than the feedback window, and a text assertion shows the
  query has no date filter on that branch);
* **explanations name the evidence** — every explanation carries a structured
  ``evidence`` list whose entries name their source, and even the no-signal
  fallback quotes a measured number.

The service tests use a stub session (canned rows) like
``tests/test_recommend_service.py`` does; the one live test skips itself when the
database proxy is not answering.
"""

from typing import Any
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from spotify_ai.api.recommend_routes import router
from spotify_ai.api.security import is_page_surface
from spotify_ai.db.models import AppFeedback
from spotify_ai.services.feedback_service import DISMISS_SIGNAL, SIGNAL_WEIGHTS
from spotify_ai.services.recommend_service import (
    EXPLANATION_SOURCES,
    RecommendService,
    explain_candidate,
)
from spotify_ai.services.taste_engine import TasteEngine


# ---------------------------------------------------------------------------
# Fakes and fixtures
# ---------------------------------------------------------------------------


class _StubResult:
    """Stand-in for a SQLAlchemy Result: the calls the service makes."""

    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def all(self) -> list[Any]:
        return self._rows

    def mappings(self) -> "_StubResult":
        return self

    def first(self) -> Any:
        return self._rows[0] if self._rows else None

    def scalar(self) -> Any:
        return self._rows[0][0] if self._rows else None


class _StubSession:
    """Minimal sync session: queued results, recorded statements and writes."""

    def __init__(self, results: list[Any] | None = None) -> None:
        self._results = list(results or [])
        self.statements: list[tuple[str, dict[str, Any] | None]] = []
        self.added: list[Any] = []
        self.commits = 0

    def execute(
        self, statement: Any, params: dict[str, Any] | None = None
    ) -> _StubResult:
        self.statements.append((str(statement), params))
        if self._results:
            return _StubResult(self._results.pop(0))
        return _StubResult([])

    def add(self, row: Any) -> None:
        self.added.append(row)

    def commit(self) -> None:
        self.commits += 1


@pytest.fixture(autouse=True)
def _clean_session_ledger() -> Any:
    """The dismissal ledger is process-global by design; keep tests independent."""
    RecommendService.reset_session_dismissals()
    yield
    RecommendService.reset_session_dismissals()


def _profile(**overrides: Any) -> dict[str, Any]:
    profile: dict[str, Any] = {
        "version": 4,
        "confidence": 0.99,
        "lookback_days": 730,
        "narrative": "42,950 plays across 5,130 artists.",
        "novelty_preference": 0.4,
        "feature_prefs": {
            "energy": {"mean": 0.68, "std": 0.19, "normalised": 0.68},
            "valence": {"mean": 0.46, "std": 0.24, "normalised": 0.46},
            "tempo": {"mean": 126.5, "std": 27.7, "normalised": 0.506},
            "instrumentalness": {"mean": 0.25, "std": 0.36, "normalised": 0.25},
            "danceability": {"mean": 0.62, "std": 0.18, "normalised": 0.62},
            "acousticness": {"mean": 0.16, "std": 0.23, "normalised": 0.16},
        },
        "artist_affinity": [
            {"artist_id": 7, "name": "Aphex Twin", "score": 900.0},
            {"artist_id": 9, "name": "Gucci Mane", "score": 300.0},
        ],
        "genre_affinity": [
            {"genre": "idm", "score": 910.0},
            {"genre": "trap", "score": 450.0},
        ],
        "mood_mix": {
            "happy": 0.2,
            "calm": 0.05,
            "intense": 0.45,
            "melancholy": 0.3,
            "dominant": "intense",
        },
        "metrics": {"plays": 42950},
    }
    profile.update(overrides)
    return profile


def _candidate(**overrides: Any) -> dict[str, Any]:
    candidate: dict[str, Any] = {
        "track_id": 1,
        "spotify_uri": "spotify:track:1",
        "track": "Xtal",
        "artist": "Aphex Twin",
        "artist_id": 7,
        "genres": ["idm", "ambient"],
        "genre_hits": ["idm"],
        "acoustic_match": 0.9,
        "artist_affinity": 1.0,
        "genre_affinity": 1.0,
        "explicit_signal": 0.0,
        "similarity": 0.98,
        "affinity_score": 0.9,
        "lane": "new_ground",
        "reasons": [],
    }
    candidate.update(overrides)
    return candidate


def _features(**overrides: Any) -> dict[str, Any]:
    features: dict[str, Any] = {
        "energy": 0.7,
        "valence": 0.45,
        "tempo": 128.0,
        "instrumentalness": 0.24,
        "danceability": 0.61,
        "acousticness": 0.17,
    }
    features.update(overrides)
    return features


def _run_for_you(
    *,
    fresh: list[dict[str, Any]],
    familiar: list[dict[str, Any]],
    limit: int,
    profile: dict[str, Any] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Drive ``for_you`` with the engine, evidence and loop-state stubbed."""
    with (
        patch.object(TasteEngine, "latest_profile", return_value=profile or _profile()),
        patch.object(TasteEngine, "rank_candidates", return_value=list(fresh)),
        patch.object(TasteEngine, "familiar_candidates", return_value=list(familiar)),
        patch.object(RecommendService, "_play_evidence", return_value={}),
        patch.object(RecommendService, "loop_state", return_value={"artists_rated": 0}),
    ):
        return RecommendService.for_you(_StubSession(), limit=limit, **kwargs)


def _ids(payload: dict[str, Any]) -> list[int]:
    return [int(item["track_id"]) for item in payload["items"]]


def _lane_counts(payload: dict[str, Any]) -> dict[str, int]:
    counts = {"new_ground": 0, "familiar": 0}
    for item in payload["items"]:
        counts[item["lane"]] = counts.get(item["lane"], 0) + 1
    return counts


# ---------------------------------------------------------------------------
# 1. The controls move the set
# ---------------------------------------------------------------------------


class TestControlPlan:
    """The knobs resolve into numbers, not into a branch nobody can check."""

    def test_novelty_moves_the_lane_split(self) -> None:
        none = RecommendService.control_plan(limit=8, novelty=0.0)
        all_new = RecommendService.control_plan(limit=8, novelty=1.0)
        assert none["familiar_target"] == 8
        assert none["fresh_target"] == 0
        assert all_new["familiar_target"] == 0
        assert all_new["fresh_target"] == 8

    def test_diversity_moves_the_per_artist_cap(self) -> None:
        assert (
            RecommendService.control_plan(limit=8, diversity=0.0)["per_artist_cap"] == 3
        )
        assert (
            RecommendService.control_plan(limit=8, diversity=0.5)["per_artist_cap"] == 2
        )
        assert (
            RecommendService.control_plan(limit=8, diversity=1.0)["per_artist_cap"] == 1
        )

    def test_the_profile_supplies_the_novelty_default_and_says_so(self) -> None:
        from_profile = RecommendService.control_plan(
            limit=10, profile=_profile(novelty_preference=0.4)
        )
        assert from_profile["novelty"] == 0.4
        assert from_profile["novelty_source"] == "profile"
        assert from_profile["familiar_target"] == 6

        without = RecommendService.control_plan(
            limit=10, profile=_profile(novelty_preference=None)
        )
        assert without["novelty_source"] == "default"
        assert without["novelty"] == 0.25

        asked = RecommendService.control_plan(
            limit=10, novelty=0.9, profile=_profile(novelty_preference=0.4)
        )
        assert asked["novelty_source"] == "request"
        assert asked["novelty"] == 0.9

    def test_controls_are_clamped(self) -> None:
        assert RecommendService.control_plan(limit=4, novelty=-3.0)["novelty"] == 0.0
        assert RecommendService.control_plan(limit=4, diversity=9.0)["diversity"] == 1.0


class TestTheSetChangesWhenTheControlMoves:
    """The acceptance criterion, driven through the service and checked on ids."""

    def _lanes(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        fresh = [
            _candidate(
                track_id=track_id,
                artist_id=100 + track_id,
                artist=f"Artist {100 + track_id}",
                track=f"fresh-{track_id}",
                affinity_score=0.9 - track_id / 100,
            )
            for track_id in range(1, 7)
        ]
        familiar = [
            _candidate(
                track_id=50,
                artist_id=7,
                artist="Aphex Twin",
                track="Digits",
                lane="familiar",
                affinity_score=0.85,
            ),
            _candidate(
                track_id=51,
                artist_id=9,
                artist="Gucci Mane",
                track="Best Friend",
                lane="familiar",
                affinity_score=0.84,
            ),
        ]
        return fresh, familiar

    def test_novelty_changes_which_tracks_come_back(self) -> None:
        fresh, familiar = self._lanes()
        stay_home = _run_for_you(fresh=fresh, familiar=familiar, limit=4, novelty=0.0)
        discover = _run_for_you(fresh=fresh, familiar=familiar, limit=4, novelty=1.0)

        assert _ids(stay_home) != _ids(discover), "the set did not move"
        assert set(_ids(stay_home)) == {50, 51, 1, 2}
        assert set(_ids(discover)) == {1, 2, 3, 4}
        assert _lane_counts(stay_home)["familiar"] == 2
        assert _lane_counts(discover)["familiar"] == 0

    def test_diversity_changes_which_tracks_come_back(self) -> None:
        fresh = [
            _candidate(track_id=1, artist_id=7, track="one", affinity_score=0.9),
            _candidate(track_id=2, artist_id=7, track="two", affinity_score=0.8),
            _candidate(track_id=3, artist_id=7, track="three", affinity_score=0.7),
            _candidate(track_id=4, artist_id=9, track="four", affinity_score=0.6),
            _candidate(track_id=5, artist_id=9, track="five", affinity_score=0.5),
            _candidate(track_id=6, artist_id=11, track="six", affinity_score=0.4),
        ]
        repeat = _run_for_you(
            fresh=fresh, familiar=[], limit=3, novelty=1.0, diversity=0.0
        )
        spread = _run_for_you(
            fresh=fresh, familiar=[], limit=3, novelty=1.0, diversity=1.0
        )

        assert _ids(repeat) != _ids(spread), "the set did not move"
        assert set(_ids(repeat)) == {1, 2, 3}
        assert set(_ids(spread)) == {1, 4, 6}

    def test_the_payload_reports_the_resolved_controls(self) -> None:
        fresh, familiar = self._lanes()
        payload = _run_for_you(
            fresh=fresh, familiar=familiar, limit=4, novelty=0.5, diversity=1.0
        )
        controls = payload["controls"]
        assert controls["novelty"] == 0.5
        assert controls["diversity"] == 1.0
        assert controls["novelty_source"] == "request"
        assert controls["per_artist_cap"] == 1
        assert controls["familiar_target"] == 2


# ---------------------------------------------------------------------------
# 2. "Don't show me again" — this session and every later one
# ---------------------------------------------------------------------------


class TestDontShowMeAgain:
    """One refusal, two effects: the list in front of you and every list after."""

    def test_the_write_is_a_durable_dont_show_signal(self) -> None:
        db = _StubSession([[{"id": 77, "artist_id": 7}]])
        result = RecommendService.dismiss(
            db, track_uri="spotify:track:77", session_id="s1"
        )

        assert result["status"] == "ok"
        assert result["persisted"] is True
        assert result["hidden_in_session"] is True
        assert result["track_id"] == 77
        assert result["weight"] == SIGNAL_WEIGHTS[DISMISS_SIGNAL]
        assert db.commits == 1
        assert len(db.added) == 1
        row = db.added[0]
        assert isinstance(row, AppFeedback)
        assert row.signal == DISMISS_SIGNAL
        assert row.track_id == 77
        assert row.artist_id == 7
        assert row.context == {"session_id": "s1"}

    def test_the_track_leaves_the_session_it_was_dismissed_in(self) -> None:
        fresh = [
            _candidate(track_id=1, artist_id=7, track="one", affinity_score=0.9),
            _candidate(track_id=2, artist_id=9, track="two", affinity_score=0.8),
            _candidate(track_id=3, artist_id=11, track="three", affinity_score=0.7),
        ]
        before = _run_for_you(fresh=fresh, familiar=[], limit=3, session_id="s1")
        assert 1 in _ids(before)

        RecommendService.dismiss(
            _StubSession([[{"id": 1, "artist_id": 7}]]),
            track_id=1,
            session_id="s1",
        )
        after = _run_for_you(fresh=fresh, familiar=[], limit=3, session_id="s1")

        assert 1 not in _ids(after)
        assert _ids(after) == [2, 3]
        assert after["hidden_in_session"] == [1]
        assert after["session_id"] == "s1"

    def test_another_session_still_gets_the_track_until_the_engine_excludes_it(
        self,
    ) -> None:
        """The ledger is per-session; the durable row is what covers the rest.

        This session's ledger must not leak into a second session — otherwise the
        durable half would be untestable and the feature would be a cache.  The
        exclusion that covers the second session is exercised in
        :class:`TestTheDismissalOutlivesTheSession`.
        """
        fresh = [
            _candidate(track_id=1, artist_id=7, track="one", affinity_score=0.9),
            _candidate(track_id=2, artist_id=9, track="two", affinity_score=0.8),
        ]
        RecommendService.dismiss(
            _StubSession([[{"id": 1, "artist_id": 7}]]),
            track_id=1,
            session_id="s1",
        )
        assert RecommendService.session_dismissals("s1") == {1}
        assert RecommendService.session_dismissals("s2") == set()
        later = _run_for_you(fresh=fresh, familiar=[], limit=2, session_id="s2")
        assert 1 in _ids(later)

    def test_an_unknown_uri_is_not_pretended_away(self) -> None:
        db = _StubSession([[]])
        result = RecommendService.dismiss(
            db, track_uri="spotify:track:not-here", session_id="s1"
        )
        assert result["status"] == "unmatched"
        assert result["persisted"] is False
        assert db.added == []
        assert db.commits == 0
        assert RecommendService.session_dismissals("s1") == set()

    def test_the_exclusion_query_has_no_date_filter_on_the_dismissal(self) -> None:
        """The durable half, stated in the SQL the engine actually sends."""
        db = _StubSession([[], []])
        TasteEngine._feedback_partiality(db, window_days=30)

        track_sql, params = db.statements[1]
        assert params is not None
        assert params["dismiss_signal"] == DISMISS_SIGNAL
        assert params["window_days"] == 30
        assert "OR signal = :dismiss_signal" in track_sql
        assert "bool_or(signal = :dismiss_signal)" in track_sql


class TestTheDismissalOutlivesTheSession:
    """A real ``app_feedback`` row, older than the window, still excludes.

    The insert runs inside a transaction that is rolled back at the end, so the
    shared database keeps no test row: what is proved is the query, not a seed.
    """

    @pytest.fixture()
    def live_session(self) -> Any:
        from sqlalchemy.orm import Session

        from spotify_ai.db.session import sync_engine

        try:
            session = Session(sync_engine)
            session.execute(text("SELECT 1"))
        except Exception as exc:  # pragma: no cover - only when the proxy is down
            pytest.skip(f"database not reachable: {exc}")
        try:
            yield session
        finally:
            session.rollback()
            session.close()

    def test_a_dismissal_older_than_the_window_is_still_excluded(
        self, live_session: Any
    ) -> None:
        track_id = live_session.execute(
            text("SELECT id FROM tracks ORDER BY id LIMIT 1")
        ).scalar()
        assert track_id is not None, "no tracks in the database to dismiss"
        live_session.execute(
            text(
                """
                INSERT INTO app_feedback
                    (user_id, signal, track_id, weight, source, context, created_at)
                VALUES
                    ('e8-test', :signal, :track_id, :weight, 'test', '{}'::jsonb,
                     NOW() - INTERVAL '400 days')
                """
            ),
            {
                "signal": DISMISS_SIGNAL,
                "track_id": int(track_id),
                "weight": SIGNAL_WEIGHTS[DISMISS_SIGNAL],
            },
        )

        # A 30-day window would drop a 400-day-old row; a dismissal ignores it.
        excluded, _scores = TasteEngine._feedback_partiality(
            live_session, window_days=30
        )
        assert int(track_id) in excluded

    def test_a_like_does_not_buy_a_dismissed_track_back(
        self, live_session: Any
    ) -> None:
        track_id = live_session.execute(
            text("SELECT id FROM tracks ORDER BY id LIMIT 1")
        ).scalar()
        assert track_id is not None
        for signal in (DISMISS_SIGNAL, "like"):
            live_session.execute(
                text(
                    """
                    INSERT INTO app_feedback
                        (user_id, signal, track_id, weight, source, context)
                    VALUES ('e8-test', :signal, :track_id, :weight, 'test', '{}'::jsonb)
                    """
                ),
                {
                    "signal": signal,
                    "track_id": int(track_id),
                    "weight": SIGNAL_WEIGHTS[signal],
                },
            )

        excluded, _scores = TasteEngine._feedback_partiality(
            live_session, window_days=30
        )
        # -2.0 dismissal + 1.0 like sums to -1.0, but the answer must not depend
        # on that arithmetic: bool_or keeps the refusal absolute.
        assert int(track_id) in excluded

    def test_a_later_ranking_drops_the_dismissed_track(self, live_session: Any) -> None:
        """The whole chain, against the real profile and the real ranker.

        A ``for_you`` call with the profile stubbed is a test of the merge, not of
        the feature.  Here the ranking is real: take the top pick, record the
        dismissal in the open transaction, rank again — the pick must be gone and
        the loop state must count it as excluded.  The transaction is rolled back,
        so the shared database keeps no dismissal.
        """
        before = RecommendService.for_you(live_session, limit=8, novelty=1.0)
        if before.get("status") != "ok" or not before["items"]:
            pytest.skip(f"no live ranking to dismiss from: {before.get('status')}")
        victim = int(before["items"][0]["track_id"])

        live_session.execute(
            text(
                """
                INSERT INTO app_feedback
                    (user_id, signal, track_id, weight, source, context)
                VALUES ('e8-test', :signal, :track_id, :weight, 'test', '{}'::jsonb)
                """
            ),
            {
                "signal": DISMISS_SIGNAL,
                "track_id": victim,
                "weight": SIGNAL_WEIGHTS[DISMISS_SIGNAL],
            },
        )

        after = RecommendService.for_you(live_session, limit=8, novelty=1.0)
        assert victim not in [int(item["track_id"]) for item in after["items"]]
        assert after["loop"]["tracks_excluded"] >= 1


# ---------------------------------------------------------------------------
# 3. Explanations name the evidence
# ---------------------------------------------------------------------------


class TestExplanationsNameEvidence:
    """A number with a named source, or it is a vibe."""

    def _check_evidence(self, explanation: dict[str, Any]) -> None:
        assert explanation["evidence"], "no evidence list"
        for entry in explanation["evidence"]:
            assert entry["source"] in EXPLANATION_SOURCES, entry
            assert isinstance(entry["value"], int | float), entry
            assert not isinstance(entry["value"], bool), entry
            assert entry["claim"]
        assert any(char.isdigit() for char in explanation["why"]), explanation["why"]

    def test_a_strong_candidate_names_its_numbers_and_sources(self) -> None:
        explanation = explain_candidate(
            _candidate(), _profile(), plays=84, features=_features()
        )
        self._check_evidence(explanation)
        sources = {entry["source"] for entry in explanation["evidence"]}
        assert "listening_history" in sources
        assert "taste_profiles.feature_prefs" in sources
        assert "taste_profiles.artist_affinity" in sources

    def test_the_no_signal_fallback_quotes_the_measured_match(self) -> None:
        """The old sentence ("among the closest acoustic matches") asserted a
        feeling; the replacement quotes the number that ranked the track."""
        bare = _candidate(
            artist_affinity=0.0,
            genre_affinity=0.0,
            genre_hits=[],
            explicit_signal=0.0,
            similarity=None,
            acoustic_match=0.42,
        )
        profile = _profile(mood_mix={"dominant": None}, feature_prefs={})
        explanation = explain_candidate(bare, profile, plays=0, features={})

        self._check_evidence(explanation)
        assert "0.42" in explanation["why"]
        assert "vibe" not in explanation["why"]
        assert "closest acoustic matches" not in explanation["why"]
        assert set(entry["claim"] for entry in explanation["evidence"]) == {
            "plays in your history",
            "spread-weighted acoustic match",
        }

    def test_a_vector_only_candidate_quotes_the_similarity(self) -> None:
        bare = _candidate(
            artist_affinity=0.0,
            genre_affinity=0.0,
            genre_hits=[],
            explicit_signal=0.0,
            similarity=0.87,
            acoustic_match=None,
        )
        profile = _profile(mood_mix={"dominant": None}, feature_prefs={})
        explanation = explain_candidate(bare, profile, plays=0, features={})
        self._check_evidence(explanation)
        assert "0.87" in explanation["why"]

    def test_mood_and_explicit_reasons_carry_their_values(self) -> None:
        explanation = explain_candidate(
            _candidate(explicit_signal=0.8),
            _profile(),
            plays=5,
            features=_features(),
        )
        self._check_evidence(explanation)
        sources = {entry["source"] for entry in explanation["evidence"]}
        assert "app_feedback" in sources
        assert "taste_profiles.mood_mix" in sources
        assert "0.80" in explanation["why"]

    def test_the_reason_chips_quote_their_values(self) -> None:
        reasons = TasteEngine._reasons(
            "Aphex Twin", artist_bonus=0.9, genre_bonus=0.8, explicit=0.5, acoustic=0.73
        )
        assert reasons[0] == "acoustic match 73% of your profile"
        assert any("artist affinity 0.90" in reason for reason in reasons)
        assert any("genre affinity 0.80" in reason for reason in reasons)
        assert any("explicit score +0.50" in reason for reason in reasons)


# ---------------------------------------------------------------------------
# 4. The routes
# ---------------------------------------------------------------------------


class TestRecommendV2Routes:
    """The two new request shapes reach the service intact."""

    @pytest.fixture()
    def client(self) -> TestClient:
        app = FastAPI()
        app.state.db_available = True
        app.include_router(router)
        return TestClient(app, raise_server_exceptions=False)

    def test_for_you_passes_both_controls_and_the_session(
        self, client: TestClient
    ) -> None:
        payload = {"status": "ok", "items": [], "lanes": {}, "loop": {}}
        with patch.object(RecommendService, "for_you", return_value=payload) as mocked:
            resp = client.get(
                "/api/recommend/for-you?limit=5&novelty=0.8&diversity=1&session_id=s9"
            )
        assert resp.status_code == 200
        kwargs = mocked.call_args.kwargs
        assert kwargs["novelty"] == 0.8
        assert kwargs["diversity"] == 1.0
        assert kwargs["session_id"] == "s9"

    def test_a_control_outside_the_unit_interval_is_refused(
        self, client: TestClient
    ) -> None:
        assert client.get("/api/recommend/for-you?novelty=1.5").status_code == 422
        assert client.get("/api/recommend/for-you?diversity=-0.1").status_code == 422

    def test_dismiss_route_calls_the_service(self, client: TestClient) -> None:
        payload = {
            "status": "ok",
            "track_id": 77,
            "persisted": True,
            "detail": "Hidden from this session and left out of every later one.",
        }
        with patch.object(RecommendService, "dismiss", return_value=payload) as mocked:
            resp = client.post(
                "/api/recommend/dismiss",
                json={"track_uri": "spotify:track:77", "session_id": "s2"},
            )
        assert resp.status_code == 200
        assert resp.json()["track_id"] == 77
        kwargs = mocked.call_args.kwargs
        assert kwargs["track_uri"] == "spotify:track:77"
        assert kwargs["session_id"] == "s2"

    def test_dismiss_is_a_page_surface_so_the_button_does_not_401(
        self, client: TestClient
    ) -> None:
        assert is_page_surface("/api/recommend/dismiss", "POST") is True
