"""The pane's render model: records in, lines and stated states out (F-4).

This module is deliberately pure — no HTTP, no database, no clock — because the
three answers the roadmap names are decisions, and a decision is worth being
able to test on its own:

* **synced** — the track has a timed lyric, so every line carries the second it
  starts at and the pane can follow the music;
* **plain** — the track has words but no timing: the requested synced mode
  *degrades to plain* and says why, rather than rendering an empty pane or
  pretending the timings are missing data it will invent;
* **empty** — the provider has no lyric for this track, we have not asked yet,
  it rate-limited us, the lookup failed, or the track is instrumental.  Each of
  those is a *stated* state with a title and a reason; none of them is an error
  page, because "no lyric exists" is an answer and not a failure.

The record shapes here are what :mod:`spotify_ai.db.lyrics_cache` reads and
writes, so the cache's columns and the pane's fields cannot drift apart.
"""

import re
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum

# ── The empty states, as constants (the pane and its tests read the same text) ──

EMPTY_NOT_CACHED_TITLE = "No lyric cached for this track"
EMPTY_NOT_CACHED_REASON = (
    "Nothing has been fetched from LRCLIB for this track yet. Reading the pane "
    "never calls out — the fetch button makes the one request, and the answer is "
    "cached in our own table with its provider and time."
)

EMPTY_NOT_FOUND_TITLE = "LRCLIB has no lyric for this track"
EMPTY_NOT_FOUND_REASON = (
    "The provider was asked and has nothing under any of its names. That is "
    "LRCLIB's answer, cached as such, not a failure of this pane."
)

EMPTY_INSTRUMENTAL_TITLE = "LRCLIB marks this track instrumental"
EMPTY_INSTRUMENTAL_REASON = (
    "There are no words to show for it, and none are invented here."
)

EMPTY_RATE_LIMITED_TITLE = "LRCLIB asked us to wait"
EMPTY_RATE_LIMITED_REASON = (
    "The provider answered 429 (rate limited) and nothing was fetched. Its "
    "Retry-After is recorded on the cache row below and is honoured before any "
    "further request."
)

EMPTY_ERROR_TITLE = "The LRCLIB lookup failed"
EMPTY_ERROR_REASON = (
    "The request did not complete, so we have no lyric *and* no answer. This is "
    "our side or the network's; it is not 'this track has no lyric'."
)

EMPTY_UNUSABLE_TITLE = "The cached answer carries no words"
EMPTY_UNUSABLE_REASON = (
    "LRCLIB answered for this track but the response held neither a plain nor a "
    "timed lyric, so there is nothing to render."
)

#: Said, not implied, when synced was asked for and only plain exists.
DEGRADED_NO_SYNCED_REASON = (
    "No timed (synced) lyric exists for this track, so the plain lyric is shown "
    "instead. Nothing is guessed at: the lines carry no timestamps because the "
    "provider has none for them."
)

#: Said when a stored translation's line count does not match the lyric's.
TRANSLATION_MISMATCH_REASON = (
    "The stored translation does not have one line per lyric line, so it is not "
    "shown next to the lyrics; translating again replaces it."
)

#: Said when a stored translation belongs to the *other* mode's line set: the
#: timed lyric and the plain lyric genuinely have different lines (a synced
#: lyric repeats a chorus at each of its timestamps), so a translation of one is
#: not a translation of the other and must not be shown against it.
TRANSLATION_MODE_REASON = (
    "The stored translation was made for the other mode's line set (timed and "
    "plain lyrics do not have the same lines), so it is not shown here; "
    "translating again in this mode replaces it."
)


class LyricsMode(StrEnum):
    """The pane's two modes."""

    SYNCED = "synced"
    PLAIN = "plain"


#: The modes in the order the pane offers them; the first is the default.
MODES: tuple[str, ...] = (LyricsMode.SYNCED, LyricsMode.PLAIN)


def normalize_mode(raw: str | None) -> str:
    """A mode from a query string, defaulting to ``synced``.

    Unknown values fall back to the default rather than raising: a URL is user
    input, and a pane that 500s on ``?mode=lyrics`` would be a worse answer
    than the synced pane.
    """
    if raw is None:
        return LyricsMode.SYNCED
    value = raw.strip().lower()
    return value if value in MODES else LyricsMode.SYNCED


# ── The cache records ─────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class LyricsRecord:
    """One row of ``lyrics.track_lyrics`` — the cache's own shape."""

    track_id: int
    provider: str
    fetch_status: str
    fetched_at: datetime | None = None
    provider_id: str | None = None
    match_kind: str = "exact"
    instrumental: bool = False
    plain_lyrics: str | None = None
    synced_lyrics: str | None = None
    retry_after_seconds: int | None = None
    detail: str | None = None

    @property
    def has_synced(self) -> bool:
        """Whether a timed lyric is stored (the sync-mode precondition)."""
        return bool(self.synced_lyrics and self.synced_lyrics.strip())

    @property
    def has_plain(self) -> bool:
        return bool(self.plain_lyrics and self.plain_lyrics.strip())


@dataclass(frozen=True, slots=True)
class TranslationRecord:
    """One row of ``lyrics.track_lyrics_translations``."""

    track_id: int
    lang: str
    lines: tuple[str, ...]
    provider: str
    mode: str = "synced"
    created_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class LyricsLine:
    """One rendered line: its timestamp when timed, its text, its translation."""

    text: str
    seconds: float | None = None
    stamp: str | None = None
    translated: str | None = None

    @property
    def timed(self) -> bool:
        return self.seconds is not None


@dataclass(frozen=True, slots=True)
class LyricsPane:
    """What the pane renders: the lines, the mode it is really in, the states.

    ``requested_mode`` and ``mode`` differ exactly when the degradation
    happened, which is why both are here: the pane can say "you asked for
    synced, this track has no timing" instead of silently showing plain lines
    under a synced heading.
    """

    track_id: int
    requested_mode: str
    mode: str
    lines: tuple[LyricsLine, ...] = ()
    provider: str | None = None
    provider_id: str | None = None
    match_kind: str | None = None
    fetched_at: datetime | None = None
    fetched_at_label: str | None = None
    status: str = "not_cached"
    instrumental: bool = False
    degrade_reason: str | None = None
    empty_title: str | None = None
    empty_reason: str | None = None
    retry_after_seconds: int | None = None
    translation_lang: str | None = None
    translation_provider: str | None = None
    translation_created_at: datetime | None = None
    translation_reason: str | None = None

    @property
    def synced(self) -> bool:
        """Whether the pane is really showing timed lines."""
        return self.mode == LyricsMode.SYNCED and self.mode == self.requested_mode

    @property
    def empty(self) -> bool:
        return not self.lines

    @property
    def degraded(self) -> bool:
        """Whether synced was asked for and plain is what exists."""
        return self.degrade_reason is not None

    @property
    def translated(self) -> bool:
        return any(line.translated for line in self.lines)

    @property
    def line_count(self) -> int:
        return len(self.lines)

    @property
    def cached(self) -> bool:
        """Whether a cache row answered (any status other than not-cached)."""
        return self.status != "not_cached"


# ── Parsing ───────────────────────────────────────────────────────────────

#: ``[mm:ss.xx]`` (or ``[mm:ss]``), which is what LRC and LRCLIB use.
_SYNCED_TAG_RE = re.compile(r"\[(\d{1,3}):(\d{2}(?:[.:]\d{1,3})?)\]")


def _stamp(seconds: float) -> str:
    """``[mm:ss.xx]`` for a line's start, the same shape the provider sent."""
    minutes, rest = divmod(seconds, 60)
    return f"[{int(minutes):02d}:{rest:05.2f}]"


def parse_synced(text: str | None) -> tuple[LyricsLine, ...]:
    """Parse an LRC lyric into timed lines, in the provider's order.

    A line may carry several tags (``[00:12.00][01:02.50] text`` — the same
    words at two points), and each becomes its own line, because the pane
    follows the music and the second occurrence must arrive on time.  Metadata
    lines (``[ar:…]``, ``[offset:…]``) and untimed text are dropped: they are
    not timed lyrics, and turning them into an untimed line would let a
    *synced* pane render something it cannot actually follow.
    """
    if not text:
        return ()
    lines: list[LyricsLine] = []
    for raw in text.splitlines():
        tags = _SYNCED_TAG_RE.findall(raw)
        if not tags:
            continue
        body = _SYNCED_TAG_RE.sub("", raw).strip()
        for minutes, seconds in tags:
            start = int(minutes) * 60 + float(seconds.replace(":", "."))
            lines.append(LyricsLine(text=body, seconds=start, stamp=_stamp(start)))
    return tuple(lines)


def plain_lines(text: str | None) -> tuple[LyricsLine, ...]:
    """A plain lyric as untimed lines, blank lines preserved as separators."""
    if not text:
        return ()
    return tuple(
        LyricsLine(text=line.strip()) for line in text.splitlines() if line.strip()
    )


# ── Building the pane ─────────────────────────────────────────────────────


def _empty(
    track_id: int,
    requested_mode: str,
    *,
    title: str,
    reason: str,
    status: str,
    record: LyricsRecord | None = None,
) -> LyricsPane:
    """One of the stated empty states, with the cache's provenance attached."""
    return LyricsPane(
        track_id=track_id,
        requested_mode=requested_mode,
        mode=requested_mode,
        status=status,
        provider=record.provider if record else None,
        provider_id=record.provider_id if record else None,
        match_kind=record.match_kind if record else None,
        fetched_at=record.fetched_at if record else None,
        fetched_at_label=_label(record.fetched_at) if record else None,
        instrumental=bool(record.instrumental) if record else False,
        retry_after_seconds=record.retry_after_seconds if record else None,
        empty_title=title,
        empty_reason=reason,
    )


def _label(moment: datetime | None) -> str | None:
    """The ``fetched_at`` as the pane prints it — UTC, to the minute."""
    if moment is None:
        return None
    return moment.strftime("%Y-%m-%d %H:%M UTC")


def build_pane(
    track_id: int,
    requested_mode: str,
    record: LyricsRecord | None,
    translation: TranslationRecord | None = None,
) -> LyricsPane:
    """The pane for one track: lines when there are any, a stated state when not.

    ``record is None`` means the cache has nothing for this track — which is the
    *not-cached* state, and the only one in which the pane offers to fetch.
    Every other outcome is a row in our own table, so it is rendered with the
    provider and the time it was written.
    """
    mode = normalize_mode(requested_mode)
    if record is None:
        return _empty(
            track_id,
            mode,
            title=EMPTY_NOT_CACHED_TITLE,
            reason=EMPTY_NOT_CACHED_REASON,
            status="not_cached",
        )

    if record.fetch_status == "found":
        return _found_pane(track_id, mode, record, translation)
    if record.fetch_status == "not_found":
        empty = _empty(
            track_id,
            mode,
            title=EMPTY_NOT_FOUND_TITLE,
            reason=EMPTY_NOT_FOUND_REASON,
            status=record.fetch_status,
            record=record,
        )
        return _attach_translation(empty, translation)
    if record.fetch_status == "rate_limited":
        reason = EMPTY_RATE_LIMITED_REASON
        if record.retry_after_seconds is not None:
            reason = (
                f"{EMPTY_RATE_LIMITED_REASON} It asked for "
                f"{record.retry_after_seconds} seconds before the next request."
            )
        empty = _empty(
            track_id,
            mode,
            title=EMPTY_RATE_LIMITED_TITLE,
            reason=reason,
            status=record.fetch_status,
            record=record,
        )
        return _attach_translation(empty, translation)

    reason = EMPTY_ERROR_REASON
    if record.detail:
        reason = f"{EMPTY_ERROR_REASON} What it said: {record.detail}"
    empty = _empty(
        track_id,
        mode,
        title=EMPTY_ERROR_TITLE,
        reason=reason,
        status=record.fetch_status,
        record=record,
    )
    return _attach_translation(empty, translation)


def _found_pane(
    track_id: int,
    mode: str,
    record: LyricsRecord,
    translation: TranslationRecord | None,
) -> LyricsPane:
    """The pane for a ``found`` row: synced when asked and possible, else plain."""
    timed = parse_synced(record.synced_lyrics)
    plain = plain_lines(record.plain_lyrics)
    lines: tuple[LyricsLine, ...]
    degrade: str | None = None
    effective = mode

    if mode == LyricsMode.SYNCED and timed:
        lines = timed
    elif mode == LyricsMode.SYNCED and plain:
        # The degradation the roadmap names: sync mode, no timings, plain shown
        # — with the reason stated rather than left to be inferred.
        lines = plain
        effective = LyricsMode.PLAIN
        degrade = DEGRADED_NO_SYNCED_REASON
    elif mode == LyricsMode.PLAIN and plain:
        lines = plain
    elif mode == LyricsMode.PLAIN and timed:
        # A plain request against a timed-only record still has words to show:
        # the timestamps are dropped, the lines are not withheld.
        lines = tuple(replace(line, seconds=None, stamp=None) for line in timed)
    else:
        title = (
            EMPTY_INSTRUMENTAL_TITLE if record.instrumental else EMPTY_UNUSABLE_TITLE
        )
        reason = (
            EMPTY_INSTRUMENTAL_REASON if record.instrumental else EMPTY_UNUSABLE_REASON
        )
        return _attach_translation(
            _empty(
                track_id,
                mode,
                title=title,
                reason=reason,
                status=record.fetch_status,
                record=record,
            ),
            translation,
        )

    pane = LyricsPane(
        track_id=track_id,
        requested_mode=mode,
        mode=effective,
        lines=lines,
        provider=record.provider,
        provider_id=record.provider_id,
        match_kind=record.match_kind,
        fetched_at=record.fetched_at,
        fetched_at_label=_label(record.fetched_at),
        status=record.fetch_status,
        instrumental=record.instrumental,
        degrade_reason=degrade,
        retry_after_seconds=record.retry_after_seconds,
    )
    return _attach_translation(pane, translation)


def _attach_translation(
    pane: LyricsPane, translation: TranslationRecord | None
) -> LyricsPane:
    """Attach a translation line by line, or say why it is not shown.

    Two conditions, both stated rather than worked around:

    * the translation must have been made for the **same mode's line set** — the
      timed and the plain lyric are different lines, so a translation of one is
      not a translation of the other
      (:data:`TRANSLATION_MODE_REASON`);
    * the counts must be equal — a translation with a different number of lines
      would otherwise be shown against the wrong lyrics, which is worse than
      showing none (:data:`TRANSLATION_MISMATCH_REASON`).
    """
    if translation is None:
        return pane
    if translation.mode != pane.mode:
        return replace(
            pane,
            translation_lang=translation.lang,
            translation_provider=translation.provider,
            translation_created_at=translation.created_at,
            translation_reason=TRANSLATION_MODE_REASON,
        )
    if len(translation.lines) != len(pane.lines):
        return replace(
            pane,
            translation_lang=translation.lang,
            translation_provider=translation.provider,
            translation_created_at=translation.created_at,
            translation_reason=TRANSLATION_MISMATCH_REASON,
        )
    lines = tuple(
        replace(line, translated=translation.lines[index])
        for index, line in enumerate(pane.lines)
    )
    return replace(
        pane,
        lines=lines,
        translation_lang=translation.lang,
        translation_provider=translation.provider,
        translation_created_at=translation.created_at,
    )
