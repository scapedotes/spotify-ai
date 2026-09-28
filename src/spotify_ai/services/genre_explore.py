"""E-4 · Explore genres — one genre, the owner's affinity in it, a playlist.

The roadmap row (Phase E, `IMG-3`): *pick a genre, get a playlist, seeded by the
owner's own affinity*.  Three acceptance criteria, and this modules carries the
second and third of them:

1. **each genre shows the owner's play count in it** — that is
   :func:`spotify_ai.db.queries.genre_play_counts`, read by
   :meth:`spotify_ai.analytics.service.AnalyticsService.genre_explore`;
2. **a generated playlist weights toward the owner's top artists in that genre**
   — :func:`allocate_slots` and :func:`build_playlist` below.  The weight is the
   owner's own play count *in that genre*, per artist, so the list is seeded by
   affinity rather than by popularity or by a hand-picked roster;
3. **artists with no genre are excluded and the exclusion count is shown** —
   the exclusion is structural (a genre's playlist is built from artists that
   carry the genre, so a genreless artist can never enter one) and
   :func:`exclusion_sentence` is the count that makes it visible instead of
   silent.  That number is KI-011's queue, read live.

**Why the weighting is an allocation and not a sort.**  Ordering every
candidate by its artist's plays is trivially "toward the top artist" and makes a
playlist of one artist: with the measured data, ``hip hop``'s top artist carries
2,796 of the owner's plays against the twelfth's 400, so a 25-row list sorted
that way would be the first artist's discography.  The published allocation —
``slots`` apportioned across artists in proportion to their plays, largest
remainder, ties by affinity order — is the standard proportional rule, is
deterministic, and is the property the tests assert: *the rows per artist are
the share that artist's plays earned*, and the artist order is the affinity
order.

**Every number is read, none is transcribed.**  ``1,620`` in the roadmap is a
measurement from before F-13's second source started draining its queue, so the
sentence prints the live count (``1,590`` of ``4,540`` artists on 2026-09-28) and
the surface says where it came from (``KI-011``) rather than restating the issue.
"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Sequence

#: The slug E-1's hub card carries (``/discover/genres``), re-exported so the
#: route, the template and the tests read one value instead of three copies.
SURFACE_SLUG = "genres"

#: The B-4 surface name the playlist rows are registered under.
SURFACE_NAME = "genre-explore"

#: The generated playlist's default size, and its ceiling.  The roadmap names no
#: number; the item states its own the way E-2 states its vibe weight.  25 is
#: the shape a genre playlist has on every streaming product, and small enough
#: that the top artist's share stays visible rather than swamping the list.
DEFAULT_PLAYLIST_SIZE = 25
MAX_PLAYLIST_SIZE = 50

#: How many genres the picker names.  Bounded, and the screen says what it left
#: out rather than pretending the library has fifty tags.
DEFAULT_GENRE_LIMIT = 50

#: The SQL the genre list is read from, printed on the screen (C-13's habit: a
#: surface states the query that produced its numbers).
GENRE_QUERY_NAME = "genre_play_counts"
PLAYLIST_QUERY_NAME = "genre_playlist_candidates"


def playlist_size(requested: Any, ceiling: int = MAX_PLAYLIST_SIZE) -> int:
    """*requested* held inside ``1 … ceiling``.

    A size from a query parameter is a request, not an instruction: the screen
    may ask for its own page size, but the allocation below is quadratic in the
    artist count and the candidate scan is bounded by it, so the ceiling is
    applied here rather than trusted.  ``int()`` as well so a string cannot
    reach the allocation as one (the D-1 cast rule, at the same boundary).
    """
    return max(1, min(int(requested), int(ceiling)))


@dataclass(frozen=True)
class AffinityArtist:
    """One of the owner's top artists in a genre, and the playlist's weight unit."""

    artist_id: int
    name: str
    plays: int


@dataclass(frozen=True)
class PlaylistCandidate:
    """One candidate track of one artist, with both play counts.

    ``track_plays`` may be ``0``: the pool is every track the library holds for
    the genre's top artists, so a playlist can introduce something by an artist
    the owner clearly loves and has not played yet.  The row says so in
    :func:`explain`.
    """

    track_id: int
    name: str
    artist_id: int
    artist_name: str
    artist_plays: int
    track_plays: int
    spotify_uri: str | None = None
    duration_ms: int | None = None


@dataclass(frozen=True)
class PlaylistRow:
    """One row of the generated playlist, with the reason it is on it."""

    track_id: int
    name: str
    artist_id: int
    artist_name: str
    artist_plays: int
    track_plays: int
    spotify_uri: str | None = None
    duration_ms: int | None = None

    @property
    def why(self) -> str:
        """The row's own sentence, naming the two numbers it was drawn by."""
        return explain(
            artist_name=self.artist_name,
            artist_plays=self.artist_plays,
            track_plays=self.track_plays,
        )


def _as_int(value: Any) -> int:
    """*value* as an ``int``, with ``Decimal``/``None`` handled like the service."""
    if value is None:
        return 0
    if isinstance(value, Decimal):
        return int(value)
    return int(value)


def affine_artists(rows: Sequence[Any]) -> list[AffinityArtist]:
    """Map SQL rows onto :class:`AffinityArtist`, keeping the statement's order.

    The order is the query's (``plays DESC, artist_id``) and is not re-sorted
    here: the weighting and the displayed ranking have to be the same order, and
    having one place decide it is what keeps them so.
    """
    return [
        AffinityArtist(
            artist_id=_as_int(row["artist_id"]),
            name=row["artist_name"] or "",
            plays=_as_int(
                row["artist_plays"] if "artist_plays" in row else row["plays"]
            ),
        )
        for row in rows
    ]


def candidates_from_rows(rows: Sequence[Any]) -> list[PlaylistCandidate]:
    """Map SQL rows onto :class:`PlaylistCandidate`, keeping the pool's order."""
    return [
        PlaylistCandidate(
            track_id=_as_int(row["track_id"]),
            name=row["name"],
            artist_id=_as_int(row["artist_id"]),
            artist_name=row["artist_name"] or "",
            artist_plays=_as_int(row["artist_plays"]),
            track_plays=_as_int(row["track_plays"]),
            spotify_uri=row["spotify_uri"],
            duration_ms=(
                None if row["duration_ms"] is None else _as_int(row["duration_ms"])
            ),
        )
        for row in rows
    ]


def allocate_slots(weights: Sequence[int], slots: int) -> tuple[int, ...]:
    """Apportion *slots* across *weights* — largest remainder, ties by order.

    The rule, stated once so the docstring and the tests agree: each artist's
    exact quota is ``slots * weight / sum(weights)``; every artist receives its
    quota rounded down; the slots that remain are handed out one each to the
    artists with the largest fractional part, ties broken by the larger weight
    and then by position (the affinity order).  The result therefore always sums
    to exactly ``slots`` (never more, never fewer) and no artist is moved ahead
    of another by anything but its own weight.

    ``slots <= 0`` or an all-zero weight list apportions nothing, and a weight
    list shorter than the slot count cannot do otherwise — the caller hands the
    unfilled slots on.
    """
    if slots <= 0 or not weights:
        return tuple(0 for _ in weights)
    total = sum(weight for weight in weights if weight > 0)
    if total <= 0:
        return tuple(0 for _ in weights)
    quotas = [slots * max(0, weight) / total for weight in weights]
    apportioned = [int(quota) for quota in quotas]
    remaining = slots - sum(apportioned)
    order = sorted(
        range(len(weights)),
        key=lambda index: (
            -(quotas[index] - apportioned[index]),
            -weights[index],
            index,
        ),
    )
    for index in order[: max(0, remaining)]:
        apportioned[index] += 1
    return tuple(apportioned)


def build_playlist(
    artists: Sequence[AffinityArtist],
    candidates: Sequence[PlaylistCandidate],
    limit: int = DEFAULT_PLAYLIST_SIZE,
) -> list[PlaylistRow]:
    """The generated playlist: *limit* rows weighted toward the top artists.

    ``artists`` is the affinity ranking (the owner's top artists in the genre,
    most plays first) and ``candidates`` the pool the query read for those
    artists, each artist's own tracks already ordered most-played-first.  The
    result keeps the affinity order — one block per artist, best artist first —
    so the weighting is legible in the list itself.

    Two things the plain allocation cannot guarantee and this function does:

    * an artist with fewer candidate tracks than its share cannot fill it, and
      the unfilled slots are handed to the next artists in affinity order rather
      than dropped (the playlist is the requested size whenever the pool is);
    * the same inputs always produce the same list, because every tie is broken
      by ids and by position rather than by set iteration order.
    """
    size = playlist_size(limit)
    ranking = list(artists)
    pools: dict[int, list[PlaylistCandidate]] = {
        artist.artist_id: [] for artist in ranking
    }
    for candidate in candidates:
        pool = pools.get(candidate.artist_id)
        if pool is not None:
            pool.append(candidate)
    for pool in pools.values():
        pool.sort(key=lambda candidate: (-candidate.track_plays, candidate.track_id))

    shares = list(allocate_slots([artist.plays for artist in ranking], size))
    taken = [
        min(shares[index], len(pools[artist.artist_id]))
        for index, artist in enumerate(ranking)
    ]

    # Redistribution: the slots an artist's pool could not fill go to the next
    # artists in affinity order that still have unselected tracks, one per pass,
    # until the list is the requested size or the pool is exhausted.
    leftover = size - sum(taken)
    while leftover > 0:
        moved = False
        for index, artist in enumerate(ranking):
            if leftover == 0:
                break
            if taken[index] < len(pools[artist.artist_id]):
                taken[index] += 1
                leftover -= 1
                moved = True
        if not moved:
            break

    rows: list[PlaylistRow] = []
    for index, artist in enumerate(ranking):
        for candidate in pools[artist.artist_id][: taken[index]]:
            rows.append(
                PlaylistRow(
                    track_id=candidate.track_id,
                    name=candidate.name,
                    artist_id=candidate.artist_id,
                    artist_name=candidate.artist_name,
                    artist_plays=candidate.artist_plays,
                    track_plays=candidate.track_plays,
                    spotify_uri=candidate.spotify_uri,
                    duration_ms=candidate.duration_ms,
                )
            )
    return rows


def explain(*, artist_name: str, artist_plays: int, track_plays: int) -> str:
    """The sentence a playlist row gives for why it is on the list.

    Both numbers are the row's own: the artist's plays *in this genre* (what the
    weighting is made of) and the track's own plays, which may honestly be zero
    — the pool is the artist's catalogue, not only what has been heard.
    """
    heard = (
        f"you have played it {track_plays} times"
        if track_plays
        else "you have not played it yet"
    )
    return (
        f"{artist_name} is one of your top artists in this genre with "
        f"{artist_plays:,} plays in it; {heard}."
    )


def allocation_sentence(rows: Sequence[PlaylistRow]) -> str:
    """What the allocation did, in the rows' own numbers.

    Written from the finished list rather than from the weights, so the sentence
    cannot claim a distribution the rows do not have.
    """
    if not rows:
        return "No track was drawn for this genre."
    counts: dict[str, int] = {}
    order: list[str] = []
    for row in rows:
        if row.artist_name not in counts:
            counts[row.artist_name] = 0
            order.append(row.artist_name)
        counts[row.artist_name] += 1
    pieces = [
        f"{counts[name]} from {name}" if counts[name] > 1 else f"1 from {name}"
        for name in order
    ]
    return (
        f"{len(rows)} tracks across {len(order)} "
        f"{'artist' if len(order) == 1 else 'artists'}, "
        f"apportioned by your plays in the genre: " + ", ".join(pieces) + "."
    )


def exclusion_sentence(exclusion: Any) -> str:
    """The KI-011 count E-4's third criterion requires to be *shown*.

    ``exclusion`` is a :class:`spotify_ai.analytics.schemas.GenreExclusion` — or
    anything with the same three attributes.  Both numbers are printed because a
    bare total is unreadable: "1,590 artists" is alarming until "of 4,540" is
    beside it.  The count moves as F-13's second source drains its queue, which
    is exactly why it is read live and not transcribed from the issue.
    """
    genreless = _as_int(getattr(exclusion, "genreless_artists", 0))
    played = _as_int(getattr(exclusion, "played_artists", 0))
    floor = _as_int(getattr(exclusion, "min_plays", 1))
    share = getattr(exclusion, "percentage", None)
    percent = f" ({share} %)" if share else ""
    return (
        f"{genreless:,} of the {played:,} artists you have played at least "
        f"{floor} times{percent} carry no genre at all, so no genre playlist can "
        "include them — that is KI-011, and F-13's second genre source is what "
        "shrinks the number."
    )


def genre_menu_share(genre: Any) -> str:
    """One genre row's own line: the play count the criterion asks to be shown.

    The count is stated with its unit and its window, because "28,008" alone is
    not a count of anything — and the window (the whole history) is the one the
    query names, not a trailing one that would answer against the wall clock.
    """
    plays = _as_int(getattr(genre, "plays", 0))
    artists = _as_int(getattr(genre, "artists", 0))
    hours = getattr(genre, "hours", 0.0)
    return (
        f"{plays:,} plays over your whole history, from {artists:,} "
        f"{'artist' if artists == 1 else 'artists'} "
        f"({float(hours or 0.0):,.1f} h)."
    )


def top_artist_sentence(artist: Any, *, rank: int) -> str:
    """One affinity row's own line: why this artist is high in the ranking."""
    plays = _as_int(getattr(artist, "plays", 0))
    return (
        f"#{rank} in this genre — {plays:,} of your plays are in it. "
        "The playlist's weight is this number."
    )


def missing_genre_reason(genre: str) -> str:
    """The reason a picked genre has nothing behind it.

    A genre with no plays is not a failure: the tag exists in the URL because
    the owner typed or linked it, and this library has no plays whose artist
    carries it — so it says that, rather than showing an empty list as if the
    genre were real here.
    """
    return (
        f"No artist in this library carries the genre {genre!r}, so there are no "
        "plays to count and nothing to weight a playlist by. Pick one of the "
        "genres below — they are the tags this library actually has."
    )


def no_genres_reason() -> str:
    """What the surface says when the library has no genre tags at all."""
    return (
        "No artist in this library carries a genre tag yet, so there is nothing "
        "to pick. F-13's second genre source is what fills them (KI-011)."
    )
