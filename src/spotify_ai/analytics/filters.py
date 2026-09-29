"""The track-filter vocabulary, resolved out of a query string (roadmap **D-4**).

D-4 names six filters — BPM range, genre, mood, popularity, release decade,
release year — and asks three things of them: that each is a URL parameter, that
they compose with each other, and that the count follows.  This module is the
half of that which is not SQL: the parameter names, what a value has to be to be
usable, and how a set of them becomes the chips a phone taps.

**A filter is a predicate over a *track*.**  Every one of the six is a column on
a track's own row or its artist's: ``track_features.tempo`` for BPM,
``energy``/``valence`` for mood (the same quadrant cut C-3 draws),
``artists.genres`` for genre, ``artists.popularity`` for popularity, and
``tracks.release_date`` for the two release filters.  Each surface therefore
applies the same object to the rows it lists — the playlist detail to the
playlist's tracks, the library grid to the playlists that *contain* a matching
track — and no surface re-implements a filter.

**What the live schema can and cannot answer (measured 2026-09-28).**
``track_features`` carries tempo for 79,560 of 84,205 tracks, so BPM and mood
narrow.  ``artists.genres`` is populated for 3,266 of 19,646 artists (605
distinct tags) and ``artists.popularity`` for 5,026 of them, so those two filters
are honest about being narrow: an artist with no popularity has *no* popularity
and a track whose artist carries none is excluded rather than read as ``0``.
**No release date exists anywhere in the schema** — not on ``tracks``, not on
``albums`` — which is why the two release parameters resolve as *requested and
unavailable* here and are never silently dropped; see
:data:`spotify_ai.db.queries.RELEASE_DATE_COLUMN_AVAILABLE`.

**Falling back is stated, never silent.**  The discipline is D-1's: an
unrecognised value is not an error, it resolves to *no filter* and the response
says which value it could not use.  A reader who hand-edits the URL gets a page
that explains itself rather than a page that quietly shows something else.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from spotify_ai.db import queries as db_queries

#: The six filters' URL parameters, in the order the roadmap and the sheet
#: render them.  ``bpm_min``/``bpm_max`` are the one *pair*: a range is two
#: parameters because a boundary can be given alone (``?bpm_min=120`` is "120 and
#: up"), and because a single ``bpm=120-140`` would have to be parsed twice.
FILTER_PARAMS: tuple[str, ...] = (
    "bpm_min",
    "bpm_max",
    "genre",
    "mood",
    "popularity_min",
    "decade",
    "year",
)

#: The BPM chips, as ``(label, floor, ceiling)``.  Presets rather than a free
#: range alone: a phone taps one, and the free range stays reachable through the
#: sheet's form.  The edges are round numbers a listener would name, not the
#: data's own quantiles — a filter says what it asks for.
BPM_PRESETS: tuple[tuple[str, float | None, float | None], ...] = (
    ("Under 90", None, 90.0),
    ("90–119", 90.0, 119.0),
    ("120–149", 120.0, 149.0),
    ("150+", 150.0, None),
)

#: The popularity chips.  Artist popularity is Spotify's 0–100 score; these three
#: cuts read as ordinary language rather than as a score, and the exact floor
#: stays reachable as ``?popularity_min=55``.
POPULARITY_PRESETS: tuple[tuple[str, int], ...] = (
    ("≥ 40", 40),
    ("≥ 60", 60),
    ("≥ 80", 80),
)

#: The decade chips: a decade start, rendered as ``1990s``.  The dataset spans
#: play history back to 2009 and the catalogue's own years are unknown, so the
#: list runs from the vinyl era to the present rather than from the data.
DECADES: tuple[int, ...] = (1950, 1960, 1970, 1980, 1990, 2000, 2010, 2020)

#: How many genre tags the sheet offers as chips.  The library holds 605 distinct
#: tags; eight is what a phone shows without scrolling, and the form's field
#: takes any of the rest.  The tags are read from the data
#: (:func:`spotify_ai.analytics.service.AnalyticsService.genre_tags`), so a chip
#: always names a tag the library actually carries.
GENRE_OPTION_LIMIT = 8

#: The bounds a value has to fall inside to be *usable*.  Outside them the value
#: is not a filter this schema can answer (a 900 BPM track does not exist and a
#: year 12000 is not a year), so it resolves to no filter and the page says so —
#: the same fallback D-1's sort and filter take.
BPM_FLOOR = 0.0
BPM_CEILING = 400.0
POPULARITY_RANGE = (0, 100)
YEAR_RANGE = (1900, 2100)
DECADE_RANGE = (1900, 2090)

#: The two parameters the schema has no column to apply, read through the flag
#: that owns that fact.  ``release_date`` is the column D-4's roadmap row names;
#: until it exists these two are accepted as parameters, echoed back and stated as
#: unavailable rather than dropped — an acceptance line that says "each filter is
#: a URL parameter" is satisfied for them, and the half that needs a column is the
#: owner's (see the flag's own docstring).
RELEASE_PARAMS: tuple[str, ...] = ("decade", "year")

#: The parameters as a form label or a notice names them.  The *values* are the
#: URL spellings (:data:`FILTER_PARAMS`) and these are the words a reader sees;
#: one table, so a parameter cannot be renamed in the URL and keep an old label
#: in the sheet.
FILTER_LABELS: dict[str, str] = {
    "bpm_min": "BPM from",
    "bpm_max": "BPM to",
    "genre": "Genre",
    "mood": "Mood",
    "popularity_min": "Artist popularity at least",
    "decade": "Release decade",
    "year": "Release year",
}


def unavailable_params() -> tuple[str, ...]:
    """The filter parameters this schema cannot apply right now.

    Read through :mod:`spotify_ai.db.queries` *at call time* rather than bound at
    import: the flag is how the owner turns the release filters on the day the
    column exists, and a value copied into this module at import would keep
    answering "unavailable" after that flips it.
    """
    if db_queries.RELEASE_DATE_COLUMN_AVAILABLE:
        return ()
    return RELEASE_PARAMS


def _format_number(value: float | int) -> str:
    """A bound value as the URL spells it — ``120``, not ``120.0``.

    The URL is the state, so it should read the way a person would type it; a
    float that is whole renders without the decimal point.
    """
    number = float(value)
    return str(int(number)) if number.is_integer() else f"{number:g}"


@dataclass(frozen=True)
class TrackFilters:
    """One resolved, *applicable* set of track filters (D-4).

    Only usable values live here: a value that fell back is in
    :class:`ResolvedFilters` and never in this object, which is what lets
    :attr:`is_active` mean "there is a predicate to apply" — the property every
    surface uses to decide whether to narrow at all.  A year or decade is never
    set here while :func:`unavailable_params` names them, because
    :func:`spotify_ai.db.queries.track_filter_sql` refuses a release filter it
    cannot answer rather than quietly ignoring it.
    """

    bpm_min: float | None = None
    bpm_max: float | None = None
    genre: str | None = None
    mood: str | None = None
    popularity_min: int | None = None
    decade: int | None = None
    year: int | None = None

    @property
    def is_active(self) -> bool:
        """Whether anything at all is narrowed by this object."""
        return any(
            value is not None
            for value in (
                self.bpm_min,
                self.bpm_max,
                self.genre,
                self.mood,
                self.popularity_min,
                self.decade,
                self.year,
            )
        )

    def params(self) -> dict[str, str]:
        """The applied filters as URL parameters, in :data:`FILTER_PARAMS` order."""
        pairs: dict[str, str] = {}
        if self.bpm_min is not None:
            pairs["bpm_min"] = _format_number(self.bpm_min)
        if self.bpm_max is not None:
            pairs["bpm_max"] = _format_number(self.bpm_max)
        if self.genre is not None:
            pairs["genre"] = self.genre
        if self.mood is not None:
            pairs["mood"] = self.mood
        if self.popularity_min is not None:
            pairs["popularity_min"] = _format_number(self.popularity_min)
        if self.decade is not None:
            pairs["decade"] = _format_number(self.decade)
        if self.year is not None:
            pairs["year"] = _format_number(self.year)
        return pairs

    def labels(self) -> tuple[str, ...]:
        """The applied filters as short phrases, for the sheet's state line.

        A chip the user tapped has to be visible somewhere or the URL is the only
        place the state exists; these are the phrases the summary and the page
        print.
        """
        phrases: list[str] = []
        if self.bpm_min is not None or self.bpm_max is not None:
            low = _format_number(self.bpm_min) if self.bpm_min is not None else ""
            high = _format_number(self.bpm_max) if self.bpm_max is not None else ""
            if low and high:
                phrases.append(f"{low}–{high} BPM")
            elif low:
                phrases.append(f"{low}+ BPM")
            else:
                phrases.append(f"under {high} BPM")
        if self.genre:
            phrases.append(f"genre {self.genre}")
        if self.mood:
            phrases.append(f"{self.mood} mood")
        if self.popularity_min is not None:
            phrases.append(f"artist popularity ≥ {self.popularity_min}")
        if self.decade is not None:
            phrases.append(f"{self.decade}s")
        if self.year is not None:
            phrases.append(str(self.year))
        return tuple(phrases)


@dataclass(frozen=True)
class ResolvedFilters:
    """What a query string asked for, and what could be done with it (D-4).

    ``applied`` is the usable set.  ``requested`` is every non-blank filter
    parameter the URL carried, by name — the form re-submits them as hidden
    inputs so a chip and a submit cannot lose each other.  ``dropped`` names the
    parameters whose value could not be used (unparsable, or outside the bound),
    and ``unavailable`` names the valid ones this schema has nowhere to apply.
    Both are *stated* on the page: a filter that vanished without a word would be
    a lie about the list on screen.
    """

    applied: TrackFilters = field(default_factory=TrackFilters)
    requested: dict[str, str] = field(default_factory=dict)
    dropped: tuple[str, ...] = ()
    unavailable: tuple[str, ...] = ()
    range_swapped: bool = False

    @property
    def is_active(self) -> bool:
        """Whether a predicate will be applied (see :attr:`TrackFilters.is_active`)."""
        return self.applied.is_active

    def params(self) -> dict[str, str]:
        """The applied filters as URL parameters (see :meth:`TrackFilters.params`)."""
        return self.applied.params()

    def labels(self) -> tuple[str, ...]:
        """The applied filters as phrases (see :meth:`TrackFilters.labels`)."""
        return self.applied.labels()

    @property
    def is_empty(self) -> bool:
        """Whether the URL carried no filter parameter at all."""
        return not self.requested


@dataclass(frozen=True)
class FilterOption:
    """One chip: the label, and the whole filter state tapping it produces."""

    label: str
    params: dict[str, str]
    active: bool = False
    unavailable: bool = False


@dataclass(frozen=True)
class FilterGroup:
    """One group of chips — a legend and its options, in render order."""

    name: str
    legend: str
    options: tuple[FilterOption, ...]
    unavailable: bool = False


def _first(raw: Mapping[str, Any], name: str) -> str | None:
    """The trimmed value of *name* in *raw*, or ``None`` when it is blank.

    A blank parameter is the same as an absent one: ``?genre=`` asks for
    everything and must not read as "the genre whose name is empty".
    """
    value = raw.get(name)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _number(text: str) -> float | None:
    try:
        return float(text)
    except TypeError, ValueError:
        return None


def _whole_number(text: str) -> int | None:
    parsed = _number(text)
    if parsed is None or not parsed.is_integer():
        return None
    return int(parsed)


def resolve_track_filters(
    raw: Mapping[str, Any],
    *,
    moods: Sequence[str] | None = None,
) -> ResolvedFilters:
    """Resolve the six filters out of a query string (D-4).

    Every value is checked here rather than in the statement: a bad value is a
    URL a reader can fix and gets a sentence saying what was ignored, while the
    statement's own job is to refuse a *resolved* filter it cannot express (see
    ``track_filter_sql``).  ``moods`` is the mood vocabulary, defaulting to the
    database's own quadrants so a mood the mood map cannot draw is not a mood
    this filter offers.
    """
    vocabulary = tuple(moods) if moods is not None else db_queries.MOOD_QUADRANTS
    unavailable = unavailable_params()
    requested: dict[str, str] = {}
    dropped: list[str] = []
    for name in FILTER_PARAMS:
        value = _first(raw, name)
        if value is not None:
            requested[name] = value

    bpm_min_raw = requested.get("bpm_min")
    bpm_max_raw = requested.get("bpm_max")
    bpm_min = _number(bpm_min_raw) if bpm_min_raw is not None else None
    bpm_max = _number(bpm_max_raw) if bpm_max_raw is not None else None
    if bpm_min_raw is not None and bpm_min is None:
        dropped.append("bpm_min")
    if bpm_max_raw is not None and bpm_max is None:
        dropped.append("bpm_max")
    for name, value in (("bpm_min", bpm_min), ("bpm_max", bpm_max)):
        if value is not None and not BPM_FLOOR <= value <= BPM_CEILING:
            dropped.append(name)
            if name == "bpm_min":
                bpm_min = None
            else:
                bpm_max = None
    # A range given the wrong way round is a typo, not an empty result: the two
    # ends swap and the page says it swapped them, because a filter that answers
    # "0 tracks" to `?bpm_min=150&bpm_max=120` hides the mistake.
    range_swapped = False
    if bpm_min is not None and bpm_max is not None and bpm_min > bpm_max:
        bpm_min, bpm_max = bpm_max, bpm_min
        range_swapped = True

    genre = requested.get("genre")

    mood_raw = requested.get("mood")
    mood: str | None = None
    if mood_raw is not None:
        for candidate in vocabulary:
            if candidate.lower() == mood_raw.lower():
                mood = candidate
                break
        if mood is None:
            dropped.append("mood")

    popularity: int | None = None
    popularity_raw = requested.get("popularity_min")
    if popularity_raw is not None:
        popularity = _whole_number(popularity_raw)
        if popularity is None or not (
            POPULARITY_RANGE[0] <= popularity <= POPULARITY_RANGE[1]
        ):
            dropped.append("popularity_min")
            popularity = None

    decade: int | None = None
    decade_raw = requested.get("decade")
    if decade_raw is not None:
        # ``1990s`` is how a person writes a decade and ``1990`` is how the SQL
        # wants it; both are accepted.
        text = decade_raw[:-1] if decade_raw.lower().endswith("s") else decade_raw
        decade = _whole_number(text)
        if decade is None or not (
            DECADE_RANGE[0] <= decade <= DECADE_RANGE[1] and decade % 10 == 0
        ):
            dropped.append("decade")
            decade = None

    year: int | None = None
    year_raw = requested.get("year")
    if year_raw is not None:
        year = _whole_number(year_raw)
        if year is None or not YEAR_RANGE[0] <= year <= YEAR_RANGE[1]:
            dropped.append("year")
            year = None

    # The release filters are valid values the schema cannot apply.  They are not
    # "dropped" (the value is fine, the column is missing) and they do not enter
    # ``applied``: ``unavailable_params`` is the one place that decides, and the
    # page turns this tuple into the sentence it prints.
    # ``requested`` is what the sheet's form is prefilled from, so it is rewritten
    # in the vocabulary's own spelling wherever a value parsed: a mood asked for as
    # ``happy`` selects the ``Happy`` option (the quadrants are capitalised), a
    # decade asked for as ``1990s`` fills in ``1990``, and a reversed BPM pair fills
    # in the order it was read as.  A value that did *not* parse keeps what the
    # reader typed, because that is the value the notice names back to them.
    if bpm_min is not None:
        requested["bpm_min"] = _format_number(bpm_min)
    if bpm_max is not None:
        requested["bpm_max"] = _format_number(bpm_max)
    if mood is not None:
        requested["mood"] = mood
    if popularity is not None:
        requested["popularity_min"] = _format_number(popularity)
    if decade is not None:
        requested["decade"] = _format_number(decade)
    if year is not None:
        requested["year"] = _format_number(year)

    still_unavailable: list[str] = []
    for name in RELEASE_PARAMS:
        if name in unavailable and name in requested:
            still_unavailable.append(name)
    if "decade" in still_unavailable:
        decade = None
    if "year" in still_unavailable:
        year = None

    applied = TrackFilters(
        bpm_min=bpm_min,
        bpm_max=bpm_max,
        genre=genre,
        mood=mood,
        popularity_min=popularity,
        decade=decade,
        year=year,
    )
    return ResolvedFilters(
        applied=applied,
        requested=requested,
        dropped=tuple(dict.fromkeys(dropped)),
        unavailable=tuple(still_unavailable),
        range_swapped=range_swapped,
    )


def _bpm_options(resolved: ResolvedFilters) -> tuple[FilterOption, ...]:
    """The BPM chips: one per preset, then any, each clearing the other end."""
    options: list[FilterOption] = []
    applied = resolved.applied
    for label, floor, ceiling in BPM_PRESETS:
        params = _base_params(resolved, {"bpm_min", "bpm_max"})
        if floor is not None:
            params["bpm_min"] = _format_number(floor)
        if ceiling is not None:
            params["bpm_max"] = _format_number(ceiling)
        options.append(
            FilterOption(
                label=label,
                params=params,
                active=(applied.bpm_min == floor and applied.bpm_max == ceiling),
            )
        )
    return tuple(options)


def _base_params(resolved: ResolvedFilters, cleared: set[str]) -> dict[str, str]:
    """The applied filters with one group's keys removed.

    A chip carries *every* filter but the ones its own group owns, so tapping a
    genre keeps the BPM range and tapping "Any" in one group clears only that
    group.  This is what makes the six filters composable in the URL rather than
    only in the statement.
    """
    return {k: v for k, v in resolved.params().items() if k not in cleared}


def _popularity_options(resolved: ResolvedFilters) -> tuple[FilterOption, ...]:
    applied = resolved.applied
    options: list[FilterOption] = []
    for label, floor in POPULARITY_PRESETS:
        params = _base_params(resolved, {"popularity_min"})
        params["popularity_min"] = _format_number(floor)
        options.append(
            FilterOption(
                label=label, params=params, active=applied.popularity_min == floor
            )
        )
    return tuple(options)


def _mood_options(
    resolved: ResolvedFilters, moods: Sequence[str]
) -> tuple[FilterOption, ...]:
    applied = resolved.applied
    options: list[FilterOption] = []
    for mood in moods:
        params = _base_params(resolved, {"mood"})
        params["mood"] = mood
        options.append(
            FilterOption(label=mood, params=params, active=applied.mood == mood)
        )
    return tuple(options)


def _genre_options(
    resolved: ResolvedFilters, tags: Sequence[str]
) -> tuple[FilterOption, ...]:
    applied = resolved.applied
    options: list[FilterOption] = []
    for tag in tags:
        params = _base_params(resolved, {"genre"})
        params["genre"] = tag
        options.append(
            FilterOption(label=tag, params=params, active=applied.genre == tag)
        )
    return tuple(options)


def _release_options(resolved: ResolvedFilters) -> tuple[FilterOption, ...]:
    """The decade chips — marked unavailable while the schema has no column.

    They are real links on purpose: a filter the roadmap asks for is a URL
    parameter whether or not this schema can answer it, and following one teaches
    the reader *why* it cannot (the page states the missing column) instead of
    showing a control that pretends the filter does not exist.  ``unavailable``
    is what the template renders as a stated, visibly-inert chip.
    """
    applied = resolved.applied
    unavailable = bool(unavailable_params())
    options: list[FilterOption] = []
    for decade in DECADES:
        params = _base_params(resolved, {"decade", "year"})
        params["decade"] = _format_number(decade)
        options.append(
            FilterOption(
                label=f"{decade}s",
                params=params,
                active=applied.decade == decade,
                unavailable=unavailable,
            )
        )
    return tuple(options)


def _any_option(resolved: ResolvedFilters, cleared: set[str]) -> FilterOption:
    """The "Any" chip: this group's keys removed, everything else kept."""
    return FilterOption(
        label="Any",
        params=_base_params(resolved, cleared),
        active=not any(key in resolved.params() for key in cleared),
    )


def option_groups(
    resolved: ResolvedFilters,
    *,
    genre_tags: Iterable[str] = (),
    moods: Sequence[str] | None = None,
) -> tuple[FilterGroup, ...]:
    """Every chip the sheet renders, grouped, with the state each one encodes (D-4).

    The groups are built here rather than in the template for the reason D-1
    gives for its labels: the vocabulary has one home, and a chip's meaning (the
    filter state it produces) is then a fact a test can assert without parsing
    HTML.
    """
    vocabulary = tuple(moods) if moods is not None else db_queries.MOOD_QUADRANTS
    tags = tuple(genre_tags)[:GENRE_OPTION_LIMIT]
    release_unavailable = bool(unavailable_params())
    groups: list[FilterGroup] = [
        FilterGroup(
            name="bpm",
            legend="Tempo",
            options=(_any_option(resolved, {"bpm_min", "bpm_max"}),)
            + _bpm_options(resolved),
        ),
        FilterGroup(
            name="genre",
            legend="Genre",
            options=(_any_option(resolved, {"genre"}),)
            + _genre_options(resolved, tags),
        ),
        FilterGroup(
            name="mood",
            legend="Mood",
            options=(_any_option(resolved, {"mood"}),)
            + _mood_options(resolved, vocabulary),
        ),
        FilterGroup(
            name="popularity",
            legend="Artist popularity",
            options=(_any_option(resolved, {"popularity_min"}),)
            + _popularity_options(resolved),
        ),
        FilterGroup(
            name="released",
            legend="Released",
            options=(_any_option(resolved, {"decade", "year"}),)
            + _release_options(resolved),
            unavailable=release_unavailable,
        ),
    ]
    return tuple(groups)
