"""Unit tests for the personalization layer: taste model, signals, chat store.

The heavy SQL paths are exercised against the live database by the smoke tests;
these tests pin the deterministic logic — normalisation maths, drift scoring,
signal weights, narrative composition and the chat-store row shapes — so a
refactor cannot silently change what the learning engine means.
"""

from types import SimpleNamespace

import pytest

import asyncio

from spotify_ai.services import taste_engine
from spotify_ai.services.chat_store import TITLE_MAX_CHARS, ChatStore
from spotify_ai.services.feedback_service import SIGNAL_WEIGHTS, FeedbackService
from spotify_ai.services.taste_engine import TasteEngine


class TestFeatureNormalisation:
    """Feature values must land in 0..1 for the vector space to be comparable."""

    @pytest.mark.parametrize(
        ("feature", "value", "expected"),
        [
            ("danceability", 0.75, 0.75),
            ("valence", 1.4, 1.0),
            ("valence", -0.2, 0.0),
            ("loudness", -60.0, 0.0),
            ("loudness", -30.0, 0.5),
            ("loudness", 3.0, 1.0),
            ("tempo", 0.0, 0.0),
            ("tempo", 125.0, 0.5),
            ("tempo", 250.0, 1.0),
            ("tempo", 400.0, 1.0),
        ],
    )
    def test_normalise_feature(
        self, feature: str, value: float, expected: float
    ) -> None:
        """Each feature maps into 0..1 with the documented anchors."""
        assert TasteEngine._normalise_feature(feature, value) == pytest.approx(
            expected, abs=1e-4
        )

    def test_normalise_feature_handles_missing(self) -> None:
        """A missing value stays missing rather than becoming 0."""
        assert TasteEngine._normalise_feature("energy", None) is None


class TestPreferredVector:
    """The candidate query vector must match the stored 12-d layout."""

    @staticmethod
    def _profile(**overrides: object) -> dict:
        prefs = {
            feature: {"mean": 0.5, "normalised": 0.5}
            for feature in taste_engine.FEATURE_COLUMNS
        }
        prefs["tempo"] = {"mean": 125.0, "normalised": 0.5}
        prefs["loudness"] = {"mean": -30.0, "normalised": 0.5}
        profile: dict = {
            "feature_prefs": prefs,
            "metrics": {"modal_signature": {"key": 11, "mode": 1, "time_signature": 7}},
        }
        profile.update(overrides)
        return profile

    def test_raw_vector_uses_raw_values(self) -> None:
        """The raw vector keeps tempo/loudness in their stored units."""
        vector = TasteEngine.preferred_vector(self._profile())
        assert vector is not None
        assert len(vector) == 12
        assert vector[8] == pytest.approx(125.0)
        assert vector[2] == pytest.approx(-30.0)
        assert vector[9] == pytest.approx(11.0)
        assert vector[11] == pytest.approx(7.0)

    def test_normalised_vector_maps_signature(self) -> None:
        """The normalised vector scales key and time signature like the column does."""
        vector = TasteEngine.preferred_vector(self._profile(), normalised=True)
        assert vector is not None
        assert vector[9] == pytest.approx(1.0)
        assert vector[10] == pytest.approx(1.0)
        assert vector[11] == pytest.approx(1.0)

    def test_missing_feature_returns_none(self) -> None:
        """An incomplete profile produces no vector instead of a partial one."""
        profile = self._profile()
        profile["feature_prefs"]["energy"] = {}
        assert TasteEngine.preferred_vector(profile) is None


class TestSnapshots:
    """Snapshot drift and narrative helpers."""

    def test_drift_scales_feature_span(self) -> None:
        """Drift is the mean normalised distance, so tempo uses its own span."""
        previous = {"energy": 0.5, "tempo": 100.0}
        current = {"energy": 0.5, "tempo": 250.0}
        drift = TasteEngine._drift(previous, current)
        assert drift is not None
        assert 0 < drift < 1

    def test_drift_identical_periods_is_zero(self) -> None:
        """Unchanged features score no drift."""
        snapshot = {"energy": 0.4, "valence": 0.2}
        assert TasteEngine._drift(snapshot, snapshot) == pytest.approx(0.0)

    def test_drift_without_overlap_is_none(self) -> None:
        """No shared features means drift cannot be claimed."""
        assert TasteEngine._drift({"energy": 0.4}, {"valence": 0.2}) is None

    def test_snapshot_narrative_mentions_headline_numbers(self) -> None:
        """The narrative states plays, hours and top names."""
        text = TasteEngine.compose_snapshot_narrative(
            {
                "plays": 1234,
                "hours": 56.7,
                "distinct_artists": 89,
                "top_artists": [{"artist": "Aphex Twin"}],
                "top_genres": [{"genre": "idm"}],
                "drift_score": 0.02,
            }
        )
        assert "1,234" in text
        assert "Aphex Twin" in text
        assert "idm" in text

    def test_profile_narrative_names_top_artists(self) -> None:
        """The profile narrative summarises the model in words."""
        text = TasteEngine.compose_narrative(
            {
                "lookback_days": 730,
                "confidence": 0.8,
                "novelty_preference": 0.5,
                "diversity_score": 0.9,
                "metrics": {"plays": 42950, "hours": 1290.7, "distinct_artists": 5130},
                "feature_prefs": {"energy": {"mean": 0.68}, "valence": {"mean": 0.46}},
                "artist_affinity": [{"artist": "Gucci Mane"}],
                "genre_affinity": [{"genre": "trap"}],
                "mood_mix": {"dominant": "intense"},
            }
        )
        assert "42,950" in text
        assert "Gucci Mane" in text
        assert "trap" in text
        assert "intense" in text


class _FakeResult:
    """Minimal stand-in for an AsyncSession execute() result."""

    def __init__(self, value: object) -> None:
        self._value = value

    def scalar_one_or_none(self) -> object:
        """Return the stubbed scalar."""
        return self._value


class _FakeSession:
    """Async session stub capturing added rows."""

    def __init__(self, track: object | None = None) -> None:
        self.track = track
        self.added: list[object] = []
        self.commits = 0

    async def execute(self, *_args: object, **_kwargs: object) -> _FakeResult:
        """Return the stubbed lookup value."""
        return _FakeResult(self.track)

    def add(self, obj: object) -> None:
        """Record the added row."""
        self.added.append(obj)

    async def commit(self) -> None:
        """Count commits."""
        self.commits += 1


class TestFeedbackRecording:
    """record() turns a UI action into a persisted, weighted signal."""

    def test_record_uses_signal_default_weight(self) -> None:
        """A like carries the like weight and resolves the track by URI."""
        session = _FakeSession(track=SimpleNamespace(id=7, artist_id=3))
        result = asyncio.run(
            FeedbackService.record(session, "like", track_uri="spotify:track:abc")
        )
        assert result["ok"] is True
        assert result["weight"] == SIGNAL_WEIGHTS["like"]
        row = session.added[0]
        assert row.track_id == 7
        assert row.artist_id == 3
        assert session.commits == 1

    def test_record_accepts_explicit_weight(self) -> None:
        """An explicit weight overrides the signal default."""
        session = _FakeSession(track=SimpleNamespace(id=9, artist_id=None))
        result = asyncio.run(
            FeedbackService.record(
                session, "skip", track_uri="spotify:track:x", weight=-0.25
            )
        )
        assert result["weight"] == -0.25

    def test_record_reports_unmatched_track(self) -> None:
        """An unknown URI records nothing rather than a dangling signal."""
        session = _FakeSession(track=None)
        result = asyncio.run(
            FeedbackService.record(session, "like", track_uri="spotify:track:missing")
        )
        assert result["ok"] is False
        assert session.added == []
        assert session.commits == 0

    def test_record_keeps_context_payload(self) -> None:
        """The signal keeps its context so the learning engine can weight by time."""
        session = _FakeSession(track=SimpleNamespace(id=1, artist_id=None))
        asyncio.run(
            FeedbackService.record(
                session,
                "play",
                track_id=1,
                source="chat",
                context={"hour": 22, "platform": "Android"},
            )
        )
        assert session.added[0].context == {"hour": 22, "platform": "Android"}
        assert session.added[0].source == "chat"


class TestChatStoreShapes:
    """Chat-store helpers must stay stable for the history endpoints."""

    def test_title_truncation_constant_is_reasonable(self) -> None:
        """Titles stay short enough for a sidebar."""
        assert 20 <= TITLE_MAX_CHARS <= 120

    def test_store_exposes_the_documented_api(self) -> None:
        """The durable store keeps its async surface."""
        for name in (
            "ensure_session",
            "append_turn",
            "history",
            "list_sessions",
            "archive",
            "delete",
            "stats",
        ):
            assert callable(getattr(ChatStore, name))


class TestTriggerHeuristics:
    """Which questions the assistant treats as taste or data questions."""

    def test_taste_handler_matches_profile_questions(self) -> None:
        """Profile and drift phrasings route to the taste handler."""
        from spotify_ai.ai.handlers.taste_handler import TasteHandler

        for question in (
            "what do I like?",
            "tell me about my taste profile",
            "how has my taste changed since 2020?",
            "why do you recommend Aphex Twin?",
        ):
            assert TasteHandler.matches(question) is True

    def test_taste_handler_ignores_generic_questions(self) -> None:
        """Ordinary data questions are left for the other handlers."""
        from spotify_ai.ai.handlers.taste_handler import TasteHandler

        assert TasteHandler.matches("how many plays did I have in 2019?") is False

    def test_fallback_handler_recognises_data_questions(self) -> None:
        """Unclassified data questions still reach the SQL engine."""
        from spotify_ai.ai.handlers.fallback_handler import FallbackHandler

        assert (
            FallbackHandler.looks_like_data_question("which artist did I play most?")
            is True
        )
        assert (
            FallbackHandler.looks_like_data_question("how many hours in 2024?") is True
        )
        assert FallbackHandler.looks_like_data_question("tell me a joke") is False
