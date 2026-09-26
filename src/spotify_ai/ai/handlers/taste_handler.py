"""Handler for taste-model questions answered by the learning engine.

Answers "what do I like", "how has my taste changed", "what should I listen to
next" and "why did you recommend this" from the persisted taste profile rather
than from the model's imagination — the numbers come from ``taste_profiles`` and
``taste_snapshots``, and the LLM only phrases them.
"""

import asyncio
import json
from typing import Any

from spotify_ai.ai.client import LLMClient
from spotify_ai.ai.handlers import HandlerBase, HandlerResult, Intent

_PROFILE_KEYWORDS: tuple[str, ...] = (
    "my taste",
    "taste profile",
    "what do i like",
    "what kind of music",
    "my style",
    "my vibe",
    "music personality",
    "why do you recommend",
    "why this recommendation",
    "recommendation reason",
)
_DRIFT_KEYWORDS: tuple[str, ...] = (
    "how has my taste changed",
    "taste changed",
    "taste drift",
    "drift",
    "compared to last year",
    "evolved",
    "changed over",
)


class TasteHandler(HandlerBase):
    """Answer taste-model questions from the learning engine's stored output."""

    def __init__(self, llm: LLMClient) -> None:
        """Initialise the handler (no DB work until execute)."""
        super().__init__(llm)

    @staticmethod
    def matches(question: str) -> bool:
        """Return True when the question is about the taste model."""
        lowered = question.lower()
        return any(k in lowered for k in _PROFILE_KEYWORDS + _DRIFT_KEYWORDS)

    async def execute(self, params: dict[str, Any]) -> HandlerResult:
        """Build an answer from the stored profile and snapshots.

        Args:
            params: Must include ``question`` (str).

        Returns:
            A HandlerResult whose ``answer`` is grounded in the taste tables.
        """
        question = params.get("question", "")
        wants_drift = any(k in question.lower() for k in _DRIFT_KEYWORDS)

        facts = await asyncio.to_thread(self._collect_facts, wants_drift)

        if facts.get("status") != "ok":
            return HandlerResult(
                intent=Intent.TASTE,
                context={"question": question, "facts": facts},
                answer=(
                    "I don't have a taste profile yet. Ask me to analyse your "
                    "listening and I'll build one from your play history."
                ),
            )

        answer = await self.llm.invoke(
            "You are the user's personal music analyst. Using ONLY the JSON facts "
            "provided, answer their question in 2-4 short sentences, in their "
            "voice, naming concrete artists, genres and numbers. Never invent "
            "facts that are not in the JSON.",
            [
                {
                    "role": "user",
                    "content": f"Question: {question}\n\nJSON facts:\n"
                    f"{json.dumps(facts, default=str)[:4000]}",
                }
            ],
            max_tokens=1024,
        )

        return HandlerResult(
            intent=Intent.TASTE,
            context={"question": question, "facts": facts},
            answer=answer,
            tool_calls=[{"tool": "taste_engine", "action": "profile_lookup"}],
        )

    @staticmethod
    def _collect_facts(wants_drift: bool) -> dict[str, Any]:
        """Read the latest profile (and snapshots for drift questions)."""
        from spotify_ai.db.session import sync_session_factory
        from spotify_ai.services.taste_engine import TasteEngine

        with sync_session_factory() as db:
            profile = TasteEngine.latest_profile(db)
            if profile is None:
                return {"status": "empty"}
            facts: dict[str, Any] = {
                "status": "ok",
                "computed_at": profile.get("computed_at"),
                "confidence": profile.get("confidence"),
                "plays_in_window": profile.get("sample_plays"),
                "lookback_days": profile.get("lookback_days"),
                "top_artists": [
                    {"artist": a["artist"], "score": a["score"], "plays": a["plays"]}
                    for a in (profile.get("artist_affinity") or [])[:10]
                ],
                "top_genres": [
                    {"genre": g["genre"], "score": g["score"]}
                    for g in (profile.get("genre_affinity") or [])[:10]
                ],
                "mood_mix": profile.get("mood_mix"),
                "energy_preference": profile.get("energy_preference"),
                "valence_preference": profile.get("valence_preference"),
                "novelty_preference": profile.get("novelty_preference"),
                "diversity_score": profile.get("diversity_score"),
                "narrative": profile.get("narrative"),
            }
            if wants_drift:
                from spotify_ai.db.models import TasteSnapshot
                from sqlalchemy import select

                rows = (
                    db.execute(
                        select(TasteSnapshot)
                        .order_by(TasteSnapshot.period_start.desc())
                        .limit(6)
                    )
                    .scalars()
                    .all()
                )
                facts["periods"] = [
                    {
                        "period": f"{row.period_start}..{row.period_end}",
                        "plays": row.plays,
                        "hours": row.hours,
                        "top_artists": [
                            a.get("artist") for a in (row.top_artists or [])[:5]
                        ],
                        "top_genres": [
                            g.get("genre") for g in (row.top_genres or [])[:5]
                        ],
                        "drift_score": row.drift_score,
                        "narrative": row.narrative,
                    }
                    for row in rows
                ]
            return facts
