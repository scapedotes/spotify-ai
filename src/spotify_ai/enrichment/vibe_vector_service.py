"""VibeVectorService — LLM-generated semantic vibe embeddings (128-dim).

Generates a 128-dimensional embedding vector for a track by prompting an LLM
to describe the track's sonic and cultural vibe as a JSON array of floats.
Results are upserted into the ``semantic_vibe_vectors`` table.

Usage::

    svc = VibeVectorService(llm=LLMClient())
    await svc.enrich_track(42, "Bohemian Rhapsody", "Queen", session)

Automated enrichment is available via
:class:`spotify_ai.services.background_scheduler.BackgroundScheduler` (opt-in
via ``ENRICHMENT_SCHEDULER_ENABLED=true``).
"""

import json
import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.ai.client import LLMClient, build_background_client
from spotify_ai.config.settings import Settings

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_VIBE_DIM = 128

_SYSTEM_PROMPT = (
    f"You are a semantic vibe embedding model.  Given a track name and artist, "
    f"output a JSON array of {_VIBE_DIM} floats representing the track's sonic "
    f"and cultural vibe.  Consider musical genre, era, mood, and cultural "
    f"associations.  The array must have exactly {_VIBE_DIM} elements.  "
    f"Return ONLY the JSON array, no other text."
)

_UPSERT_SQL = text("""
    INSERT INTO semantic_vibe_vectors (track_id, semantic_vibe_vector)
    VALUES (:track_id, CAST(:vector AS vector(128)))
    ON CONFLICT (track_id) DO UPDATE
    SET semantic_vibe_vector = CAST(:vector AS vector(128)),
        vibe_generated_at = NOW()
""")


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


class VibeVectorService:
    """Generate and persist 128-dim vibe embeddings for tracks.

    Each call to :meth:`enrich_track` (or :meth:`enrich_track_with_lyrics`)
    invokes the LLM to produce a vibe vector, parses it, and upserts it into
    the ``semantic_vibe_vectors`` table inside the caller's session.
    """

    def __init__(
        self,
        settings: Settings | None = None,
        llm: LLMClient | None = None,
    ) -> None:
        """Initialize the vibe vector service.

        Args:
            settings: App settings (defaults to ``Settings()``).
            llm: Optional LLM client (defaults to ``LLMClient()``).
        """
        self.settings = settings or Settings()
        self._llm = llm or build_background_client()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def enrich_track(
        self,
        track_id: int,
        track_name: str,
        artist_name: str,
        session: AsyncSession,
    ) -> list[float] | None:
        """Generate a vibe vector for *track_name* by *artist_name* and upsert it.

        Args:
            track_id: The track's primary key.
            track_name: Track title.
            artist_name: Artist name.
            session: An active async SQLAlchemy session (caller manages commit).

        Returns:
            The generated vector (128 floats) or ``None`` on failure.
        """
        prompt_text = f"Track: {track_name} by {artist_name}"
        vector = await self._generate_vector(prompt_text)
        if vector is None:
            return None

        await self._upsert_vector(track_id, vector, session)
        logger.info(
            "Vibe vector generated for track %d (%s - %s)",
            track_id,
            artist_name,
            track_name,
        )
        return vector

    async def enrich_track_with_lyrics(
        self,
        track_id: int,
        track_name: str,
        artist_name: str,
        lyrics: str,
        session: AsyncSession,
    ) -> list[float] | None:
        """Generate a vibe vector including lyrics for richer embeddings.

        Args:
            track_id: The track's primary key.
            track_name: Track title.
            artist_name: Artist name.
            lyrics: Track lyrics text.
            session: An active async SQLAlchemy session.

        Returns:
            The generated vector (128 floats) or ``None`` on failure.
        """
        truncated = lyrics[:4000]
        prompt_text = f"Track: {track_name} by {artist_name}\n\nLyrics:\n{truncated}"
        vector = await self._generate_vector(prompt_text)
        if vector is None:
            return None

        await self._upsert_vector(track_id, vector, session)
        logger.info(
            "Vibe vector (with lyrics) generated for track %d (%s - %s)",
            track_id,
            artist_name,
            track_name,
        )
        return vector

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    async def _generate_vector(self, prompt_text: str) -> list[float] | None:
        """Call the LLM and parse the returned JSON array of 128 floats."""
        try:
            raw = await self._llm.invoke(
                system_prompt=_SYSTEM_PROMPT,
                messages=[{"role": "user", "content": prompt_text}],
                max_tokens=4096,
                temperature=0.0,
            )
        except Exception:
            logger.exception("LLM vibe vector generation failed")
            return None

        try:
            return _parse_vector(raw)
        except (json.JSONDecodeError, ValueError) as exc:
            logger.error("Failed to parse vibe vector: %s", exc)
            return None

    async def _upsert_vector(
        self,
        track_id: int,
        vector: list[float],
        session: AsyncSession,
    ) -> None:
        """Upsert the vector into ``semantic_vibe_vectors``."""
        vector_str = "[" + ",".join(str(v) for v in vector) + "]"
        await session.execute(
            _UPSERT_SQL,
            {"track_id": track_id, "vector": vector_str},
        )
        await session.commit()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _parse_vector(raw: str) -> list[float]:
    """Parse a JSON array of floats, validating length is exactly 128.

    Raises:
        json.JSONDecodeError: If *raw* is not valid JSON.
        ValueError: If the parsed array is not 128 elements long.
    """
    parsed: Any = json.loads(raw)
    if not isinstance(parsed, list):
        raise ValueError(f"Expected a JSON array, got {type(parsed).__name__}")
    if len(parsed) != _VIBE_DIM:
        raise ValueError(f"Expected {_VIBE_DIM}-dim vector, got {len(parsed)} dims")
    return [float(v) for v in parsed]
