"""The lyrics pane's one service: read the cache, fetch-and-cache, translate (F-4).

Three answers, and the difference between them is the whole point of the cache:

* :meth:`LyricsPaneService.pane` — **a read, and only a read.**  It never calls
  the provider, so loading a track page cannot be turned into an outbound
  request per reader, and a provider that is down cannot make the page slow or
  fail.  A track with no cache row renders the *not-cached* state, which is
  where the fetch button lives.
* :meth:`LyricsPaneService.fetch` — the one call out.  It asks the provider and
  **writes the answer down whatever it is** — found, not found, rate-limited or
  errored — with the provider's name and the time.  That is F-4's *"cached in
  our own table"* and *"the cache records provider and fetched_at"* in one
  method.
* :meth:`LyricsPaneService.translate` — the LLM pass over the lyric's own lines,
  cached per (track, language, mode) so a second reader of the same translation
  spends nothing.

The HTTP client and the translator are injectable, and both are built lazily:
importing this module must not build an LLM client, and a translated pane must
not require one until someone asks for a translation.
"""

import logging
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.config.settings import Settings
from spotify_ai.db import lyrics_cache
from spotify_ai.lyrics.lrclib import LrclibClient, LrclibLookup, LyricPayload
from spotify_ai.lyrics.pane import (
    LyricsPane,
    build_pane,
    normalize_mode,
)
from spotify_ai.lyrics.translate import LyricsTranslator, TranslationFailed

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class TranslationOutcome:
    """What a translation press produced, in the pane's own vocabulary."""

    ok: bool
    lang: str
    line_count: int = 0
    provider: str | None = None
    reason: str | None = None


class LyricsPaneService:
    """The pane's cache reads, its one fetch, and its translation pass."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        client: LrclibClient | None = None,
        translator: LyricsTranslator | None = None,
    ) -> None:
        self.settings = settings or Settings()
        self.client = client or LrclibClient(settings=self.settings)
        self._translator = translator

    @property
    def translator(self) -> LyricsTranslator:
        """The translator, built on first use (it needs an LLM client)."""
        if self._translator is None:
            self._translator = LyricsTranslator(settings=self.settings)
        return self._translator

    # ── Reads ─────────────────────────────────────────────────────────────

    async def pane(
        self,
        session: AsyncSession,
        track_id: int,
        mode: str | None = None,
        lang: str | None = None,
    ) -> LyricsPane:
        """The pane for one track from the cache alone — never the network.

        ``lang`` selects a stored translation; there is no path from here that
        asks the LLM for one, so reading the pane is free of side effects.
        """
        requested = normalize_mode(mode)
        record = await lyrics_cache.read_lyrics(session, track_id)
        translation = (
            await lyrics_cache.read_translation(session, track_id, lang)
            if lang and record is not None
            else None
        )
        return build_pane(track_id, requested, record, translation)

    # ── The one call out ──────────────────────────────────────────────────

    async def fetch(
        self,
        session: AsyncSession,
        track_id: int,
        lookup: LrclibLookup,
        *,
        mode: str | None = None,
        lang: str | None = None,
    ) -> tuple[LyricPayload, LyricsPane]:
        """Ask the provider once, cache the answer, and return the new pane.

        The payload comes back beside the pane because it carries what the
        *response* was — how long a ``Retry-After`` made us wait, which endpoint
        answered — which the pane renders from the cache row instead.
        """
        payload = await self.client.fetch(lookup)
        await lyrics_cache.write_lyrics(session, track_id, payload)
        logger.info(
            "Lyrics fetch for track %d: %s via %s (%s)",
            track_id,
            payload.status,
            payload.provider,
            payload.match_kind,
        )
        pane = await self.pane(session, track_id, mode, lang)
        return payload, pane

    async def close(self) -> None:
        """Close the provider client if this service owns one."""
        close = getattr(self.client, "aclose", None)
        if close is not None:
            await close()

    # ── Translation ───────────────────────────────────────────────────────

    async def translate(
        self,
        session: AsyncSession,
        track_id: int,
        lang: str,
        mode: str | None = None,
    ) -> TranslationOutcome:
        """Translate the lyric the pane is showing, and cache it.

        The lines translated are the ones **the pane currently shows** — the
        timed lines in synced mode, the plain lines when it degraded — so the
        stored translation aligns with what a reader of that mode sees.  A
        failure (:class:`TranslationFailed`) is returned as an outcome with its
        reason, never raised at the route: a translation is an extra, and its
        absence must not cost a reader the lyric they already have.
        """
        requested = normalize_mode(mode)
        pane = await self.pane(session, track_id, requested)
        if pane.empty:
            return TranslationOutcome(
                ok=False,
                lang=lang,
                reason=(
                    "There is nothing to translate yet: fetch the lyric first "
                    "or pick another track."
                ),
            )
        try:
            result = await self.translator.translate(
                [line.text for line in pane.lines], lang
            )
        except TranslationFailed as exc:
            return TranslationOutcome(ok=False, lang=lang, reason=exc.reason)
        await lyrics_cache.write_translation(
            session,
            track_id,
            result.lang,
            result.lines,
            result.provider,
            mode=pane.mode,
        )
        return TranslationOutcome(
            ok=True,
            lang=result.lang,
            line_count=result.line_count,
            provider=result.provider,
        )


#: The pane service the routes use unless one is injected (tests do).
_DEFAULT_SERVICE: LyricsPaneService | None = None


def default_pane_service() -> LyricsPaneService:
    """The process-wide pane service — one provider client, one LLM client.

    A singleton because both of its clients are worth reusing: the provider
    client's spacing is only a real throttle if the calls share it, and building
    an LLM client per request would reconnect the rail on every click.
    """
    global _DEFAULT_SERVICE
    if _DEFAULT_SERVICE is None:
        _DEFAULT_SERVICE = LyricsPaneService()
    return _DEFAULT_SERVICE


def reset_default_pane_service() -> None:
    """Forget the singleton (its tests build their own, and so does a reload)."""
    global _DEFAULT_SERVICE
    _DEFAULT_SERVICE = None
