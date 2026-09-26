"""Unit and Hypothesis property tests for CompatibilityService."""

from hypothesis import given, strategies as st

from spotify_ai.services.compatibility_service import (
    CompatibilityService,
    cosine_similarity,
    jaccard_similarity,
)


def test_cosine_similarity_identical():
    vec = [0.5, 0.8, 0.2, 0.9]
    assert abs(cosine_similarity(vec, vec) - 1.0) < 1e-5


def test_cosine_similarity_orthogonal():
    vec_a = [1.0, 0.0]
    vec_b = [0.0, 1.0]
    assert abs(cosine_similarity(vec_a, vec_b)) < 1e-5


def test_jaccard_similarity():
    set_a = {"The Weeknd", "Daft Punk", "M83"}
    set_b = {"The Weeknd", "M83", "Kendrick Lamar"}
    # Intersection = 2, Union = 4 -> 0.5
    assert abs(jaccard_similarity(set_a, set_b) - 0.5) < 1e-5


@given(
    list_a=st.lists(st.floats(min_value=-10.0, max_value=10.0), min_size=5, max_size=5),
    list_b=st.lists(st.floats(min_value=-10.0, max_value=10.0), min_size=5, max_size=5),
)
def test_cosine_similarity_bounds(list_a, list_b):
    """Property test verifying cosine similarity is bounded to [-1.0..1.0]."""
    sim = cosine_similarity(list_a, list_b)
    assert -1.0 <= sim <= 1.0


def test_compute_compatibility():
    service = CompatibilityService()
    artists_a = ["The Weeknd", "Daft Punk", "M83"]
    artists_b = ["The Weeknd", "M83", "Charli xcx"]
    features_a = [0.8, 0.7, 0.6]
    features_b = [0.75, 0.65, 0.55]

    score = service.compute_compatibility(artists_a, artists_b, features_a, features_b)
    assert 0.0 <= score.overall_score <= 1.0
    assert 0.0 <= score.overall_percentage <= 100.0
    assert "The Weeknd" in score.shared_artists
    assert score.compatibility_label is not None
