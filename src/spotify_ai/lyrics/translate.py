"""The pane's translation pass (roadmap F-4): the LLM, over the pane's own lines.

Translation is deliberately **not** a provider feature here — LRCLIB serves
lyrics, not translations — so the pane translates the text it already has, line
by line, and caches the result under the same track (``lyrics.
track_lyrics_translations``) with the model that produced it.

Line-for-line is the whole contract: a translation with a different number of
lines than the lyric cannot be aligned to the music (or to the synced
timestamps), so a mismatch is a *failure* — :class:`TranslationFailed`, carrying
both counts — and the pane then says so instead of showing misaligned text.  The
same rule is applied again on the way out in
:func:`spotify_ai.lyrics.pane.build_pane`, so a stored translation that has
drifted from its lyric is refused there too.
"""

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass

from spotify_ai.ai.client import LLMClient, build_background_client
from spotify_ai.config.settings import Settings

logger = logging.getLogger(__name__)

#: The provenance written on a stored translation.  The model that answered is
#: appended when the client knows it (``llm:claude-…``).
TRANSLATION_PROVIDER = "llm"

#: A language tag, not a sentence: ``de``, ``pt-BR``, ``zh``.  Anything else is
#: refused before a model call is spent on it.
LANG_RE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})?$")

#: A lyric longer than this is not sent in one prompt; the pane's own ceiling,
#: so a runaway lyric cannot turn a click into a very large bill.
MAX_TRANSLATED_LINES = 300

_SYSTEM_PROMPT = (
    "You are a lyric translator. You receive numbered source lines and a target "
    "language. Return ONLY the translated lines, one per source line, in the "
    "same order, with no numbering, no source text and no commentary. Keep an "
    "empty source line empty. Translate the words; do not explain them, do not "
    "add or remove lines."
)


class TranslationFailed(RuntimeError):
    """The translation cannot be used, with the reason the pane prints.

    ``reason`` is written for the owner, not for a log: it is what the pane
    states under the lyrics when it cannot show a translation.
    """

    def __init__(
        self, reason: str, *, expected: int | None = None, got: int | None = None
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.expected = expected
        self.got = got


@dataclass(frozen=True, slots=True)
class TranslationResult:
    """One usable translation: the lines, and the model that produced them."""

    lang: str
    lines: tuple[str, ...]
    provider: str
    source_lines: int

    @property
    def line_count(self) -> int:
        return len(self.lines)


def translation_provider(client: object) -> str:
    """The provider label for *client*: ``llm``, or ``llm:<model>`` when known."""
    model = getattr(client, "model", None)
    if isinstance(model, str) and model.strip():
        return f"{TRANSLATION_PROVIDER}:{model.strip()}"
    return TRANSLATION_PROVIDER


class LyricsTranslator:
    """Translate the pane's lines with the app's LLM, one line per line."""

    def __init__(
        self,
        llm: LLMClient | None = None,
        *,
        settings: Settings | None = None,
        max_lines: int = MAX_TRANSLATED_LINES,
    ) -> None:
        self.settings = settings or Settings()
        self._llm = llm or build_background_client(settings=self.settings)
        self._max_lines = max_lines

    @property
    def provider(self) -> str:
        """The label a translation from this translator is stored under."""
        return translation_provider(self._llm)

    async def translate(self, lines: Sequence[str], lang: str) -> TranslationResult:
        """Translate *lines* into *lang*, or raise :class:`TranslationFailed`.

        Raises rather than returning a partial answer: a translation is shown
        beside the lyric it translates, so a wrong-length one is not a degraded
        result, it is an unusable one.
        """
        target = (lang or "").strip()
        if not LANG_RE.match(target):
            raise TranslationFailed(
                f"'{lang}' is not a language tag (try de, en, pt-BR)."
            )
        source = [line for line in lines]
        if not source:
            raise TranslationFailed("There are no lyric lines to translate.")
        if len(source) > self._max_lines:
            raise TranslationFailed(
                f"This lyric has {len(source)} lines; at most {self._max_lines} "
                "are translated in one pass."
            )

        numbered = "\n".join(
            f"{index + 1}\t{line}" for index, line in enumerate(source)
        )
        try:
            answer = await self._llm.invoke(
                system_prompt=_SYSTEM_PROMPT,
                messages=[
                    {
                        "role": "user",
                        "content": (
                            f"Target language: {target}\n"
                            f"Source lines: {len(source)}\n\n{numbered}"
                        ),
                    }
                ],
                max_tokens=4096,
                temperature=0.0,
            )
        except Exception as exc:
            logger.warning("Lyric translation call failed: %s", exc)
            raise TranslationFailed(
                f"The translation call failed ({type(exc).__name__}), so nothing "
                "was stored."
            ) from exc

        produced = _translated_lines(answer, len(source))
        if produced is None:
            got = len([line for line in answer.splitlines() if line.strip()])
            raise TranslationFailed(
                f"The model returned {got} line(s) for {len(source)} lyric "
                "line(s); a translation is only usable line for line.",
                expected=len(source),
                got=got,
            )
        return TranslationResult(
            lang=target,
            lines=produced,
            provider=self.provider,
            source_lines=len(source),
        )


def _translated_lines(answer: str, expected: int) -> tuple[str, ...] | None:
    """The model's answer as exactly *expected* lines, or ``None``.

    The prompt asks for no numbering; a model that adds it anyway gets it
    stripped rather than failing the whole translation, because the numbering is
    noise the reader never sees.  Blank lines are kept in place: a blank line in
    a lyric is a section break, and dropping it would misalign every line after
    it.  Trailing whitespace-only lines left by the model are dropped first, so
    a stanza break at the end of the song does not fail the count.
    """
    if not isinstance(answer, str):
        return None
    raw = answer.splitlines()
    while raw and not raw[-1].strip():
        raw.pop()
    produced = tuple(_strip_numbering(line).strip() for line in raw)
    if len(produced) != expected:
        return None
    return produced


_NUMBERING_RE = re.compile(r"^\s*\d{1,4}[.)\]:\t-]\s*")


def _strip_numbering(line: str) -> str:
    """Remove a leading ``1.``/``2)``/``3:`` the model added against orders."""
    return _NUMBERING_RE.sub("", line, count=1)
