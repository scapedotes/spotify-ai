"""E-5 · Discover unknown — an artist's unplayed tracks, ranked by your taste.

Roadmap acceptance (verbatim): *"for a fixture artist, the list contains no
already-played track (asserted) and is non-empty when the catalogue has unplayed
material; the empty case names why"*.  And the item's whole reason for existing
over the reference app (IMG-3/IMG-4): the ranking is by **feature similarity to
what the owner already likes**, *not by popularity*.

One module owns the surface's words, E-2's and E-3's precedent:

* the three predicates that make the list what the item promises are in the SQL
  (:func:`spotify_ai.db.queries.unknown_artist_tracks`) and are restated in
  :data:`EXCLUSION_RULE` so the screen and the tests read one wording;
* the ranking term is the SQL's ``1 - (candidate <=> taste)`` — the cosine to the
  play-weighted centroid of the tracks the owner has played — and
  :func:`spotify_ai.db.queries.taste_centroid` owns the sample it is a mean of.
  There is no second arithmetic to drift from: the row carries the similarity the
  statement computed, and :func:`explain` prints it;
* every empty state has its own sentence, because the three absences are
  different answers: **nothing unplayed** (the whole catalogue has been heard),
  **nothing rankable** (unplayed tracks exist but none carries a 12-d vector), and
  **no taste to rank against** (no played track carries a vector, so there is no
  centroid).  A failed *read* is a fourth, and the page renders its degraded state
  for it rather than any of these.

Why the taste vector is a centroid of plays and not a ``taste_profiles`` row:
E-6 reads the profile for its affinity signals, but that row is written by a
background job, so a surface that depended on it would answer "nothing" whenever
the job had not run.  The centroid is computed live from ``listening_history`` —
the same evidence the engine weights by — so the surface is answerable on any
account that has played anything, and the empty state it *does* have ("no played
track carries a usable vector") is a fact about the data rather than about a
scheduler.
"""

from dataclasses import dataclass
from typing import Any

from spotify_ai.db.queries import (
    TASTE_QUERY_NAME,
    UNKNOWN_ARTIST_LIMIT_DEFAULT,
    UNKNOWN_ARTIST_LIMIT_MAX,
    UNKNOWN_LIMIT_DEFAULT,
    UNKNOWN_LIMIT_MAX,
    UNKNOWN_QUERY_NAME,
)

#: The hub slug this item fills (E-1's *Discover unknown* card) and the surface's
#: id in ``web/surfaces.py`` (the name the offline shell lists it under).
SURFACE_SLUG = "unknown"
SURFACE_NAME = "unknown-tracks"

#: Re-exported so the route, the sentence and the tests share the statement's own
#: bounds rather than restating them (E-2's ``SIMILAR_DEFAULT_LIMIT`` precedent).
DEFAULT_LIMIT = UNKNOWN_LIMIT_DEFAULT
MAX_LIMIT = UNKNOWN_LIMIT_MAX

#: The picker's bounds, re-exported for the same reason.
DEFAULT_ARTIST_LIMIT = UNKNOWN_ARTIST_LIMIT_DEFAULT
MAX_ARTIST_LIMIT = UNKNOWN_ARTIST_LIMIT_MAX

#: The one-sentence statement of what the list excludes, printed on the screen so
#: the acceptance criterion is visible to the owner and not only to a test.
EXCLUSION_RULE = (
    "Every row here is a track we hold for the artist that you have never "
    "played, so no row carries a play count of its own."
)

#: The ranking rule, in one sentence, with the two words the roadmap uses.
RANKING_RULE = (
    "Ranked by feature similarity to the shape of what you already like — not by "
    "popularity, which would rank nothing at all here."
)


def limit_value(requested: Any, ceiling: int = MAX_LIMIT) -> int:
    """*requested* held inside ``1 … ceiling`` (``queries._clamped``'s rule).

    The surface may ask for its own page size, but an unbounded read of a
    catalogue we do not control the size of is what the ceiling exists to stop.
    """
    try:
        value = int(requested)
    except TypeError, ValueError:
        value = DEFAULT_LIMIT
    return max(1, min(value, int(ceiling)))


def artist_limit_value(requested: Any, ceiling: int = MAX_ARTIST_LIMIT) -> int:
    """The picker's page size, held the same way."""
    try:
        value = int(requested)
    except TypeError, ValueError:
        value = DEFAULT_ARTIST_LIMIT
    return max(1, min(value, int(ceiling)))


@dataclass(frozen=True)
class TasteCentroid:
    """The owner's taste vector, as the two facts the surface needs about it.

    ``play_weight`` is the number of plays whose track carries a usable normalised
    12-d vector — the sample the centroid is the mean of.  ``has_vector`` is false
    when that sample is empty, which is the "no taste yet" state.
    """

    play_weight: int = 0
    has_vector: bool = False


@dataclass(frozen=True)
class UnknownArtist:
    """One picker row: an artist we hold material for, and how much is unheard."""

    artist_id: int
    name: str
    genres: tuple[str, ...] = ()
    tracks: int = 0
    albums: int = 0
    unplayed: int = 0
    plays: int = 0

    @property
    def heard(self) -> int:
        """How many of the artist's tracks the owner has played at least once."""
        return max(0, self.tracks - self.unplayed)


@dataclass(frozen=True)
class UnknownRow:
    """One ranked row: a track of the artist's catalogue the owner has never played.

    ``similarity`` is the statement's own ``1 - (candidate <=> taste)`` — the
    cosine to the play-weighted centroid of what the owner has played.  It is
    carried, not recomputed: there is one arithmetic and it lives in the SQL.
    """

    track_id: int
    name: str
    artist_id: int
    artist_name: str
    album_id: int | None = None
    album_name: str | None = None
    spotify_uri: str | None = None
    duration_ms: int | None = None
    similarity: float = 0.0
    energy: float | None = None
    valence: float | None = None
    danceability: float | None = None
    instrumentalness: float | None = None
    tempo: float | None = None
    play_weight: int = 0

    @property
    def why(self) -> str:
        """The row's own sentence, naming the number it was ranked on."""
        return explain(
            similarity=self.similarity,
            play_weight=self.play_weight,
            track_name=self.name,
            artist_name=self.artist_name,
        )


def _percent(value: float) -> str:
    """*value* (a 0–1 share) as a whole-number percentage, floored at 0."""
    return f"{round(max(0.0, value) * 100):d} %"


def unplayed_share_sentence(artist: UnknownArtist) -> str:
    """A picker row's own line: how much of the artist is still unknown.

    A row with nothing unplayed says so rather than printing ``0 of 117`` — the
    share is the reason to tap, and "all heard" is the honest inverse of it.
    """
    if artist.tracks <= 0:
        return "We hold no track by this artist, so there is nothing to discover."
    if artist.unplayed <= 0:
        return (
            f"You have heard all {artist.tracks:,} tracks we hold by "
            f"{artist.name} — nothing here is unknown."
        )
    return (
        f"{artist.unplayed:,} of {artist.tracks:,} tracks we hold by "
        f"{artist.name} have never been played ({_percent(artist.unplayed / artist.tracks)})."
    )


def explain(
    *,
    similarity: float,
    play_weight: int,
    track_name: str,
    artist_name: str,
) -> str:
    """The row's ``why``: the cosine it was ranked on, and the sample behind it.

    The number is the row's own; the play count is the size of the sample the
    taste vector is the mean of, so the reader can weigh a 0.97 that came from
    270,778 plays differently from one that came from three.
    """
    return (
        f"12-d feature cosine {similarity:.4f} to the shape of what you already "
        f"like (the centroid of {play_weight:,} plays). You have never played "
        f"this track."
    )


def taste_evidence(centroid: TasteCentroid) -> str:
    """What the ranking was measured against, in the sample's own size."""
    if not centroid.has_vector or centroid.play_weight <= 0:
        return (
            "There is no taste vector yet: not one of your played tracks carries "
            "a usable normalised 12-d feature vector, so there is nothing to "
            "measure an unplayed track against."
        )
    return (
        f"Your taste vector is the play-weighted centroid of the "
        f"{centroid.play_weight:,} plays whose track carries a usable normalised "
        f"12-d feature vector (migration 011's space). A track you return to "
        f"pulls the centroid further toward its own sound."
    )


def ranking_sentence(rows: list[UnknownRow], centroid: TasteCentroid) -> str:
    """What the ranking did, written from the finished rows' own numbers."""
    if not rows:
        return ""
    total = max(row.similarity for row in rows)
    floor = min(row.similarity for row in rows)
    return (
        f"{len(rows)} never-played tracks, closest first: the 12-d feature cosine "
        f"to your taste runs {floor:.4f}–{total:.4f} down this list. The order is "
        f"that cosine, not a play count — every row's own count is zero — over the "
        f"centroid of {centroid.play_weight:,} plays."
    )


def no_taste_reason() -> str:
    """The "no taste to rank against" absence, in its own words.

    Distinct from "nothing unplayed": an account with no played track carrying a
    vector has no centroid, so *no* artist could be ranked, not just this one.
    """
    return (
        "There is no taste to rank against yet: not one played track carries a "
        "usable 12-d feature vector, so no unplayed track can be measured against "
        "what you like."
    )


def no_catalogue_reason(artist_name: str) -> str:
    """The "we hold nothing by this artist" absence.

    Distinct from "you have heard it all": an artist we hold no track for has no
    catalogue to be unknown *in*, which is a fact about our data rather than about
    the owner's listening.
    """
    return (
        f"We hold no track by {artist_name} in this catalogue, so there is no "
        f"catalogue for anything to be unknown in."
    )


def no_unplayed_reason(*, artist_name: str, tracks: int) -> str:
    """The "whole catalogue heard" absence, with the count that proves it."""
    return (
        f"You have already played all {tracks:,} tracks we hold for "
        f"{artist_name} at least once, so nothing in this catalogue is unknown "
        f"to you."
    )


def no_features_reason(
    *, artist_name: str, unplayed: int, unplayed_with_features: int
) -> str:
    """The "nothing rankable" absence: unplayed material with no vector to rank by."""
    return (
        f"{artist_name} has {unplayed:,} never-played tracks, but none of them "
        f"carries a usable 12-d feature vector, so there is nothing to measure "
        f"their similarity by ({unplayed_with_features:,} rankable)."
    )


def empty_reason(
    *,
    centroid: TasteCentroid,
    artist_name: str,
    tracks: int,
    unplayed: int,
    unplayed_with_features: int,
) -> str:
    """Which absence this empty list is, named.

    The order matters: "no taste at all" makes every artist empty, so it is
    checked first; then "we hold nothing by this artist"; then "nothing unplayed"
    (a fact about this artist); then "nothing rankable" (unplayed tracks that no
    similarity can reach).  The four are different answers and the surface must
    not draw one as another.
    """
    if not centroid.has_vector or centroid.play_weight <= 0:
        return no_taste_reason()
    if tracks <= 0:
        return no_catalogue_reason(artist_name)
    if unplayed <= 0:
        return no_unplayed_reason(artist_name=artist_name, tracks=tracks)
    return no_features_reason(
        artist_name=artist_name,
        unplayed=unplayed,
        unplayed_with_features=unplayed_with_features,
    )


#: The query names the surface prints, one per read it made (C-13's rule).
QUERY_NAMES: tuple[str, ...] = (TASTE_QUERY_NAME, UNKNOWN_QUERY_NAME)
