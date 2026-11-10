"""L1 · the install layer: manifest, worker headers, head partial, client script.

What is pinned here, and why each pin is a real contract rather than a
restatement:

(a) the manifest is *installable* and fully backed by files — every icon,
    shortcut icon and screenshot it declares exists on disk, is non-empty and
    (for the screenshots) is really the size it claims, read out of the PNG
    IHDR chunk.  The two screenshots are captures of the running app, so a
    stale one is caught by its dimensions only if the viewport changes; the
    honest guarantee is that the file is a real PNG of the declared size.
(b) ``/sw.js`` is served with the two headers a worker update depends on
    (``Service-Worker-Allowed: /`` and ``Cache-Control: no-cache``) for GET and
    for HEAD, because a probe that gets 405 reads as "no worker at all".
(c) ``base.html`` includes ``partials/_pwa_head.html`` exactly once — the
    partial owns the apple/meta pair and the install slot, and two copies would
    mean two slots and two sets of apple icons.
(d) the two theme colours in the partial are the token sheet's
    ``--color-surface`` for each theme.  They are the only colour literals this
    lane adds, and a copy that drifts from design-tokens.css is worse than no
    copy at all.
(e) ``pwa.js`` parses (``node --check``) and declares exactly the public
    surface the lane promises — and no colour literal, since it is under the
    B-1 ad-hoc census.
"""

import json
import re
import shutil
import struct
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from spotify_ai.api.main import create_app

WEB_DIR = Path(__file__).resolve().parents[1] / "src" / "spotify_ai" / "web"
STATIC_DIR = WEB_DIR / "static"
TEMPLATES = WEB_DIR / "templates"
MANIFEST = STATIC_DIR / "manifest.webmanifest"
SW = STATIC_DIR / "sw.js"
PWA_JS = STATIC_DIR / "js" / "pwa.js"
PWA_CSS = STATIC_DIR / "css" / "pwa.css"
HEAD_PARTIAL = TEMPLATES / "partials" / "_pwa_head.html"
BASE = TEMPLATES / "base.html"
TOKENS = STATIC_DIR / "css" / "design-tokens.css"
NODE = shutil.which("node")

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _js_array(source: str, name: str) -> list[str]:
    match = re.search(rf"const\s+{name}\s*=\s*\[(.*?)\];", source, re.S)
    assert match, f"sw.js must declare a {name} array"
    return re.findall(r"'([^']*)'", match.group(1))


def _png_size(path: Path) -> tuple[int, int]:
    data = path.read_bytes()
    assert data.startswith(PNG_SIGNATURE), path
    return struct.unpack(">II", data[16:24])


def _token(name: str, scope: str = ":root") -> str:
    """The value of ``--name`` in the block that starts at ``scope``."""
    source = TOKENS.read_text(encoding="utf-8")
    start = source.index(scope)
    # the theme blocks are flat enough for a first-match read after the anchor
    match = re.search(rf"{re.escape(name)}:\s*([^;]+);", source[start:])
    assert match, f"{name} not found after {scope}"
    return match.group(1).strip()


@pytest.fixture(scope="module")
def manifest() -> dict:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def sw_source() -> str:
    return SW.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def partial() -> str:
    return HEAD_PARTIAL.read_text(encoding="utf-8")


class TestManifestIsInstallable:
    def test_identity_and_scope_are_unchanged(self, manifest: dict) -> None:
        assert manifest["id"] == "/"
        assert manifest["start_url"] == "/"
        assert manifest["scope"] == "/"
        assert manifest["display"] == "standalone"

    def test_display_override_prefers_standalone_then_minimal_ui(
        self, manifest: dict
    ) -> None:
        assert manifest["display_override"][0] == "standalone"
        assert "minimal-ui" in manifest["display_override"]

    def test_language_direction_and_categories(self, manifest: dict) -> None:
        assert manifest["lang"] == "en"
        assert manifest["dir"] == "ltr"
        assert isinstance(manifest["categories"], list) and manifest["categories"]
        assert "music" in manifest["categories"]

    def test_a_native_app_is_never_preferred(self, manifest: dict) -> None:
        assert manifest["prefer_related_applications"] is False

    def test_every_icon_is_a_real_non_empty_file(self, manifest: dict) -> None:
        icons = manifest["icons"]
        assert len(icons) >= 4
        purposes = {icon.get("purpose") for icon in icons}
        assert "maskable" in purposes, "one maskable icon is the install minimum"
        for icon in icons:
            path = STATIC_DIR / icon["src"][len("/static/") :]
            assert path.is_file(), icon["src"]
            assert path.stat().st_size > 0, icon["src"]
            if icon["sizes"] != "any":
                assert _png_size(path) == tuple(
                    int(part) for part in icon["sizes"].split("x")
                ), icon["src"]

    def test_shortcuts_point_at_pages_that_exist_and_a_sized_icon(
        self, manifest: dict
    ) -> None:
        shortcuts = {
            shortcut["short_name"]: shortcut for shortcut in manifest["shortcuts"]
        }
        assert set(shortcuts) == {"Chat", "Library", "Discover"}
        assert shortcuts["Chat"]["url"] == "/chat"
        assert shortcuts["Library"]["url"] == "/library"
        assert shortcuts["Discover"]["url"] == "/discover"
        for shortcut in manifest["shortcuts"]:
            assert shortcut["name"] and shortcut["description"]
            for icon in shortcut["icons"]:
                assert icon["sizes"] == "192x192", icon
                path = STATIC_DIR / icon["src"][len("/static/") :]
                assert path.is_file(), icon["src"]
                assert path.stat().st_size > 0

    def test_screenshots_are_real_captures_at_the_declared_sizes(
        self, manifest: dict
    ) -> None:
        screenshots = manifest["screenshots"]
        assert {shot["form_factor"] for shot in screenshots} == {"narrow", "wide"}
        assert len({shot["src"] for shot in screenshots}) == len(screenshots)
        for shot in screenshots:
            path = STATIC_DIR / shot["src"][len("/static/") :]
            assert path.is_file(), shot["src"]
            assert path.stat().st_size > 5000, f"{shot['src']} looks like a stub"
            declared = tuple(int(part) for part in shot["sizes"].split("x"))
            assert _png_size(path) == declared, (shot["src"], declared)

    def test_the_screenshots_exist_in_the_shape_a_store_listing_needs(
        self, manifest: dict
    ) -> None:
        by_kind = {shot["form_factor"]: shot for shot in manifest["screenshots"]}
        assert by_kind["narrow"]["sizes"] == "390x844"
        assert by_kind["wide"]["sizes"] == "1440x900"
        for shot in manifest["screenshots"]:
            assert shot["type"] == "image/png"
            assert shot["label"], "a screenshot without a label is not shown by Chrome"


class TestServiceWorkerRoute:
    @pytest.fixture(scope="class")
    @staticmethod
    def client() -> TestClient:
        return TestClient(create_app(), raise_server_exceptions=False)

    def test_get_serves_the_worker_with_its_scope_and_no_cache(
        self, client: TestClient
    ) -> None:
        response = client.get("/sw.js")
        assert response.status_code == 200
        assert response.headers["service-worker-allowed"] == "/"
        assert "no-cache" in response.headers["cache-control"]

    def test_head_answers_with_the_same_headers(self, client: TestClient) -> None:
        response = client.head("/sw.js")
        assert response.status_code == 200, (
            "a 405 on HEAD reads as 'no worker' to a deploy probe"
        )
        assert response.headers["service-worker-allowed"] == "/"
        assert "no-cache" in response.headers["cache-control"]

    def test_the_new_shell_assets_are_precached(self, sw_source: str) -> None:
        urls = _js_array(sw_source, "PRECACHE_URLS")
        assert len(urls) == len(set(urls)), "duplicate entry in PRECACHE_URLS"
        for asset in (
            "/static/css/pwa.css",
            "/static/css/player.css",
            "/static/css/chat-player.css",
            "/static/css/debug.css",
            "/static/js/store.js",
            "/static/js/player.js",
            "/static/js/pwa.js",
            "/static/js/debug-console.js",
            "/static/js/chat-playlist-card.js",
            "/static/js/memory-pill.js",
        ):
            assert asset in urls, asset
            assert (STATIC_DIR / asset[len("/static/") :]).is_file(), asset

    def test_html_is_still_never_precached(self, sw_source: str) -> None:
        assert not [
            url
            for url in _js_array(sw_source, "PRECACHE_URLS")
            if url.endswith(".html")
        ]
        assert ".html" not in _js_array(sw_source, "CACHEABLE_ASSET_EXTENSIONS")

    def test_a_waiting_worker_can_be_asked_to_activate(self, sw_source: str) -> None:
        assert "addEventListener('message'" in sw_source
        assert "SKIP_WAITING" in sw_source

    def test_the_cache_version_was_bumped_for_this_wave(self, sw_source: str) -> None:
        version = re.search(r"const\s+CACHE_VERSION\s*=\s*'([^']+)';", sw_source)
        assert version, "CACHE_VERSION must be a quoted constant"
        assert int(version.group(1)) >= 6, (
            "v5 is the studio redesign's cache; this wave's assets need a bump"
        )


class TestHeadPartial:
    def test_base_includes_the_partial_exactly_once(self) -> None:
        html = BASE.read_text(encoding="utf-8")
        assert html.count('{% include "partials/_pwa_head.html" %}') == 1

    def test_apple_touch_icons_cover_the_three_sizes(self, partial: str) -> None:
        for size, src in (
            ("180x180", "/static/icons/icon-180.png"),
            ("192x192", "/static/icons/icon-192.png"),
            ("512x512", "/static/icons/icon-512.png"),
        ):
            assert f'rel="apple-touch-icon" sizes="{size}" href="{src}"' in partial
            path = STATIC_DIR / src[len("/static/") :]
            assert path.is_file() and path.stat().st_size > 0, src

    def test_the_standalone_flags_are_both_declared(self, partial: str) -> None:
        assert 'name="apple-mobile-web-app-capable" content="yes"' in partial
        assert 'name="mobile-web-app-capable" content="yes"' in partial
        assert 'name="apple-mobile-web-app-title"' in partial
        assert 'name="apple-mobile-web-app-status-bar-style"' in partial

    def test_the_theme_colours_are_the_token_values(self, partial: str) -> None:
        dark = _token("--color-surface", ":root")
        light = _token("--color-surface", 'html[data-theme="light"]')
        assert dark == "#121212"
        assert f'media="(prefers-color-scheme: dark)" content="{dark}"' in partial, (
            "the dark theme colour must mirror --color-surface"
        )
        assert f'media="(prefers-color-scheme: light)" content="{light}"' in partial, (
            "the light theme colour must mirror the light --color-surface"
        )

    def test_telephone_detection_is_off(self, partial: str) -> None:
        assert 'name="format-detection"' in partial
        assert "telephone=no" in partial

    def test_the_install_slot_is_declared_inside_a_template(self, partial: str) -> None:
        assert (
            '<div id="pwa-install-slot" data-testid="pwa-install-slot"></div>'
            in partial
        )
        # A live <div> in <head> would end the head early and re-parent every
        # stylesheet into <body>; the slot therefore ships inert.
        assert '<template id="pwa-install-slot-template">' in partial
        head_start = partial.index("<template")
        div_at = partial.index('<div id="pwa-install-slot"')
        assert head_start < div_at


class TestClientScript:
    @pytest.mark.skipif(NODE is None, reason="node is not installed")
    def test_pwa_js_parses(self) -> None:
        result = subprocess.run(
            [str(NODE), "--check", str(PWA_JS)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr

    def test_the_public_surface_is_the_one_promised(self) -> None:
        source = PWA_JS.read_text(encoding="utf-8")
        assert "window.HermesPWA = api;" in source
        for member in ("register", "refresh", "installPromptAvailable", "install"):
            assert f"{member}:" in source, member
        assert "if (window.HermesPWA) return;" in source, "it must not run twice"

    def test_dismissal_is_remembered_under_the_documented_key(self) -> None:
        source = PWA_JS.read_text(encoding="utf-8")
        assert "hermes:pwaInstallDismissed" in source
        assert "appinstalled" in source
        assert "beforeinstallprompt" in source

    def test_the_card_is_only_drawn_from_a_real_event(self) -> None:
        source = PWA_JS.read_text(encoding="utf-8")
        # buildCard() has exactly one call site and it is inside the event
        # handler; a timer or a heuristic would be a fake prompt.
        assert source.count("buildCard(") == 2  # definition + one call
        handler = source[source.index("addEventListener('beforeinstallprompt'") :]
        assert "renderInstallCard()" in handler
        assert "setTimeout" not in source

    def test_ios_gets_a_hint_not_a_prompt(self) -> None:
        source = PWA_JS.read_text(encoding="utf-8")
        assert "renderIosHint" in source
        assert "Add to Home Screen" in source

    def test_every_step_is_logged_to_the_debug_console_when_it_exists(self) -> None:
        source = PWA_JS.read_text(encoding="utf-8")
        assert "window.HermesDebug?.log" in source or "window.HermesDebug" in source
        assert "HermesDebug.log('api'," in source
        assert "try {" in source, "the console hook must be guarded"

    def test_the_script_and_stylesheet_state_no_colour_literal(self) -> None:
        pattern = re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(")
        assert pattern.findall(PWA_JS.read_text(encoding="utf-8")) == []
        assert pattern.findall(PWA_CSS.read_text(encoding="utf-8")) == []

    def test_the_stylesheet_styles_the_card_it_draws(self) -> None:
        css = PWA_CSS.read_text(encoding="utf-8")
        for class_name in (
            ".pwa-install-card",
            ".pwa-install-hint",
            ".pwa-install-accept",
            ".pwa-install-dismiss",
        ):
            assert class_name in css, class_name
        assert "prefers-reduced-motion" in css
        assert "env(safe-area-inset-top" in css
