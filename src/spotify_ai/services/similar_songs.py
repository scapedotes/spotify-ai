"""E-2 · Similar songs — the mood vocabulary, the ranking score, the D-3 handoff.

IMG-11 is a *Similar songs* list seeded by one track; IMG-12 is the mood list
that filters it.  This module is the item's single source of truth for the
parts that are vocabulary rather than query: the five moods of IMG-12, the
ranking's own arithmetic, the sentence each row owes the owner, and the address
the *Create playlist* button hands off to.

**The ranking.**  Two cosines, added:

    score = feature_similarity + VIBE_WEIGHT * vibe_similarity

``feature_similarity`` is the 12-d normalised feature space (migration 011)
and ``vibe_similarity`` is B-10's 128-d semantic vector.  The SQL in
:func:`spotify_ai.db.queries.similar_tracks` computes the same expression and
:func:`combined_score` recomputes it here, so the number a row shows and the
number that ordered it are one rule with one test (``tests/test_similar_songs.py``
compares them on live rows).  A candidate with no vibe vector contributes 0 to
the vibe term — cosine similarity's own neutral, so an unknown vector neither
buys a bonus nor loses one — and its row says so.

**The moods.**  IMG-12's list maps *directly* onto columns this database
already has (its own note: ``instrumentalness``, ``energy``, ``valence``,
``danceability``), which is why no new data was needed.  The image names the
moods, not the cut-offs: the thresholds below are this item's documented
default, and each one is stated on the screen beside the mood it belongs to
rather than left for the owner to guess.  Each keeps a large pool (measured
2026-09-28 over the 79,560 tracks with features: ``energy ≥ 0.70`` 40.6 %,
``danceability ≥ 0.70`` 35.8 %, ``instrumentalness ≥ 0.50`` 20.0 %,
``valence ≥ 0.70`` 18.2 %), so a mood changes *which* tracks rank rather than
emptying the list.

**The handoff.**  IMG-11's *Create playlist* is ``D-3``'s preview, not this
item's screen: D-3's row is *"from a playlist (or one track), generate a new
playlist … a preview precedes creation"*.  This module builds that address
(:func:`preview_url`) and reports whether the destination exists
(:func:`preview_available`) — E-2 hands off, it does not create.  D-3 has not
landed on this branch, so today the button renders disabled with the reason
stated instead of pointing at a 404; the moment D-3 registers its route the
same page renders the handoff as a live link, and both states are pinned by
tests.  That is the item's one open dependency, recorded here and in its
report rather than simulated.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from spotify_ai.db.queries import (
    SIMILAR_DEFAULT_LIMIT,
    SIMILAR_MAX_LIMIT,
    SIMILAR_VIBE_WEIGHT,
)

#: The hub slug this item fills (``E-1``'s card for *Similar songs*).  The route
#: is ``{"discovery.HUB_PATH"}/{SURFACE_SLUG}``; the test that pins the card and
#: the screen to each other reads both, so a renamed slug cannot leave the hub
#: pointing at a 404.
SURFACE_SLUG = "similar"

#: The surface's name in ``web/surfaces.py`` — the id the offline shell names.
SURFACE_NAME = "similar-songs"


@dataclass(frozen=True)
class Mood:
    """One entry of IMG-12's mood list.

    ``column`` and ``threshold`` are the whole pre-filter: the SQL builder in
    :mod:`spotify_ai.db.queries` accepts a column only from
    :data:`spotify_ai.db.queries.SIMILAR_MOOD_COLUMNS`, so a mood is data here
    and never a fragment of SQL.  ``ANY`` has neither and filters nothing.
    """

    slug: str
    label: str
    summary: str
    icon: str
    column: str | None = None
    threshold: float | None = None

    @property
    def filters(self) -> bool:
        """Whether this mood restricts the candidate set at all."""
        return self.column is not None and self.threshold is not None

    @property
    def predicate_label(self) -> str:
        """The cut-off, in the words the screen shows: ``energy ≥ 0.70``."""
        if not self.filters:
            return "no filter — every track with audio features is a candidate"
        return f"{self.column} ≥ {self.threshold:.2f}"


#: IMG-12's list, in the image's own order: ``ANY``, ``INSTRUMENTALITY``,
#: ``ENERGETIC``, ``POSITIVENESS``, ``DANCEABLE``.  Single-select, which is why
#: the screen renders one row per entry rather than a set of checkboxes.
MOODS: tuple[Mood, ...] = (
    Mood(
        slug="any",
        label="ANY",
        summary="No pre-filter: rank the catalogue on the seed alone.",
        icon="M12 3v18M3 12h18M5.6 5.6l12.8 12.8M18.4 5.6 5.6 18.4",
    ),
    Mood(
        slug="instrumentality",
        label="INSTRUMENTALITY",
        summary="Tracks with little or no vocal in them.",
        icon="M9 18V5l10-2v13M9 18a3 3 0 1 1-6 0 3 3 0 0 1 6 0M19 16a3 3 0 1 1-6 0 3 3 0 0 1 6 0",
        column="instrumentalness",
        threshold=0.50,
    ),
    Mood(
        slug="energetic",
        label="ENERGETIC",
        summary="Tracks that come in loud and fast.",
        icon="M13 2 4 14h6l-1 8 9-12h-6l1-8z",
        column="energy",
        threshold=0.70,
    ),
    Mood(
        slug="positiveness",
        label="POSITIVENESS",
        summary="Bright, upbeat-sounding tracks.",
        icon="M12 7a5 5 0 1 0 0 10 5 5 0 0 0 0-10M12 1v2M12 21v2M4.2 4.2l1.4 1.4M18.4 18.4l1.4 1.4M1 12h2M21 12h2M4.2 19.8l1.4-1.4M18.4 5.6l1.4-1.4",
        column="valence",
        threshold=0.70,
    ),
    Mood(
        slug="danceable",
        label="DANCEABLE",
        summary="Tracks with a strong groove.",
        icon="M3 12h3l2-6 3 12 3-9 2 3h5",
        column="danceability",
        threshold=0.70,
    ),
)

#: ``slug`` → mood, for the route, the screen and the tests.
MOOD_BY_SLUG: dict[str, Mood] = {mood.slug: mood for mood in MOODS}

#: What the screen falls back to when no mood (or an unknown one) is named.
DEFAULT_MOOD = MOODS[0]


def mood_filter(slug: str | None) -> Mood:
    """The mood *slug* names, or :data:`DEFAULT_MOOD` for anything else.

    A greeting to an unknown mood is not an error worth an HTTP status: the
    screen is a pre-filter, ``ANY`` is its documented default, and a hand-typed
    ``?mood=`` that matches nothing must not 404 the whole surface.  Matching is
    case-insensitive so the URL the screen generates is not the only spelling
    that works.
    """
    if not slug:
        return DEFAULT_MOOD
    return MOOD_BY_SLUG.get(slug.strip().lower(), DEFAULT_MOOD)


def combined_score(
    feature_similarity: float | None, vibe_similarity: float | None
) -> float:
    """The ranking score: ``feature + VIBE_WEIGHT * vibe`` (missing terms → 0).

    The same expression :func:`spotify_ai.db.queries.similar_tracks` orders by.
    A missing *feature_similarity* contributes 0 too — the row is not ranked by
    a term it does not have — which is the only honest reading of a ``NULL``.
    """
    feature = max(feature_similarity or 0.0, 0.0)
    vibe = vibe_similarity or 0.0
    return feature + SIMILAR_VIBE_WEIGHT * vibe


def mood_evidence(row: Any, mood: Mood) -> float | None:
    """The candidate's own value in the mood's column, or ``None``.

    Reads a mapping or an object, so the same helper serves the SQL rows and
    the response models the page renders.
    """
    if not mood.filters or mood.column is None:
        return None
    value = (
        row.get(mood.column)
        if isinstance(row, dict)
        else getattr(row, mood.column, None)
    )
    return None if value is None else float(value)


def explain(
    *,
    feature_similarity: float,
    vibe_similarity: float | None,
    mood: Mood | None = None,
    mood_value: float | None = None,
    subject: str = "the seed",
) -> str:
    """Why this row is in the list — the evidence, one short paragraph.

    E-2's third criterion is *"each row says why"*, so the row names what was
    compared and how close it came:

    * both terms — ``"vibe-vector cosine 0.41 to the seed; 12-d feature cosine
      0.96 to the seed."``
    * no vibe vector — the same sentence, plus the absence: the row is ranked
      on features alone and says so rather than implying a comparison that did
      not happen (0.6 % of tracks carry a vector today; B-10 is the item that
      raises it).
    * a mood — the value that passed its cut-off, in the row's own numbers.

    ``subject`` is what the row says it was measured *against*.  It defaults to
    E-2's own words, and ``D-3`` passes its source instead — the same sentence,
    with the subject this item's ranking actually used, so a playlist-seeded
    row never claims a comparison against a seed it does not have.
    """
    clauses = [f"12-d feature cosine {feature_similarity:.2f} to {subject}"]
    if vibe_similarity is None:
        clauses.append("no vibe vector yet, so the vibe term does not apply")
    else:
        clauses.insert(0, f"vibe-vector cosine {vibe_similarity:.2f} to {subject}")
    why = "; ".join(clauses) + "."
    if mood is not None and mood.filters and mood_value is not None:
        why += f" {mood.label}: {mood.column} {mood_value:.2f} ≥ {mood.threshold:.2f}."
    return why


# ---------------------------------------------------------------------------
# The handoff to D-3's preview (IMG-11's green *Create playlist* button)
# ---------------------------------------------------------------------------

#: The screen D-3 owns.  D-3's row is *"Create similar: from a playlist (or one
#: track), generate a new playlist … a preview precedes creation"*, and this is
#: the address E-2 hands it: D-3's preview sits in the `/recommend` namespace the
#: app already owns.  **Documented default, not a fact about D-3**: D-3 has not
#: landed on this branch, so the path is this item's stated default and the
#: single place to change when D-3 names its own route.  E-2 never creates a
#: playlist and never writes to Spotify — it hands off.
D3_PREVIEW_PATH = "/recommend/similar"

#: The reason the screen gives when the destination does not exist yet.
D3_NOT_BUILT_REASON = (
    "D-3's preview does not exist on this branch yet, so there is nowhere to "
    "hand the selection to — the button is inert rather than pointing at a 404."
)


def _route_paths(app: Any) -> Iterator[str]:
    """Every path *app* serves, the routes behind an ``include_router`` included.

    FastAPI 0.139 keeps an ``include_router`` call as one wrapper route instead
    of flattening its children into ``app.router.routes``, so walking that list
    alone finds only the routes registered directly on the app and misses every
    route the application actually mounts through a router — which is all of
    them.  This walks the tree instead: a route's own ``routes`` (a ``Mount``) and
    the ``original_router`` of an include wrapper, with a seen-set so a router
    included twice cannot be walked twice.

    The bug this replaces was invisible to E-2's tests, which register their stub
    *directly* on a bare ``FastAPI()``; on the real app the answer was ``False``
    for a route the app really served.
    """
    stack = list(getattr(getattr(app, "router", None), "routes", ()) or ())
    seen: set[int] = set()
    while stack:
        route = stack.pop()
        if id(route) in seen:
            continue
        seen.add(id(route))
        path = getattr(route, "path", None)
        if isinstance(path, str):
            yield path
        for child in (
            getattr(route, "original_router", None),
            route if hasattr(route, "routes") else None,
        ):
            if child is not None:
                stack.extend(getattr(child, "routes", ()) or ())


def preview_available(app: Any) -> bool:
    """Whether *app* has registered D-3's preview route.

    Asked of the running application rather than assumed: the answer is a fact
    about the app, so the *Create playlist* control is a live handoff the moment
    D-3 lands and an honest, disabled control until then.
    """
    return any(path == D3_PREVIEW_PATH for path in _route_paths(app))


def preview_url(
    *, seed_track_id: int, mood: Mood, track_ids: tuple[int, ...] | list[int]
) -> str:
    """The handoff address: the seed, the mood and the ranked tracks, in order.

    The list is the *whole* input D-3's preview needs to regenerate what the
    owner was looking at — a handoff that dropped the mood would hand off a
    different list than the one on screen.  Order is preserved (it is the
    ranking) and the track ids are comma-separated rather than repeated, so the
    address stays one line for a 25-row list.
    """
    query = urlencode(
        {
            "seed": int(seed_track_id),
            "mood": mood.slug,
            "tracks": ",".join(str(int(track_id)) for track_id in track_ids),
        }
    )
    return f"{D3_PREVIEW_PATH}?{query}"


def create_playlist_handoff(
    app: Any,
    *,
    seed_track_id: int,
    mood: Mood,
    track_ids: tuple[int, ...] | list[int],
) -> dict[str, Any]:
    """The *Create playlist* control's state, as the template reads it.

    ``{"available": bool, "url": str | None, "reason": str | None}`` — one
    shape for both states, so the template has no branch to get wrong and a
    test can assert each half without a browser.
    """
    if not preview_available(app):
        return {"available": False, "url": None, "reason": D3_NOT_BUILT_REASON}
    return {
        "available": True,
        "url": preview_url(seed_track_id=seed_track_id, mood=mood, track_ids=track_ids),
        "reason": None,
    }


#: Re-exported so the service, the page and the tests read one default rather
#: than restating it (the same reason ``web/deep_links.py`` exports its scheme).
DEFAULT_LIMIT = SIMILAR_DEFAULT_LIMIT
MAX_LIMIT = SIMILAR_MAX_LIMIT
