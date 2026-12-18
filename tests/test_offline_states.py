"""B-4 · offline and degraded states as first-class UI.

Roadmap B-4's acceptance criteria, and where each one is measured here:

* *"with the network disabled the shell still renders and names what is
  unavailable"* — ``TestTheOfflineShell`` runs the real service worker in Node
  with the network failing, dispatches a navigation fetch event through the
  worker's own listener, and reads what a navigation gets back: the app shell,
  its tab bar, the offline connection state, and every registered data surface
  named one by one.
* *"every data surface has all four states"* — ``TestEverySurfaceHasFourStates``
  renders every partial in ``web/surfaces.py``'s registry in each of ``ready``,
  ``empty`` and ``error``, and pins the fourth (``loading``) to the two places
  it can come from: the ``surface_state_block`` macro and the in-flight hook in
  ``static/js/surface-state.js``.
* *"a test asserts each partial renders its empty state"* — the parametrized
  ``test_the_empty_state_names_why`` below, one case per surface.

Every partial is rendered through an environment that registers **no** B-4
global: if a template needed a Python function to resolve its own state, this
file's renders would raise ``UndefinedError`` and the contract would live in two
places.  ``test_the_template_macro_agrees_with_the_python_rule`` is what pins
the template half to ``surfaces.surface_state``.

What is deliberately *not* proven here, because it needs a browser: that CSS
paints the offline banner and that ``connection.js`` reacts to a real
``offline`` event.  ``tests/e2e/test_pwa_playwright.py`` is where a browser
would do that; the source-level pins below hold the wiring in place until a
browser test exercises it.
"""

import json
import re
import shutil
import subprocess
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from jinja2 import Environment, FileSystemLoader
from starlette.responses import HTMLResponse

from spotify_ai.analytics.provenance import build_daily_series
from spotify_ai.db.queries import RADAR_AXES
from spotify_ai.services.playback import (
    PlaybackDevice,
    PlaybackState,
    TrackInfo,
    build_strip,
)
from spotify_ai.web import pages, surfaces
from spotify_ai.web.deep_links import TEMPLATE_GLOBALS
from spotify_ai.web.surfaces import SURFACES, Surface, surface_state

WEB_DIR = Path(__file__).resolve().parents[1] / "src" / "spotify_ai" / "web"
TEMPLATES = WEB_DIR / "templates"
STATIC_DIR = WEB_DIR / "static"
SW = STATIC_DIR / "sw.js"
BASE = TEMPLATES / "base.html"
MACROS = TEMPLATES / "_macros.html"
COMPONENTS = STATIC_DIR / "css" / "components.css"
CONNECTION_JS = STATIC_DIR / "js" / "connection.js"
SURFACE_JS = STATIC_DIR / "js" / "surface-state.js"
PROBE = Path(__file__).resolve().parent / "fixtures" / "sw_shell_probe.js"

#: The tab bar's five destinations, read out of a rendered page below rather
#: than restated from ``base.html``.
TABBAR = re.compile(r'<nav class="tabbar".*?</nav>', re.S)
TABBAR_LINK = re.compile(
    r'<a class="tabbar-link[^"]*" href="([^"]+)"[^>]*>.*?'
    r'<span class="tabbar-label">([^<]+)</span>',
    re.S,
)

PARAMS = [pytest.param(surface, id=surface.name) for surface in SURFACES]


# ---------------------------------------------------------------------------
# fixtures: one context per surface, minimal and honest
# ---------------------------------------------------------------------------


def _history(rows: list[object]) -> SimpleNamespace:
    return SimpleNamespace(rows=rows, next_cursor=None, limit=20)


def _ready_state() -> PlaybackState:
    """A Connect device actively playing a catalogue track — F-3's ready state."""
    return PlaybackState(
        available=True,
        is_playing=True,
        device=PlaybackDevice(
            id="device-1",
            name="Pixel 9",
            kind="Smartphone",
            is_active=True,
            volume_percent=61,
        ),
        track=TrackInfo(
            spotify_id="4uLU6hMCjMI75M1A2tKUQC",
            uri="spotify:track:4uLU6hMCjMI75M1A2tKUQC",
            name="Bohemian Rhapsody",
            artists="Queen",
            album="A Night at the Opera",
            image_url="https://i.scdn.co/image/cover",
            duration_ms=354_000,
        ),
        progress_ms=41_000,
        read_at=datetime(2026, 9, 29, 9, 30, tzinfo=UTC),
    )


#: The context that renders each surface with nothing to show.  ``None`` and
#: ``[]`` are what the fragment routes hand a partial when their read answered
#: "nothing in this window", so these are the real inputs, not stand-ins.
EMPTY_CONTEXT: dict[str, dict[str, object]] = {
    "stats-bar": {"stats": None},
    "streak": {"streak": None},
    "top-artists": {"artists": []},
    "top-tracks": {"tracks": []},
    "genres": {"genres": []},
    "daily-trend": {"series": None},
    "platforms": {"platforms": []},
    "hourly-heatmap": {"patterns": []},
    "listening-clock": {"clock": None},
    "tempo-breakdown": {"tempo_breakdown": None},
    "mood-map": {"mood_map": None},
    "sound-radar": {"sound_radar": None},
    "explore-chart": {"chart_data": [], "chart_type": "bar", "period": 30},
    "history": {"history": _history([])},
    "ingest-health": {"health": []},
    "similar-songs": {"similar": SimpleNamespace(rows=[], empty_reason=None, limit=25)},
    "genre-explore": {
        "explore": SimpleNamespace(playlist=[], empty_reason=None, limit=25)
    },
    # E-6 · the release list: no rows, no recorded run — the state a store with no
    # ``new_releases`` row renders.
    "releases": {"releases": None},
    "unknown-tracks": {"tracks": SimpleNamespace(rows=[], empty_reason=None, limit=25)},
    "create-similar": {"plan": SimpleNamespace(rows=[], empty_reason=None, limit=25)},
    # E-7 · the Mood DJ stream: no picks yet, no reason recorded — the state a
    # session with an unread pool renders.
    "mood-dj": {"stream": SimpleNamespace(rows=[], empty_reason=None)},
    # F-3 · the now-playing strip with no reading.  That is the state a *hidden*
    # strip renders (the token does not carry the playback scope, so the reason
    # is the sentence under the surface) and the state an account with no device
    # anywhere renders — the same claim either way: nothing to show.
    "now-playing": {"now_playing": None},
}

#: The context that renders each surface with data — the third of the four
#: states, and the one most likely to be quietly broken by a state refactor.
READY_CONTEXT: dict[str, dict[str, object]] = {
    "stats-bar": {
        "stats": SimpleNamespace(
            total_plays=1234,
            total_hours=56.75,
            timespan_years=2.5,
            unique_artists=99,
            unique_tracks=321,
            avg_daily_plays=3.4,
        )
    },
    "streak": {
        "streak": SimpleNamespace(
            current_streak_days=3,
            longest_streak_days=9,
            streak_start=date(2026, 1, 1),
            streak_end=date(2026, 1, 3),
        )
    },
    "top-artists": {
        "artists": [
            SimpleNamespace(
                name="DJ Roxx", plays=189, hours=9.5, genre_hint="eurodance"
            )
        ]
    },
    "top-tracks": {
        "tracks": [
            SimpleNamespace(
                name="Roof Garden", artist_name="DJ Roxx", plays=42, hours=1.2
            )
        ]
    },
    "genres": {
        "genres": [SimpleNamespace(genre="eurodance", plays=400, percentage=32.5)]
    },
    "daily-trend": {
        # C-13 · the trend surface draws a calendar series now: three days of a
        # five-day window, so the ready state covers a real line and a real gap.
        "series": build_daily_series(
            [
                (date(2026, 1, 1), 100, 4.0),
                (date(2026, 1, 3), 60, 2.5),
                (date(2026, 1, 5), 20, 1.0),
            ],
            window_start=date(2026, 1, 1),
            window_end=date(2026, 1, 5),
            period_days=5,
            period_label="5 days",
        )
    },
    "platforms": {
        "platforms": [SimpleNamespace(platform="android", plays=800, hours=40.0)]
    },
    "hourly-heatmap": {
        "patterns": [SimpleNamespace(hour=17, plays=250, avg_duration_seconds=201.5)]
    },
    "listening-clock": {
        "clock": SimpleNamespace(
            hours=[SimpleNamespace(hour=hour, plays=10) for hour in range(24)],
            peak_hour=17,
            peak_plays=250,
            timezone="Europe/Berlin",
            headline_sentence="You press play most at 17:00",
        )
    },
    "tempo-breakdown": {
        "tempo_breakdown": SimpleNamespace(
            buckets=[
                SimpleNamespace(
                    bucket="slow",
                    label="Slow",
                    track_count=10,
                    play_count=20,
                    percentage=25.0,
                )
            ],
            period_days=30,
            period_label="last 30 days",
            mapped_tracks=40,
            played_tracks=45,
            excluded_tracks=5,
        )
    },
    "mood-map": {
        "mood_map": SimpleNamespace(
            mapped_tracks=1,
            period_days=30,
            period_label="last 30 days",
            played_tracks=2,
            excluded_tracks=1,
            points=[
                SimpleNamespace(
                    name="Roof Garden",
                    artist_name="DJ Roxx",
                    energy=0.8,
                    valence=0.9,
                    plays=42,
                    quadrant="Happy",
                )
            ],
            quadrants=[SimpleNamespace(name="Happy", count=1, share=100.0)],
        )
    },
    "sound-radar": {
        "sound_radar": SimpleNamespace(
            period_days=30,
            period_label="30 days",
            axes=[
                SimpleNamespace(
                    axis=axis,
                    label=axis.title(),
                    current=0.5,
                    previous=0.25,
                )
                for axis in RADAR_AXES
            ],
            current_tracks=41,
            current_plays=41,
            played_tracks=82,
            excluded_tracks=41,
            previous_tracks=4166,
            previous_plays=7059,
            previous_available=True,
        )
    },
    "explore-chart": {
        "chart_data": [
            SimpleNamespace(name="Roof Garden", artist_name="DJ Roxx", plays=42)
        ],
        "chart_type": "bar",
        "period": 30,
    },
    "history": {
        "history": _history(
            [
                SimpleNamespace(
                    play_id=1,
                    name="Roof Garden",
                    artist_name="DJ Roxx",
                    observed_at=datetime(2026, 1, 1, 17, 0),
                    observed_at_label="a day ago",
                    genre="eurodance",
                    source="api",
                    platform="android",
                    skipped=False,
                )
            ]
        )
    },
    "ingest-health": {
        "health": [
            SimpleNamespace(
                source="playlists",
                label="Playlists",
                stale=False,
                last_success_label="2 h ago",
                interval_label="every 15 min",
                overdue_label="",
            )
        ]
    },
    "similar-songs": {
        "similar": SimpleNamespace(
            rows=[
                SimpleNamespace(
                    track_id=7,
                    name="Roof Garden",
                    artist_name="DJ Roxx",
                    spotify_id=None,
                    spotify_uri=None,
                    score=1.25,
                    why="12-d feature cosine 0.97 to the seed.",
                )
            ],
            empty_reason=None,
            limit=25,
        )
    },
    "releases": {
        "releases": SimpleNamespace(
            rows=[
                SimpleNamespace(
                    album_id="2E6NHT6PZ4FJuEyRTqYCkz",
                    name="Night Drive",
                    artist_id=51,
                    artist_name="The Cure",
                    album_type="single",
                    release_date="2026-09-19",
                    total_tracks=2,
                    held_tracks=0,
                    already_held=False,
                    score=59.8,
                    spotify_url="https://open.spotify.com/album/2E6NHT6PZ4FJuEyRTqYCkz",
                    why="The Cure is #7 in your artist affinity (195 plays).",
                )
            ],
            empty_reason=None,
        )
    },
    "genre-explore": {
        "explore": SimpleNamespace(
            playlist=[
                SimpleNamespace(
                    track_id=11,
                    name="SUNNY",
                    artist_name="BROCKHAMPTON",
                    artist_id=3,
                    spotify_id=None,
                    spotify_uri=None,
                    artist_plays=2796,
                    track_plays=41,
                    why=(
                        "BROCKHAMPTON is one of your top artists in this genre "
                        "with 2,796 plays in it; you have played it 41 times."
                    ),
                )
            ],
            empty_reason=None,
            limit=25,
        )
    },
    "unknown-tracks": {
        "tracks": SimpleNamespace(
            rows=[
                SimpleNamespace(
                    track_id=59694,
                    name="Gotta Be A Star",
                    artist_name="Wiz Khalifa",
                    artist_id=11537,
                    album_id=None,
                    album_name="Show And Prove",
                    spotify_id=None,
                    spotify_uri=None,
                    duration_ms=240000,
                    similarity=0.9716,
                    why=(
                        "12-d feature cosine 0.9716 to the shape of what you "
                        "already like (the centroid of 270,778 plays). You have "
                        "never played this track."
                    ),
                )
            ],
            empty_reason=None,
            limit=25,
        )
    },
    "create-similar": {
        "plan": SimpleNamespace(
            rows=[
                SimpleNamespace(
                    track_id=42,
                    name="Roof Garden",
                    artist_name="DJ Roxx",
                    spotify_id=None,
                    spotify_uri=None,
                    score=1.0212,
                    why=(
                        "12-d feature cosine 0.97 to the seed; no vibe vector "
                        "yet, so the vibe term does not apply. Your taste model "
                        "rates DJ Roxx 0.42 of its strongest artist affinity."
                    ),
                )
            ],
            empty_reason=None,
            limit=25,
        )
    },
    # E-7 · the Mood DJ stream with one pick: the row's own why, a position and
    # the session's score, plus a skip link.
    "mood-dj": {
        "stream": SimpleNamespace(
            rows=[
                SimpleNamespace(
                    position=1,
                    track_id=11,
                    name="Roof Garden",
                    artist_name="DJ Roxx",
                    spotify_id=None,
                    spotify_uri=None,
                    score=1.05,
                    base_score=1.05,
                    penalty=0.0,
                    why="12-d feature cosine 0.97 to the seed.",
                )
            ],
            empty_reason=None,
        ),
        "skip_links": {11: "/discover/mood-dj?seed=94&skipped=11"},
    },
    # F-3 · the strip as the route builds it: the *real* view object from the
    # real module, because its fields (which control is the toggle, the quarter
    # marks, the seeded E-2 link) are computed rules rather than raw rows — a
    # hand-written stand-in would be a second version of them, and the one that
    # drifts would be the fixture.
    "now-playing": {"now_playing": build_strip(_ready_state(), seed_track_id=11213)},
}


def _context(name: str, *, db_offline: bool = False) -> dict[str, object]:
    """The empty context for *name*, with the database's state on top.

    ``db_offline`` is what every fragment route sets through ``_render``; it is
    the one input that turns a surface into its error state.
    """
    context: dict[str, object] = dict(EMPTY_CONTEXT[name])
    if db_offline:
        context["db_offline"] = True
    return context


def _environment() -> Environment:
    """The real render environment's shape, minus every B-4 global.

    ``jinja2.ext.do`` is here because ``pages.py`` needs it (the chart partials
    build SVG path strings with ``{% do parts.append(...) %}``); registering the
    E-10 link builder is what ``tests/test_action_row.py`` does for the same
    reason.  Nothing from ``surfaces.py`` is registered, on purpose.
    """
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES)),
        extensions=["jinja2.ext.do"],
        autoescape=True,
    )
    env.globals.update(TEMPLATE_GLOBALS)
    # The app's own row formatters (platform/source labels) live on
    # ``pages._jinja_env``; a harness that renders the same partial needs them,
    # or a template that formats its values fails here instead of in the app.
    from spotify_ai.web import pages as _pages

    env.filters.update(
        {
            name: func
            for name, func in _pages._jinja_env.filters.items()
            if name in {"platform_label", "source_label"}
        }
    )
    return env


def _render(template: str, context: dict[str, object]) -> str:
    """Render a partial through an environment with no B-4 global registered."""
    env = _environment()
    env.globals.update(TEMPLATE_GLOBALS)
    return env.get_template(template).render(**context)


def _render_macro(source: str, **context: object) -> str:
    """Render a fragment of Jinja in the same bare environment as the partials."""
    return _environment().from_string(source).render(**context)


def _state_of(html: str) -> str:
    match = re.search(r'data-surface-state="([a-z]+)"', html)
    assert match is not None, "no data-surface-state in the response"
    return match.group(1)


def _js_objects(source: str, name: str) -> list[dict[str, str]]:
    """The ``{ key: 'value' }`` entries of ``const NAME = [ ... ];`` in sw.js."""
    match = re.search(rf"const\s+{name}\s*=\s*\[(.*?)\];", source, re.S)
    assert match is not None, f"sw.js must declare {name}"
    return [
        dict(re.findall(r"(\w+):\s*'([^']*)'", entry))
        for entry in re.findall(r"\{(.*?)\}", match.group(1), re.S)
    ]


def _router_pages() -> list[str]:
    """Every full page the app serves — the router's own list, not a copy.

    The fragments (``/dashboard/stats-bar``, ``/history/rows`` …) live one
    segment deeper and are not pages; that is how they are told apart, exactly
    as ``tests/test_tab_nav.py`` does.
    """
    found = []
    for route in pages.router.routes:
        if "GET" not in getattr(route, "methods", set()):
            continue
        response_class = getattr(route, "response_class", None)
        if not isinstance(response_class, type) or not issubclass(
            response_class, HTMLResponse
        ):
            continue
        path = getattr(route, "path", "")
        if len([part for part in path.strip("/").split("/") if part]) <= 1:
            found.append(path)
    return sorted(found)


@pytest.fixture(scope="module")
def client() -> TestClient:
    """Every page, on a minimal app with the database reported unreachable.

    The shell is the same on every page — including the connection state this
    module is about — and ``db_available = False`` keeps the whole file
    hermetic: no database, no network, no server.
    """
    app = FastAPI()
    app.state.db_available = False
    app.include_router(pages.router)
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture(scope="module")
def shell() -> dict:
    """The worker's offline path, executed for real (skipped without Node)."""
    node = shutil.which("node")
    if node is None:
        pytest.skip(
            "node is not installed; the worker's offline path needs a JS engine"
        )
    assert node is not None
    result = subprocess.run(
        [node, str(PROBE), str(SW)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


# ---------------------------------------------------------------------------
# (a) one rule, stated twice, pinned together
# ---------------------------------------------------------------------------


class TestTheStateRule:
    """``ready``/``empty``/``error`` has exactly one meaning, in two languages."""

    @pytest.mark.parametrize(
        ("rows", "db_offline", "expected"),
        [
            ([], False, "empty"),
            (None, False, "empty"),
            ([1], False, "ready"),
            ("a row", False, "ready"),
            ([], True, "error"),
            ([1], True, "error"),
            (None, True, "error"),
        ],
    )
    def test_the_python_rule(self, rows, db_offline, expected) -> None:
        assert surface_state(rows, db_offline) == expected

    def test_the_four_states_are_the_documented_ones(self) -> None:
        assert surfaces.STATES == ("loading", "ready", "empty", "error")

    @pytest.mark.parametrize(
        ("expression", "context", "expected"),
        [
            ("empty", {"rows": []}, "empty"),
            ("empty", {"rows": None}, "empty"),
            ("ready", {"rows": [1]}, "ready"),
            ("error", {"rows": [1]}, "error"),
            ("error", {"rows": []}, "error"),
        ],
    )
    def test_the_template_macro_agrees_with_the_python_rule(
        self, expression: str, context: dict, expected: str
    ) -> None:
        """The macro and the function must answer identically, forever.

        Two render paths, two languages, one contract: this is the pin.  The
        macro is what every partial imports; the function is what the Python
        side and the offline shell's registry are written against.
        """
        macro = (
            '{% from "_macros.html" import surface_state with context %}'
            "{{ surface_state(rows, db_offline) }}"
        )
        rendered = _render_macro(
            macro, db_offline=expression == "error", **context
        ).strip()
        assert rendered == surface_state(context["rows"], expression == "error")
        assert rendered == expected

    def test_every_registered_surface_names_its_template_and_empty_message(
        self,
    ) -> None:
        assert SURFACES, "the registry cannot be empty"
        for surface in SURFACES:
            assert isinstance(surface, Surface)
            assert (TEMPLATES / surface.template).is_file(), surface.template
            assert surface.label and surface.empty_message
        names = [surface.name for surface in SURFACES]
        assert len(names) == len(set(names)), "duplicate surface name"


# ---------------------------------------------------------------------------
# (b) every data surface has all four states
# ---------------------------------------------------------------------------


class TestEverySurfaceHasFourStates:
    """The registry, one parametrized case per surface and per state."""

    @pytest.mark.parametrize("surface", PARAMS)
    def test_the_empty_state_names_why(self, surface: Surface) -> None:
        """B-4's own criterion: each partial renders its empty state."""
        html = _render(surface.template, _context(surface.name))
        assert f'data-surface="{surface.name}"' in html
        assert _state_of(html) == "empty"
        assert "ui-surface-state--empty" in html
        assert surface.empty_message in html
        assert 'role="status"' in html

    @pytest.mark.parametrize("surface", PARAMS)
    def test_the_error_state_says_the_database_could_not_be_read(
        self, surface: Surface
    ) -> None:
        html = _render(surface.template, _context(surface.name, db_offline=True))
        assert f'data-surface="{surface.name}"' in html
        assert _state_of(html) == "error"
        assert "ui-surface-state--error" in html
        assert 'role="alert"' in html
        assert "database" in html

    @pytest.mark.parametrize("surface", PARAMS)
    def test_the_ready_state_replaces_the_state_block(self, surface: Surface) -> None:
        html = _render(surface.template, READY_CONTEXT[surface.name])
        assert _state_of(html) == "ready"
        assert "ui-surface-state--empty" not in html
        assert "ui-surface-state--error" not in html

    @pytest.mark.parametrize("surface", PARAMS)
    def test_the_empty_and_error_states_are_not_the_same_claim(
        self, surface: Surface
    ) -> None:
        """``empty`` and ``error`` must differ in words, not only in a class.

        The defect B-4 exists to remove is a region that says "nothing here"
        when the truth is "we could not look": these two renders must not have
        the same body.
        """
        empty = _render(surface.template, _context(surface.name))
        error = _render(surface.template, _context(surface.name, db_offline=True))
        assert empty != error
        message = re.search(
            r'<p class="ui-surface-state-message">(.*?)</p>', error, re.S
        )
        assert message is not None, surface.name
        assert message.group(1).strip() not in empty

    def test_the_loading_state_renders_from_the_macro(self) -> None:
        html = _render_macro(
            '{% from "_macros.html" import surface_state_block with context %}'
            '{{ surface_state_block("loading", "Loading …", surface="top-tracks") }}'
        )
        assert 'data-surface-state="loading"' in html
        assert "ui-surface-state--loading" in html
        assert 'data-surface="top-tracks"' in html

    def test_the_server_renders_a_loading_state_where_a_fragment_will_arrive(
        self,
    ) -> None:
        """``loading`` is not client-only: ``_stats_home.html`` knows at render
        time that three panels are about to be filled, and says so rather than
        claiming "no artists" for a window nobody has read."""
        html = _render("partials/_stats_home.html", {"stats_home": None})
        assert html.count('data-surface-state="loading"') >= 3
        assert "Loading top artists…" in html
        assert "Loading top songs…" in html
        assert "Loading top genres…" in html

    def test_the_client_resolves_the_two_states_the_server_cannot(self) -> None:
        source = SURFACE_JS.read_text(encoding="utf-8")
        assert "htmx:beforeRequest" in source
        assert "'loading'" in source
        for event in ("htmx:responseError", "htmx:sendError", "htmx:timeout"):
            assert event in source, event
        assert "ui-surface-state--error" in source
        assert "closest('[data-surface]')" in source

    def test_a_surface_is_never_blank_when_it_has_no_data(self) -> None:
        """The whole point, stated as a property: no surface renders empty HTML.

        A partial that resolved to nothing would leave the page with no
        explanation at all — the defect ``_mood_map.html`` had before B-4.
        """
        for surface in SURFACES:
            html = _render(surface.template, _context(surface.name))
            assert html.strip(), surface.name
            assert "ui-surface-state-message" in html, surface.name


# ---------------------------------------------------------------------------
# (c) the visible connection state
# ---------------------------------------------------------------------------


class TestTheVisibleConnectionStatus:
    def test_every_page_shows_the_connection_state(self, client: TestClient) -> None:
        for path in _router_pages():
            response = client.get(path)
            assert response.status_code == 200, path
            body = response.text
            assert 'id="connection-status"' in body, path
            assert "data-connection-status" in body, path
            # The server can only report what was true when it rendered: this
            # HTML arrived over the network, so "online" is the honest default
            # and the script corrects it if the radio is already down.
            assert 'data-connection-state="online"' in body, path
            assert 'role="status"' in body, path
            assert 'aria-live="polite"' in body, path

    def test_the_status_says_what_it_means(self) -> None:
        html = _render("partials/_connection_status.html", {})
        assert "Connected" in html
        assert "data-connection-label" in html
        assert "data-connection-detail" in html
        # With scripting off the state cannot change, and the page says so
        # instead of keeping a stale "live" claim.
        assert "<noscript>" in html

    def test_the_status_is_visible_rather_than_hidden_by_default(self) -> None:
        css = COMPONENTS.read_text(encoding="utf-8")
        block = css[css.index(".ui-connection-status {") :]
        block = block[: block.index("}")]
        assert "display: none" not in block
        assert "visibility: hidden" not in block
        assert "display: flex" in block

    def test_the_base_template_loads_both_scripts(self) -> None:
        html = BASE.read_text(encoding="utf-8")
        assert "/static/js/connection.js" in html
        assert "/static/js/surface-state.js" in html
        assert '{% include "partials/_connection_status.html" %}' in html

    def test_losing_the_connection_marks_every_surface_stale(self) -> None:
        source = CONNECTION_JS.read_text(encoding="utf-8")
        assert "navigator.onLine" in source
        assert "addEventListener('online'" in source
        assert "addEventListener('offline'" in source
        assert "data-stale" in source
        assert "querySelectorAll('[data-surface]')" in source
        # It must not blank or rewrite the data: the last reading was not wrong,
        # only old.
        assert "removeChild" not in source
        assert "innerHTML" not in source

    def test_the_offline_status_is_styled_from_tokens(self) -> None:
        css = COMPONENTS.read_text(encoding="utf-8")
        assert '.ui-connection-status[data-connection-state="offline"]' in css
        assert '[data-surface][data-stale="true"]' in css
        assert re.search(r"#!?\s*[0-9a-fA-F]{3,8}\b|\brgba?\(", css) is None


# ---------------------------------------------------------------------------
# (d) the offline shell
# ---------------------------------------------------------------------------


class TestTheOfflineShell:
    def test_a_navigation_without_a_network_gets_the_app_shell(
        self, shell: dict
    ) -> None:
        """B-4's first criterion, run rather than read."""
        assert shell["fetch_listeners"] == 1
        assert shell["answered_without_network"] is True
        assert shell["status"] == 200
        assert shell["content_type"].startswith("text/html")
        assert shell["shell_has_doctype"] is True

    def test_the_shell_is_the_chrome_not_a_bare_notice(self, shell: dict) -> None:
        assert shell["shell_has_nav"] is True
        assert shell["shell_has_tabbar"] is True
        assert shell["shell_bytes"] > 1000, "a notice, not a shell"

    def test_the_shell_names_every_unavailable_surface(self, shell: dict) -> None:
        assert shell["shell_connection_state"] == "offline"
        assert shell["shell_unavailable_named"] == len(surfaces.SURFACES)
        assert shell["offline_surfaces"] == [
            {"name": surface.name, "label": surface.label} for surface in SURFACES
        ]

    def test_the_shell_serves_its_stylesheets_out_of_the_precache(
        self, shell: dict
    ) -> None:
        """Both halves of "cache-first": the stylesheet is answered with the
        network down, and it is the cached copy that answers."""
        assert shell["shell_assets_precached"] is True
        assert shell["shell_assets"], "the shell must link the cached stylesheets"
        assert shell["asset_answered_offline"] is True
        assert shell["asset_body"] == "CACHED-STYLESHEET"

    def test_the_shell_navigation_is_the_tab_bar(
        self, shell: dict, client: TestClient
    ) -> None:
        """The shell's nav is the app's nav, parsed from both sides."""
        page = client.get("/").text
        bar = TABBAR.search(page)
        assert bar is not None
        expected = [
            {"href": href, "label": label}
            for href, label in TABBAR_LINK.findall(bar.group(0))
        ]
        assert expected, "the tab bar rendered no links"
        assert shell["destinations"] == expected

    def test_the_registry_is_pinned_without_a_javascript_engine(self) -> None:
        """The same pin, textually, so it holds wherever Node is absent."""
        source = SW.read_text(encoding="utf-8")
        offline = _js_objects(source, "OFFLINE_SURFACES")
        assert offline == [
            {"name": surface.name, "label": surface.label} for surface in SURFACES
        ]
        destinations = _js_objects(source, "SHELL_DESTINATIONS")
        # The Discover tab has landed on ``/discover`` since E-1 moved it off
        # ``/recommend`` (``base.html``); the shell's own copy of the five
        # destinations had been left behind, which is exactly the divergence this
        # pin exists to catch.
        assert [entry["href"] for entry in destinations] == [
            "/dashboard",
            "/library",
            "/discover",
            "/",
            "/memory",
        ]

    def test_the_worker_still_refuses_to_cache_a_document(self) -> None:
        """B-3's policy, unchanged by B-4: the shell is generated, not stored.

        There are now two ``cache.put`` sites — the precache and the
        stale-while-revalidate refresh — and both must live inside
        ``cacheFirst``: the asset fetch handler.  A ``cache.put`` reachable from
        the navigation branch would store a document, which is the thing the
        count was standing in for.
        """
        source = SW.read_text(encoding="utf-8")
        assert source.count("cache.put(") == 2, (
            "a third cache-write site needs the document guard re-checked"
        )
        navigation = re.search(r"function networkFirst\(.*?\n\}", source, re.S)
        assert navigation is not None
        assert "cache.put(" not in navigation.group(0)
        # The two writes are the precache (install) and the asset refresh
        # (cacheFirst); both hold /static/ files, never a page.
        macro = re.search(r"function cacheFirst\(.*?\n\}", source, re.S)
        refresh = macro.group(0) if macro else ""
        assert "cache.put(" in refresh
        assert "text/html" in source  # the accept guard in isCacheableAsset
        assert "'/static/manifest.webmanifest'" in source

    def test_the_shell_is_reachable_only_through_the_navigation_branch(self) -> None:
        source = SW.read_text(encoding="utf-8")
        assert "offlineNotice()" in source
        assert "renderOfflineShell()" in source
        macro = re.search(r"function offlineNotice\(\).*?\n\}", source, re.S)
        assert macro is not None
        assert "renderOfflineShell()" in macro.group(0)


# ---------------------------------------------------------------------------
# (e) no page can render an unexplained blank
# ---------------------------------------------------------------------------


class TestNoUnexplainedBlank:
    def test_every_data_surface_in_the_templates_is_registered(self) -> None:
        """A ``data-surface`` the registry does not know is a surface the
        offline shell cannot name, which is the blank B-4 removes."""
        known = set(surfaces.surface_names())
        seen: dict[str, Path] = {}
        for path in TEMPLATES.rglob("*.html"):
            for name in re.findall(
                r'data-surface="([a-z][a-z0-9-]*)"', path.read_text(encoding="utf-8")
            ):
                seen.setdefault(name, path)
        assert seen, "no data-surface attribute anywhere — did the contract move?"
        unknown = {name: path for name, path in seen.items() if name not in known}
        assert unknown == {}, unknown

    def test_a_registered_surface_is_actually_rendered_by_a_template(self) -> None:
        rendered: set[str] = set()
        for path in TEMPLATES.rglob("*.html"):
            rendered.update(
                re.findall(
                    r'data-surface="([a-z][a-z0-9-]*)"',
                    path.read_text(encoding="utf-8"),
                )
            )
        for surface in SURFACES:
            assert surface.name in rendered, surface.name

    def test_the_surfaces_that_had_no_empty_state_now_have_one(self) -> None:
        """The regression, named.

        ``_mood_map.html`` rendered *nothing at all* when it had no data — a
        page region that vanished without explanation.  It is the clearest case
        of what B-4 is about, so it is pinned by name as well as by the
        parametrized sweep above.
        """
        source = (TEMPLATES / "partials" / "_mood_map.html").read_text(encoding="utf-8")
        # The partial states both non-data states itself; the class names come
        # from the shared macro, so what is pinned here is that it calls it.
        assert 'surface_state_block("empty"' in source
        assert 'surface_state_block("error"' in source
        html = _render("partials/_mood_map.html", {"mood_map": None})
        assert html.strip(), "a missing mood map must still render an answer"
        assert _state_of(html) == "empty"

    def test_the_degraded_banner_still_renders_where_it_always_did(
        self, client: TestClient
    ) -> None:
        """B-4 adds reasons to regions; it does not remove the page-level one."""
        body = client.get("/").text
        assert 'class="degraded-banner"' in body
