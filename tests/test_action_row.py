"""B-6 · the dual-action row, used everywhere a track appears.

The row is one Jinja macro (``templates/_macros.html`` → ``track_actions``)
rendered by every server-rendered track list.  The roadmap's acceptance is
tested here:

* three actions in the documented order — *primary* (add to queue / play),
  *secondary* (open on Spotify), third (*open context*, our own view);
* the primary action is **scope-gated on A-11**: until the owner's token
  carries ``user-modify-playback-state`` it renders as *OPEN ON SPOTIFY* and
  **no play/queue endpoint is linked at all** (asserted below);
* every action is a real, keyboard-reachable ``<a>``/``<button>`` — never a
  clickable ``<div>``;
* the Spotify action is the official ``open.spotify.com/track/<id>`` URL when
  the track id is known, and (E-10's documented fallback) Spotify's search URL
  for ``"<name> <artist>"`` when it is not — every server-rendered surface
  carries the id on the analytics response it renders (KI-027), so those pages
  emit the deep link, and only a track with no real id still searches;
* the context action points at our own view, never at Spotify.

The masked state renders two actions rather than three *on purpose*: the
roadmap collapses the primary onto the Spotify action, and printing the same
``OPEN ON SPOTIFY`` link twice would be noise.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from jinja2 import Environment, FileSystemLoader

from spotify_ai.analytics.schemas import (
    DashboardSummary,
    InsightsSummary,
    SimilarSeedTrack,
    SimilarSongs,
    SimilarTrack,
    TopArtistResponse,
    TopTrackResponse,
    TotalStats,
)
from spotify_ai.analytics.service import spotify_track_id
from spotify_ai.services.similar_songs import explain, mood_filter
from spotify_ai.web import pages
from spotify_ai.web.deep_links import TEMPLATE_GLOBALS

TEMPLATES = Path(pages.__file__).resolve().parent / "templates"
MACROS = TEMPLATES / "_macros.html"
COMPONENTS = Path(pages.__file__).resolve().parent / "static" / "css" / "components.css"

#: The track the fixtures render, and the id the deep link must carry.
TRACK = {"name": "Roof Garden", "artist_name": "DJ Roxx"}
KNOWN_TRACK_ID = "4uLU6hMCjMI75M1A2tKUQC"
KNOWN_TRACK_URI = f"spotify:track:{KNOWN_TRACK_ID}"
OFFICIAL_TRACK_URL = f"https://open.spotify.com/track/{KNOWN_TRACK_ID}"
SEARCH_URL = "https://open.spotify.com/search/Roof%20Garden%20DJ%20Roxx"
CONTEXT_URL = "/explore?track=Roof%20Garden&amp;artist=DJ%20Roxx"

#: ``data-track-action`` marks every element of the row, so the order, the tag
#: and the label of each action can be read back from the markup.
ACTION_RE = re.compile(
    r"<(?P<tag>a|button)\b[^>]*\bdata-track-action=\"(?P<action>[a-z]+)\"[^>]*>"
    r"(?P<text>[^<]*)"
)

#: Templates that list tracks and must carry the shared row (one call each).
TRACK_LIST_TEMPLATES = (
    "partials/_top_tracks.html",
    "insights.html",
    "explore.html",
)


def _render(call: str, **context: Any) -> str:
    """Render *call* through the app's Jinja loader, macro imported with context."""
    env = Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=True)
    # E-10 · the row builds its two Spotify addresses with ``spotify_link``,
    # which ``web/pages.py`` registers on the app's environment.  The same dict
    # is registered here, so this bare environment renders exactly what the app
    # renders (``tests/test_deep_links.py`` pins the pair itself).
    env.globals.update(TEMPLATE_GLOBALS)
    template = env.from_string(
        "{% from '_macros.html' import track_actions with context %}" + call
    )
    return template.render(**context)


def _literal(value: Any) -> str:
    """Jinja source for *value* — strings quoted, booleans as ``true``/``false``."""
    if isinstance(value, str):
        return repr(value)
    if value is True:
        return "true"
    if value is False:
        return "false"
    return str(value)


def _row(**kwargs: Any) -> str:
    """Render the row for the fixture track; *kwargs* are macro arguments."""
    arguments = ", ".join(f"{key}={_literal(value)}" for key, value in kwargs.items())
    return _render(
        "{{ track_actions(track" + (", " + arguments if arguments else "") + ") }}",
        track=TRACK,
    )


def _actions(html: str) -> list[dict[str, str]]:
    """The row's actions, in document order."""
    return [match.groupdict() for match in ACTION_RE.finditer(html)]


def _tag_for(action: str, html: str) -> str:
    """The whole opening tag of the *action*'s element."""
    match = re.search(rf"<[a-z]+\b[^>]*data-track-action=\"{action}\"[^>]*>", html)
    assert match is not None, (action, html)
    return match.group(0)


class TestTheDocumentedActions:
    """B-6: primary, secondary, third — in that order, in both flag states."""

    def test_three_actions_in_the_documented_order_when_the_scope_is_granted(
        self,
    ) -> None:
        actions = _actions(_row(queue_enabled=True))
        assert [action["action"] for action in actions] == [
            "queue",
            "spotify",
            "context",
        ]

    def test_the_primary_action_is_open_on_spotify_until_the_scope_is_granted(
        self,
    ) -> None:
        html = _row()
        actions = _actions(html)
        assert [action["action"] for action in actions] == ["spotify", "context"]
        primary = actions[0]
        assert primary["tag"] == "a", "the primary action must be keyboard-reachable"
        assert primary["text"] == "Open on Spotify"
        assert "ui-btn-primary" in _tag_for("spotify", html)

    def test_the_gated_row_links_no_play_or_queue_endpoint(self) -> None:
        """A-11 is not granted, so no queue affordance is emitted at all."""
        html = _row()
        assert "queue" not in html.lower()
        assert not re.search(r"hx-(post|put|patch|get)", html)
        assert not re.search(r'href="[^"]*(queue|player)', html)

    def test_turning_the_flag_on_changes_the_primary_action(self) -> None:
        gated = _row()
        granted = _row(queue_enabled=True, spotify_uri=KNOWN_TRACK_URI)
        assert gated != granted
        primary = _actions(granted)[0]
        assert primary["tag"] == "button"
        assert primary["text"] == "Add to queue"
        assert 'type="button"' in granted
        # The queue control carries the track, not an endpoint we do not have.
        assert f'data-track-uri="{KNOWN_TRACK_URI}"' in granted
        assert f'data-track-id="{KNOWN_TRACK_ID}"' in granted
        assert not re.search(r"hx-(post|put)", granted)

    def test_the_third_action_is_the_context_view_in_both_states(self) -> None:
        for html in (_row(), _row(queue_enabled=True)):
            assert _actions(html)[-1]["action"] == "context"


class TestTheFeatureFlag:
    """The queue action is behind one explicit flag, off, wired for A-11."""

    def test_the_flag_constant_is_off(self) -> None:
        source = MACROS.read_text(encoding="utf-8")
        assert re.search(
            r"\{%-?\s*set\s+QUEUE_PLAYBACK_SCOPE_GRANTED\s*=\s*false\s*-?%\}", source
        ), "the A-11 scope flag must exist and must default to false"

    def test_the_default_render_is_the_gated_one(self) -> None:
        assert _row() == _row(queue_enabled=False)

    def test_the_render_context_can_grant_the_flag(self) -> None:
        html = _render(
            "{{ track_actions(track) }}", track=TRACK, queue_playback_enabled=True
        )
        assert _actions(html)[0]["action"] == "queue"

    def test_the_call_argument_wins_over_the_context(self) -> None:
        html = _render(
            "{{ track_actions(track, queue_enabled=false) }}",
            track=TRACK,
            queue_playback_enabled=True,
        )
        assert "queue" not in html.lower()

    def test_the_app_state_can_grant_the_flag(self) -> None:
        """A-11's scope report will set this on the app, not in a template."""
        granted = client(app_state={"queue_playback_enabled": True})
        gated = client()
        granted_body = granted.get("/dashboard/top-tracks?period=30").text
        gated_body = gated.get("/dashboard/top-tracks?period=30").text
        assert 'data-track-action="queue"' in granted_body
        assert "Add to queue" in granted_body
        assert "queue" not in gated_body.lower()


class TestTheSpotifyAction:
    """E-10: the official web URL, with its documented fallback."""

    def test_the_link_is_the_official_track_url_for_a_known_id(self) -> None:
        html = _row(spotify_id=KNOWN_TRACK_ID)
        assert f'href="{OFFICIAL_TRACK_URL}"' in html

    def test_the_track_url_is_read_from_a_spotify_uri(self) -> None:
        html = _row(spotify_uri=KNOWN_TRACK_URI)
        assert f'href="{OFFICIAL_TRACK_URL}"' in html
        as_object = _render(
            "{{ track_actions(track) }}",
            track={**TRACK, "spotify_uri": KNOWN_TRACK_URI},
        )
        assert f'href="{OFFICIAL_TRACK_URL}"' in as_object

    def test_a_track_without_an_id_falls_back_to_spotify_search(self) -> None:
        """A track we cannot identify still gets a working Spotify action."""
        html = _row()
        assert f'href="{SEARCH_URL}"' in html

    def test_the_id_is_read_from_the_track_the_page_received(self) -> None:
        """KI-027: the response model carries the id, so the row deep-links."""
        html = _render("{{ track_actions(track) }}", track=TOP_TRACK)
        assert _href(_spotify_tag(html)) == OFFICIAL_TRACK_URL

    def test_a_synthetic_uri_is_not_turned_into_a_track_url(self) -> None:
        """Imported tracks identify as ``local:``/UUID ids no Spotify page has."""
        html = _render(
            "{{ track_actions(track) }}",
            track={**TRACK, "spotify_uri": "local:track:2f1c0f9e-3f7b-4d0a-9f1f"},
        )
        assert _href(_spotify_tag(html)) == SEARCH_URL

    def test_the_link_opens_in_a_new_tab_without_a_referrer(self) -> None:
        html = _row(spotify_id=KNOWN_TRACK_ID)
        tag = _spotify_tag(html)
        assert 'rel="noopener"' in tag
        assert 'target="_blank"' in tag

    def test_the_host_is_the_official_one(self) -> None:
        href = _href(_spotify_tag(_row(spotify_id=KNOWN_TRACK_ID)))
        assert href == OFFICIAL_TRACK_URL
        assert href.startswith("https://open.spotify.com/")


def _spotify_tag(html: str) -> str:
    """The whole ``OPEN ON SPOTIFY`` anchor tag."""
    match = re.search(r"<(?:a|button)\b[^>]*data-track-action=\"spotify\"[^>]*>", html)
    assert match is not None, html
    return match.group(0)


def _href(tag: str) -> str:
    match = re.search(r'href="([^"]*)"', tag)
    assert match is not None, tag
    return match.group(1)


class TestTheContextAction:
    """*Open context* opens our own view — never Spotify's."""

    def test_the_context_link_points_at_our_own_view(self) -> None:
        html = _row()
        tag = _context_tag(html)
        assert f'href="{CONTEXT_URL}"' in tag
        assert "spotify.com" not in tag

    def test_an_explicit_context_url_wins(self) -> None:
        html = _row(context_url="/insights#top-tracks-alltime-card")
        assert 'href="/insights#top-tracks-alltime-card"' in _context_tag(html)

    def test_the_context_label_can_be_overridden(self) -> None:
        html = _row(context_label="Open track features")
        assert "Open track features" in html


def _context_tag(html: str) -> str:
    match = re.search(r"<a\b[^>]*data-track-action=\"context\"[^>]*>", html)
    assert match is not None, html
    return match.group(0)


class TestTheActionsAreKeyboardReachable:
    """B-8's bar applied to the row: real links and buttons, in order."""

    def test_every_action_is_an_anchor_or_a_button(self) -> None:
        for html in (_row(), _row(queue_enabled=True)):
            actions = _actions(html)
            assert actions
            assert all(action["tag"] in {"a", "button"} for action in actions)

    def test_no_clickable_div_renders_the_row(self) -> None:
        for html in (_row(), _row(queue_enabled=True)):
            assert not re.search(r"<div\b[^>]*data-track-action=", html)

    def test_the_row_is_a_labelled_group(self) -> None:
        html = _row()
        assert 'role="group"' in html
        assert 'aria-label="Track actions for Roof Garden by DJ Roxx"' in html

    def test_every_link_has_an_href_and_every_button_a_type(self) -> None:
        granted = _row(queue_enabled=True)
        actions = _actions(granted)
        assert len(actions) == 3
        for action in actions:
            tag = _tag_for(action["action"], granted)
            if action["tag"] == "a":
                assert re.search(r'href="[^"]+"', tag), tag
            else:
                assert 'type="button"' in tag, tag


# ---------------------------------------------------------------------------
# The surfaces: every server-rendered track list renders the shared row
# ---------------------------------------------------------------------------

TOTAL_STATS = TotalStats(
    total_plays=1234,
    total_hours=56.75,
    timespan_years=2.5,
    unique_artists=99,
    unique_tracks=321,
    avg_daily_plays=3.4,
)
TOP_TRACK = TopTrackResponse(
    name="Roof Garden",
    artist_name="DJ Roxx",
    plays=42,
    hours=1.2,
    spotify_id=KNOWN_TRACK_ID,
    spotify_uri=KNOWN_TRACK_URI,
)
#: The same track as imported history can leave it: a synthetic local URI, no
#: real Spotify identity.  Its row must keep the search fallback (KI-027).
UNIDENTIFIED_TRACK = TopTrackResponse(
    name="Roof Garden",
    artist_name="DJ Roxx",
    plays=42,
    hours=1.2,
    spotify_uri="local:track:2f1c0f9e-3f7b-4d0a-9f1f",
)
TOP_ARTIST = TopArtistResponse(
    name="DJ Roxx", plays=189, hours=9.5, genre_hint="eurodance"
)


class StubService:
    """A database-free AnalyticsService stand-in returning one track."""

    def __init__(self, track: TopTrackResponse | None = None) -> None:
        self._track = track if track is not None else TOP_TRACK

    async def dashboard_summary(self) -> DashboardSummary:
        return DashboardSummary(
            top_artists=[TOP_ARTIST],
            top_tracks=[self._track],
            total_stats=TOTAL_STATS,
            hourly_patterns=[],
            platform_breakdown=[],
            recent_trend=[],
        )

    async def insights_summary(self) -> InsightsSummary:
        return InsightsSummary(
            total_stats=TOTAL_STATS,
            monthly_trend=[],
            day_of_week=[],
            platform_breakdown=[],
            overall_skip_rate=0.25,
            top_artists_all_time=[TOP_ARTIST],
            top_tracks_all_time=[self._track],
        )

    async def top_tracks(self, *, period_days: int = 30, limit: int = 20) -> list[Any]:
        return [self._track]

    async def top_artists(self, *, period_days: int = 30, limit: int = 10) -> list[Any]:
        return [TOP_ARTIST]

    async def genre_distribution(self, *, period_days: int = 30) -> list[Any]:
        return []

    async def platform_breakdown(self) -> list[Any]:
        return []

    async def listening_clock(self) -> Any:
        """C-7's clock widget: the stub renders the empty state (``_safe``'s fallback)."""
        return None

    async def tempo_breakdown(self, *, period_days: int = 30) -> Any:
        """C-8's tempo widget: the stub renders the empty state."""
        return None

    async def similar_songs(
        self, seed_track_id: int, *, mood: str = "any", **_: Any
    ) -> Any:
        """E-2's ranked list — one row, so the row count stays checkable.

        The row carries the injected track's own identity (KI-027), so the
        fallback tests see the id the page would really be handed.
        """
        return SimilarSongs(
            seed=SimilarSeedTrack(
                track_id=seed_track_id,
                name=self._track.name,
                artist_name=self._track.artist_name,
                spotify_id=self._track.spotify_id,
                spotify_uri=self._track.spotify_uri,
                duration_ms=180000,
                has_features=True,
                has_vibe=True,
            ),
            mood=mood,
            mood_label=mood_filter(mood).label,
            mood_predicate=mood_filter(mood).predicate_label,
            rows=[
                SimilarTrack(
                    track_id=self._track.track_id or 7,
                    name=self._track.name,
                    artist_name=self._track.artist_name,
                    spotify_id=self._track.spotify_id,
                    spotify_uri=self._track.spotify_uri,
                    duration_ms=180000,
                    feature_similarity=0.97,
                    vibe_similarity=0.4,
                    score=1.07,
                    why=explain(feature_similarity=0.97, vibe_similarity=0.4),
                )
            ],
        )


def client(
    *, app_state: dict[str, Any] | None = None, track: TopTrackResponse | None = None
) -> TestClient:
    """The pages router with the analytics service stubbed out."""
    app = FastAPI()
    app.state.db_available = True
    for key, value in (app_state or {}).items():
        setattr(app.state, key, value)
    app.include_router(pages.router)
    app.dependency_overrides[pages.get_service] = lambda: StubService(track)
    return TestClient(app, raise_server_exceptions=False)


#: Every server-rendered surface that lists tracks, with the row's count.
TRACK_LIST_SURFACES = (
    "/dashboard",
    "/dashboard/top-tracks?period=30",
    "/insights",
    "/explore?chart_type=bar&period=365",
    # E-2's ranked list is a track list like any other, so B-6's row belongs on
    # it.  The seed is 7: the stub answers it with one row whatever id it gets.
    "/discover/similar?seed=7",
)


class TestTheRowAppearsOnEveryTrackList:
    """One macro, rendered by every list surface we have.

    The remaining surfaces (``recommend``, ``cultural``, ``compatibility``,
    ``quiz``, ``memory``, ``visualizer``) draw their cards from JSON in the
    browser, so they carry no server-rendered track list to convert yet.
    """

    @pytest.mark.parametrize("path", TRACK_LIST_SURFACES)
    def test_the_row_renders_on_the_surface(self, path: str) -> None:
        response = client().get(path)
        assert response.status_code == 200, path
        body = response.text
        assert "data-track-actions" in body, path
        assert "Open on Spotify" in body, path
        assert "Open context" in body, path
        assert body.count("data-track-actions") == 1, path

    @pytest.mark.parametrize("path", TRACK_LIST_SURFACES)
    def test_the_surface_links_no_queue_until_a11_lands(self, path: str) -> None:
        assert "Add to queue" not in client().get(path).text, path

    def test_the_track_lists_call_the_one_shared_macro(self) -> None:
        """Every list surface imports the shared row *with context*, and calls it once.

        The import is asserted as an import, not as one exact string: a template
        that imports ``track_actions`` beside another macro
        (``insights.html``: ``import track_actions, chart_provenance with
        context``) satisfies the rule the test exists for — the row comes from
        ``_macros.html`` and the call site can see the enclosing scope — while
        the old literal ``"import track_actions with context"`` substring
        reading called it a violation.
        """
        for name in TRACK_LIST_TEMPLATES:
            source = (TEMPLATES / name).read_text(encoding="utf-8")
            assert source.count("track_actions(") == 1, name
            imports = re.findall(
                r"\{%-?\s*from\s+\"_macros\.html\"\s+import\s+(.+?)-?%\}", source, re.S
            )
            assert any(
                "with context" in spec
                and "track_actions"
                in [n.strip() for n in spec.split(" with context")[0].split(",")]
                for spec in imports
            ), name

    def test_no_template_draws_its_own_row_markup(self) -> None:
        """The row's markup lives in exactly one file."""
        owners = [
            path.name
            for path in TEMPLATES.rglob("*.html")
            if 'class="ui-track-actions"' in path.read_text(encoding="utf-8")
        ]
        assert owners == ["_macros.html"], owners


class TestThePagesEmitTheOfficialTrackUrl:
    """KI-027: a real page's row is a track deep link, not a search page.

    The macro-level tests above prove the branch; these fetch the rendered page
    and read the ``href`` back off the row the page actually emitted, which is
    what the owner clicks.
    """

    @pytest.mark.parametrize("path", TRACK_LIST_SURFACES)
    def test_the_row_links_the_track_url(self, path: str) -> None:
        body = client().get(path).text
        assert _href(_spotify_tag(body)) == OFFICIAL_TRACK_URL, path

    @pytest.mark.parametrize("path", TRACK_LIST_SURFACES)
    def test_the_page_never_links_a_search_for_a_track_it_knows(
        self, path: str
    ) -> None:
        body = client().get(path).text
        assert "open.spotify.com/search/" not in body, path

    @pytest.mark.parametrize("path", TRACK_LIST_SURFACES)
    def test_a_track_with_no_real_id_still_gets_the_search_fallback(
        self, path: str
    ) -> None:
        body = client(track=UNIDENTIFIED_TRACK).get(path).text
        assert _href(_spotify_tag(body)) == SEARCH_URL, path


class TestTheTrackIdentityOnTheResponse:
    """KI-027: the response carries the id, and only a real one links a track."""

    def test_the_model_keeps_both_identity_fields_optional(self) -> None:
        bare = TopTrackResponse(name="T", artist_name="A", plays=1, hours=0.0)
        assert bare.spotify_id is None
        assert bare.spotify_uri is None

    def test_the_id_is_extracted_from_a_spotify_track_uri(self) -> None:
        assert spotify_track_id(KNOWN_TRACK_URI) == KNOWN_TRACK_ID

    def test_the_id_is_extracted_from_an_open_spotify_url(self) -> None:
        assert spotify_track_id(OFFICIAL_TRACK_URL) == KNOWN_TRACK_ID

    def test_a_bare_id_is_already_an_id(self) -> None:
        assert spotify_track_id(KNOWN_TRACK_ID) == KNOWN_TRACK_ID

    @pytest.mark.parametrize(
        "uri",
        (
            None,
            "",
            "local:track:2f1c0f9e",
            "2f1c0f9e-3f7b-4d0a-9f1f-0d2c9a7e4b11",  # an import-era synthetic uuid
            "spotify:artist:4uLU6hMCjMI75M1A2tKUQC",
        ),
    )
    def test_a_track_without_a_real_id_yields_no_id(self, uri: str | None) -> None:
        assert spotify_track_id(uri) is None


class TestTheRowStyles:
    """The row's CSS is the token-built component layer (B-1's contract)."""

    def test_the_component_layer_declares_the_row(self) -> None:
        css = COMPONENTS.read_text(encoding="utf-8")
        assert ".ui-track-actions {" in css

    def test_the_row_derives_its_size_from_the_tap_target_token(self) -> None:
        css = COMPONENTS.read_text(encoding="utf-8")
        block = css.split(".ui-track-actions > a,")[1]
        assert "min-height: var(--tap-min)" in block
        assert "min-width: var(--tap-min)" in block

    def test_the_row_wraps_instead_of_widening_the_page(self) -> None:
        css = COMPONENTS.read_text(encoding="utf-8")
        block = css.split(".ui-track-actions {")[1].split("}")[0]
        assert "flex-wrap: wrap" in block
        assert "max-width: 100%" in block

    def test_the_row_carries_no_colour_or_spacing_literals(self) -> None:
        css = COMPONENTS.read_text(encoding="utf-8")
        row_css = css.split(".ui-track-actions {")[1]
        literals = re.findall(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(", row_css)
        assert literals == [], literals
