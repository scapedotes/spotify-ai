"""Unit tests for AudioFeatureService and 12D audio feature vector normalization."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import httpx
from hypothesis import given, settings
from hypothesis.strategies import dictionaries, floats, integers, text
from spotify_ai.enrichment.audio_feature_service import (
    AudioFeatureService,
    clamp,
    normalize_12d_vector,
    parse_key_to_int,
    parse_mode_to_float,
    parse_time_signature_to_meter,
    safe_float,
)
from spotify_ai.db.queries import (
    get_tracks_needing_audio_features,
    update_track_audio_features,
    upsert_track_audio_features_stmt,
)
from sqlalchemy import TextClause


# ---------------------------------------------------------------------------
# Helper Utility Tests
# ---------------------------------------------------------------------------


class TestNormalizationHelpers:
    """Test helper functions for clamping and parsing audio features."""

    def test_clamp(self) -> None:
        assert clamp(0.5) == 0.5
        assert clamp(-0.5) == 0.0
        assert clamp(1.5) == 1.0

    def test_safe_float(self) -> None:
        assert safe_float(3.14) == 3.14
        assert safe_float("2.5") == 2.5
        assert safe_float(None, default=1.0) == 1.0
        assert safe_float("invalid", default=0.5) == 0.5

    def test_parse_key_to_int(self) -> None:
        assert parse_key_to_int(0) == 0
        assert parse_key_to_int(11) == 11
        assert parse_key_to_int(-1) == 0
        assert parse_key_to_int(12) == 0
        assert parse_key_to_int("5") == 5
        assert parse_key_to_int("C#") == 1
        assert parse_key_to_int("G") == 7
        assert parse_key_to_int("BB") == 10
        assert parse_key_to_int(None) == 0

    def test_parse_mode_to_float(self) -> None:
        assert parse_mode_to_float(1) == 1.0
        assert parse_mode_to_float(0) == 0.0
        assert parse_mode_to_float("Major") == 1.0
        assert parse_mode_to_float("minor") == 0.0
        assert parse_mode_to_float(None) == 1.0

    def test_parse_time_signature_to_meter(self) -> None:
        assert parse_time_signature_to_meter(4) == 4.0
        assert parse_time_signature_to_meter("3/4") == 3.0
        assert parse_time_signature_to_meter("4") == 4.0
        assert parse_time_signature_to_meter(None) == 4.0


# ---------------------------------------------------------------------------
# 12D Vector Normalization Tests
# ---------------------------------------------------------------------------


class TestNormalize12dVector:
    """Test 12D normalization mapping and strict [0.0, 1.0] clamping."""

    def test_normalize_exact_boundaries(self) -> None:
        raw_features = {
            "danceability": 0.8,
            "energy": 0.9,
            "loudness": -60.0,  # -> (-60+60)/60 = 0.0
            "speechiness": 0.1,
            "acousticness": 0.2,
            "instrumentalness": 0.0,
            "liveness": 0.15,
            "valence": 0.7,
            "tempo": 250.0,  # -> 250/250 = 1.0
            "key": 11,  # -> 11/11 = 1.0
            "mode": 1,  # -> Major = 1.0
            "time_signature": 7,  # -> 7/7 = 1.0
        }
        vec = normalize_12d_vector(raw_features)
        assert len(vec) == 12
        assert vec[0] == 0.8
        assert vec[1] == 0.9
        assert vec[2] == 0.0
        assert vec[3] == 0.1
        assert vec[4] == 0.2
        assert vec[5] == 0.0
        assert vec[6] == 0.15
        assert vec[7] == 0.7
        assert vec[8] == 1.0
        assert vec[9] == 1.0
        assert vec[10] == 1.0
        assert vec[11] == 1.0
        assert all(0.0 <= x <= 1.0 for x in vec)

    def test_normalize_out_of_bounds_clamping(self) -> None:
        extreme_features = {
            "danceability": 1.5,
            "energy": -0.2,
            "loudness": 10.0,  # >0 -> (10+60)/60 = 1.166 -> 1.0
            "speechiness": 2.0,
            "acousticness": -1.0,
            "instrumentalness": 5.0,
            "liveness": -0.5,
            "valence": 1.2,
            "tempo": 350.0,  # >250 -> 350/250 = 1.4 -> 1.0
            "key": -5,  # -> max(0, -5) = 0 -> 0.0
            "mode": "minor",  # -> 0.0
            "time_signature": 9,  # >7 -> 9/7 = 1.28 -> 1.0
        }
        vec = normalize_12d_vector(extreme_features)
        assert len(vec) == 12
        assert all(0.0 <= x <= 1.0 for x in vec)
        assert vec[0] == 1.0
        assert vec[1] == 0.0
        assert vec[2] == 1.0
        assert vec[8] == 1.0
        assert vec[9] == 0.0
        assert vec[10] == 0.0
        assert vec[11] == 1.0

    @given(
        features=dictionaries(
            keys=text(alphabet="abcdefghijklmnopqrstuvwxyz_", max_size=20),
            values=floats(allow_nan=False, allow_infinity=False)
            | integers(min_value=-100, max_value=500),
        )
    )
    @settings(max_examples=50)
    def test_hypothesis_normalization_invariants(self, features: dict) -> None:
        vec = normalize_12d_vector(features)
        assert len(vec) == 12
        assert all(isinstance(x, float) for x in vec)
        assert all(0.0 <= x <= 1.0 for x in vec)


# ---------------------------------------------------------------------------
# AudioFeatureService Tests
# ---------------------------------------------------------------------------


class TestAudioFeatureService:
    """Test Spotify API fetching, 2-tier fallback, and track enrichment."""

    def test_clean_track_id(self) -> None:
        assert (
            AudioFeatureService._clean_track_id("4iV5W9uYEdYUVa79Axb7Rh")
            == "4iV5W9uYEdYUVa79Axb7Rh"
        )
        assert (
            AudioFeatureService._clean_track_id("spotify:track:4iV5W9uYEdYUVa79Axb7Rh")
            == "4iV5W9uYEdYUVa79Axb7Rh"
        )

    def test_heuristic_estimation_deterministic(self) -> None:
        svc = AudioFeatureService()
        res1 = svc.estimate_audio_features_heuristic("Bohemian Rhapsody", "Queen")
        res2 = svc.estimate_audio_features_heuristic("Bohemian Rhapsody", "Queen")
        assert res1 == res2
        assert len(res1) == 12
        assert 0.0 <= res1["danceability"] <= 1.0
        assert 0.0 <= res1["energy"] <= 1.0
        assert -60.0 <= res1["loudness"] <= 0.0
        assert 60.0 <= res1["tempo"] <= 180.0
        assert 0 <= res1["key"] <= 11
        assert res1["mode"] in (0, 1)

        res3 = svc.estimate_audio_features_heuristic(
            "Stairway to Heaven", "Led Zeppelin"
        )
        assert res1 != res3

    def test_fetch_audio_features_spotify_success(self) -> None:
        async def run() -> None:
            mock_client = AsyncMock(spec=httpx.AsyncClient)
            mock_resp = MagicMock()
            mock_resp.status_code = 200
            mock_resp.json.return_value = {
                "audio_features": [
                    {
                        "id": "4iV5W9uYEdYUVa79Axb7Rh",
                        "danceability": 0.7,
                        "energy": 0.8,
                        "loudness": -5.0,
                        "speechiness": 0.04,
                        "acousticness": 0.1,
                        "instrumentalness": 0.0,
                        "liveness": 0.12,
                        "valence": 0.6,
                        "tempo": 120.0,
                        "key": 5,
                        "mode": 1,
                        "time_signature": 4,
                    }
                ]
            }
            mock_client.request.return_value = mock_resp

            svc = AudioFeatureService(http_client=mock_client)
            res = await svc.fetch_audio_features_spotify(
                "token123", ["spotify:track:4iV5W9uYEdYUVa79Axb7Rh"]
            )
            assert "4iV5W9uYEdYUVa79Axb7Rh" in res
            assert res["4iV5W9uYEdYUVa79Axb7Rh"]["danceability"] == 0.7

        asyncio.run(run())

    def test_estimate_audio_features_llm_success(self) -> None:
        async def run() -> None:
            mock_llm = AsyncMock()
            mock_llm.invoke.return_value = """
            ```json
            {
                "danceability": 0.6,
                "energy": 0.7,
                "loudness": -8.0,
                "speechiness": 0.05,
                "acousticness": 0.3,
                "instrumentalness": 0.01,
                "liveness": 0.1,
                "valence": 0.5,
                "tempo": 110.0,
                "key": 2,
                "mode": 1,
                "time_signature": 4
            }
            ```
            """
            svc = AudioFeatureService(llm=mock_llm)
            res = await svc.estimate_audio_features_llm("Hotel California", "Eagles")
            assert res is not None
            assert res["danceability"] == 0.6
            assert res["key"] == 2

        asyncio.run(run())

    def test_extract_features_fallback_chain(self) -> None:
        async def run() -> None:
            # Test Tier 2 Heuristic when LLM returns None and no Spotify token
            mock_llm = AsyncMock()
            mock_llm.invoke.return_value = "invalid json"
            svc = AudioFeatureService(llm=mock_llm)

            res = await svc.extract_features(1, "Track A", "Artist B")
            assert res is not None
            assert "danceability" in res
            assert "tempo" in res

        asyncio.run(run())

    def test_enrich_track(self) -> None:
        async def run() -> None:
            svc = AudioFeatureService()
            mock_session = AsyncMock()
            mock_session.get.return_value = None

            result = await svc.enrich_track(
                track_id=42,
                track_name="Karma Police",
                artist_name="Radiohead",
                session=mock_session,
            )

            assert "features" in result
            assert "feature_vector" in result
            assert len(result["feature_vector"]) == 12
            assert all(0.0 <= x <= 1.0 for x in result["feature_vector"])

        asyncio.run(run())


# ---------------------------------------------------------------------------
# Database Queries Tests
# ---------------------------------------------------------------------------


class TestAudioFeatureQueries:
    """Test SQL query helper generation for audio features."""

    def test_get_tracks_needing_audio_features(self) -> None:
        stmt = get_tracks_needing_audio_features(limit=50)
        assert isinstance(stmt, TextClause)
        sql = str(stmt).upper()
        assert "FROM TRACKS" in sql
        assert "TRACK_FEATURES" in sql
        assert "LIMIT" in sql

    def test_upsert_track_audio_features_stmt(self) -> None:
        features = {
            "danceability": 0.8,
            "energy": 0.7,
            "loudness": -6.0,
            "speechiness": 0.05,
            "acousticness": 0.1,
            "instrumentalness": 0.0,
            "liveness": 0.2,
            "valence": 0.5,
            "tempo": 120.0,
            "key": 0,
            "mode": 1,
            "time_signature": 4,
        }
        vec = normalize_12d_vector(features)
        stmt = upsert_track_audio_features_stmt(101, features, vec)
        assert isinstance(stmt, TextClause)
        sql = str(stmt).upper()
        assert "INSERT INTO TRACK_FEATURES" in sql
        assert "ON CONFLICT" in sql

    def test_update_track_audio_features(self) -> None:
        async def run() -> None:
            mock_session = AsyncMock()
            mock_session.get.return_value = None

            features = {
                "danceability": 0.8,
                "energy": 0.7,
                "loudness": -6.0,
                "speechiness": 0.05,
                "acousticness": 0.1,
                "instrumentalness": 0.0,
                "liveness": 0.2,
                "valence": 0.5,
                "tempo": 120.0,
                "key": 0,
                "mode": 1,
                "time_signature": 4,
            }
            vec = normalize_12d_vector(features)

            tf = await update_track_audio_features(mock_session, 42, features, vec)
            assert tf.track_id == 42
            assert tf.danceability == 0.8
            assert tf.feature_vector == vec
            mock_session.add.assert_called_once_with(tf)

        asyncio.run(run())

    def test_upsert_track_audio_features_stmt_with_none_values(self) -> None:
        features_with_none = {
            "danceability": None,
            "energy": None,
            "loudness": None,
            "speechiness": None,
            "acousticness": None,
            "instrumentalness": None,
            "liveness": None,
            "valence": None,
            "tempo": None,
            "key": None,
            "mode": None,
            "time_signature": None,
        }
        vec = normalize_12d_vector(features_with_none)
        stmt = upsert_track_audio_features_stmt(102, features_with_none, vec)
        assert isinstance(stmt, TextClause)
        params = stmt.compile().params
        assert params["danceability"] == 0.5
        assert params["key"] == "0"
        assert params["mode"] == "1"
        assert params["time_signature"] == "4"
