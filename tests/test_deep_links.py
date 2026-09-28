"""E-10 · the deep-link round trip — and the half of it proved where.

E-10's acceptance criterion is one sentence: *the track page offers both the URI
and the web link; a test asserts both are well-formed and that the fallback is
used when the URI handler is absent.*  Read as three claims, each with a class:

1. **Both addresses are offered.**  :class:`TestThePair` pins the two documented
   shapes (``spotify:track:<id>`` and ``https://open.spotify.com/track/<id>``)
   and the search fallback of a track with no genuine id; :class:`TestTheRow` and
   :class:`TestTheTrackPagesOfferBoth` read the pair back out of rendered
   markup, on the shared row and on every page that lists tracks.
2. **Both are well-formed, and they are the same track.**  Same classes: the URI
   is matched against the 22-character base62 shape, the web link against the
   ``open.spotify.com`` track page, and the two ids are asserted equal — a URI
   and a web link that name different tracks would be worse than one link.
3. **The fallback is used when the URI handler is absent.**  Not a string match:
   :class:`TestTheBrowserScript` runs ``static/js/deep-link.js`` under node,
   drives a click through a fake DOM with the handler absent and again with it
   present, and asserts where the browser is sent in each case; the last test in
   :class:`TestTheTrackPagesOfferBoth` feeds a real page's own ``href`` and
   ``data-spotify-uri`` into that same rule.

The browser half needs node on PATH.  It is here (the campaign runner has it),
and where it is not these tests **skip with the reason** rather than assert
nothing loudly — the Python half of the rule is still pinned either way.
"""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from jinja2 import Environment, FileSystemLoader

from spotify_ai.analytics.schemas import (
    DashboardSummary,
    InsightsSummary,
    TopArtistResponse,
    TopTrackResponse,
    TotalStats,
)
from spotify_ai.web import pages
from spotify_ai.web.deep_links import (
    SEARCH_KIND,
    SPOTIFY_ID_PATTERN,
    SPOTIFY_URI_SCHEME,
    SPOTIFY_WEB_ORIGIN,
    TEMPLATE_GLOBALS,
    TRACK_KIND,
    SpotifyLink,
    is_spotify_id,
    search_web_url,
    track_link,
    track_uri,
    track_web_url,
)

WEB_DIR = Path(pages.__file__).resolve().parent
TEMPLATES_DIR = WEB_DIR / "templates"
STATIC_DIR = WEB_DIR / "static"
DEEP_LINK_JS = STATIC_DIR / "js" / "deep-link.js"
SEARCH_JS = STATIC_DIR / "js" / "search.js"
BASE_HTML = TEMPLATES_DIR / "base.html"
RECOMMEND_HTML = TEMPLATES_DIR / "recommend.html"

#: node runs the browser half; absent, those tests skip (with the reason) and
#: the rest of the file still pins the shapes and the rendered pair.
NODE = shutil.which("node")
requires_node = pytest.mark.skipif(
    NODE is None,
    reason="node is not on PATH, so static/js/deep-link.js cannot be executed",
)

#: The fixture track as the responses carry it, and as the search query wants it.
TRACK = {"name": "Roof Garden", "artist_name": "DJ Roxx"}
TRACK_NAME = TRACK["name"]
TRACK_ARTIST = TRACK["artist_name"]
KNOWN_TRACK_ID = "4uLU6hMCjMI75M1A2tKUQC"
KNOWN_TRACK_URI = f"spotify:track:{KNOWN_TRACK_ID}"
KNOWN_TRACK_URL = f"https://open.spotify.com/track/{KNOWN_TRACK_ID}"
#: An import-era identity: a real id shape it is not (KI-027).
SYNTHETIC_TRACK_URI = "local:track:2f1c0f9e-0000-4000-8000-000000000000"

TRACK_URI_RE = re.compile(r"^spotify:track:([A-Za-z0-9]{22})$")
TRACK_URL_RE = re.compile(r"^https://open\.spotify\.com/track/([A-Za-z0-9]{22})$")
SEARCH_URL_RE = re.compile(r"^https://open\.spotify\.com/search/[^?]*$")
SPOTIFY_ANCHOR_RE = re.compile(r"<a\b[^>]*data-track-action=\"spotify\"[^>]*>")

#: The page-level fixtures: one track that has a real Spotify identity.
TOP_ARTIST = TopArtistResponse(name="DJ Roxx", plays=189, hours=9.5)
TOP_TRACK = TopTrackResponse(
    name="Roof Garden",
    artist_name="DJ Roxx",
    plays=189,
    hours=9.5,
    spotify_id=KNOWN_TRACK_ID,
    spotify_uri=KNOWN_TRACK_URI,
)
TOTAL_STATS = TotalStats(
    total_plays=1000,
    total_hours=50.0,
    timespan_years=2.5,
    unique_artists=90,
    unique_tracks=300,
    avg_daily_plays=1.1,
)

#: Every server-rendered surface that lists tracks (the same set
#: ``tests/test_action_row.py`` drives), including the dashboard fragment an
#: HTMX swap adds to a page that is already on screen.
TRACK_LIST_SURFACES = (
    "/",
    "/dashboard/top-tracks?period=30",
    "/insights",
    "/explore?chart_type=bar&period=365",
)


# =============================================================================
# 1/2 · the pair itself
# =============================================================================


class TestThePair:
    """Both addresses, from one id — and the collapse when there is no id."""

    def test_the_uri_is_the_scheme_and_a_real_id(self) -> None:
        uri = track_uri(KNOWN_TRACK_ID)
        assert uri == KNOWN_TRACK_URI
        match = TRACK_URI_RE.match(uri or "")
        assert match is not None, uri
        assert match.group(1) == KNOWN_TRACK_ID

    def test_the_web_url_is_the_track_page(self) -> None:
        url = track_web_url(KNOWN_TRACK_ID)
        assert url == KNOWN_TRACK_URL
        assert TRACK_URL_RE.match(url or "") is not None, url

    def test_the_two_addresses_name_the_same_track(self) -> None:
        uri_id = TRACK_URI_RE.match(KNOWN_TRACK_URI)
        url_id = TRACK_URL_RE.match(KNOWN_TRACK_URL)
        assert uri_id is not None and url_id is not None
        assert uri_id.group(1) == url_id.group(1) == KNOWN_TRACK_ID

    def test_the_web_origin_and_scheme_are_the_documented_ones(self) -> None:
        assert SPOTIFY_WEB_ORIGIN == "https://open.spotify.com"
        assert SPOTIFY_URI_SCHEME == "spotify:"
        assert KNOWN_TRACK_URL.startswith(f"{SPOTIFY_WEB_ORIGIN}/")
        assert KNOWN_TRACK_URI.startswith(SPOTIFY_URI_SCHEME)

    def test_a_synthetic_or_missing_identity_has_no_address(self) -> None:
        """A ``local:`` URI, a UUID and a blank name no app and no page (KI-027)."""
        for value in (
            None,
            "",
            SYNTHETIC_TRACK_URI,
            "2f1c0f9e-0000-4000-8000-000000000000",
            "local:1",
        ):
            assert track_uri(value) is None, value
            assert track_web_url(value) is None, value

    def test_the_id_shape_is_twenty_two_base62_characters(self) -> None:
        assert is_spotify_id(KNOWN_TRACK_ID)
        assert is_spotify_id(f"  {KNOWN_TRACK_ID}  ")
        for value in (
            None,
            "",
            KNOWN_TRACK_ID[:-1],
            KNOWN_TRACK_ID + "0",
            "2f1c0f9e-0000-4000-8000-000000000000",
            "4uLU6hMCjMI75M1A2tKUQ!",
        ):
            assert not is_spotify_id(value), value

    def test_one_call_builds_the_pair_from_a_bare_id(self) -> None:
        link = track_link(KNOWN_TRACK_ID)
        assert link == SpotifyLink(
            kind=TRACK_KIND,
            uri=KNOWN_TRACK_URI,
            web_url=KNOWN_TRACK_URL,
            track_id=KNOWN_TRACK_ID,
        )
        assert link.has_uri

    @pytest.mark.parametrize(
        "identity", [KNOWN_TRACK_ID, KNOWN_TRACK_URI, KNOWN_TRACK_URL]
    )
    def test_either_identity_shape_gives_the_same_pair(self, identity: str) -> None:
        assert track_link(spotify_uri=identity) == track_link(track_id=identity)
        assert track_link(spotify_uri=identity).uri == KNOWN_TRACK_URI

    def test_the_id_wins_over_the_uri_it_came_with(self) -> None:
        """A response that carries both is taken at its word on the id."""
        link = track_link(KNOWN_TRACK_ID, spotify_uri=SYNTHETIC_TRACK_URI)
        assert link.uri == KNOWN_TRACK_URI
        assert link.track_id == KNOWN_TRACK_ID

    def test_a_track_with_no_real_identity_collapses_to_the_search_url(self) -> None:
        link = track_link(
            spotify_uri=SYNTHETIC_TRACK_URI, name=TRACK_NAME, artist=TRACK_ARTIST
        )
        assert link.kind == SEARCH_KIND
        assert link.uri is None and link.track_id is None
        assert SEARCH_URL_RE.match(link.web_url) is not None, link.web_url
        assert link.web_url.startswith(f"{SPOTIFY_WEB_ORIGIN}/search/")
        assert not link.has_uri

    def test_the_search_query_is_the_string_the_row_has_always_disclosed(self) -> None:
        """The exact URL ``tests/test_action_row.py`` pins as ``SEARCH_URL``."""
        assert (
            search_web_url("Roof Garden", "DJ Roxx")
            == "https://open.spotify.com/search/Roof%20Garden%20DJ%20Roxx"
        )

    def test_the_search_query_encodes_a_space_the_way_the_browser_does(self) -> None:
        """``encodeURIComponent`` in search.js: ``%20``, never ``+``."""
        query = search_web_url("Roof Garden", "DJ Roxx")
        assert "%20" in query and "+" not in query

    def test_a_half_filled_search_query_still_produces_a_url(self) -> None:
        assert search_web_url("Roof Garden") == (
            "https://open.spotify.com/search/Roof%20Garden"
        )
        assert search_web_url(None, "DJ Roxx") == (
            "https://open.spotify.com/search/DJ%20Roxx"
        )
        assert search_web_url("", "") == f"{SPOTIFY_WEB_ORIGIN}/search/"


# =============================================================================
# 3 · the fallback rule (the half the acceptance criterion names)
# =============================================================================


class TestTheDocumentedFallback:
    """One rule: the URI when the device has a handler, the web URL when not."""

    def test_the_uri_is_chosen_when_the_device_has_a_handler(self) -> None:
        assert track_link(KNOWN_TRACK_ID).href(uri_handler=True) == KNOWN_TRACK_URI

    def test_the_web_url_is_used_when_it_has_none(self) -> None:
        assert track_link(KNOWN_TRACK_ID).href(uri_handler=False) == KNOWN_TRACK_URL

    def test_a_link_with_no_uri_falls_back_even_when_a_handler_exists(self) -> None:
        link = track_link(name="Roof Garden", artist="DJ Roxx")
        assert link.href(uri_handler=True) == link.web_url
        assert link.href(uri_handler=False) == link.web_url

    def test_the_search_fallback_is_what_a_handlerless_client_follows(self) -> None:
        link = track_link(
            spotify_uri=SYNTHETIC_TRACK_URI, name=TRACK_NAME, artist=TRACK_ARTIST
        )
        assert link.href(uri_handler=False) == link.web_url
        assert link.href(uri_handler=True) == link.web_url


# =============================================================================
# 3 (executed) · the browser script
# =============================================================================


def _run_node(expression: str) -> Any:
    """Evaluate *expression* in node with the script's API bound as ``api``.

    The script exports its rule as data (``module.exports``) when it is required
    rather than loaded by a browser, which is what lets this file *run* the
    fallback instead of asserting that a string is present in a file.
    """
    snippet = (
        "const api = require(process.env.DEEP_LINK_JS);"
        f"process.stdout.write(JSON.stringify({expression}));"
    )
    result = subprocess.run(
        [NODE or "node", "-e", snippet],
        capture_output=True,
        text=True,
        timeout=60,
        env={**os.environ, "DEEP_LINK_JS": str(DEEP_LINK_JS)},
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _js(value: str | None) -> str:
    """A JSON string literal for node (``None`` becomes JS ``null``)."""
    return json.dumps(value)


@requires_node
class TestTheBrowserScript:
    """``static/js/deep-link.js``, executed rather than read."""

    def test_its_constants_still_agree_with_this_module(self) -> None:
        out = _run_node(
            "({"
            " scheme: api.URI_SCHEME,"
            " origin: api.WEB_ORIGIN,"
            " idPattern: api.ID_PATTERN.source,"
            " timeout: api.HANDOFF_TIMEOUT_MS"
            "})"
        )
        assert out["scheme"] == SPOTIFY_URI_SCHEME
        assert out["origin"] == SPOTIFY_WEB_ORIGIN
        assert out["idPattern"] == SPOTIFY_ID_PATTERN.pattern
        assert isinstance(out["timeout"], int) and out["timeout"] > 0

    def test_it_builds_the_same_uris_and_refuses_the_same_ids(self) -> None:
        out = _run_node(
            "({"
            f" track: api.uriFor('track', {_js(KNOWN_TRACK_ID)}),"
            f" synthetic: api.uriFor('track', '2f1c0f9e-0000-4000-8000-000000000000'),"
            " empty: api.uriFor('track', ''),"
            f" short: api.uriFor('track', {_js(KNOWN_TRACK_ID[:-1])})"
            "})"
        )
        assert out["track"] == track_uri(KNOWN_TRACK_ID)
        assert out["synthetic"] is None
        assert out["empty"] is None
        assert out["short"] is None

    def test_its_routing_rule_is_the_one_this_module_states(self) -> None:
        out = _run_node(
            "({"
            f" withHandler: api.hrefFor({{uri: {_js(KNOWN_TRACK_URI)},"
            f" web: {_js(KNOWN_TRACK_URL)}}}, true),"
            f" withoutHandler: api.hrefFor({{uri: {_js(KNOWN_TRACK_URI)},"
            f" web: {_js(KNOWN_TRACK_URL)}}}, false),"
            f" noUri: api.hrefFor({{uri: null, web: {_js(KNOWN_TRACK_URL)}}}, true)"
            "})"
        )
        link = track_link(KNOWN_TRACK_ID)
        assert out["withHandler"] == link.href(uri_handler=True) == KNOWN_TRACK_URI
        assert out["withoutHandler"] == link.href(uri_handler=False) == KNOWN_TRACK_URL
        assert out["noUri"] == KNOWN_TRACK_URL

    def test_the_fallback_trigger_reads_the_handoff(self) -> None:
        out = _run_node(
            "({"
            " absent: api.fallbackNeeded({blurred: false, hidden: false}),"
            " tookIt: api.fallbackNeeded({blurred: true, hidden: false}),"
            " hidden: api.fallbackNeeded({blurred: false, hidden: true}),"
            " nothing: api.fallbackNeeded(null)"
            "})"
        )
        assert out["absent"] is True, "no handler: the web URL is the fallback"
        assert out["tookIt"] is False
        assert out["hidden"] is False
        assert out["nothing"] is True

    def test_a_click_is_handed_to_the_uri_and_falls_back_without_a_handler(
        self,
    ) -> None:
        """The round trip, driven through a fake DOM: absent handler vs present.

        The fake window defers ``setTimeout`` to the test, so both branches run
        without waiting out ``HANDOFF_TIMEOUT_MS``: the click always offers the
        URI first, and the web ``href`` is followed only when nothing took the
        handoff (no blur, no hidden document).
        """
        out = _run_node(
            "(() => {"
            f" const uri = {_js(KNOWN_TRACK_URI)};"
            f" const web = {_js(KNOWN_TRACK_URL)};"
            "  function scenario(handlerTakesIt) {"
            "    const navigations = [];"
            "    const listeners = {};"
            "    const location = { assign(url) { navigations.push(['assign', url]); } };"
            "    Object.defineProperty(location, 'href',"
            "      { set(url) { navigations.push(['href', url]); }, get() { return ''; } });"
            "    let timer = null;"
            "    const win = {"
            "      location,"
            "      setTimeout(fn) { timer = fn; return 1; },"
            "      clearTimeout() {},"
            "      addEventListener(type, fn) { listeners['win:' + type] = fn; },"
            "      removeEventListener() {},"
            "    };"
            "    const doc = {"
            "      visibilityState: 'visible',"
            "      defaultView: win,"
            "      addEventListener(type, fn) { listeners['doc:' + type] = fn; },"
            "      removeEventListener() {},"
            "    };"
            "    const anchor = {"
            "      nodeType: 1,"
            "      parentNode: null,"
            "      getAttribute(name) {"
            "        return name === 'data-spotify-uri' ? uri"
            "          : (name === 'href' ? web : null);"
            "      },"
            "      matches(selector) { return selector === 'a[data-spotify-uri]'; },"
            "    };"
            "    api.bind(doc);"
            "    let prevented = false;"
            "    listeners['doc:click']({"
            "      target: anchor,"
            "      defaultPrevented: false,"
            "      metaKey: false, ctrlKey: false, shiftKey: false, altKey: false,"
            "      preventDefault() { prevented = true; },"
            "    });"
            "    if (handlerTakesIt && listeners['win:blur']) listeners['win:blur']();"
            "    if (timer) timer();"
            "    return { prevented, navigations };"
            "  }"
            "  return { absent: scenario(false), present: scenario(true) };"
            "})()"
        )

        absent = out["absent"]
        assert absent["prevented"] is True, "the script owns the click"
        assert absent["navigations"][0] == ["href", KNOWN_TRACK_URI]
        assert absent["navigations"][-1] == ["assign", KNOWN_TRACK_URL], (
            "with no handler the click must land on the web URL"
        )

        present = out["present"]
        assert present["prevented"] is True
        assert present["navigations"] == [["href", KNOWN_TRACK_URI]], (
            "a handler that took the URI must not also get the web page"
        )

    def test_it_binds_one_delegated_click_on_the_documented_selector(self) -> None:
        source = DEEP_LINK_JS.read_text(encoding="utf-8")
        assert source.count('addEventListener("click"') == 1
        assert "a[data-spotify-uri]" in source
        assert "event.preventDefault()" in source
        # A modified click keeps the browser's own behaviour: the web href.
        for modifier in ("metaKey", "ctrlKey", "shiftKey", "altKey"):
            assert modifier in source, modifier


# =============================================================================
# 1 · the rendered row
# =============================================================================


def _bare_environment() -> Environment:
    """The macro rendered the way ``tests/test_action_row.py`` renders it."""
    env = Environment(loader=FileSystemLoader(str(TEMPLATES_DIR)), autoescape=True)
    env.globals.update(TEMPLATE_GLOBALS)
    return env


def _render_row(env: Environment, **context: Any) -> str:
    template = env.from_string(
        "{% from '_macros.html' import track_actions with context %}"
        "{{ track_actions(track) }}"
    )
    return template.render(**context)


def _spotify_tag(markup: str) -> str:
    match = SPOTIFY_ANCHOR_RE.search(markup)
    assert match is not None, markup
    return match.group(0)


def _attr(tag: str, name: str) -> str | None:
    match = re.search(rf'\b{name}="([^"]*)"', tag)
    return match.group(1) if match else None


class TestTheRow:
    """The shared row offers both addresses, on either render path."""

    def test_the_row_carries_the_uri_and_the_web_link(self) -> None:
        tag = _spotify_tag(_render_row(_bare_environment(), track=TOP_TRACK))
        uri = _attr(tag, "data-spotify-uri")
        href = _attr(tag, "href")
        assert uri is not None and href is not None
        uri_match = TRACK_URI_RE.match(uri)
        url_match = TRACK_URL_RE.match(href)
        assert uri_match is not None, uri
        assert url_match is not None, href
        assert uri_match.group(1) == url_match.group(1) == KNOWN_TRACK_ID

    def test_the_bare_and_the_app_environments_render_the_same_row(self) -> None:
        bare = _render_row(_bare_environment(), track=TOP_TRACK)
        app = _render_row(pages.templates.env, track=TOP_TRACK)
        assert bare == app

    def test_a_track_with_no_real_id_offers_only_the_search_link(self) -> None:
        tag = _spotify_tag(_render_row(_bare_environment(), track=TRACK))
        assert _attr(tag, "data-spotify-uri") is None
        assert _attr(tag, "href") == search_web_url(TRACK_NAME, TRACK_ARTIST)
        assert SEARCH_URL_RE.match(_attr(tag, "href") or "") is not None

    def test_an_id_given_as_a_uri_still_produces_both_halves(self) -> None:
        template = _bare_environment().from_string(
            "{% from '_macros.html' import track_actions with context %}"
            "{{ track_actions(track, spotify_uri=uri) }}"
        )
        tag = _spotify_tag(template.render(track=TRACK, uri=KNOWN_TRACK_URI))
        assert _attr(tag, "href") == KNOWN_TRACK_URL
        assert _attr(tag, "data-spotify-uri") == KNOWN_TRACK_URI


# =============================================================================
# 1/3 · the pages — "the track page offers both the URI and the web link"
# =============================================================================


class StubService:
    """A database-free AnalyticsService stand-in returning one track."""

    async def dashboard_summary(self) -> DashboardSummary:
        return DashboardSummary(
            top_artists=[TOP_ARTIST],
            top_tracks=[TOP_TRACK],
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
            top_tracks_all_time=[TOP_TRACK],
        )

    async def top_tracks(self, *, period_days: int = 30, limit: int = 20) -> list[Any]:
        return [TOP_TRACK]

    async def top_artists(self, *, period_days: int = 30, limit: int = 10) -> list[Any]:
        return [TOP_ARTIST]

    async def genre_distribution(self, *, period_days: int = 30) -> list[Any]:
        return []

    async def platform_breakdown(self) -> list[Any]:
        return []

    async def listening_clock(self) -> Any:
        return None

    async def tempo_breakdown(self, *, period_days: int = 30) -> Any:
        return None


def _client() -> TestClient:
    """The pages router, the static mount and a one-track service."""
    app = FastAPI()
    app.state.db_available = True
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    app.include_router(pages.router)
    app.dependency_overrides[pages.get_service] = lambda: StubService()
    return TestClient(app, raise_server_exceptions=False)


class TestTheTrackPagesOfferBoth:
    """The acceptance criterion, read off real pages rather than a template."""

    @pytest.mark.parametrize("path", TRACK_LIST_SURFACES)
    def test_the_page_offers_a_well_formed_uri_and_web_link(self, path: str) -> None:
        response = _client().get(path)
        assert response.status_code == 200, path
        tags = SPOTIFY_ANCHOR_RE.findall(response.text)
        assert len(tags) == 1, path

        uri = _attr(tags[0], "data-spotify-uri")
        href = _attr(tags[0], "href")
        assert uri is not None, (path, tags[0])
        assert href is not None, (path, tags[0])

        uri_match = TRACK_URI_RE.match(uri)
        url_match = TRACK_URL_RE.match(href)
        assert uri_match is not None, (path, uri)
        assert url_match is not None, (path, href)
        assert uri_match.group(1) == url_match.group(1) == KNOWN_TRACK_ID, path

    @pytest.mark.parametrize("path", TRACK_LIST_SURFACES)
    def test_the_page_publishes_the_web_url_as_the_fallback_half(
        self, path: str
    ) -> None:
        """``href`` is the half a client with no script and no handler follows."""
        tag = _spotify_tag(_client().get(path).text)
        assert _attr(tag, "href") == KNOWN_TRACK_URL

    @requires_node
    def test_a_handlerless_client_follows_the_web_url_the_page_published(self) -> None:
        """The page's own pair, through the script's own rule, both ways."""
        pairs = []
        for path in TRACK_LIST_SURFACES:
            tag = _spotify_tag(_client().get(path).text)
            pairs.append((_attr(tag, "data-spotify-uri"), _attr(tag, "href")))
        links = ", ".join(
            f"{{uri: {_js(uri)}, web: {_js(href)}}}" for uri, href in pairs
        )
        out = _run_node(
            f"([{links}].map(function (link) {{"
            "  return { withoutHandler: api.hrefFor(link, false),"
            "           withHandler: api.hrefFor(link, true) };"
            "}))"
        )
        assert len(out) == len(pairs)
        for (uri, href), result in zip(pairs, out, strict=True):
            assert result["withoutHandler"] == href, href
            assert result["withHandler"] == uri, uri

    def test_every_page_loads_the_round_trip_script_once(self) -> None:
        base = BASE_HTML.read_text(encoding="utf-8")
        assert base.count('src="/static/js/deep-link.js"') == 1
        assert 'src="/static/js/deep-link.js" defer' in base

    def test_the_script_is_served_as_javascript(self) -> None:
        response = _client().get("/static/js/deep-link.js")
        assert response.status_code == 200
        assert "javascript" in response.headers["content-type"]
        assert response.content == DEEP_LINK_JS.read_bytes()
        assert "data-spotify-uri" in response.text


# =============================================================================
# The external actions the browser builds itself
# =============================================================================


class TestTheOtherExternalActionsCarryTheUri:
    """A row built in the browser marks the same attribute, from the same rule."""

    def test_the_search_field_marks_its_rows(self) -> None:
        source = SEARCH_JS.read_text(encoding="utf-8")
        assert "window.SpotifyDeepLink" in source
        assert "api.uriFor(hit.kind, hit.spotify_id)" in source
        assert 'link.setAttribute("data-spotify-uri", uri)' in source

    def test_the_for_you_card_marks_its_open_action(self) -> None:
        source = RECOMMEND_HTML.read_text(encoding="utf-8")
        assert "spotifyDeepUri" in source
        assert "data-spotify-uri='" in source
        assert 'api.uriFor("track"' in source
