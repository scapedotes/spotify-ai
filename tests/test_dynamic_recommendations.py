"""Tests for dynamic multi-horizon, mood, Hindsight-aware Recommendations & Discover."""

from pathlib import Path
from typing import Any

from spotify_ai.api.recommend_routes import AICurateRequest, router as recommend_router
from spotify_ai.services.recommend_service import (
    EXPLANATION_SOURCES,
    MOOD_PROFILES,
    WINDOW_DAYS,
    RecommendService,
)

ROOT = Path(__file__).resolve().parent.parent
RECOMMEND_HTML = ROOT / "src" / "spotify_ai" / "web" / "templates" / "recommend.html"
DISCOVER_HTML = ROOT / "src" / "spotify_ai" / "web" / "templates" / "discover.html"
DISCOVER_HUB_JS = (
    ROOT / "src" / "spotify_ai" / "web" / "static" / "js" / "discover-hub.js"
)


def _sample_candidates() -> list[dict[str, Any]]:
    return [
        {
            "track_id": 1,
            "spotify_uri": "spotify:track:aaa1",
            "track": "Midnight Drift",
            "artist_id": 10,
            "artist": "Boards of Canada",
            "genre_hits": ["ambient", "downtempo"],
            "plays": 0,
            "lane": "new_ground",
            "affinity_score": 0.72,
            "reasons": [],
        },
        {
            "track_id": 2,
            "spotify_uri": "spotify:track:bbb2",
            "track": "Sprint Anthem",
            "artist_id": 20,
            "artist": "Fred again..",
            "genre_hits": ["electronic", "house"],
            "plays": 12,
            "lane": "familiar",
            "affinity_score": 0.74,
            "reasons": [],
        },
        {
            "track_id": 3,
            "spotify_uri": "spotify:track:ccc3",
            "track": "Hidden Gem",
            "artist_id": 30,
            "artist": "Khruangbin",
            "genre_hits": ["psychedelic soul", "chill"],
            "plays": 0,
            "lane": "new_ground",
            "affinity_score": 0.70,
            "reasons": [],
        },
        {
            "track_id": 4,
            "spotify_uri": "spotify:track:ddd4",
            "track": "Club Heater",
            "artist_id": 40,
            "artist": "Disclosure",
            "genre_hits": ["house", "dance"],
            "plays": 8,
            "lane": "familiar",
            "affinity_score": 0.73,
            "reasons": [],
        },
    ]


def _sample_evidence() -> dict[int, dict[str, Any]]:
    return {
        1: {
            "plays": 0,
            "features": {
                "energy": 0.30,
                "valence": 0.32,
                "tempo": 92.0,
                "danceability": 0.42,
                "acousticness": 0.55,
                "instrumentalness": 0.65,
            },
        },
        2: {
            "plays": 12,
            "features": {
                "energy": 0.90,
                "valence": 0.70,
                "tempo": 132.0,
                "danceability": 0.80,
                "acousticness": 0.05,
                "instrumentalness": 0.02,
            },
        },
        3: {
            "plays": 0,
            "features": {
                "energy": 0.45,
                "valence": 0.55,
                "tempo": 102.0,
                "danceability": 0.60,
                "acousticness": 0.50,
                "instrumentalness": 0.40,
            },
        },
        4: {
            "plays": 8,
            "features": {
                "energy": 0.86,
                "valence": 0.68,
                "tempo": 126.0,
                "danceability": 0.82,
                "acousticness": 0.08,
                "instrumentalness": 0.01,
            },
        },
    }


def test_mood_presets_actually_change_top_ranked_tracks() -> None:
    empty_win: dict[str, Any] = {
        "effective_window": "recent",
        "artist_weights": {},
        "genre_weights": {},
    }
    late_night, _ = RecommendService._apply_dynamic_rerank(
        _sample_candidates(),
        window_ctx=empty_win,
        mood="late-night",
        memories=[],
        novelty=0.5,
        refresh_nonce=0,
        exclude_uris=set(),
        evidence=_sample_evidence(),
        limit=4,
    )
    high_energy, _ = RecommendService._apply_dynamic_rerank(
        _sample_candidates(),
        window_ctx=empty_win,
        mood="high-energy",
        memories=[],
        novelty=0.5,
        refresh_nonce=0,
        exclude_uris=set(),
        evidence=_sample_evidence(),
        limit=4,
    )
    assert late_night[0]["track"] == "Midnight Drift"
    assert high_energy[0]["track"] in {"Sprint Anthem", "Club Heater"}
    assert late_night[0]["track"] != high_energy[0]["track"]


def test_hindsight_memories_boost_matching_tracks_and_report_provenance() -> None:
    empty_win: dict[str, Any] = {
        "effective_window": "week",
        "artist_weights": {},
        "genre_weights": {},
    }
    memories = [
        {
            "id": 99,
            "category": "preference",
            "content": "User loves Khruangbin for late evening wind-down sessions.",
        }
    ]
    reranked, applied = RecommendService._apply_dynamic_rerank(
        _sample_candidates(),
        window_ctx=empty_win,
        mood=None,
        memories=memories,
        novelty=0.5,
        refresh_nonce=0,
        exclude_uris=set(),
        evidence=_sample_evidence(),
        limit=4,
    )
    assert reranked[0]["artist"] == "Khruangbin"
    assert "✦ Hindsight memory match" in reranked[0]["reasons"]
    assert len(applied) == 1
    assert "Khruangbin" in applied[0]["content"]


def test_refresh_exclude_uris_and_nonce_rotate_picks() -> None:
    empty_win: dict[str, Any] = {
        "effective_window": "month",
        "artist_weights": {},
        "genre_weights": {},
    }
    first, _ = RecommendService._apply_dynamic_rerank(
        _sample_candidates(),
        window_ctx=empty_win,
        mood=None,
        memories=[],
        novelty=0.5,
        refresh_nonce=0,
        exclude_uris=set(),
        evidence=_sample_evidence(),
        limit=2,
    )
    shown_uris = {item["spotify_uri"] for item in first[:2]}
    refreshed, _ = RecommendService._apply_dynamic_rerank(
        _sample_candidates(),
        window_ctx=empty_win,
        mood=None,
        memories=[],
        novelty=0.5,
        refresh_nonce=1,
        exclude_uris=shown_uris,
        evidence=_sample_evidence(),
        limit=2,
    )
    refreshed_uris = {item["spotify_uri"] for item in refreshed[:2]}
    assert shown_uris.isdisjoint(refreshed_uris)


def test_window_listening_context_boosts_active_horizon_artist() -> None:
    week_ctx: dict[str, Any] = {
        "effective_window": "week",
        "artist_weights": {30: 1.0},
        "genre_weights": {"chill": 0.9},
    }
    reranked, _ = RecommendService._apply_dynamic_rerank(
        _sample_candidates(),
        window_ctx=week_ctx,
        mood=None,
        memories=[],
        novelty=0.5,
        refresh_nonce=0,
        exclude_uris=set(),
        evidence=_sample_evidence(),
        limit=4,
    )
    assert reranked[0]["artist"] == "Khruangbin"
    assert any("this week's listening" in r for r in reranked[0]["reasons"])


def test_constants_and_ai_curate_route_registered() -> None:
    assert set(WINDOW_DAYS.keys()) >= {
        "today",
        "week",
        "month",
        "year",
        "all",
        "recent",
    }
    assert "late-night" in MOOD_PROFILES
    assert "high-energy" in MOOD_PROFILES
    assert "deep-cuts" in MOOD_PROFILES
    assert "hindsight_memory" in EXPLANATION_SOURCES
    assert "recent_listening" in EXPLANATION_SOURCES

    paths = {getattr(r, "path", "") for r in recommend_router.routes}
    assert "/api/recommend/ai-curate" in paths
    req = AICurateRequest(
        prompt="late night electronic", window="week", mood="late-night"
    )
    assert req.use_hindsight is True
    assert req.window == "week"


def test_recommend_and_discover_templates_wire_dynamic_controls() -> None:
    rec_html = RECOMMEND_HTML.read_text(encoding="utf-8")
    assert 'id="fy-ai-form"' in rec_html
    assert 'data-fy-window="today"' in rec_html
    assert 'data-fy-window="year"' in rec_html
    assert 'id="fy-use-hindsight"' in rec_html
    assert "refreshForYou()" in rec_html
    assert "runForYouAiCurate()" in rec_html
    assert "currentQueue" not in rec_html  # Bug fixed: used undefined currentQueue

    disc_html = DISCOVER_HTML.read_text(encoding="utf-8")
    assert 'id="discover-ai-form"' in disc_html
    assert 'data-discover-window="today"' in disc_html
    assert 'data-discover-window="year"' in disc_html
    assert 'data-discover-mood="late-night"' in disc_html
    assert "data-discover-refresh" in disc_html

    disc_js = DISCOVER_HUB_JS.read_text(encoding="utf-8")
    assert "/api/recommend/ai-curate" in disc_js
    assert "exclude_uris" in disc_js
    assert "refresh_nonce" in disc_js
    assert 'credentials: "same-origin"' in disc_js
