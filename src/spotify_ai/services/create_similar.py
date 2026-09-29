"""D-3 · Create similar — a new playlist from the taste model + the vibe vectors.

The row: *"from a playlist (or one track), generate a new playlist from the taste
model + vibe vectors, with an explanation per track"*.  Three things it owes the
owner, and where each one lives:

**A list reproducible from its inputs.**  The inputs are the *source* (one
track, or a playlist's own ordered rows), the mood pre-filter and the requested
size — plus, for the taste term, the newest stored profile.  Nothing else.  This
module is the whole of the arithmetic: :func:`centroid` averages the source
tracks' vectors in a **sorted** order so the sum's floating-point result depends
on the set rather than on the row order it arrived in, :func:`vector_text`
renders that centroid at a fixed four decimals (the precision the rest of the
app's vector literals use), and :func:`rank_rows` orders the candidates by
``(-score, track_id)`` — a *total* order, so a tie cannot shuffle.  Same inputs →
same list, bit for bit; ``tests/test_create_similar.py`` asserts it twice from
two independently built requests.

**Two signals, not one.**  ``score = feature_similarity + VIBE_WEIGHT *
vibe_similarity + TASTE_WEIGHT * taste_affinity``:

* the first two terms are E-2's ranking rule, reused verbatim
  (:func:`spotify_ai.services.similar_songs.combined_score`), measured against
  the **centroid** of the source tracks rather than against one seed;
* the third is the taste model — the newest profile's artist affinity, read
  through :meth:`spotify_ai.services.taste_engine.TasteEngine._affinity_weights`
  and normalised by the strongest artist exactly as
  ``TasteEngine._score_row`` normalises it, so the number this item calls
  "affinity" is the number the profile's own ranker uses.

**A reason per track.**  :func:`explain` composes E-2's sentence (the two
cosines, the mood's own value, each with the subject it was measured against)
and appends the taste clause, so a row names every term that put it in the list
and every number it names is the row's own.

**Nothing here writes.**  This is the *preview* the item's third criterion
demands: D-3 computes a proposed playlist and shows it.  Writing a playlist to
Spotify is D-9's job behind A-11's scope check, and no code on this path calls
Spotify at all.

**One input this module deliberately does not rank on.**  E-2's *Create
playlist* hands over ``?seed=&mood=&tracks=``, and ``tracks`` is the list the
owner was looking at.  D-3 *accepts* it — the address must not 404 — and
**discloses** it (:data:`HANDED_NOTE`), but it is not a ranking input: the item
generates its own list from the taste model and the vectors, and a list copied
from the handoff would be E-2's list under a new name.  The page says how many
tracks were handed over and that this preview regenerates them.
"""

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from spotify_ai.services.similar_songs import (
    DEFAULT_LIMIT,
    DEFAULT_MOOD,
    MAX_LIMIT,
    Mood,
    combined_score,
    explain as seed_explain,
    mood_evidence,
    mood_filter,
)

# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------

#: A source that is one track — IMG-11's *Create playlist* handoff, and the
#: roadmap's "(or one track)".
SOURCE_SEED = "seed"

#: A source that is a whole playlist — the roadmap's "from a playlist".
SOURCE_PLAYLIST = "playlist"

#: D-3's documented default for the taste term's weight.  The roadmap names
#: none, so the item states its own, on the same reasoning E-2 states
#: :data:`spotify_ai.db.queries.SIMILAR_VIBE_WEIGHT`: the artist affinity is a
#: **bounded bonus** that moves a row by at most this much, so the source's own
#: similarity decides the list and the taste model breaks its plateaus rather
#: than running it.  The seed term can reach 1.25, so 0.25 is a fifth of it.
TASTE_WEIGHT = 0.25

#: How many of a playlist's own rows feed the centroid.  A playlist here holds
#: up to 636,243 membership rows (measured 2026-09-28) and the source read is
#: one statement: the cap is what keeps it one bounded read, and it is stated on
#: the screen whenever it bites rather than applied quietly.
SOURCE_TRACK_LIMIT = 200

#: How many candidates the SQL shortlists per row the owner asked for.  The
#: shortlist is ordered by the **seed** term (the SQL's own ``ORDER BY``), and
#: the taste bonus is applied over it in :func:`rank_rows` — so the pool has to
#: be wider than the list, or a taste-favoured row could be cut before the term
#: that favours it is ever applied.  ``RecommendService`` uses the same shape
#: (``max(limit * 4, 40)``) for the same reason.
POOL_FACTOR = 4

#: The smallest playlist worth proposing.  Below this the list is not a playlist
#: and the owner is better served by the similar-songs list itself.  The default
#: size and the ceiling are **E-2's own** (:data:`DEFAULT_LIMIT`,
#: :data:`MAX_LIMIT`, imported from ``services.similar_songs`` rather than
#: restated): the new playlist is the size of the list the *Create playlist*
#: button was offering, and two items stating two ceilings is one too many.
MIN_LIMIT = 5

#: What the screen says about a handoff it accepted but did not rank on.
HANDED_NOTE = (
    "E-2 handed over its own ranked list; this preview does not copy it — it "
    "regenerates the list from the taste model and the vibe vectors, so the two "
    "may differ."
)

#: The subject E-2's sentence names when the source is one track.
SEED_SUBJECT = "the seed"


# ---------------------------------------------------------------------------
# The request: what a preview address asks for
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CreateSimilarRequest:
    """One *Create similar* preview, resolved from its address.

    ``kind`` is :data:`SOURCE_SEED` or :data:`SOURCE_PLAYLIST`; the matching id
    is the one that is set.  ``mood`` is the raw slug (resolved by
    :func:`spotify_ai.services.similar_songs.mood_filter`, which is what makes a
    hand-typed ``?mood=`` a fallback rather than an error) and ``limit`` is the
    playlist size asked for.  ``handed_tracks`` is E-2's list, kept so the page
    can disclose it — never a ranking input.
    """

    kind: str
    track_id: int | None = None
    playlist_id: int | None = None
    mood: str = DEFAULT_MOOD.slug
    limit: int = DEFAULT_LIMIT
    handed_tracks: tuple[int, ...] = ()

    @property
    def mood_object(self) -> Mood:
        """The mood this request names, or the documented ``ANY`` fallback."""
        return mood_filter(self.mood)

    @property
    def size(self) -> int:
        """The requested size, clamped to ``[MIN_LIMIT, MAX_LIMIT]``."""
        return max(MIN_LIMIT, min(int(self.limit), MAX_LIMIT))

    @property
    def pool(self) -> int:
        """How many candidates the SQL shortlist should return."""
        return max(self.size * POOL_FACTOR, self.size)


def parse_track_ids(
    raw: str | None, *, limit: int = SOURCE_TRACK_LIMIT
) -> tuple[int, ...]:
    """The track ids a comma-separated address carries, in order, de-duplicated.

    E-2 builds this parameter as ``",".join(...)`` over its ranked rows, so the
    order *is* the ranking and is preserved here.  Anything that is not a
    positive integer is dropped rather than raising: this is a hand-editable
    address, and a stray token is not worth an HTTP status (E-2's own rule for
    ``?mood=``).  Duplicates are dropped because the same track twice in a
    centroid would weight it twice for no reason.
    """
    if not raw:
        return ()
    seen: list[int] = []
    for part in str(raw).split(","):
        token = part.strip()
        if not token:
            continue
        try:
            value = int(token)
        except ValueError:
            continue
        if value <= 0 or value in seen:
            continue
        seen.append(value)
        if len(seen) >= limit:
            break
    return tuple(seen)


def _positive_int(raw: Any) -> int | None:
    """A positive integer from a query value, or ``None`` for anything else."""
    if raw is None:
        return None
    try:
        value = int(str(raw).strip())
    except TypeError, ValueError:
        return None
    return value if value > 0 else None


def request_from_query(query: Mapping[str, Any]) -> CreateSimilarRequest | None:
    """The request a preview address names, or ``None`` when it names no source.

    ``?playlist=`` wins over ``?seed=``: a playlist is a stronger statement than
    a seed, and the two never appear together in an address this app builds
    (D-2's page links a playlist, E-2's button links a seed).  An address with
    neither is not an error — it is the entry screen, which is why ``None`` and
    not a raised exception.
    """
    handed = parse_track_ids(query.get("tracks"))
    mood = str(query.get("mood") or DEFAULT_MOOD.slug)
    limit = _positive_int(query.get("limit")) or DEFAULT_LIMIT
    playlist_id = _positive_int(query.get("playlist"))
    if playlist_id is not None:
        return CreateSimilarRequest(
            kind=SOURCE_PLAYLIST,
            playlist_id=playlist_id,
            mood=mood,
            limit=limit,
            handed_tracks=handed,
        )
    track_id = _positive_int(query.get("seed"))
    if track_id is not None:
        return CreateSimilarRequest(
            kind=SOURCE_SEED,
            track_id=track_id,
            mood=mood,
            limit=limit,
            handed_tracks=handed,
        )
    return None


# ---------------------------------------------------------------------------
# Vectors — the source's centroid, and the literals the query is handed
# ---------------------------------------------------------------------------


def parse_vector(raw: Any) -> list[float] | None:
    """The floats a pgvector text literal carries, or ``None`` for anything else.

    ``semantic_vibe_vectors.semantic_vibe_vector::text`` and
    ``track_features.feature_vector_norm::text`` both render as
    ``[a,b,c]``; a ``NULL`` renders as ``None`` and a value that is not a
    literal at all is refused here rather than reaching :func:`centroid`.
    """
    if raw is None:
        return None
    body = str(raw).strip()
    if len(body) < 3 or not body.startswith("[") or not body.endswith("]"):
        return None
    inner = body[1:-1].strip()
    if not inner:
        return None
    try:
        values = [float(part) for part in inner.split(",")]
    except ValueError:
        return None
    return values or None


def has_direction(vector: Sequence[float] | None) -> bool:
    """Whether *vector* can define a direction — i.e. is not all zeros.

    One ``feature_vector_norm`` in 79,560 is all zeros (measured 2026-09-28,
    ``tracks.id`` 37937): every cosine against it is *NaN*, which PostgreSQL
    sorts above every number, and the query's cosine band is what keeps it out
    of a list.  A centroid of nothing but zero vectors is the same case, so the
    source is refused before the query runs rather than answered with an empty
    list and no reason.
    """
    return vector is not None and any(float(value) != 0.0 for value in vector)


def centroid(vectors: Sequence[Sequence[float]]) -> list[float] | None:
    """The mean of *vectors*, or ``None`` when there is nothing to average.

    The vectors are summed in **sorted order**, so the floating-point total is a
    function of the set and not of the row order the rows arrived in — the
    first half of the item's reproducibility criterion.  Vectors of a different
    width than the first are dropped (a 128-d vibe vector and a 12-d feature
    vector are never averaged together by a caller, but a malformed literal
    would otherwise shift every slot after it).
    """
    usable = [
        tuple(float(value) for value in vector)
        for vector in vectors
        if vector is not None and len(vector) > 0
    ]
    if not usable:
        return None
    width = len(usable[0])
    usable = [vector for vector in usable if len(vector) == width]
    if not usable:
        return None
    total = [0.0] * width
    for vector in sorted(usable):
        for index, value in enumerate(vector):
            total[index] += value
    count = float(len(usable))
    return [value / count for value in total]


def vector_text(vector: Sequence[float]) -> str:
    """A pgvector literal — ``[0.1234,0.5678]`` — at a fixed four decimals.

    The precision is part of the contract, not a detail: the literal is what the
    query casts, so two runs that rounded differently would rank differently.
    Four decimals is what the rest of the app's vector literals use
    (``TasteEngine.rank_candidates``), and ``tests/test_create_similar.py`` pins
    the round-trip.
    """
    return "[" + ",".join(f"{float(value):.4f}" for value in vector) + "]"


def source_subject(kind: str, name: str | None = None) -> str:
    """The words a row's reason names its source by.

    A seed is *the seed*; a playlist is named, because "0.94 to the playlist" is
    only honest if the screen has said *which* playlist — and a playlist whose
    name the read could not resolve falls back to the plain noun rather than
    inventing one.
    """
    if kind == SOURCE_PLAYLIST:
        return f'the playlist "{name}"' if name else "the playlist"
    return SEED_SUBJECT


# ---------------------------------------------------------------------------
# The score — one expression, two terms from E-2, one from the taste model
# ---------------------------------------------------------------------------


def taste_affinity(
    artist_id: Any,
    artist_scores: Mapping[int, float],
    max_artist: float,
) -> float:
    """The taste model's own artist affinity for one candidate's artist, in 0..1.

    ``artist_scores`` and ``max_artist`` are exactly what
    ``TasteEngine._affinity_weights`` returns, and the division is exactly what
    ``TasteEngine._score_row`` does with them — so this number is the profile
    ranker's own, not a second opinion about it.  An artist the profile does not
    name scores 0, which is the term's neutral: it neither buys nor loses.
    """
    if not max_artist or artist_id is None:
        return 0.0
    try:
        key = int(artist_id)
    except TypeError, ValueError:
        return 0.0
    value = float(artist_scores.get(key, 0.0)) / float(max_artist)
    return max(0.0, min(value, 1.0))


def create_similar_score(
    feature_similarity: float | None,
    vibe_similarity: float | None,
    taste: float | None,
) -> float:
    """The ranking score: E-2's two terms plus the taste model's bounded bonus.

    ``feature + VIBE_WEIGHT * vibe + TASTE_WEIGHT * taste``.  The first half is
    :func:`spotify_ai.services.similar_songs.combined_score` unchanged — a
    missing term contributes its own neutral (0) rather than being guessed at —
    and the taste bonus is clamped into 0..1 by :func:`taste_affinity`, so the
    whole expression stays a function of three numbers a row can print.
    """
    seed_term = combined_score(
        feature_similarity=feature_similarity, vibe_similarity=vibe_similarity
    )
    return round(seed_term + TASTE_WEIGHT * max(float(taste or 0.0), 0.0), 10)


def explain(
    *,
    feature_similarity: float,
    vibe_similarity: float | None,
    taste: float,
    artist_name: str | None,
    mood: Mood | None = None,
    mood_value: float | None = None,
    subject: str = SEED_SUBJECT,
) -> str:
    """Why this row is in the new playlist — the evidence, naming every term.

    The sentence is E-2's own (:func:`spotify_ai.services.similar_songs.explain`,
    called with this item's *subject* so a playlist-seeded row does not claim to
    have been measured against "the seed"), plus one clause for the term E-2
    does not have:

    * the two cosines, each against the source it was measured from, and the
      absence stated when a row carries no vibe vector;
    * the mood's value where a mood cut the candidate set;
    * the taste model's artist affinity — or, honestly, the fact that it has
      none for this artist, which is a different sentence from a small number.
    """
    reason = seed_explain(
        feature_similarity=feature_similarity,
        vibe_similarity=vibe_similarity,
        mood=mood,
        mood_value=mood_value,
        subject=subject,
    )
    name = artist_name or "this artist"
    if taste > 0.0:
        reason += (
            f" Your taste model rates {name} {taste:.2f} of its strongest "
            "artist affinity."
        )
    else:
        reason += (
            f" Your taste model carries no artist affinity for {name}, so the "
            "taste term adds nothing."
        )
    return reason


def rank_rows(
    rows: Sequence[Mapping[str, Any]],
    *,
    subject: str,
    mood: Mood,
    artist_scores: Mapping[int, float],
    max_artist: float,
    limit: int,
) -> list[dict[str, Any]]:
    """Score, explain and order the candidates — the planner, over plain rows.

    Pure: it is handed the query's rows, the source's subject, the mood and the
    profile's affinity lookup, and returns the ordered rows with ``score``,
    ``taste_affinity`` and ``why`` added.  The order is ``(-score, track_id)``,
    a **total** order — two rows that score identically still have one order, so
    "same inputs → same list" is a property of the code rather than of the
    database's row order.
    """
    ranked: list[dict[str, Any]] = []
    for row in rows:
        record = dict(row)
        vibe = record.get("vibe_similarity")
        feature = float(record.get("feature_similarity") or 0.0)
        vibe_value = None if vibe is None else float(vibe)
        taste = taste_affinity(record.get("artist_id"), artist_scores, max_artist)
        record["taste_affinity"] = round(taste, 10)
        record["score"] = create_similar_score(
            feature_similarity=feature, vibe_similarity=vibe_value, taste=taste
        )
        record["why"] = explain(
            feature_similarity=feature,
            vibe_similarity=vibe_value,
            taste=taste,
            artist_name=record.get("artist_name"),
            mood=mood,
            mood_value=mood_evidence(record, mood),
            subject=subject,
        )
        ranked.append(record)
    ranked.sort(key=lambda item: (-float(item["score"]), int(item["track_id"])))
    return ranked[: max(int(limit), 0)]


# ---------------------------------------------------------------------------
# The sentences the screen states
# ---------------------------------------------------------------------------

#: Why a source cannot seed a list: nothing in it has a usable 12-d vector, so
#: there is nothing to measure the catalogue against.
EMPTY_SOURCE_REASON = (
    "This source cannot seed a playlist: none of its tracks carries a usable "
    "12-d feature vector (no features row, or a degenerate all-zero one), so "
    "there is nothing to measure other tracks against."
)

#: Why a measurable source still produced no rows.
EMPTY_POOL_REASON = (
    "No track in the catalogue could be ranked against this source: the mood's "
    "cut-off left nothing, or every candidate is already in the source."
)

#: What the screen says when the owner has no taste profile yet.  The list is
#: still generated — the seed term is the whole of the ranking — and saying so
#: is the difference between a list ranked on one term and a list claiming two.
NO_PROFILE_NOTE = (
    "No taste profile is stored yet, so the taste term is neutral for every row "
    "and this list is ranked on the source's own similarity alone. Compute a "
    "profile to bring the second term in."
)
