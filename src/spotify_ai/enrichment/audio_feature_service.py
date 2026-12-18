"""AudioFeatureService — Extract, estimate, and normalize track audio features.

Supports Spotify Web API fetching with OAuth tokens, 2-tier fallback
(LLM estimation -> deterministic acoustic heuristic), and 12D vector
normalization for pgvector storage.
"""

import asyncio
import hashlib
import json
import logging
import time
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.ai.client import LLMClient, build_background_client
from spotify_ai.config.settings import Settings
from spotify_ai.core.type_utils import safe_float
from spotify_ai.db.queries import update_track_audio_features
from spotify_ai.services.spotify_rate_limit import (
    SpotifyQuotaExceeded,
    is_quota_blocked,
    is_quota_exceeded,
    mark_quota_blocked,
    parse_retry_after,
    spotify_request_async,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Spotify Web API rate limit: 300 requests per minute per client.
# We use a conservative 240 RPM to leave headroom for other endpoints
# that may share the same token.
_SPOTIFY_RATE_LIMIT_RPM = 240

# Concurrency cap — no more than 4 simultaneous audio-features requests.
# The Spotify API endpoint is per-request, so parallelising beyond this
# adds no throughput benefit and risks 429 responses.
_SPOTIFY_MAX_CONCURRENCY = 4

_SYSTEM_PROMPT = (
    "You are an expert acoustic analyzer. Given a track name and artist, "
    "estimate its 12 audio feature parameters matching Spotify Web API metrics. "
    "Return ONLY a valid JSON object with keys: danceability, energy, key (0-11), "
    "loudness (-60 to 0), mode (0 or 1), speechiness, acousticness, "
    "instrumentalness, liveness, valence, tempo (50 to 220), time_signature (3 to 7)."
)


# ---------------------------------------------------------------------------
# Helper Parsing & Clamping Functions
# ---------------------------------------------------------------------------


def clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    """Clamp a floating point value strictly to [low, high] inclusive."""
    return max(low, min(high, float(value)))


def parse_key_to_int(key_val: Any) -> int:
    """Parse key into integer pitch class [0..11].

    Supports Spotify API pitch classes (0-11), pitch names ("C", "C#", "D", etc.),
    numeric strings ("5"), and defaults to 0 for missing/invalid/negative keys (-1).
    """
    if key_val is None:
        return 0

    if isinstance(key_val, (int, float)):
        val = int(key_val)
        return val if 0 <= val <= 11 else 0

    if isinstance(key_val, str):
        key_str = key_val.strip().upper()
        if key_str.lstrip("-").isdigit():
            val = int(key_str)
            return val if 0 <= val <= 11 else 0

        # Check 2-character pitch names before 1-character pitch names
        pitch_map = {
            "C#": 1,
            "DB": 1,
            "D#": 3,
            "EB": 3,
            "F#": 6,
            "GB": 6,
            "G#": 8,
            "AB": 8,
            "A#": 10,
            "BB": 10,
            "C": 0,
            "D": 2,
            "E": 4,
            "F": 5,
            "G": 7,
            "A": 9,
            "B": 11,
        }
        for pitch_name, pitch_int in sorted(
            pitch_map.items(), key=lambda item: len(item[0]), reverse=True
        ):
            if key_str.startswith(pitch_name):
                return pitch_int

    return 0


def parse_mode_to_float(mode_val: Any) -> float:
    """Parse mode into 1.0 (Major) or 0.0 (Minor).

    Supports 1/0 int, 1.0/0.0 float, "1"/"0" str, "major"/"minor" str.
    """
    if mode_val is None:
        return 1.0

    if isinstance(mode_val, (int, float)):
        return 1.0 if float(mode_val) >= 0.5 else 0.0

    if isinstance(mode_val, str):
        val_str = mode_val.strip().lower()
        if val_str in ("1", "1.0", "major", "maj"):
            return 1.0
        if val_str in ("0", "0.0", "minor", "min"):
            return 0.0

    return 1.0


def parse_time_signature_to_meter(ts_val: Any) -> float:
    """Parse time signature into numeric meter (e.g. 4.0 for 4/4)."""
    if ts_val is None:
        return 4.0

    if isinstance(ts_val, (int, float)):
        return float(ts_val)

    if isinstance(ts_val, str):
        val_str = ts_val.strip()
        if "/" in val_str:
            parts = val_str.split("/")
            try:
                return float(parts[0])
            except ValueError:
                return 4.0
        try:
            return float(val_str)
        except ValueError:
            return 4.0

    return 4.0


def normalize_12d_vector(features: dict[str, Any]) -> list[float]:
    """Normalize 12 audio features into a 12-dimensional pgvector float list in [0.0, 1.0].

    Dimension Index Mapping:
      0: danceability (0..1)
      1: energy (0..1)
      2: loudness ((loudness + 60.0) / 60.0 clamped to 0..1)
      3: speechiness (0..1)
      4: acousticness (0..1)
      5: instrumentalness (0..1)
      6: liveness (0..1)
      7: valence (0..1)
      8: tempo (tempo / 250.0 clamped to 0..1)
      9: key (max(0, key) / 11.0 clamped to 0..1)
     10: mode (Major=1.0, Minor=0.0)
     11: time_signature (meter / 7.0 clamped to 0..1)
    """
    # 0: danceability
    danceability = clamp(safe_float(features.get("danceability"), 0.5), 0.0, 1.0)

    # 1: energy
    energy = clamp(safe_float(features.get("energy"), 0.5), 0.0, 1.0)

    # 2: loudness (-60..0 -> 0..1)
    raw_loudness = safe_float(features.get("loudness"), -10.0)
    loudness_norm = clamp((raw_loudness + 60.0) / 60.0, 0.0, 1.0)

    # 3: speechiness
    speechiness = clamp(safe_float(features.get("speechiness"), 0.05), 0.0, 1.0)

    # 4: acousticness
    acousticness = clamp(safe_float(features.get("acousticness"), 0.5), 0.0, 1.0)

    # 5: instrumentalness
    instrumentalness = clamp(
        safe_float(features.get("instrumentalness"), 0.0), 0.0, 1.0
    )

    # 6: liveness
    liveness = clamp(safe_float(features.get("liveness"), 0.1), 0.0, 1.0)

    # 7: valence
    valence = clamp(safe_float(features.get("valence"), 0.5), 0.0, 1.0)

    # 8: tempo (0..250 -> 0..1)
    raw_tempo = safe_float(features.get("tempo"), 120.0)
    tempo_norm = clamp(raw_tempo / 250.0, 0.0, 1.0)

    # 9: key (0..11 pitch class -> 0..1)
    raw_key = parse_key_to_int(features.get("key"))
    key_norm = clamp(max(0, raw_key) / 11.0, 0.0, 1.0)

    # 10: mode (Major=1.0, Minor=0.0)
    mode_norm = parse_mode_to_float(features.get("mode"))

    # 11: time_signature (meter / 7.0 -> 0..1)
    meter = parse_time_signature_to_meter(features.get("time_signature"))
    ts_norm = clamp(meter / 7.0, 0.0, 1.0)

    return [
        danceability,
        energy,
        loudness_norm,
        speechiness,
        acousticness,
        instrumentalness,
        liveness,
        valence,
        tempo_norm,
        key_norm,
        mode_norm,
        ts_norm,
    ]


# ---------------------------------------------------------------------------
# AudioFeatureService Class
# ---------------------------------------------------------------------------


class AudioFeatureService:
    """Extract, estimate, and normalize track audio features.

    Supports Spotify Web API fetching with OAuth tokens, 2-tier fallback
    (LLM estimation -> deterministic acoustic heuristic), and 12D vector
    normalization for pgvector storage.
    """

    def __init__(
        self,
        settings: Settings | None = None,
        llm: LLMClient | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        """Initialize AudioFeatureService."""
        self.settings = settings or Settings()
        self._llm = llm or build_background_client()
        self._http_client = http_client
        # Spotify API rate limiting state
        self._rate_limit_semaphore = asyncio.Semaphore(_SPOTIFY_MAX_CONCURRENCY)
        self._last_request_time: float = 0.0

    async def _throttle_spotify_api(self) -> None:
        """Throttle outgoing Spotify API calls to stay within rate limits.

        Uses a semaphore to cap concurrency and a time-based throttle to
        ensure the average request rate stays below ``_SPOTIFY_RATE_LIMIT_RPM``.
        """
        async with self._rate_limit_semaphore:
            min_interval = 60.0 / _SPOTIFY_RATE_LIMIT_RPM
            elapsed = time.monotonic() - self._last_request_time
            if elapsed < min_interval:
                await asyncio.sleep(min_interval - elapsed)
            self._last_request_time = time.monotonic()

    async def _ensure_http_client(self) -> httpx.AsyncClient:
        """Return a reusable httpx.AsyncClient."""
        if (
            self._http_client is None
            or getattr(self._http_client, "is_closed", False) is True
        ):
            self._http_client = httpx.AsyncClient(timeout=httpx.Timeout(10.0))
        return self._http_client

    @staticmethod
    def _clean_track_id(raw_id: str) -> str:
        """Clean Spotify track ID or URI to raw 22-char ID."""
        raw = raw_id.strip()
        if raw.startswith("spotify:track:"):
            return raw.split(":")[-1]
        if "/" in raw and "track/" in raw:
            return raw.split("track/")[-1].split("?")[0]
        return raw

    async def fetch_audio_features_spotify(
        self,
        spotify_token: str,
        track_ids: list[str],
    ) -> dict[str, dict[str, Any] | None]:
        """Fetch audio features from Spotify Web API in batches of up to 100 IDs.

        Args:
            spotify_token: Spotify OAuth Bearer token.
            track_ids: List of Spotify track IDs or URIs.

        Returns:
            Dictionary mapping cleaned track ID to audio features dict (or None if missing).
        """
        if not spotify_token or not track_ids:
            return {self._clean_track_id(tid): None for tid in track_ids}

        client = await self._ensure_http_client()
        cleaned_ids = [self._clean_track_id(tid) for tid in track_ids]
        results: dict[str, dict[str, Any] | None] = {tid: None for tid in cleaned_ids}

        # Batch in chunks of 100
        batch_size = 100
        for i in range(0, len(cleaned_ids), batch_size):
            if is_quota_blocked() > 0:
                raise SpotifyQuotaExceeded(
                    "Spotify Development Mode QUOTA_EXCEEDED breaker is active; "
                    "skipping audio-features fetch."
                )
            chunk = cleaned_ids[i : i + batch_size]
            await self._throttle_spotify_api()
            url = f"https://api.spotify.com/v1/audio-features?ids={','.join(chunk)}"
            headers = {"Authorization": f"Bearer {spotify_token}"}
            try:
                response = await spotify_request_async(
                    client, "GET", url, headers=headers
                )
                if response.status_code == 429 and is_quota_exceeded(response):
                    waited = mark_quota_blocked(parse_retry_after(response, 1))
                    logger.error(
                        "Spotify Developer Mode QUOTA_EXCEEDED on audio-features; "
                        "breaker set for %.0fs",
                        waited,
                    )
                    raise SpotifyQuotaExceeded(
                        "Spotify QUOTA_EXCEEDED on /audio-features"
                    )
                if response.status_code == 200:
                    data = response.json()
                    features_list = data.get("audio_features", [])
                    for tid, feat in zip(chunk, features_list, strict=False):
                        if feat and isinstance(feat, dict):
                            results[tid] = feat
                else:
                    logger.warning(
                        "Spotify audio features API error (status %d): %s",
                        response.status_code,
                        response.text,
                    )
                    if response.status_code == 429:
                        # Do not burn the remaining batches against a rate limit.
                        break
            except SpotifyQuotaExceeded:
                raise
            except Exception as exc:
                logger.warning("Failed to fetch Spotify audio features: %s", exc)

        return results

    async def estimate_audio_features_llm(
        self,
        track_name: str,
        artist_name: str,
    ) -> dict[str, Any] | None:
        """Tier 1 Fallback: Estimate 12 acoustic metrics using LLMClient.invoke().

        Args:
            track_name: Track title.
            artist_name: Artist name.

        Returns:
            Features dictionary or None on failure/parse error.
        """
        user_message = f"Track: {track_name} by {artist_name}"
        messages = [{"role": "user", "content": user_message}]

        try:
            raw_response = await self._llm.invoke(
                system_prompt=_SYSTEM_PROMPT,
                messages=messages,
                temperature=0.3,
            )
            if not raw_response:
                return None

            # Extract JSON from potential markdown codeblocks
            text_content = raw_response.strip()
            if "```json" in text_content:
                text_content = text_content.split("```json")[1].split("```")[0].strip()
            elif "```" in text_content:
                text_content = text_content.split("```")[1].split("```")[0].strip()

            parsed = json.loads(text_content)
            if not isinstance(parsed, dict):
                return None

            # Ensure required keys exist (or defaults)
            expected_keys = [
                "danceability",
                "energy",
                "loudness",
                "speechiness",
                "acousticness",
                "instrumentalness",
                "liveness",
                "valence",
                "tempo",
                "key",
                "mode",
                "time_signature",
            ]
            for key in expected_keys:
                if key not in parsed:
                    return None

            return parsed
        except Exception as exc:
            logger.warning("LLM audio feature estimation failed: %s", exc)
            return None

    def estimate_audio_features_heuristic(
        self,
        track_name: str,
        artist_name: str,
    ) -> dict[str, Any]:
        """Tier 2 Fallback: Deterministic acoustic heuristic based on SHA256 string hash.

        100% offline, guaranteed to return a valid audio features dictionary.

        Args:
            track_name: Track title.
            artist_name: Artist name.

        Returns:
            Dictionary with 12 acoustic metrics.
        """
        key_str = f"{artist_name.lower().strip()}:{track_name.lower().strip()}"
        hash_bytes = hashlib.sha256(key_str.encode("utf-8")).digest()

        return {
            "danceability": round(hash_bytes[0] / 255.0, 4),
            "energy": round(hash_bytes[1] / 255.0, 4),
            "loudness": round(-60.0 + (hash_bytes[2] / 255.0) * 55.0, 2),
            "speechiness": round((hash_bytes[3] / 255.0) * 0.5, 4),
            "acousticness": round(hash_bytes[4] / 255.0, 4),
            "instrumentalness": round(hash_bytes[5] / 255.0, 4),
            "liveness": round((hash_bytes[6] / 255.0) * 0.8, 4),
            "valence": round(hash_bytes[7] / 255.0, 4),
            "tempo": round(60.0 + (hash_bytes[8] / 255.0) * 120.0, 2),
            "key": int(hash_bytes[9] % 12),
            "mode": int(hash_bytes[10] % 2),
            "time_signature": 3 + int(hash_bytes[11] % 5),
        }

    async def extract_features(
        self,
        track_id: str | int,
        track_name: str,
        artist_name: str,
        spotify_token: str | None = None,
        spotify_uri: str | None = None,
    ) -> dict[str, Any]:
        """Hybrid audio feature extractor: Spotify Web API -> Tier 1 LLM -> Tier 2 Heuristic.

        Args:
            track_id: Track primary key or string identifier.
            track_name: Track title.
            artist_name: Artist name.
            spotify_token: Optional Spotify Bearer token.
            spotify_uri: Optional Spotify URI (e.g. spotify:track:4iV5W...).

        Returns:
            Extracted/estimated features dictionary.
        """
        # Tier 0: Try Spotify Web API if token is provided
        lookup_id = spotify_uri or str(track_id)
        if spotify_token and (
            lookup_id.startswith("spotify:track:")
            or len(self._clean_track_id(lookup_id)) == 22
        ):
            clean_id = self._clean_track_id(lookup_id)
            api_res = await self.fetch_audio_features_spotify(spotify_token, [clean_id])
            feat = api_res.get(clean_id)
            if feat:
                return feat

        # Tier 1: Try LLM estimation
        llm_feat = await self.estimate_audio_features_llm(track_name, artist_name)
        if llm_feat:
            return llm_feat

        # Tier 2: Deterministic Heuristic fallback
        return self.estimate_audio_features_heuristic(track_name, artist_name)

    def normalize_12d_vector(self, features: dict[str, Any]) -> list[float]:
        """Delegate instance call to module-level normalize_12d_vector function."""
        return normalize_12d_vector(features)

    async def enrich_track(
        self,
        track_id: int,
        track_name: str,
        artist_name: str,
        session: AsyncSession | Any,
        spotify_token: str | None = None,
        spotify_uri: str | None = None,
    ) -> dict[str, Any]:
        """Extract features, compute 12D normalized vector, and update TrackFeatures in DB."""
        features = await self.extract_features(
            track_id=track_id,
            track_name=track_name,
            artist_name=artist_name,
            spotify_token=spotify_token,
            spotify_uri=spotify_uri,
        )
        vec_12d = self.normalize_12d_vector(features)
        await update_track_audio_features(session, track_id, features, vec_12d)
        return {"features": features, "feature_vector": vec_12d}
