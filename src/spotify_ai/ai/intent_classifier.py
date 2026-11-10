"""Intent classifier that maps user input to one of the known intents.

Uses a keyword-matching pass first, then falls back to an optional LLM
classification call when no keyword matches.
"""

import json
import logging
import re
from typing import Any

from spotify_ai.ai.handlers import Intent, IntentResult

logger = logging.getLogger(__name__)

# Keyword-to-intent mapping: (pattern, intent, param_key)
# Order matters — more specific patterns are checked first.
#
# S3's two tools come first, and that placement is the item: the existing rules
# are greedy over exactly these words ("playlist" is matched by
# ``AGENTIC_RECOMMEND``, "play next" by ``QUEUE_CURATE``), so a transport command
# or a write request that was checked later would be swallowed by a read-only
# intent and never reach the tool.  A phrase rule still wins over the LLM
# fallback, which is why these are deterministic rather than prompt-only.
_KEYWORD_RULES: list[tuple[re.Pattern, Intent, str]] = [
    (
        # "make me a playlist for the gym", "build a rainy-day mix",
        # "playlist named Sunday Slow" — a *write*, not a recommendation.
        re.compile(
            r"(?:\b(?:make|build|create|generate|put together|whip up)\b[^.?!]{0,60}?"
            r"\b(?:playlist|mix)\b)"
            r"|(?:\bplaylist\s+(?:named|called)\b)",
            re.IGNORECASE,
        ),
        Intent.CREATE_PLAYLIST,
        "question",
    ),
    (
        # A transport command, anchored at the sentence's start so a question
        # *about* playback ("why did pause not work") is not one.  "play" alone
        # cannot match "playlist" — the word boundary after ``play`` is what
        # keeps the two rules apart.
        re.compile(
            r"^\s*(?:please\s+|hey\s+|ok(?:ay)?\s+|could you\s+|can you\s+)*"
            r"(?:pause|resume|unpause|skip|next track|previous track|go back|"
            r"turn (?:it )?(?:up|down)|volume (?:up|down)|louder|quieter|"
            r"transfer(?: playback)?|queue(?:\s+(?:this|that|it))?|"
            r"stop(?: the music| playback)?|"
            r"play(?:\s+(?:it|this|that|some\s+music|my\s+music))?(?:\s+again)?)\b",
            re.IGNORECASE,
        ),
        Intent.PLAYBACK_CONTROL,
        "question",
    ),
    (
        re.compile(
            r"(?:my taste|taste profile|what do i like|what kind of music|why.*recommend|"
            r"recommendation reason|how has my taste|taste changed|taste drift|my listening personality|"
            r"my music personality|what.s my vibe)",
            re.IGNORECASE,
        ),
        Intent.TASTE,
        "question",
    ),
    (
        re.compile(
            r"(?:look up|search web|find online|what is|who is|weather|news about)",
            re.IGNORECASE,
        ),
        Intent.SEARCH_WEB,
        "query",
    ),
    (
        re.compile(
            r"(?:lyrics|words|verse|chorus|song text|what.*sing|lyric)", re.IGNORECASE
        ),
        Intent.SEARCH_LYRICS,
        "query",
    ),
    (
        re.compile(
            r"(?:remember that|save this|prefer|i love|i like|my favorite|favourite|i enjoy)",
            re.IGNORECASE,
        ),
        Intent.STORE_MEMORY,
        "content",
    ),
    (
        re.compile(
            r"(?:what do you (?:know|remember|have)|remember me|what have i|recall|remind me|what.*know about me)",
            re.IGNORECASE,
        ),
        Intent.RECALL_MEMORY,
        "question",
    ),
    (
        re.compile(
            r"(?:gap|unfinished|not finished|incomplete|half.*(?:listened|played|heard)|unplayed|neglected|one.hit|abandon)",
            re.IGNORECASE,
        ),
        Intent.GAP_ANALYSIS,
        "question",
    ),
    (
        re.compile(
            r"(?:discover|what.s new|find new music|explore|trending|new releases|upcoming|what.s trending)",
            re.IGNORECASE,
        ),
        Intent.DISCOVER,
        "question",
    ),
    (
        re.compile(
            r"(?:what to listen|next track|queue.*(?:for|up)|curate|sequence|listen.*next|play.*next|build.*queue|auto.*play)",
            re.IGNORECASE,
        ),
        Intent.QUEUE_CURATE,
        "question",
    ),
    (
        re.compile(
            r"(?:playlist|queue|dinner party|road trip|workout|party mix|chill vibes)",
            re.IGNORECASE,
        ),
        Intent.AGENTIC_RECOMMEND,
        "question",
    ),
    (
        re.compile(
            r"(?:recommend|suggest|similar|like|more songs.*like|what should i listen)",
            re.IGNORECASE,
        ),
        Intent.RECOMMEND,
        "track_name",
    ),
    (
        re.compile(
            r"(?:what.*(?:was|were).*(?:listening|playing|hearing)|nostalgia|back in|years ago|this date)",
            re.IGNORECASE,
        ),
        Intent.NOSTALGIA,
        "question",
    ),
    (
        re.compile(
            r"(?:find|search for|looking for|tell me about|tracks? by|songs? by|albums? by|music by)",
            re.IGNORECASE,
        ),
        Intent.SEARCH_ARTIST,
        "query",
    ),
    (
        re.compile(
            r"(?:stats|statistics|top artists|most played|how many|how much|hour|minute|trends?|genre|count|ranking)",
            re.IGNORECASE,
        ),
        Intent.QUERY_DB,
        "question",
    ),
    (
        re.compile(
            r"(?:what.*most|which.*year|listen.*time|day|week|month|listen time)",
            re.IGNORECASE,
        ),
        Intent.QUERY_DB,
        "question",
    ),
]

_CLASSIFIER_SYSTEM_PROMPT = """You are an intent classifier for a Spotify analytics assistant.

Intents:
- query_db: Questions about listening statistics, play counts, trends
- recommend: Requests for music recommendations
- search_artist: Looking up artists, albums, tracks in the database
- search_web: General web knowledge questions
- search_lyrics: Looking up song lyrics
- nostalgia: Looking back at past listening periods
- gap_analysis: Finding gaps in listening (unfinished albums, neglected artists)
- store_memory: Saving a preference or observation about the user
- recall_memory: Asking about previously saved user information
- agentic_recommend: Building curated playlists or queues based on a vibe/mood request
- discover: Asking about new music, what's trending, exploring new releases
- queue_curate: Curating a listening queue or what to play next based on mood/time/context
- playback_control: Controlling playback right now (play, pause, skip, queue a track, volume, transfer to a device)
- create_playlist: Writing a new playlist to Spotify ("make me a playlist for…", "playlist named …")
- unknown: General chat, greetings, anything that doesn't fit

Respond with JSON only:
{"intent": "intent_name", "confidence": 0.95, "params": {"key": "value"}}

Include relevant params extracted from the message."""


def _params_for(intent: Intent, text: str, param_key: str) -> dict[str, Any]:
    """The params a matched rule hands its handler.

    A plain keyword rule passes the sentence under one key (unchanged
    behaviour).  The two S3 tools need more: the transport handler wants an
    ``action`` it can act on, and the playlist handler wants the name and the
    vibe separately — both derived by the handler module that consumes them, so
    the classifier and the tool cannot disagree about what "pause" or
    "playlist named X" means.

    The imports are local on purpose: the classifier is imported by the router
    and by tests that have no business loading the Spotify client.
    """
    if intent is Intent.PLAYBACK_CONTROL:
        try:
            from spotify_ai.ai.handlers.playback_handler import action_from_text

            action = action_from_text(text)
        except Exception:  # noqa: BLE001 — classification must never raise
            action = None
        params: dict[str, Any] = {"question": text}
        if action:
            params["action"] = action
        return params
    if intent is Intent.CREATE_PLAYLIST:
        try:
            from spotify_ai.ai.handlers.playlist_handler import parse_request

            name, vibe = parse_request(text)
        except Exception:  # noqa: BLE001 — classification must never raise
            name, vibe = "", text
        return {"question": text, "name": name, "vibe": vibe}
    return {param_key: text}


class IntentClassifier:
    """Classify user input into one of the known intents.

    Uses a fast keyword-matching pass first, then falls back to an LLM
    classification call when keyword confidence is below threshold.
    """

    def __init__(self, llm: Any | None = None) -> None:
        """Initialise the classifier.

        Args:
            llm: Optional LLMClient instance for LLM-based classification
                fallback. When ``None``, only keyword matching is used.
        """
        self.llm = llm

    async def classify(self, text: str) -> IntentResult:
        """Classify the user's text and return an IntentResult.

        Args:
            text: The user's raw input message.

        Returns:
            An IntentResult with the classified intent, confidence score,
            and extracted parameters.
        """
        # Fast keyword pass
        for pattern, intent, param_key in _KEYWORD_RULES:
            if pattern.search(text):
                return IntentResult(
                    intent=intent,
                    confidence=0.7,
                    params=_params_for(intent, text, param_key),
                )

        # LLM fallback when available
        if self.llm is not None:
            return await self._classify_llm(text)

        # Default fallback
        return IntentResult(
            intent=Intent.UNKNOWN,
            confidence=0.3,
            params={"question": text},
        )

    async def _classify_llm(self, text: str) -> IntentResult:
        """Use the LLM to classify the intent."""
        try:
            response = await self.llm.invoke(
                _CLASSIFIER_SYSTEM_PROMPT,
                [{"role": "user", "content": text}],
                max_tokens=256,
            )
            data = json.loads(response)
            intent = Intent(data.get("intent", "unknown"))
            return IntentResult(
                intent=intent,
                confidence=float(data.get("confidence", 0.5)),
                params=data.get("params", {"question": text}),
            )
        except (json.JSONDecodeError, ValueError, KeyError) as exc:
            logger.warning("LLM classification failed: %s", exc)
            return IntentResult(
                intent=Intent.UNKNOWN,
                confidence=0.3,
                params={"question": text},
            )
