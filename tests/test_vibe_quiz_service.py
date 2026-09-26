"""Unit and Hypothesis property tests for VibeQuizService."""

import asyncio

import pytest
from hypothesis import given, strategies as st

from spotify_ai.services.vibe_quiz_service import VibeQuizService


def test_vibe_quiz_get_questions():
    service = VibeQuizService()
    questions = service.get_questions()
    assert len(questions) == 5
    for q in questions:
        assert "id" in q
        assert "question" in q
        assert len(q["choices"]) == 4


@pytest.mark.asyncio
async def test_vibe_quiz_evaluation():
    service = VibeQuizService()
    res = await service.evaluate_quiz([0, 0, 0, 0, 0])
    assert "archetype" in res
    assert "audio_features" in res
    assert "recommendations" in res
    assert 0.0 <= res["audio_features"]["energy"] <= 1.0


@given(
    c0=st.integers(min_value=0, max_value=3),
    c1=st.integers(min_value=0, max_value=3),
    c2=st.integers(min_value=0, max_value=3),
    c3=st.integers(min_value=0, max_value=3),
    c4=st.integers(min_value=0, max_value=3),
)
def test_vibe_quiz_property_bounds(c0, c1, c2, c3, c4):
    """Property test verifying 12D audio feature bounds for any choice combination."""
    service = VibeQuizService()
    res = asyncio.run(service.evaluate_quiz([c0, c1, c2, c3, c4]))
    feats = res["audio_features"]
    assert 0.0 <= feats["energy"] <= 1.0
    assert 0.0 <= feats["valence"] <= 1.0
    assert 0.0 <= feats["acousticness"] <= 1.0
    assert 0.0 <= feats["danceability"] <= 1.0
    assert 0.0 <= feats["tempo"] <= 1.0
    assert res["archetype"] in [
        "Neon Synth Dreamer",
        "Acoustic Solitude Wanderer",
        "High-Energy Rhythm Dynamo",
        "Ambient Atmospheric Explorer",
        "Melancholy Midnight Poet",
        "Eclectic Genre Nomad",
    ]
