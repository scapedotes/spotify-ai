# Sub-Project 5: Multi-Agent Recommendations — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Two AI agents debate a playlist queue. Agent 1 suggests tracks via pgvector mood matching; Agent 2 critiques each track against skip history, energy mismatch, and recency rules. Produces a curated, skip-resistant playlist.

**Architecture:** A new `AgenticRecommender` handler runs two staged LLM calls (Agent 1 suggests → Agent 2 critiques → merge). A new `Intent.AGENTIC_RECOMMEND` intent routes to it. The existing HybridRecommender is reused for pgvector similarity search. Agent 2 uses `async_session_factory` for skip-ratio and play-history queries. Handler plugged into `_INTENT_TO_HANDLER` in Router; keyword rule added to IntentClassifier.

**Tech Stack:** Python 3.14, SQLAlchemy async, pgvector, LLMClient, uv, pytest

## Global Constraints

- Python 3.14 native lazy annotations (no `from __future__ import annotations`)
- No `# type: ignore` or `# ty: ignore` comments
- Use `uv run` for commands
- Use `uv run pytest -v --tb=short` for tests
- Tests follow existing patterns: `asyncio.run()` with MagicMock/AsyncMock
- All imports top-level (no TYPE_CHECKING/local first-party imports)
- Use `async_session_factory` from `spotify_ai.db.session` for DB operations
- LLMClient from `spotify_ai.ai.client` for all LLM calls
- HandlerBase from `spotify_ai.ai.handlers`
- Intent enum already exists in `spotify_ai.ai.handlers`

---
### Task 1: Add AgenticRecommender handler

**Files:**
- Create: `src/spotify_ai/ai/handlers/agentic_recommender.py`
- Test: `tests/test_agentic_recommender.py`

**Interfaces:**
- Consumes: `LLMClient`, `HandlerBase`, `HandlerResult`, `Intent` from `spotify_ai.ai.handlers`; `async_session_factory` from `spotify_ai.db.session`
- Produces: `AgenticRecommender` class with `execute(params) -> HandlerResult`

**Design:**
- Agent 1 receives the user's request (e.g. "build a 2-hour dinner party queue") and returns a JSON array of desired moods, genres, energy ranges, and a target track count (e.g. `{"moods": ["chill", "jazz"], "target_count": 15}`)
- Agent 1 then selects tracks: for each mood/genre, query pgvector for similar tracks to a reference, building a candidate pool
- Actually, for simplicity: Agent 1 gets a system prompt instructing it to output a JSON list of candidate track URIs/track names from what it knows. Since the LLM doesn't have direct DB access, the handler itself handles the pgvector queries based on the moods Agent 1 identifies.
- Better approach: Agent 1 identifies the desired moods/energy/genre profile. The handler then queries pgvector using the HybridRecommender's `_find_similar` approach, selecting tracks that match the mood profile (energy, valence, acousticness ranges). Agent 2 gets the candidate tracks with their metadata, skip ratios, and play counts, and returns a ranked/filtered list.
- Simpler approach matching the spec: The handler manages the full flow:
  1. Agent 1 (proposer): Given a natural-language request, returns a list of track suggestions (track names) and a mood/theme description
  2. Handler resolves each suggested track name to a URI via `_resolve_track()`, fetches its audio features
  3. Skip ratio query: `SELECT reason_end = 'fwdbtn' count / total plays per track`
  4. Last 50 played query: `SELECT DISTINCT track_id FROM listening_history ORDER BY played_at DESC LIMIT 50`
  5. Agent 2 (critic): Given the proposals with skip data, energy, and recency, returns a filtered and ranked list

**Simplest viable approach (YAGNI):**
- Agent 1 (proposer): Extract mood/genre/energy from the request. The LLM returns a JSON description of the desired vibe.
- Handler: Use the existing `HybridRecommender._find_similar()` with a seed track that matches the vibe, or query tracks by genre/energy range. Since we don't have genre metadata in tracks, we use mood matching via audio features: query tracks with energy/valence/acousticness in the specified ranges.
- Agent 2 (critic): Each candidate track's metadata + skip_ratio + is_in_last_50 flag is presented to the LLM. The LLM returns a curated subset.

**Simplest implementable version:**
- AgenticRecommender.execute(params) runs 2 sequential LLM calls within the handler:
  1. Agent 1 (proposer): "You're a music curator. Given a request like 'dinner party playlist', suggest 10-15 track descriptions (artist + song name) that match. Return JSON array of objects with track_name, artist_name, reason."
     - But the LLM doesn't have access to the actual tracks DB... This would be hallucinated.
   
   Actually, the correct approach based on the spec:
   1. Agent 1 identifies the mood/vibe/genre profile from the user's request
   2. Handler queries the DB for tracks matching that profile using audio features
   3. Agent 2 critiques each real DB track against skip history and recency
   4. Handler returns the curated list

Let me write it as:

1. Agent 1 (proposer - "mood interpreter"): Given user request, determines target energy range, valence range, acousticness range, and target count
2. Handler queries tracks matching those feature ranges from the DB (with skip_ratio and play history)
3. Agent 2 (critic): Given the candidate tracks with metadata, audio features, skip ratios, and "in last 50 played" flag, returns a ranked subset with rationales

This avoids hallucination and uses real DB data.

- [ ] **Step 1: Write the failing test**

```python
"""Tests for AgenticRecommender — multi-agent playlist curation."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from spotify_ai.ai.handlers import HandlerResult, Intent
from spotify_ai.ai.handlers.agentic_recommender import AgenticRecommender


class TestAgenticRecommender:
    """Verify AgenticRecommender runs two-stage agent debate."""

    def test_execute_returns_handler_result(self):
        handler = AgenticRecommender(llm=MagicMock())

        # Mock Agent 1 to return a mood profile
        handler._run_proposer = AsyncMock(
            return_value={"energy_range": [0.2, 0.6], "valence_range": [0.3, 0.8],
                          "acousticness_range": [0.3, 1.0], "target_count": 10}
        )
        # Mock DB query for candidate tracks
        handler._fetch_candidates = AsyncMock(
            return_value=[
                {"track_name": "Track A", "artist_name": "Artist A",
                 "energy": 0.4, "valence": 0.6, "acousticness": 0.7,
                 "skip_ratio": 0.1, "play_count": 5, "in_last_50": False,
                 "spotify_uri": "spotify:track:a"},
                {"track_name": "Track B", "artist_name": "Artist B",
                 "energy": 0.3, "valence": 0.5, "acousticness": 0.8,
                 "skip_ratio": 0.4, "play_count": 3, "in_last_50": True,
                 "spotify_uri": "spotify:track:b"},
            ]
        )
        # Mock Agent 2 to approve subset
        handler._run_critic = AsyncMock(
            return_value=[
                {"track_name": "Track A", "artist_name": "Artist A",
                 "reason": "Perfect dinner party vibe with low skip rate"}
            ]
        )

        async def run():
            result = await handler.execute({"question": "build a 2-hour dinner party playlist"})
            assert isinstance(result, HandlerResult)
            assert result.intent == Intent.AGENTIC_RECOMMEND
            assert "playlist" in result.context
            assert len(result.context["playlist"]) == 1

        import asyncio
        asyncio.run(run())

    def test_return_empty_playlist_on_no_candidates(self):
        handler = AgenticRecommender(llm=MagicMock())
        handler._run_proposer = AsyncMock(
            return_value={"energy_range": [0.0, 1.0], "valence_range": [0.0, 1.0],
                          "acousticness_range": [0.0, 1.0], "target_count": 5}
        )
        handler._fetch_candidates = AsyncMock(return_value=[])

        async def run():
            result = await handler.execute({"question": "playlist"})
            assert result.intent == Intent.AGENTIC_RECOMMEND
            assert len(result.context["playlist"]) == 0
            assert "message" in result.context

        import asyncio
        asyncio.run(run())

    def test_passes_question_as_session_id_default(self):
        """When no session_id in params, handler should still work."""
        handler = AgenticRecommender(llm=MagicMock())
        handler._run_proposer = AsyncMock(
            return_value={"energy_range": [0.0, 0.5], "valence_range": [0.0, 0.5],
                          "acousticness_range": [0.0, 0.5], "target_count": 3}
        )
        handler._fetch_candidates = AsyncMock(return_value=[])
        handler._run_critic = AsyncMock(return_value=[])

        async def run():
            result = await handler.execute({"question": "chill vibes"})
            assert result.intent == Intent.AGENTIC_RECOMMEND

        import asyncio
        asyncio.run(run())
```

- [ ] **Step 2: Run test to verify it fails**

```bash
cd /home/ubuntu/spotify-ai && uv run pytest -v --tb=short tests/test_agentic_recommender.py
```

Expected: FAIL with ModuleNotFoundError

- [ ] **Step 3: Write minimal implementation**

<creation>src/spotify_ai/ai/handlers/agentic_recommender.py</creation>

```python
"""Handler for multi-agent playlist curation.

Two LLM agents debate a queue:
  1. Agent 1 (proposer) interprets the user's request into a mood/energy profile.
  2. Handler queries the database for tracks matching that profile.
  3. Agent 2 (critic) reviews each candidate against skip history and recency.
"""

import json
import logging
from typing import Any

from sqlalchemy import text

from spotify_ai.ai.client import LLMClient
from spotify_ai.ai.handlers import HandlerBase, HandlerResult, Intent
from spotify_ai.db.session import async_session_factory

logger = logging.getLogger(__name__)

_PROPOSER_SYSTEM_PROMPT = """You are a music mood interpreter. Given a user's request for a playlist or set of tracks, determine the ideal audio feature profile.

Respond with JSON only:
{
  "energy_range": [min, max],
  "valence_range": [min, max],
  "acousticness_range": [min, max],
  "target_count": <integer>,
  "vibe_description": "<short description of the mood>"
}

Feature ranges are 0.0 to 1.0. Default to broad ranges [0.0, 1.0] if uncertain but try to narrow based on the request.
For example:
- "chill dinner party" → low energy, medium valence, higher acousticness
- "workout pump-up" → high energy, high valence, low acousticness
- "late night study" → low energy, medium-low valence, high acousticness
- "road trip" → medium-high energy, high valence, medium acousticness"""

_CRITIC_SYSTEM_PROMPT = """You are a playlist curator critiquing candidate tracks. Review each track's metadata, skip ratio, and recency.

Return a JSON array of the tracks that should be included in the final playlist, with a one-sentence rationale for each. Sort by playlist order (best first).

Rules:
- Remove tracks with skip_ratio > 0.3 (users often skip these)
- Remove tracks already in the user's last 50 plays (too recent)
- Favor tracks with higher valence for upbeat moods, higher acousticness for chill moods
- Keep the playlist diverse — avoid the same artist appearing more than twice
- Aim for the target count but prefer quality over quantity

Response format:
[
  {"track_name": "...", "artist_name": "...", "reason": "...", "playlist_position": 1},
  ...
]"""


class AgenticRecommender(HandlerBase):
    """Multi-agent playlist curator.

    Uses two LLM agents — a proposer and a critic — to build curated,
    skip-resistant playlists from the user's natural-language request.
    """

    def __init__(self, llm: LLMClient) -> None:
        super().__init__(llm)

    async def execute(self, params: dict[str, Any]) -> HandlerResult:
        """Build a curated playlist based on a natural-language request.

        Args:
            params: Must include ``question`` (str) — the user's playlist
                request. May include ``session_id`` (str).

        Returns:
            A HandlerResult with a ``playlist`` key containing the curated
            list and a ``vibe`` key with the interpreted mood description.
        """
        question = params.get("question", "")
        if not question:
            return HandlerResult(
                intent=Intent.AGENTIC_RECOMMEND,
                context={"playlist": [], "message": "No request provided."},
            )

        # Step 1: Agent 1 — interpret mood
        profile = await self._run_proposer(question)
        target_count = profile.get("target_count", 10)

        # Step 2: Query candidate tracks from DB
        candidates = await self._fetch_candidates(profile)

        if not candidates:
            return HandlerResult(
                intent=Intent.AGENTIC_RECOMMEND,
                context={
                    "playlist": [],
                    "vibe": profile.get("vibe_description", ""),
                    "message": "No matching tracks found in your library.",
                },
            )

        # Step 3: Agent 2 — critique and curate
        playlist = await self._run_critic(candidates, target_count)

        return HandlerResult(
            intent=Intent.AGENTIC_RECOMMEND,
            context={
                "playlist": playlist,
                "vibe": profile.get("vibe_description", ""),
                "total_candidates": len(candidates),
            },
        )

    async def _run_proposer(self, question: str) -> dict[str, Any]:
        """Agent 1: Interpret the user's request into a mood profile.

        Args:
            question: The user's natural-language playlist request.

        Returns:
            A dict with energy_range, valence_range, acousticness_range,
            target_count, and vibe_description.
        """
        try:
            response = await self.llm.invoke(
                _PROPOSER_SYSTEM_PROMPT,
                [{"role": "user", "content": question}],
                max_tokens=512,
            )
            profile = json.loads(response)
            # Ensure all required keys exist with defaults
            return {
                "energy_range": profile.get("energy_range", [0.0, 1.0]),
                "valence_range": profile.get("valence_range", [0.0, 1.0]),
                "acousticness_range": profile.get("acousticness_range", [0.0, 1.0]),
                "target_count": int(profile.get("target_count", 10)),
                "vibe_description": profile.get("vibe_description", ""),
            }
        except (json.JSONDecodeError, ValueError, TypeError) as exc:
            logger.warning("Proposer LLM failed to return valid profile: %s", exc)
            return {
                "energy_range": [0.0, 1.0],
                "valence_range": [0.0, 1.0],
                "acousticness_range": [0.0, 1.0],
                "target_count": 10,
                "vibe_description": "",
            }

    async def _fetch_candidates(self, profile: dict[str, Any]) -> list[dict[str, Any]]:
        """Query the database for tracks matching the mood profile.

        Args:
            profile: Dict with energy_range, valence_range, acousticness_range.

        Returns:
            A list of candidate track dicts with metadata, features, skip
            ratios, and recency flags.
        """
        energy_min, energy_max = profile.get("energy_range", [0.0, 1.0])
        valence_min, valence_max = profile.get("valence_range", [0.0, 1.0])
        acoustic_min, acoustic_max = profile.get("acousticness_range", [0.0, 1.0])

        sql = """
            WITH last_50 AS (
                SELECT DISTINCT lh.track_id
                FROM listening_history lh
                ORDER BY lh.played_at DESC
                LIMIT 50
            )
            SELECT
                t.spotify_uri,
                t.name                              AS track_name,
                a.name                              AS artist_name,
                tf.energy,
                tf.valence,
                tf.acousticness,
                tf.danceability,
                tf.tempo,
                COALESCE(skip_stats.skip_ratio, 0.0) AS skip_ratio,
                COALESCE(skip_stats.play_count, 0)   AS play_count,
                CASE WHEN l50.track_id IS NOT NULL THEN true ELSE false END AS in_last_50
            FROM tracks t
            JOIN artists a ON a.id = t.artist_id
            JOIN track_features tf ON tf.track_id = t.id
            LEFT JOIN (
                SELECT
                    lh.track_id,
                    COUNT(*)                                                AS play_count,
                    COUNT(*) FILTER (WHERE lh.reason_end = 'fwdbtn')::FLOAT
                        / NULLIF(COUNT(*), 0)                               AS skip_ratio
                FROM listening_history lh
                GROUP BY lh.track_id
            ) skip_stats ON skip_stats.track_id = t.id
            LEFT JOIN last_50 l50 ON l50.track_id = t.id
            WHERE tf.energy BETWEEN :energy_min AND :energy_max
              AND tf.valence BETWEEN :valence_min AND :valence_max
              AND tf.acousticness BETWEEN :acoustic_min AND :acoustic_max
            ORDER BY RANDOM()
            LIMIT :limit
        """

        async with async_session_factory() as session:
            result = await session.execute(
                text(sql),
                {
                    "energy_min": energy_min,
                    "energy_max": energy_max,
                    "valence_min": valence_min,
                    "valence_max": valence_max,
                    "acoustic_min": acoustic_min,
                    "acoustic_max": acoustic_max,
                    "limit": 30,
                },
            )
            columns = list(result.keys())
            return [dict(zip(columns, row)) for row in result.fetchall()]

    async def _run_critic(
        self,
        candidates: list[dict[str, Any]],
        target_count: int,
    ) -> list[dict[str, Any]]:
        """Agent 2: Critique and curate the candidate tracks.

        Args:
            candidates: List of candidate track dicts.
            target_count: Target number of tracks for the playlist.

        Returns:
            A curated list of track dicts with reasons.
        """
        if not candidates:
            return []

        # Compact candidate data for the LLM
        candidate_summary = [
            {
                "track_name": c["track_name"],
                "artist_name": c["artist_name"],
                "energy": round(c.get("energy", 0.5), 2),
                "valence": round(c.get("valence", 0.5), 2),
                "acousticness": round(c.get("acousticness", 0.5), 2),
                "skip_ratio": round(c.get("skip_ratio", 0.0), 2),
                "play_count": c.get("play_count", 0),
                "in_last_50": c.get("in_last_50", False),
            }
            for c in candidates
        ]

        prompt = (
            f"Target playlist size: {target_count} tracks.\n\n"
            f"Candidate tracks:\n{json.dumps(candidate_summary, indent=2)}\n\n"
            f"Select and rank the best tracks for this playlist. "
            f"Return a JSON array of selected tracks with your rationale."
        )

        try:
            response = await self.llm.invoke(
                _CRITIC_SYSTEM_PROMPT,
                [{"role": "user", "content": prompt}],
                max_tokens=4096,
            )
            playlist = json.loads(response)
            if isinstance(playlist, list):
                return playlist
            return []
        except (json.JSONDecodeError, ValueError, TypeError) as exc:
            logger.warning("Critic LLM failed to return valid playlist: %s", exc)
            # Fallback: return top candidates sorted by skip_ratio ascending
            sorted_candidates = sorted(
                candidates, key=lambda c: c.get("skip_ratio", 0.0)
            )
            return [
                {
                    "track_name": c["track_name"],
                    "artist_name": c["artist_name"],
                    "reason": f"Low skip rate ({c.get('skip_ratio', 0.0):.0%})",
                }
                for c in sorted_candidates[:target_count]
            ]
```

- [ ] **Step 4: Run test to verify it passes**

```bash
cd /home/ubuntu/spotify-ai && uv run pytest -v --tb=short tests/test_agentic_recommender.py
```

Expected: 3 PASS

- [ ] **Step 5: Commit**

```bash
cd /home/ubuntu/spotify-ai && git add src/spotify_ai/ai/handlers/agentic_recommender.py tests/test_agentic_recommender.py && git commit -m "feat: add AgenticRecommender handler with two-agent debate flow"
```

---
### Task 2: Add AGENTIC_RECOMMEND intent and wire into Router

**Files:**
- Modify: `src/spotify_ai/ai/handlers/__init__.py` — add Intent.AGENTIC_RECOMMEND
- Modify: `src/spotify_ai/ai/router.py` — import AgenticRecommender, add to _INTENT_TO_HANDLER
- Modify: `src/spotify_ai/ai/intent_classifier.py` — add keyword rule for playlist/dinner party/queue requests
- Test: `tests/test_handlers.py` — add test for AgenticRecommender routing
- Test: `tests/test_router.py` — verify routing works

**Interfaces:**
- Consumes: Existing `Intent` enum, `_INTENT_TO_HANDLER`, `_KEYWORD_RULES`
- Produces: Router dispatches `Intent.AGENTIC_RECOMMEND` to `AgenticRecommender`

- [ ] **Step 1: Add AGENTIC_RECOMMEND to Intent enum**

Add to `src/spotify_ai/ai/handlers/__init__.py`:
```python
AGENTIC_RECOMMEND = "agentic_recommend"
```

In the Intent class, after `UNKNOWN = "unknown"`:
```python
AGENTIC_RECOMMEND = "agentic_recommend"
```

- [ ] **Step 2: Wire into Router**

In `src/spotify_ai/ai/router.py`:
- Add import: `from spotify_ai.ai.handlers.agentic_recommender import AgenticRecommender`
- Add to `_INTENT_TO_HANDLER`: `Intent.AGENTIC_RECOMMEND: AgenticRecommender,`

- [ ] **Step 3: Add keyword rule to IntentClassifier**

In `src/spotify_ai/ai/intent_classifier.py`, add before the `RECOMMEND` rule (more specific patterns first):
```python
(
    re.compile(
        r"(?:playlist|queue|dinner party|road trip|workout|party mix|chill vibes|curat)",
        re.IGNORECASE,
    ),
    Intent.AGENTIC_RECOMMEND,
    "question",
),
```

This is deliberately broad — playlist/curation/set-building phrases map to AGENTIC_RECOMMEND. The existing RECOMMEND rule (for single-track suggestions like "recommend songs like...") remains for individual recommendations via RecommendHandler.

- [ ] **Step 4: Write failing test for routing**

Add to `tests/test_handlers.py`:
```python
class TestAgenticRecommenderRouting:
    """Verify AgenticRecommender is reachable via the Router."""

    def test_router_dispatches_agentic_recommend(self):
        from spotify_ai.ai.router import Router, _INTENT_TO_HANDLER
        from spotify_ai.ai.handlers.agentic_recommender import AgenticRecommender

        assert Intent.AGENTIC_RECOMMEND in _INTENT_TO_HANDLER
        assert _INTENT_TO_HANDLER[Intent.AGENTIC_RECOMMEND] is AgenticRecommender

    def test_intent_classifier_matches_playlist_keywords(self):
        from spotify_ai.ai.intent_classifier import IntentClassifier
        from spotify_ai.ai.handlers import Intent

        classifier = IntentClassifier()
        result = classifier.classify("Build a dinner party playlist")
        assert result.intent == Intent.AGENTIC_RECOMMEND
```

- [ ] **Step 5: Run tests**

```bash
cd /home/ubuntu/spotify-ai && uv run pytest -v --tb=short tests/test_handlers.py -k "Agentic"
```

Expected: PASS (2 tests)

- [ ] **Step 6: Run full handler and router tests**

```bash
cd /home/ubuntu/spotify-ai && uv run pytest -v --tb=short tests/test_handlers.py tests/test_router.py
```

Expected: All PASS

- [ ] **Step 7: Commit**

```bash
cd /home/ubuntu/spotify-ai && git add src/spotify_ai/ai/handlers/__init__.py src/spotify_ai/ai/router.py src/spotify_ai/ai/intent_classifier.py tests/test_handlers.py && git commit -m "feat: add AGENTIC_RECOMMEND intent and wire AgenticRecommender into Router"
```

---
### Task 3: Final verification — full test suite and CI

- [ ] **Step 1: Run full test suite**

```bash
cd /home/ubuntu/spotify-ai && uv run pytest -v --tb=short
```

Expected: All tests PASS (existing 114 + new ~8 = ~122)

- [ ] **Step 2: Run ruff checks**

```bash
cd /home/ubuntu/spotify-ai && uv run ruff format --check . && uv run ruff check .
```

Expected: No formatting or linting issues

- [ ] **Step 3: Verify git log**

```bash
cd /home/ubuntu/spotify-ai && git log --oneline -5
```

Confirm: 2 commits present with correct messages.
