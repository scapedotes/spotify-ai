"""Unit and Hypothesis property tests for LyricSentimentService."""

from hypothesis import given, strategies as st

from spotify_ai.enrichment.sentiment_service import LyricSentimentService


def test_sentiment_service_basic():
    service = LyricSentimentService()
    res = service.analyze_text("I love happy sunshine and sweet joy!")
    assert res.primary_emotion == "Joy"
    assert res.polarity > 0.0
    assert res.valence > 0.5
    assert len(res.vibe_vector_128d) == 128


def test_sentiment_service_sadness():
    service = LyricSentimentService()
    res = service.analyze_text("Dark rain pain lonely broken tears sorrow")
    assert res.primary_emotion in ("Sadness", "Melancholy")
    assert res.polarity < 0.0
    assert len(res.vibe_vector_128d) == 128


def test_sentiment_service_empty_text():
    service = LyricSentimentService()
    res = service.analyze_text("")
    assert res.polarity == 0.0
    assert res.primary_emotion == "Melancholy"
    assert len(res.vibe_vector_128d) == 128


@given(text_input=st.text(max_size=200))
def test_sentiment_property_bounds(text_input):
    """Property test verifying sentiment metrics stay strictly bounded for arbitrary text."""
    service = LyricSentimentService()
    res = service.analyze_text(text_input)
    assert -1.0 <= res.polarity <= 1.0
    assert 0.0 <= res.valence <= 1.0
    assert 0.0 <= res.energy <= 1.0
    assert 0.0 <= res.dominance <= 1.0
    assert res.primary_emotion in [
        "Joy",
        "Sadness",
        "Anger",
        "Nostalgia",
        "Energetic",
        "Melancholy",
    ]
    assert len(res.vibe_vector_128d) == 128
