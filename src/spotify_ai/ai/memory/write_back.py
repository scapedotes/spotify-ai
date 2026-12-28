"""Write-back from real activity — what is worth remembering, and why (F-9).

Nothing wrote memories automatically before this module (``KI-016``: 19 rows,
12 of them one kind, all written by hand-run chat turns).  This is the rulebook
and the writer for the four real activities the roadmap names:

======================  =====================================================
activity                worth remembering when
======================  =====================================================
**chat turns**          the post-turn extractor found a statement about the
                        listener that survives a noise gate — length, and not
                        an acknowledgement (``chat.turn_extraction``)
**ingest results**      a sync brought in *new* things the owner deliberately
                        acted on: likes, followed artists, playlist
                        memberships (``ingest.new_likes``,
                        ``ingest.new_follows``, ``ingest.new_memberships``),
                        and a bulk-play delta only when it is large enough to
                        be a change rather than a tick
                        (``ingest.play_volume``)
**enrichment outcomes** the pass just filled in sound data for a track the
                        owner actually plays (``enrichment.sound_filled``)
**feedback signals**    a *deliberate* signal — like, dislike, save, unsave —
                        with a real weight (``feedback.explicit_signal``);
                        implicit plays and skips are evidence for the taste
                        model, not memories
======================  =====================================================

Every rule is a pure function over data the caller already has, so it can be
tested without a database, and every rule is *bounded*: one memory per category
per ingest run, one per enrichment run, one per feedback signal.  A nightly job
must not be able to flood the store — hundreds of rows over a week of use is the
target, thousands per night is the failure mode.

The writer, :class:`MemoryWriteBack`, never raises: a write-back is decoration on
top of a chat turn or a nightly job, and "extraction failures never break a chat
turn" (the item's own acceptance criterion) is enforced here and in
``spotify_ai.ai.routes``.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text

from spotify_ai.ai.memory.lifecycle import dedupe_key, merge_target
from spotify_ai.ai.memory.provenance import (
    GLOBAL_SESSION_ID,
    MemoryProvenance,
    MemorySource,
)

logger = logging.getLogger(__name__)

# ── chat turns ───────────────────────────────────────────────────────────────

CHAT_RULE = "chat.turn_extraction"

#: A one-model read of one turn is worth keeping, but not worth trusting like a
#: measured count: half-way between "guess" and "fact".
CHAT_CONFIDENCE = 0.7

#: Shorter than this is a fragment ("jazz"), not a statement about the listener.
CHAT_MIN_CHARS = 12

#: Turns like these extract to acknowledgements, not preferences.
CHAT_STOP_TERMS = frozenset(
    {
        "thanks",
        "thank you",
        "hello",
        "hi",
        "hey",
        "ok",
        "okay",
        "sure",
        "yes",
        "no",
        "maybe",
        "nothing",
        "unknown",
        "n/a",
    }
)


# ── ingest results ───────────────────────────────────────────────────────────

#: ``ingest_service`` category → (count key, rule, the sentence it produces).
#: Only categories whose summary counts something *new the owner did* are here;
#: ``top_items`` and ``artist_genres`` re-derive what is already known.
INGEST_RULES: dict[str, tuple[str, str, str]] = {
    "liked_songs": ("inserted", "ingest.new_likes", "saved {n} to Liked Songs"),
    "followed_artists": ("added", "ingest.new_follows", "followed {n}"),
    "playlists": (
        "memberships_added",
        "ingest.new_memberships",
        "added {n} to playlists",
    ),
}

#: A play delta below this is the app working, not a change in the listener.
INGEST_MIN_NEW_PLAYS = 25

INGEST_PLAY_RULE = "ingest.play_volume"

#: The ``run_due`` source whose summary carries the play delta.  Named here so
#: the rule and the service's own source list can be checked against each other
#: (``tests/test_memory_write_back.py``).
INGEST_PLAY_CATEGORY = "recently_played"

#: Spotify's own API said so, and the row is a copy of its answer.
INGEST_CONFIDENCE = 0.9


# ── enrichment outcomes ──────────────────────────────────────────────────────

ENRICHMENT_RULE = "enrichment.sound_filled"

#: How many tracks of one run are looked up for their play counts.
ENRICHMENT_MAX_LOOKUPS = 25

#: How far back "does the owner actually play this" is asked.
ENRICHMENT_PLAY_WINDOW_DAYS = 180

#: Below this, a track is not in the owner's rotation and its sound data is
#: noise about the catalogue rather than a fact about the listener.
ENRICHMENT_MIN_PLAYS = 25

#: Derived from listening history plus an enrichment pass: real, but indirect.
ENRICHMENT_CONFIDENCE = 0.6


# ── feedback signals ─────────────────────────────────────────────────────────

FEEDBACK_RULE = "feedback.explicit_signal"

#: The signals that are a decision by the owner.  ``play``, ``skip``,
#: ``repeat``, ``queue_add``, ``remove`` and ``mood`` are evidence for the
#: taste model, not statements to remember one by one.
FEEDBACK_EXPLICIT_SIGNALS: dict[str, tuple[str, str]] = {
    "like": ("preference", "You like {track} by {artist}."),
    "dislike": ("preference", "You dislike {track} by {artist}."),
    "save": ("preference", "You saved {track} by {artist} to your library."),
    "unsave": ("preference", "You removed {track} by {artist} from your library."),
}

#: Below this absolute weight a signal is too faint to be a statement.
FEEDBACK_MIN_WEIGHT = 0.5

#: ``save`` weighs 1.5 in ``FeedbackService.SIGNAL_WEIGHTS``; that is the most
#: any explicit signal can mean, so it normalises confidence to 1.0.
FEEDBACK_WEIGHT_CEILING = 1.5


# ── the candidate ────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Candidate:
    """One memory a rule has decided is worth remembering.

    A candidate is not a memory yet: it becomes one when
    :meth:`MemoryWriteBack.remember` pairs it with a
    :class:`~spotify_ai.ai.memory.provenance.MemoryProvenance` and writes both.
    """

    source: MemorySource
    memory_type: str
    memory_text: str
    confidence: float
    rule: str
    note: str
    details: dict[str, Any] = field(default_factory=dict)
    session_id: str = GLOBAL_SESSION_ID
    observed_at: datetime | None = None

    def provenance(self, *, at: datetime | None = None) -> MemoryProvenance:
        """This candidate's provenance, dated *at* (or its own observation)."""
        return MemoryProvenance(
            source=self.source,
            observed_at=self.observed_at or at or datetime.now(UTC),
            confidence=self.confidence,
            rule=self.rule,
            note=self.note,
            details=dict(self.details),
        )


# ── the rules ────────────────────────────────────────────────────────────────

LIVE_PLAYBACK_REPEAT_RULE = "live_playback.repeat"
LIVE_PLAYBACK_SKIP_RULE = "live_playback.skip"
PROMPT_FEEDBACK_RULE = "chat.prompt_feedback"


def live_playback_candidate(
    signal: str,
    track_name: str,
    artist_name: str,
    *,
    ms_played: int = 0,
    platform: str = "",
) -> Candidate | None:
    """Turn a high-signal live playback transition (repeat/skip) into a Candidate."""
    sig = (signal or "").strip().lower()
    track = (track_name or "").strip()
    artist = (artist_name or "").strip()
    if not track:
        return None
    label = f"{track} by {artist}" if artist else track
    if sig == "repeat":
        return Candidate(
            source=MemorySource.FEEDBACK,
            memory_type="behavioral_pattern",
            memory_text=f"You immediately replayed {label}.",
            confidence=0.85,
            rule=LIVE_PLAYBACK_REPEAT_RULE,
            note="live_poller repeat detection",
            details={
                "signal": "repeat",
                "track": track,
                "artist": artist,
                "ms_played": int(ms_played),
                "platform": platform,
            },
        )
    if sig == "skip":
        return Candidate(
            source=MemorySource.FEEDBACK,
            memory_type="behavioral_pattern",
            memory_text=f"You skipped {label} early.",
            confidence=0.65,
            rule=LIVE_PLAYBACK_SKIP_RULE,
            note="live_poller early skip detection",
            details={
                "signal": "skip",
                "track": track,
                "artist": artist,
                "ms_played": int(ms_played),
                "platform": platform,
            },
        )
    return None


def prompt_feedback_candidate(
    action: str,
    label: str,
    query: str,
    *,
    session_id: str = GLOBAL_SESSION_ID,
) -> Candidate | None:
    """Turn a dynamic suggested prompt click or dismissal into a preference Candidate."""
    act = (action or "").strip().lower()
    cleaned_label = (label or "").strip()
    cleaned_query = (query or "").strip()
    topic = cleaned_label or cleaned_query
    if len(topic) < 4:
        return None
    if act in ("click", "accept"):
        return Candidate(
            source=MemorySource.CHAT,
            memory_type="preference",
            memory_text=f"You engage with suggested prompts about: {topic[:140]}.",
            confidence=0.65,
            rule=PROMPT_FEEDBACK_RULE,
            note="suggested prompt tap-through",
            details={"action": act, "label": cleaned_label, "query": cleaned_query},
            session_id=session_id,
        )
    if act == "dismiss":
        return Candidate(
            source=MemorySource.CHAT,
            memory_type="preference",
            memory_text=f"You dismissed suggested prompts about: {topic[:140]}.",
            confidence=0.6,
            rule=PROMPT_FEEDBACK_RULE,
            note="suggested prompt dismissal",
            details={"action": act, "label": cleaned_label, "query": cleaned_query},
            session_id=session_id,
        )
    return None


def worth_remembering_from_chat(memory_type: str, content: str) -> bool:
    """Is a fact extracted from a chat turn worth keeping? (``chat`` source)

    The extractor's LLM already decided the turn *contains* a statement; this is
    the deterministic half — a statement has to be long enough to mean anything
    and must not be an acknowledgement the model hallucinated into a "fact".
    """
    text_value = (content or "").strip()
    if len(text_value) < CHAT_MIN_CHARS:
        return False
    return text_value.strip(".!? ").lower() not in CHAT_STOP_TERMS


def chat_candidate(
    memory_type: str, content: str, *, question: str = ""
) -> Candidate | None:
    """The chat-turn candidate for one extracted fact, or ``None`` if noise."""
    if not worth_remembering_from_chat(memory_type, content):
        return None
    return Candidate(
        source=MemorySource.CHAT,
        memory_type=memory_type,
        memory_text=content.strip(),
        confidence=CHAT_CONFIDENCE,
        rule=CHAT_RULE,
        note=(
            "The post-turn extractor read this statement about the listener out "
            "of one conversation turn."
        ),
        details={"question_chars": len(question)},
    )


def worth_remembering_from_ingest(result: Mapping[str, Any]) -> list[Candidate]:
    """Ingest-run candidates: what one sync actually brought in (``ingest``).

    Args:
        result: ``SpotifyIngestService.run_due``'s return value — the summary of
            every source that ran, keyed by category.

    Returns:
        At most one candidate per category, newest facts first.  Categories the
        rulebook does not list, and runs that brought in nothing, produce none.
    """
    summaries = result.get("results")
    if not isinstance(summaries, Mapping):
        return []

    candidates: list[Candidate] = []
    for category, (count_key, rule, sentence) in INGEST_RULES.items():
        summary = summaries.get(category)
        if not isinstance(summary, Mapping):
            continue
        if summary.get("status") not in (None, "success"):
            continue
        count = _as_int(summary.get(count_key))
        if count <= 0:
            continue
        noun = _plural(count)
        mem_text = f"You {sentence.format(n=noun)} (Spotify sync)."
        if category == "liked_songs":
            recent_saves = summary.get("recent_saves")
            if isinstance(recent_saves, list) and recent_saves:
                named = [
                    f"{s.get('name')} by {s.get('artist')}"
                    if s.get("artist")
                    else str(s.get("name"))
                    for s in recent_saves[:6]
                    if isinstance(s, Mapping) and s.get("name")
                ]
                if named:
                    mem_text = (
                        f"You {sentence.format(n=noun)} (Spotify sync): "
                        + ", ".join(named)
                        + "."
                    )
        candidates.append(
            Candidate(
                source=MemorySource.INGEST,
                memory_type="observation",
                memory_text=mem_text,
                confidence=INGEST_CONFIDENCE,
                rule=rule,
                note=(
                    f"The {category} sync inserted {count} new row(s); the count "
                    "comes from Spotify's API answer, not from an estimate."
                ),
                details={"category": category, "count": count},
            )
        )

    plays = summaries.get(INGEST_PLAY_CATEGORY)
    if isinstance(plays, Mapping) and plays.get("status") in (None, "success"):
        inserted = _as_int(plays.get("inserted"))
        if inserted >= INGEST_MIN_NEW_PLAYS:
            candidates.append(
                Candidate(
                    source=MemorySource.INGEST,
                    memory_type="observation",
                    memory_text=(
                        "Your play history grew by "
                        f"{inserted} newly-seen plays (Spotify sync)."
                    ),
                    confidence=INGEST_CONFIDENCE,
                    rule=INGEST_PLAY_RULE,
                    note=(
                        f"The recently-played sync inserted {inserted} new plays, "
                        f"at or above the {INGEST_MIN_NEW_PLAYS}-play bar for "
                        "'a change in listening rather than a tick'."
                    ),
                    details={"category": "recently_played", "count": inserted},
                )
            )
    return candidates


def worth_remembering_from_enrichment(
    result: Any,
    plays: Mapping[int, int] | None = None,
) -> list[Candidate]:
    """Enrichment-run candidate: the track the owner plays whose sound we just learned.

    Args:
        result: An ``EnrichmentResult`` (or any object with the same detail
            lists).  Only the tracks the run *filled in* are eligible.
        plays: Play counts for those tracks.  An empty mapping means the
            listener does not play any of them — which is the honest answer for
            a run over the catalogue's fringe, and yields no memory.

    Returns:
        One candidate at most: the most-played track of the run above
        :data:`ENRICHMENT_MIN_PLAYS`.
    """
    candidates: dict[int, dict[str, Any]] = {}
    for attribute in ("tracks_vibe_details", "tracks_audio_details"):
        for entry in getattr(result, attribute, None) or []:
            track_id = entry.get("track_id")
            if isinstance(track_id, int) and track_id not in candidates:
                candidates[track_id] = entry
    if not candidates or not plays:
        return []

    ranked = sorted(
        (
            (int(plays.get(track_id, 0)), track_id, entry)
            for track_id, entry in candidates.items()
        ),
        key=lambda item: item[0],
        reverse=True,
    )
    count, track_id, entry = ranked[0]
    if count < ENRICHMENT_MIN_PLAYS:
        return []

    name = entry.get("track_name") or f"track {track_id}"
    artist = entry.get("artist_name")
    played = f"{name} by {artist}" if artist else name
    return [
        Candidate(
            source=MemorySource.ENRICHMENT,
            memory_type="observation",
            memory_text=(
                f"You have played {played} {_times(count)}; its sound data was "
                "filled in by the enrichment pass."
            ),
            confidence=ENRICHMENT_CONFIDENCE,
            rule=ENRICHMENT_RULE,
            note=(
                f"The enrichment pass added sound data for {len(candidates)} "
                f"track(s); this is the most-played one, with {count} play(s) in "
                f"the last {ENRICHMENT_PLAY_WINDOW_DAYS} days."
            ),
            details={"track_id": track_id, "plays": count},
        )
    ]


def worth_remembering_from_feedback(
    signal: str,
    weight: float,
    *,
    track_name: str | None = None,
    artist_name: str | None = None,
    track_id: int | None = None,
) -> Candidate | None:
    """The candidate for one taste signal, or ``None`` when it is not a statement.

    Only deliberate signals (:data:`FEEDBACK_EXPLICIT_SIGNALS`) with a real
    weight become memories: an implicit play or skip is evidence the taste model
    already consumes, and remembering each one would drown the store.
    """
    shape = FEEDBACK_EXPLICIT_SIGNALS.get(signal)
    if shape is None or (not track_name):
        return None
    try:
        magnitude = abs(float(weight))
    except TypeError, ValueError:
        return None
    if magnitude < FEEDBACK_MIN_WEIGHT:
        return None

    memory_type, template = shape
    return Candidate(
        source=MemorySource.FEEDBACK,
        memory_type=memory_type,
        memory_text=template.format(
            track=track_name, artist=artist_name or "an unknown artist"
        ),
        confidence=round(min(1.0, magnitude / FEEDBACK_WEIGHT_CEILING), 3),
        rule=FEEDBACK_RULE,
        note=(
            f"The owner sent the explicit signal {signal!r} (weight {magnitude:g}) "
            "on this track."
        ),
        details={"signal": signal, "weight": magnitude, "track_id": track_id},
    )


# ── the writer ───────────────────────────────────────────────────────────────

#: ``(track_ids) -> {track_id: plays}``.  Injectable so a rule can be tested
#: without a database.
PlaysLookup = Callable[[Sequence[int]], Awaitable[Mapping[int, int]]]


class MemoryWriteBack:
    """Write memories back from real activity, each with its provenance.

    Args:
        store: The ``MemoryStore`` that owns the ``conversation_memory`` row.
        plays_lookup: How play counts are read for the enrichment rule.
        feedback_reader: How recent *unremembered* feedback rows are read.
        cursor_store: Where the feedback cursor lives (``sync_state``).

    Every method swallows its own failures and returns ``None``/``[]``: the
    activity that triggered the write-back is the thing that matters, and it
    must never break because remembering it failed.
    """

    def __init__(
        self,
        store: Any,
        *,
        plays_lookup: PlaysLookup | None = None,
        feedback_reader: Callable[[int], Awaitable[list[dict[str, Any]]]] | None = None,
        cursor_store: Any = None,
    ) -> None:
        self._store = store
        self._plays_lookup = plays_lookup or _plays_for_tracks
        self._feedback_reader = feedback_reader or _recent_unremembered_feedback
        self._cursor_store = cursor_store  # None → the default sync_state cursor

    # ── the one write ───────────────────────────────────────────────────────

    async def remember(
        self,
        candidate: Candidate,
        *,
        at: datetime | None = None,
        sentiment_score: float | None = None,
        mood_tag: str | None = None,
    ) -> int | None:
        """Write *candidate* and its provenance; return the new memory id.

        ``None`` means nothing was written — a malformed provenance or a failing
        store.  This method never raises.
        """
        try:
            provenance = candidate.provenance(at=at)
            memory_id = await self._write(
                candidate,
                provenance=provenance,
                at=at,
                sentiment_score=sentiment_score,
                mood_tag=mood_tag,
            )
        except Exception:  # noqa: BLE001 — a failed write-back is not a failed turn
            logger.exception(
                "Memory write-back failed for %s (%s)", candidate.rule, candidate.source
            )
            return None
        logger.info(
            "memory.writeback source=%s rule=%s memory_id=%s confidence=%.2f",
            candidate.source.value,
            candidate.rule,
            memory_id,
            candidate.confidence,
        )
        return memory_id

    async def _write(
        self,
        candidate: Candidate,
        *,
        provenance: MemoryProvenance,
        at: datetime | None,
        sentiment_score: float | None,
        mood_tag: str | None,
    ) -> int:
        """Merge *candidate* into the memory it restates, or write a new row.

        Roadmap **F-10**.  The same fact said twice is one memory: the second time
        it is *evidence* — the merge stamps the row and returns its id — rather
        than a twin row that recall would then hand to the model twice, ranked
        against itself.

        Both halves are deliberately tolerant, because neither is worth failing a
        turn over: a store without the lookup, a lookup that errors and a merge
        that errors all fall through to the insert this method has always done.
        The cost of that is a duplicate; the cost of the alternative is a memory
        the owner stated and the app dropped.
        """
        key = dedupe_key(candidate.memory_type, candidate.memory_text)
        target = await self._merge_target(key)
        if target is not None:
            try:
                merged_id = await self._store.merge_memory(
                    target,
                    key=key,
                    memory_text=candidate.memory_text,
                    sentiment_score=sentiment_score,
                    mood_tag=mood_tag,
                    at=at,
                )
            except Exception:  # noqa: BLE001 — fall through and insert
                logger.warning(
                    "memory.merge failed for memory_id=%s; inserting instead",
                    target,
                    exc_info=True,
                )
            else:
                logger.info("memory.merged memory_id=%s key=%s", merged_id, key)
                return int(merged_id)

        return await self._store.store_memory(
            session_id=candidate.session_id,
            memory_type=candidate.memory_type,
            memory_text=candidate.memory_text,
            provenance=provenance,
            sentiment_score=sentiment_score,
            mood_tag=mood_tag,
        )

    async def _merge_target(self, key: str) -> int | None:
        """The id an existing live memory gives *key*, or ``None``.

        A store that cannot answer keeps the pre-F-10 behaviour exactly, so a
        double in an older test — or a store whose rows predate the key column —
        writes a new row instead of failing.
        """
        if not key or not hasattr(self._store, "find_by_key"):
            return None
        try:
            existing = await self._store.find_by_key(key)
        except Exception:  # noqa: BLE001 — the lookup is an optimisation
            logger.warning(
                "memory.merge lookup failed for key=%s; inserting instead",
                key,
                exc_info=True,
            )
            return None
        return merge_target(key, existing)

    async def remember_all(
        self, candidates: Sequence[Candidate], *, at: datetime | None = None
    ) -> list[int]:
        """Write every candidate, skipping the ones that fail."""
        written: list[int] = []
        for candidate in candidates:
            memory_id = await self.remember(candidate, at=at)
            if memory_id is not None:
                written.append(memory_id)
        return written

    # ── senders ─────────────────────────────────────────────────────────────

    async def from_chat_turn(
        self,
        session_id: str,
        memory_type: str,
        content: str,
        *,
        question: str = "",
        at: datetime | None = None,
        sentiment_score: float | None = None,
        mood_tag: str | None = None,
    ) -> int | None:
        """Remember one fact extracted from a chat turn, under its session."""
        candidate = chat_candidate(memory_type, content, question=question)
        if candidate is None:
            return None
        return await self.remember(
            replace(candidate, session_id=session_id),
            at=at,
            sentiment_score=sentiment_score,
            mood_tag=mood_tag,
        )

    async def from_ingest_result(
        self, result: Mapping[str, Any], *, at: datetime | None = None
    ) -> list[int]:
        """Remember what one ingest run brought in."""
        return await self.remember_all(worth_remembering_from_ingest(result), at=at)

    async def from_enrichment_result(
        self, result: Any, *, at: datetime | None = None
    ) -> list[int]:
        """Remember the run's most-played newly-enriched track, if any."""
        try:
            track_ids = [
                entry["track_id"]
                for attribute in ("tracks_vibe_details", "tracks_audio_details")
                for entry in (getattr(result, attribute, None) or [])
                if isinstance(entry.get("track_id"), int)
            ][:ENRICHMENT_MAX_LOOKUPS]
            plays = await self._plays_lookup(track_ids) if track_ids else {}
        except Exception:  # noqa: BLE001 — the play lookup is best-effort
            logger.exception("Memory write-back could not read play counts")
            return []
        return await self.remember_all(
            worth_remembering_from_enrichment(result, plays), at=at
        )

    async def from_live_playback(
        self,
        signal: str,
        track_name: str,
        artist_name: str,
        *,
        ms_played: int = 0,
        platform: str = "",
        at: datetime | None = None,
    ) -> int | None:
        """Remember high-signal live playback events (repeats & early skips)."""
        candidate = live_playback_candidate(
            signal,
            track_name,
            artist_name,
            ms_played=ms_played,
            platform=platform,
        )
        if candidate is None:
            return None
        return await self.remember(candidate, at=at)

    async def from_prompt_feedback(
        self,
        action: str,
        label: str,
        query: str,
        *,
        session_id: str = GLOBAL_SESSION_ID,
        at: datetime | None = None,
    ) -> int | None:
        """Remember prompt tap-through or dismissal signals so suggestions adapt."""
        candidate = prompt_feedback_candidate(
            action, label, query, session_id=session_id
        )
        if candidate is None:
            return None
        return await self.remember(candidate, at=at)

    async def from_recent_feedback(
        self, *, limit: int = 50, at: datetime | None = None
    ) -> list[int]:
        """Remember every explicit signal that has not been remembered yet.

        The cursor is the ``created_at`` of the newest signal seen, kept in
        ``sync_state`` under :data:`FEEDBACK_CURSOR_SOURCE`, so a signal is
        remembered exactly once however often the job runs.
        """
        try:
            rows = await self._feedback_reader(limit)
        except Exception:  # noqa: BLE001 — reading feedback is best-effort
            logger.exception("Memory write-back could not read feedback")
            return []

        written: list[int] = []
        newest: datetime | None = None
        for row in rows:
            candidate = worth_remembering_from_feedback(
                str(row.get("signal") or ""),
                row.get("weight") or 0.0,
                track_name=row.get("track_name"),
                artist_name=row.get("artist_name"),
                track_id=row.get("track_id"),
            )
            created = row.get("created_at")
            if isinstance(created, datetime) and (newest is None or created > newest):
                newest = created
            if candidate is None:
                continue
            memory_id = await self.remember(
                candidate,
                at=created if isinstance(created, datetime) else at,
            )
            if memory_id is not None:
                written.append(memory_id)

        if newest is not None:
            await self._advance_cursor(newest)
        return written

    # ── the cursor ──────────────────────────────────────────────────────────

    async def feedback_cursor(self) -> datetime | None:
        """The ``created_at`` of the newest feedback signal already remembered."""
        store = self._cursor_store or _default_cursor_store
        try:
            value = await store.read_cursor()
        except Exception:  # noqa: BLE001 — a missing cursor means "start now"
            logger.warning("Memory write-back could not read its cursor")
            return None
        return value

    async def _advance_cursor(self, at: datetime) -> None:
        store = self._cursor_store or _default_cursor_store
        try:
            await store.write_cursor(at)
        except Exception:  # noqa: BLE001 — the memories are written; the cursor is bookkeeping
            logger.warning("Memory write-back could not advance its cursor")


# ── helpers ──────────────────────────────────────────────────────────────────


def _plural(count: int) -> str:
    return f"{count} track" if count == 1 else f"{count} tracks"


def _times(count: int) -> str:
    return "once" if count == 1 else f"{count} times"


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except TypeError, ValueError:
        return 0


#: ``sync_state.source`` under which the feedback cursor is kept — the app's
#: existing server-side place for a small piece of job state.
FEEDBACK_CURSOR_SOURCE = "memory_writeback"

#: The key inside ``sync_state.details`` holding the cursor.
_FEEDBACK_CURSOR_KEY = "feedback_cursor"

#: How far back the first run looks when there is no cursor yet.
FEEDBACK_FIRST_RUN_DAYS = 7


async def read_feedback_cursor(session: Any) -> datetime:
    """The feedback cursor out of ``sync_state``, or a first-run default.

    A missing or unreadable cursor reads as "the last ``FEEDBACK_FIRST_RUN_DAYS``
    days" rather than as "everything": the first run after a deploy must not try
    to remember the whole history in one pass, and a corrupted value must not
    stop the batch.
    """
    row = (
        await session.execute(
            text(
                "SELECT details->>'feedback_cursor' FROM sync_state "
                "WHERE source = :source"
            ),
            {"source": FEEDBACK_CURSOR_SOURCE},
        )
    ).first()
    if row is None or not row[0]:
        return datetime.now(UTC) - timedelta(days=FEEDBACK_FIRST_RUN_DAYS)
    try:
        return datetime.fromisoformat(str(row[0]))
    except ValueError:
        logger.warning("Memory write-back cursor is not a timestamp: %r", row[0])
        return datetime.now(UTC) - timedelta(days=FEEDBACK_FIRST_RUN_DAYS)


async def write_feedback_cursor(session: Any, at: datetime) -> None:
    """Record how far the feedback batch has read, in ``sync_state``."""
    await session.execute(
        text(
            """
            INSERT INTO sync_state
                (source, cursor, last_run_at, last_status, items_total, details)
            VALUES
                (:source, :cursor, :now, 'success', 0, :details)
            ON CONFLICT (source) DO UPDATE SET
                cursor = EXCLUDED.cursor,
                last_run_at = EXCLUDED.last_run_at,
                last_status = EXCLUDED.last_status,
                details = sync_state.details || EXCLUDED.details
            """
        ),
        {
            "source": FEEDBACK_CURSOR_SOURCE,
            "cursor": at.isoformat(),
            "now": datetime.now(UTC),
            "details": json.dumps({_FEEDBACK_CURSOR_KEY: at.isoformat()}),
        },
    )
    await session.commit()


async def unremembered_feedback(
    session: Any, cursor: datetime, limit: int = 50
) -> list[dict[str, Any]]:
    """Explicit feedback signals newer than *cursor*, oldest first.

    Oldest first matters: the cursor advances to the newest row *processed*, so
    a batch that dies half way resumes where it stopped instead of skipping.
    """
    rows = (
        await session.execute(
            text(
                """
                SELECT f.id, f.signal, f.weight, f.created_at,
                       t.name AS track_name, ar.name AS artist_name, f.track_id
                FROM app_feedback f
                JOIN tracks t ON t.id = f.track_id
                LEFT JOIN artists ar ON ar.id = t.artist_id
                WHERE f.signal = ANY(:signals)
                  AND f.track_id IS NOT NULL
                  AND f.created_at > :cursor
                ORDER BY f.created_at ASC, f.id ASC
                LIMIT :limit
                """
            ),
            {
                "signals": sorted(FEEDBACK_EXPLICIT_SIGNALS),
                "cursor": cursor,
                "limit": int(limit),
            },
        )
    ).fetchall()
    return [dict(row._mapping) for row in rows]


class _CursorStore:
    """The default cursor store: ``sync_state`` through its own sessions."""

    async def read_cursor(self) -> datetime:
        from spotify_ai.db.session import async_session_factory

        async with async_session_factory() as session:
            return await read_feedback_cursor(session)

    async def write_cursor(self, at: datetime) -> None:
        from spotify_ai.db.session import async_session_factory

        async with async_session_factory() as session:
            await write_feedback_cursor(session, at)


_default_cursor_store = _CursorStore()


async def _plays_for_tracks(track_ids: Sequence[int]) -> Mapping[int, int]:
    """Play counts for *track_ids* over the enrichment window."""
    if not track_ids:
        return {}
    from spotify_ai.db.session import async_session_factory

    cutoff = datetime.now(UTC) - timedelta(days=ENRICHMENT_PLAY_WINDOW_DAYS)
    async with async_session_factory() as session:
        rows = await session.execute(
            text(
                """
                SELECT track_id, count(*) AS plays
                FROM listening_history
                WHERE track_id = ANY(:ids) AND ts >= :cutoff
                GROUP BY track_id
                """
            ),
            {"ids": [int(track_id) for track_id in track_ids], "cutoff": cutoff},
        )
        return {int(row[0]): int(row[1]) for row in rows.fetchall()}


async def _recent_unremembered_feedback(limit: int = 50) -> list[dict[str, Any]]:
    """The default feedback reader: the batch, through its own session."""
    from spotify_ai.db.session import async_session_factory

    cursor = await _default_cursor_store.read_cursor()
    async with async_session_factory() as session:
        return await unremembered_feedback(session, cursor, limit)


#: The write-back used outside the chat path, built once per process.
_DEFAULT: MemoryWriteBack | None = None


def default_write_back() -> MemoryWriteBack:
    """The write-back used outside the chat path, built once per process.

    Constructing it loads nothing; the embedding model behind
    ``MemoryStore`` is loaded on the first memory actually written, so a job
    that finds nothing to remember pays nothing.
    """
    global _DEFAULT
    if _DEFAULT is None:
        from spotify_ai.ai.memory.store import MemoryStore

        _DEFAULT = MemoryWriteBack(MemoryStore(embed_service=_default_embedder()))
    return _DEFAULT


def _default_embedder() -> Any:
    from spotify_ai.ai.embedding import EmbeddingService

    return EmbeddingService()
