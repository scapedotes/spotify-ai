"""E-7 · Mood DJ / vibe radio — a seeded, explainable stream you skip through.

IMG-12's mood list picks the mood; E-2's ranking (the 12-d feature cosine plus
B-10's 128-d vibe cosine) picks the *order*; this module owns the part that
makes it a radio rather than a list: a **session**.

**The session is the URL.**  ``?seed=<track>&mood=<mood>&length=<n>&skipped=<ids>``
is the whole state, exactly as ``?seed=`` is for E-2 and ``?window=`` is for
E-6.  Nothing here needs a server-side session store, so a shared link opens
the same stream, the back button undoes a skip, and no request in this item
writes to the database.  The durable write-back of a skip is ``F-9``'s item,
not this one: this loop is deliberately session-scoped.

**The skip loop.**  A skip is evidence about the *artist*, not only about the
one track — the same reading ``app_feedback``'s ``skip`` weight and
``TasteEngine``'s artist demotion already encode durably (``F-9``).  So:

* the skipped track leaves the stream entirely (it has been heard and rejected),
* every *other* track by the same artist loses :data:`SKIP_ARTIST_PENALTY`,
* and every pick's sentence names both facts when they apply.

The penalty is bounded on purpose: an unbounded one would empty a mood stream
after a few skips and could not tell "this artist is not for this mood" from
"this artist is not for me".  It is applied in Python, over the pool the SQL
statement returns, because the artist penalty is this item's own arithmetic and
the row's shown score has to be the number that ordered it — the same rule E-2
pins for its own score (``tests/test_mood_dj.py`` recomputes it on live rows).

**The length.**  ``length`` is configurable per session and clamped to
[:data:`MIN_LENGTH`, :data:`MAX_LENGTH`]: the pool behind it is one query, so an
unclamped ``?length=100000`` would be a denial-of-service the owner asked for.
The picker offers :data:`LENGTH_CHOICES` and the page states the ceiling.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from spotify_ai.db.queries import SIMILAR_MAX_LIMIT
from spotify_ai.services.similar_songs import (
    DEFAULT_MOOD,
    MOOD_BY_SLUG,
    MOODS,
    Mood,
    combined_score,
    explain,
    mood_evidence,
)

#: The discovery-namespace slug this item's screen lives at.  E-1's hub has its
#: five cards fixed by the roadmap, so E-7 is *not* a sixth card: it is a
#: two-segment door under the hub (``/discover/mood-dj``), launched from E-2's
#: seed screen with the seed and mood already chosen.
SURFACE_SLUG = "mood-dj"

#: The surface's id in ``web/surfaces.py`` — the name the offline shell lists.
SURFACE_NAME = "mood-dj"

#: The screen's own words, for the page header and the registers.
SURFACE_LABEL = "Mood DJ"
SURFACE_SUMMARY = (
    "Pick a mood and a seed, and get a stream of picks you can skip through — "
    "every pick says why it is there, and a skip changes the picks after it."
)

#: How many picks a session shows when the address does not ask for a number.
DEFAULT_LENGTH = 12

#: The session length's own bounds.  ``MIN_LENGTH`` is 1 because a radio that
#: shows nothing is not a radio; ``MAX_LENGTH`` keeps the candidate pool one
#: bounded query (see :attr:`DjSession.pool_limit`) and stays under E-2's own
#: ceiling for a ranked list.
MIN_LENGTH = 1
MAX_LENGTH = 24

#: The lengths the screen offers as links, the same shape E-6's window picker
#: uses: a small single-select rather than a field to type into.
LENGTH_CHOICES: tuple[int, ...] = (6, 12, 24)

#: How many extra candidates the pool carries beyond the session, so a skip can
#: be absorbed without shortening the stream.  Four is enough for the skips a
#: sitting normally produces before the pool itself is refreshed by a re-run.
POOL_MARGIN = 4

#: How much of its score a track loses when a *different* track by the same
#: artist was skipped earlier in this session.  Measured against E-2's own
#: score range (feature cosine 0.39…0.998, so a score of ~1.0 to ~1.25 for a
#: near match): 0.25 is a demotion that reorders the near-identical plateau —
#: the same job ``app_feedback``'s ``skip`` weight (``-0.5``) does durably — and
#: never enough to remove an artist from a mood's stream outright.
SKIP_ARTIST_PENALTY = 0.25

#: What the score line calls the thing every pick was measured against.
SEED_SUBJECT = "the seed"


def length_value(raw: Any) -> int:
    """The session length *raw* asks for, clamped to the item's bounds.

    A missing, empty or non-numeric ``?length=`` is :data:`DEFAULT_LENGTH` —
    a hand-typed address must not 400 the screen — and a number outside
    [:data:`MIN_LENGTH`, :data:`MAX_LENGTH`] is clamped rather than refused,
    so the worst a hand-typed value can do is ask for a bigger session than the
    picker offers.
    """
    try:
        value = int(raw)
    except TypeError, ValueError:
        return DEFAULT_LENGTH
    return max(MIN_LENGTH, min(value, MAX_LENGTH))


def parse_skipped(raw: Any) -> tuple[int, ...]:
    """The track ids this session has skipped, in the order they were skipped.

    Reads the ``?skipped=`` form (``"1,2,3"``) or an iterable of ids, and is
    forgiving by design: a token that is not a positive integer is dropped
    (a hand-typed address must not 404 the whole stream), and a repeat is kept
    once — skipping the same track twice is one fact, and the row is already
    gone from the stream after the first.
    """
    if raw is None:
        return ()
    chunks = raw.split(",") if isinstance(raw, str) else [str(part) for part in raw]
    seen: list[int] = []
    for chunk in chunks:
        token = chunk.strip()
        if not token:
            continue
        try:
            value = int(token)
        except ValueError:
            continue
        if value <= 0 or value in seen:
            continue
        seen.append(value)
    return tuple(seen)


def encode_skipped(track_ids: Iterable[int]) -> str:
    """The ``?skipped=`` form of *track_ids* — comma-separated, one line."""
    return ",".join(str(int(track_id)) for track_id in track_ids)


@dataclass(frozen=True)
class DjCandidate:
    """One track the ranking can put in a session, with its evidence."""

    track_id: int
    name: str
    artist_id: int | None = None
    artist_name: str = ""
    spotify_uri: str | None = None
    duration_ms: int | None = None
    feature_similarity: float = 0.0
    vibe_similarity: float | None = None
    energy: float | None = None
    valence: float | None = None
    danceability: float | None = None
    instrumentalness: float | None = None

    @property
    def base_score(self) -> float:
        """E-2's own score: ``feature + VIBE_WEIGHT * vibe`` (missing term → 0)."""
        return combined_score(self.feature_similarity, self.vibe_similarity)


@dataclass(frozen=True)
class DjPick:
    """One place in the stream, with the score that earned it and the reason."""

    position: int
    candidate: DjCandidate
    score: float
    penalty: float
    why: str

    @property
    def track_id(self) -> int:
        """``tracks.id`` — what the row's *Skip* control carries."""
        return self.candidate.track_id

    @property
    def name(self) -> str:
        """The track's name, as the row shows it."""
        return self.candidate.name

    @property
    def artist_name(self) -> str:
        """The track's primary artist, as the row shows it."""
        return self.candidate.artist_name

    @property
    def demoted(self) -> bool:
        """Whether this session's skips lowered this pick's score."""
        return self.penalty > 0.0


@dataclass(frozen=True)
class DjSession:
    """Everything that decides a stream but is not a candidate row.

    ``skipped_artist_ids`` is separate from ``skipped_track_ids`` because the
    URL carries only the tracks (that is what the owner pressed) and the
    artists behind them are resolved from the database when the stream is
    rebuilt — a session cannot know the artist of a track that has already
    left its pool.
    """

    seed_track_id: int
    mood: Mood = DEFAULT_MOOD
    length: int = DEFAULT_LENGTH
    skipped_track_ids: tuple[int, ...] = ()
    skipped_artist_ids: tuple[int, ...] = ()

    @property
    def shown_length(self) -> int:
        """The length clamped to the item's bounds, however the session was built."""
        return length_value(self.length)

    @property
    def skipped_count(self) -> int:
        """How many tracks this session has skipped so far."""
        return len(self.skipped_track_ids)

    @property
    def pool_limit(self) -> int:
        """How many candidates the ranking must fetch for this session.

        One row per place wanted, one more per skip already taken (each removed
        a row from the pool), plus :data:`POOL_MARGIN` spare — capped at E-2's
        own ceiling, since the pool *is* E-2's ranking.
        """
        wanted = self.shown_length + self.skipped_count + POOL_MARGIN
        return max(self.shown_length, min(wanted, SIMILAR_MAX_LIMIT))

    def with_skip(self, track_id: int) -> "DjSession":
        """This session with *track_id* recorded as skipped (the loop's step).

        The artists of the skipped tracks are *not* recomputed here: the next
        stream rebuild resolves them from the database and passes them back in
        through ``skipped_artist_ids``, so this stays a pure function of the
        address.
        """
        skipped = self.skipped_track_ids
        if int(track_id) not in skipped:
            skipped = skipped + (int(track_id),)
        return DjSession(
            seed_track_id=self.seed_track_id,
            mood=self.mood,
            length=self.length,
            skipped_track_ids=skipped,
            skipped_artist_ids=self.skipped_artist_ids,
        )

    def restarted(self) -> "DjSession":
        """This session with no skips — the *Start over* control's state."""
        return DjSession(
            seed_track_id=self.seed_track_id,
            mood=self.mood,
            length=self.length,
            skipped_track_ids=(),
            skipped_artist_ids=(),
        )


def score_for(
    candidate: DjCandidate, *, skipped_artist_ids: Iterable[int]
) -> tuple[float, float]:
    """``(session_score, penalty)`` for *candidate* under this session's skips.

    The penalty is :data:`SKIP_ARTIST_PENALTY` when the candidate's artist is
    one this session has skipped, else ``0.0``; the score is the candidate's
    base score minus it.  Both are returned because the row has to state the
    number it was ordered by *and* the part of it the loop moved.
    """
    penalty = 0.0
    if candidate.artist_id is not None and candidate.artist_id in set(
        skipped_artist_ids
    ):
        penalty = SKIP_ARTIST_PENALTY
    return round(candidate.base_score - penalty, 6), penalty


def explain_pick(
    candidate: DjCandidate,
    *,
    mood: Mood,
    penalty: float = 0.0,
    subject: str = SEED_SUBJECT,
) -> str:
    """Why this pick is in the stream — E-2's evidence, plus the loop's.

    The first sentence is E-2's own (:func:`spotify_ai.services.similar_songs.explain`):
    the two cosines, the absence of a vector when there is none, and the mood's
    own value against its cut-off.  The second is added only when the session's
    skips actually moved this row, and it names the artist, the size of the
    demotion and the score before and after it — so "a later pick reflects the
    skip" is a statement the row itself makes, not a claim the test alone knows.
    """
    why = explain(
        feature_similarity=candidate.feature_similarity,
        vibe_similarity=candidate.vibe_similarity,
        mood=mood,
        mood_value=mood_evidence(candidate, mood),
        subject=subject,
    )
    if penalty:
        why += (
            f" This session skipped {candidate.artist_name} earlier, so this "
            f"pick lost {penalty:.2f} of its score "
            f"({candidate.base_score:.2f} → {candidate.base_score - penalty:.2f})."
        )
    return why


def build_stream(candidates: Iterable[DjCandidate], session: DjSession) -> list[DjPick]:
    """The session's stream: the ranked picks, and the skips already applied.

    Ordering is ``(-score, track_id)`` — E-2's own total order with the
    session's penalty folded into the score — so a session with no skips shows
    exactly E-2's ranking, and the whole stream is deterministic for a fixed
    seed, mood and skip list.  A candidate this session already skipped is left
    out entirely.

    Rows are numbered from 1 as they are placed, so the *Skip* control can say
    which place it is skipping.
    """
    skipped = set(session.skipped_track_ids)
    ranked: list[tuple[DjCandidate, float, float]] = []
    for candidate in candidates:
        if candidate.track_id in skipped:
            continue
        score, penalty = score_for(
            candidate, skipped_artist_ids=session.skipped_artist_ids
        )
        ranked.append((candidate, score, penalty))
    ranked.sort(key=lambda row: (-row[1], row[0].track_id))
    return [
        DjPick(
            position=position,
            candidate=candidate,
            score=score,
            penalty=penalty,
            why=explain_pick(candidate, mood=session.mood, penalty=penalty),
        )
        for position, (candidate, score, penalty) in enumerate(
            ranked[: session.shown_length], start=1
        )
    ]


# ---------------------------------------------------------------------------
# The session's addresses (the URL is the whole state)
# ---------------------------------------------------------------------------


def mood_href(mood: Mood, *, path: str, seed_track_id: int | None = None) -> str:
    """The picker's link for one mood: the same screen, the mood switched.

    A mood pick keeps the seed when there is one, so changing the mood on a
    stream is one tap rather than a trip back to the chooser.
    """
    query: dict[str, Any] = {"mood": mood.slug}
    if seed_track_id is not None:
        query["seed"] = int(seed_track_id)
    return f"{path}?{urlencode(query)}"


def length_href(length: int, *, path: str, seed_track_id: int, mood: Mood) -> str:
    """The session's link for one length: the same stream, the session re-sized."""
    return f"{path}?{urlencode({'seed': int(seed_track_id), 'mood': mood.slug, 'length': int(length)})}"


def session_url(*, path: str, session: DjSession) -> str:
    """The address of *session* — seed, mood, length and every skip so far.

    The skip list keeps its commas (``?,`` is a legal query value), so the
    address reads as the list it is; :func:`parse_skipped` reads either form,
    and the screen's own links are the only author.
    """
    query: dict[str, Any] = {
        "seed": int(session.seed_track_id),
        "mood": session.mood.slug,
        "length": session.shown_length,
    }
    if session.skipped_track_ids:
        query["skipped"] = encode_skipped(session.skipped_track_ids)
    return f"{path}?{urlencode(query, safe=',')}"


def skip_url(*, path: str, session: DjSession, track_id: int) -> str:
    """The address the row's *Skip* control points at: this session, plus one skip.

    It is a plain link, so the loop works with no script: the browser follows
    it, the server rebuilds the stream from the address, and the picks after
    the skipped one come back with the artist's demotion already applied.
    """
    return session_url(path=path, session=session.with_skip(track_id))


def load_mood(slug: str | None) -> Mood:
    """The mood *slug* names, or :data:`DEFAULT_MOOD` — E-2's own vocabulary."""
    if not slug:
        return DEFAULT_MOOD
    return MOOD_BY_SLUG.get(slug.strip().lower(), DEFAULT_MOOD)


def no_rows_reason(session: DjSession) -> str:
    """Why a session has no picks, in the session's own terms.

    Three distinct absences: the pool is empty because every candidate was
    skipped (the loop's own doing, and *Start over* fixes it), the mood's
    cut-off left nothing to rank, or the seed cannot seed at all — the last is
    E-2's, and its own screen already says it.
    """
    if session.skipped_count:
        return (
            f"Every candidate this session had has been skipped ({session.skipped_count} "
            "skips). Start over to rebuild the stream, or widen the mood."
        )
    return (
        f"Nothing in the library passes {session.mood.label} "
        f"({session.mood.predicate_label}), so this mood has no picks to rank. "
        "Try ANY."
    )


def progress_label(session: DjSession, shown: int) -> str:
    """The stream's progress line: how many places, how many skipped."""
    parts = [f"{shown} of {session.shown_length} picks"]
    if session.skipped_count:
        parts.append(f"{session.skipped_count} skipped")
    return " · ".join(parts)


__all__ = [
    "DEFAULT_LENGTH",
    "DEFAULT_MOOD",
    "DjCandidate",
    "DjPick",
    "DjSession",
    "LENGTH_CHOICES",
    "MAX_LENGTH",
    "MIN_LENGTH",
    "MOODS",
    "POOL_MARGIN",
    "SEED_SUBJECT",
    "SKIP_ARTIST_PENALTY",
    "SURFACE_LABEL",
    "SURFACE_NAME",
    "SURFACE_SLUG",
    "SURFACE_SUMMARY",
    "build_stream",
    "encode_skipped",
    "explain_pick",
    "length_href",
    "length_value",
    "load_mood",
    "mood_href",
    "no_rows_reason",
    "parse_skipped",
    "progress_label",
    "score_for",
    "session_url",
    "skip_url",
]
