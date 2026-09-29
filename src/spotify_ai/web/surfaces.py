"""Roadmap B-4 · the four states every data surface can render.

A *surface* is one region of a page that draws data: a ranked list, a chart,
the lifetime totals, the ingest table.  A phone loses connectivity constantly,
and the app used to answer that with either nothing at all or a raw error — a
blank card the owner cannot tell apart from a slow one.  B-4 makes the state of
every surface a stated fact instead.

The contract is one attribute, ``data-surface-state``, on the surface's own root
element, with one of four values:

===========  ==================================================================
``loading``  a request is in flight; this region is about to be filled
``ready``    the region holds data
``empty``    the read succeeded and there is nothing to show for this window
``error``    the region could not be read, and it says why
===========  ==================================================================

``empty`` and ``error`` are deliberately different: "you have not listened to
anything this month" and "we could not read your history" are different answers
and the owner acts differently on each.

Who resolves which state:

``ready``/``empty``
    The server, from the rows it was handed — ``surface_state(rows, db_offline)``
    below, and the same rule as the ``surface_state`` macro in
    ``templates/_macros.html`` that every partial imports.  Two languages, one
    rule: ``tests/test_offline_states.py`` pins the macro to this function, so
    the template half cannot drift from the registry.

``error``
    The server, when the startup probe already failed (``db_offline``): the
    region names the database rather than pretending the owner listened to
    nothing.  Also the client (``static/js/surface-state.js``) when a fragment
    request fails, which is the only way a *network* failure reaches a page whose
    HTML was already rendered.

``loading``
    The client, on ``htmx:beforeRequest``, and the server where a page already
    knows a fragment will arrive (``_stats_home.html``'s placeholders).

``SURFACES`` is the registry the offline shell and the tests read.  The shell
names every surface it cannot reach, and ``tests/test_offline_states.py`` renders
each partial and asserts its empty state — including that no template renders a
``data-surface`` this registry does not know, because a surface the shell has
never heard of is exactly the unexplained blank B-4 exists to remove.

What is *not* in this registry, and why: three pages draw a data region of their
own rather than through a partial — the library grid (``library.html``), the
memory list (``memory.html``) and the weekly digest (``digest.html``).  Each
already states its own degraded reason on the page (the ``degraded-banner``
block) and its own empty state, and two of them are drawn or re-drawn in the
browser, so folding them in here would mean rebuilding their empty behaviour
rather than stating it.  They are named here so the omission is a decision
somebody can revisit, not a surface the sweep quietly missed.
"""

from dataclasses import dataclass
from typing import Any

#: The four states, in the order a surface passes through them.
STATES: tuple[str, ...] = ("loading", "ready", "empty", "error")


@dataclass(frozen=True)
class Surface:
    """One data surface: where it renders, how it is named, what empty means."""

    #: The value of the root element's ``data-surface`` attribute.
    name: str
    #: The partial that renders it, relative to ``web/templates``.
    template: str
    #: The human name, used by the offline shell and by error copy.
    label: str
    #: What the surface says when the read succeeded and there is nothing.
    empty_message: str


SURFACES: tuple[Surface, ...] = (
    Surface(
        "stats-bar",
        "partials/_stats_bar.html",
        "Lifetime totals",
        "No listening data recorded yet.",
    ),
    Surface(
        "streak",
        "partials/_streak.html",
        "Listening streak",
        "No listening data available yet.",
    ),
    Surface(
        "top-artists",
        "partials/_top_artists.html",
        "Top artists",
        "No artist data available for this period.",
    ),
    Surface(
        "top-tracks",
        "partials/_top_tracks.html",
        "Top tracks",
        "No track data available for this period.",
    ),
    Surface(
        "genres",
        "partials/_genres.html",
        "Genre mix",
        "No genre data available.",
    ),
    Surface(
        "daily-trend",
        "partials/_daily_trend.html",
        "Daily trend",
        "No trend data available.",
    ),
    Surface(
        "platforms",
        "partials/_platforms.html",
        "Platform breakdown",
        "No platform data available.",
    ),
    Surface(
        "hourly-heatmap",
        "partials/_hourly_heatmap.html",
        "Hourly heatmap",
        "No hourly data available.",
    ),
    Surface(
        "listening-clock",
        "partials/_listening_clock.html",
        "Listening clock",
        "No listening clock data available.",
    ),
    Surface(
        "tempo-breakdown",
        "partials/_tempo_breakdown.html",
        "Tempo breakdown",
        "No tempo data available for this period.",
    ),
    Surface(
        "mood-map",
        "partials/_mood_map.html",
        "Mood map",
        "No audio-feature data available for this period, so there is nothing to plot.",
    ),
    Surface(
        "sound-radar",
        "partials/_sound_radar.html",
        "Recent-sound radar",
        "No track played in this period has a usable audio-feature row, so there is no radar to draw.",
    ),
    Surface(
        "explore-chart",
        "partials/_explore_chart.html",
        "Explorer chart",
        "No data available for the current selection.",
    ),
    Surface(
        "history",
        "partials/_history_rows.html",
        "Playback history",
        "No plays to show",
    ),
    Surface(
        "ingest-health",
        "partials/_ingest_health_table.html",
        "Ingest health",
        "No ingest categories are registered yet.",
    ),
    # E-2 · the ranked similar-songs list.  Registered rather than excluded (the
    # three surfaces the module docstring lists as outside the registry are ones
    # the browser draws from JSON): this list is server-rendered HTML that can
    # come back empty for four different reasons, so the offline shell has to be
    # able to name it and the four-state contract has to hold on it.
    Surface(
        "similar-songs",
        "partials/_similar_rows.html",
        "Similar songs",
        "No similar tracks to show for this seed.",
    ),
    # E-4 · one genre's generated playlist.  Registered for the same reason
    # E-2's list is: it is server-rendered HTML that can come back empty for
    # several different reasons (a genre with no plays, an artist pool whose
    # tracks are not held locally, a read that failed), so the offline shell has
    # to be able to name it and the four-state contract has to hold on it.
    Surface(
        "genre-explore",
        "partials/_genre_playlist.html",
        "Genre playlist",
        "No playlist for this genre yet.",
    ),
    # E-6 · the scored release list.  Server-rendered HTML that can be empty for
    # four different reasons (never ingested, nothing stored, nothing in the
    # window, all of it already in the catalogue), so it is registered for the
    # same reason E-2's list is: the shell can name it and the four-state
    # contract has to hold on it.
    Surface(
        "releases",
        "partials/_release_rows.html",
        "Releases",
        "No new releases from the artists you follow right now.",
    ),
    # E-5 · one artist's never-played tracks.  Registered for the same reason
    # E-2's and E-4's surfaces are: it is server-rendered HTML that can come back
    # empty for four different reasons — no taste to rank against, the whole
    # catalogue already played, unplayed tracks with no vector to measure, and a
    # read that failed — and "nothing came out" and "the database could not be
    # read" must stay different answers.
    Surface(
        "unknown-tracks",
        "partials/_unknown_rows.html",
        "Unknown tracks",
        "No unplayed track to show for this artist.",
    ),
    # D-3 · the proposed playlist a source generates.  Registered for E-2's and
    # E-4's reason, and for one more of its own: this is the *preview* the item's
    # third criterion demands, so the one state it may never render as a blank
    # card is the state where nothing could be computed — the empty and error
    # halves have to be told apart or the owner cannot tell "no track is close to
    # this source" from "we could not look".
    Surface(
        "create-similar",
        "partials/_create_similar_rows.html",
        "Create similar",
        "No track in the catalogue could be ranked against this source.",
    ),
    # E-7 · the Mood DJ stream.  Registered for E-2's reason (server-rendered
    # HTML that comes back empty for several distinct reasons) and one more: the
    # stream's own loop can empty it after a run of skips, and "you skipped
    # everything" is a different answer from "this mood had nothing" *and* from
    # "the database could not be read" — the three the row's empty state tells
    # apart.
    Surface(
        "mood-dj",
        "partials/_mood_dj_rows.html",
        "Mood DJ",
        "No picks to show for this seed and mood yet.",
    ),
    # F-3 · the now-playing strip.  Its empty state is the *read* one Spotify
    # answers with when no device is active anywhere — "nothing is playing right
    # now" — which is why the strip can be empty and still hold a transfer
    # control, and why an unreadable player state is the error state instead.
    Surface(
        "now-playing",
        "partials/_now_playing.html",
        "Now playing",
        "Nothing is playing right now.",
    ),
)

_BY_NAME = {surface.name: surface for surface in SURFACES}


def surface_state(rows: Any, db_offline: bool = False) -> str:
    """The state a surface is in, from the rows it was handed.

    This is the server's half of the contract, and the only place the rule
    lives.  ``db_offline`` wins over the rows: a read that could not happen is
    an ``error``, never an ``empty``, because telling the owner they listened to
    nothing is a different claim from telling them we could not look.
    """
    if db_offline:
        return "error"
    return "empty" if not rows else "ready"


def surface_names() -> tuple[str, ...]:
    """Every registered surface name, in registry order."""
    return tuple(surface.name for surface in SURFACES)


def surface_for(name: str) -> Surface:
    """The registered surface called *name*; ``KeyError`` if there is none."""
    return _BY_NAME[name]


def surface_label(name: str) -> str:
    """The human name of a surface, or the raw name when it is unregistered."""
    surface = _BY_NAME.get(name)
    return surface.label if surface else name
