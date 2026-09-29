"""The lyrics pane (roadmap **F-4**) — synced/plain, translated, cached.

One provider, LRCLIB, and it is genuinely key-less: no account, no token, no
`lyrics_api_key` in the settings.  What its terms do require is in
:mod:`spotify_ai.lyrics.lrclib` — a descriptive ``User-Agent`` and honouring
``Retry-After`` on a 429 — and both are asserted by tests, because a
single-owner app that ignores them gets throttled into uselessness.

Layout::

    lyrics.lrclib     the provider client: one lookup in, one LyricPayload out
    lyrics.pane       the render model: records -> lines, and the two degradations
    lyrics.translate  the LLM translation pass over the pane's own lines
    lyrics.service    read the cache, fetch-and-cache, translate-and-cache

The cache is *ours*: ``lyrics.track_lyrics`` records the provider, the answer
and ``fetched_at`` for every lookup, so the pane renders a stored fact instead
of calling out on page load.  This module set replaces the Genius scraper that
used to live in :mod:`spotify_ai.enrichment.lyrics_service`.
"""

from spotify_ai.lyrics.lrclib import (
    PROVIDER_NAME,
    LrclibClient,
    LrclibLookup,
    LyricPayload,
    parse_retry_after,
)
from spotify_ai.lyrics.pane import (
    EMPTY_INSTRUMENTAL_REASON,
    EMPTY_INSTRUMENTAL_TITLE,
    EMPTY_NOT_CACHED_REASON,
    EMPTY_NOT_CACHED_TITLE,
    EMPTY_NOT_FOUND_REASON,
    EMPTY_NOT_FOUND_TITLE,
    EMPTY_RATE_LIMITED_TITLE,
    MODES,
    LyricsLine,
    LyricsMode,
    LyricsPane,
    LyricsRecord,
    TranslationRecord,
    build_pane,
    normalize_mode,
    parse_synced,
    plain_lines,
)
from spotify_ai.lyrics.service import (
    LyricsPaneService,
    TranslationOutcome,
    default_pane_service,
)
from spotify_ai.lyrics.translate import LyricsTranslator, TranslationFailed

__all__ = [
    "EMPTY_INSTRUMENTAL_REASON",
    "EMPTY_INSTRUMENTAL_TITLE",
    "EMPTY_NOT_CACHED_REASON",
    "EMPTY_NOT_CACHED_TITLE",
    "EMPTY_NOT_FOUND_REASON",
    "EMPTY_NOT_FOUND_TITLE",
    "EMPTY_RATE_LIMITED_TITLE",
    "MODES",
    "PROVIDER_NAME",
    "LrclibClient",
    "LrclibLookup",
    "LyricPayload",
    "LyricsLine",
    "LyricsMode",
    "LyricsPane",
    "LyricsPaneService",
    "LyricsRecord",
    "LyricsTranslator",
    "TranslationFailed",
    "TranslationOutcome",
    "TranslationRecord",
    "build_pane",
    "default_pane_service",
    "normalize_mode",
    "parse_retry_after",
    "parse_synced",
    "plain_lines",
]
