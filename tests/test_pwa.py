"""Installable-PWA wiring tests (roadmap item B-3).

Guards four contracts, and nothing else:

(a) the service worker states an **explicit** cache policy — a versioned
    cache name, a precache list that holds app-shell assets only, ``/api/``
    excluded outright, no ``.html`` in the cacheable allow-list and exactly
    one cache write (the static-asset branch);
(b) a mirror of that policy, driven by the constants parsed out of ``sw.js``,
    rejects dynamic HTML and every ``/api/`` path and accepts shell assets —
    the documented fear was stale HTML, so its absence is asserted as
    behaviour, not just as a missing string;
(c) the manifest parses, declares ``standalone`` and a ``start_url``, and
    every icon it declares exists on disk, matches the size it claims and is
    really served by the ``/static`` mount;
(d) ``base.html`` links the manifest, declares a theme colour taken from the
    B-1 token sheet, and registers the worker only where a browser has one;
(e) **KI-025** · the worker is fetched from the *root* (``/sw.js``), because a
    worker's scope is its script's directory — from ``/static/sw.js`` it was
    ``/static/``, which covers no navigation, so the network-first HTML branch,
    the cached fallback and the offline notice were all dormant.  The route
    that serves it, the header that states the scope, and the update path (a
    ``CACHE_VERSION`` bump) are pinned here; what a browser *reports* as the
    scope is measured in ``tests/e2e/test_pwa_playwright.py``.
"""

import json
import posixpath
import re
import struct
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient

from spotify_ai.api.main import create_app
from spotify_ai.web import pages

WEB_DIR = Path(__file__).resolve().parents[1] / "src" / "spotify_ai" / "web"
STATIC_DIR = WEB_DIR / "static"
MANIFEST = STATIC_DIR / "manifest.webmanifest"
SW = STATIC_DIR / "sw.js"
BASE = WEB_DIR / "templates" / "base.html"
TOKENS = STATIC_DIR / "css" / "design-tokens.css"

#: The four stylesheets/scripts every page loads, and the manifest itself: the
#: app shell the worker is allowed to precache.
SHELL_ASSETS = (
    "/static/css/design-tokens.css",
    "/static/css/components.css",
    "/static/style.css",
    "/static/manifest.webmanifest",
)

#: Paths that carry live data.  None of these may ever be cached.
DYNAMIC_PATHS = (
    "/",
    "/dashboard",
    "/chat",
    "/insights",
    "/system-status",
    "/dashboard/streak",
    "/explore/chart",
    "/api/chat/query",
    "/api/analytics/dashboard",
)

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _js_array(source: str, name: str) -> list[str]:
    """The single-quoted strings of ``const NAME = [ ... ];`` in the worker."""
    match = re.search(rf"const\s+{name}\s*=\s*\[(.*?)\];", source, re.S)
    assert match, f"sw.js must declare a {name} array"
    return re.findall(r"'([^']*)'", match.group(1))


def _js_function(source: str, name: str) -> str:
    """The body of ``function name(...) { ... }`` (brace-balanced, no nesting
    games — these helpers are flat)."""
    start = source.index(f"function {name}(")
    depth = 0
    for index in range(source.index("{", start), len(source)):
        if source[index] == "{":
            depth += 1
        elif source[index] == "}":
            depth -= 1
            if depth == 0:
                return source[start : index + 1]
    raise AssertionError(f"{name} is not brace-balanced")


def _mirror_policy(
    source: str,
    pathname: str,
    *,
    mode: str = "no-cors",
    method: str = "GET",
    accept: str = "text/css",
) -> bool:
    """``isCacheableAsset`` re-expressed in Python from the *parsed* constants.

    Deliberately a mirror: it must move when the worker's own constants move.
    """
    if mode == "navigate":
        return False
    if method != "GET":
        return False
    if any(pathname.startswith(p) for p in _js_array(source, "NEVER_CACHE_PREFIXES")):
        return False
    if not pathname.startswith("/static/"):
        return False
    if "text/html" in accept:
        return False
    extensions = _js_array(source, "CACHEABLE_ASSET_EXTENSIONS")
    return any(pathname.endswith(ext) for ext in extensions)


@pytest.fixture(scope="module")
def sw_source() -> str:
    return SW.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def manifest() -> dict:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


class TestServiceWorkerCachePolicy:
    """(a) the worker's policy is explicit and conservative."""

    def test_cache_name_is_versioned(self, sw_source: str) -> None:
        prefix = re.search(r"const\s+CACHE_PREFIX\s*=\s*'([^']+)';", sw_source)
        version = re.search(r"const\s+CACHE_VERSION\s*=\s*'([^']+)';", sw_source)
        assert prefix, "sw.js must name its cache prefix"
        assert version and version.group(1), "sw.js must version its cache name"
        assert re.search(
            r"const\s+CACHE_NAME\s*=\s*`\$\{CACHE_PREFIX\}-v\$\{CACHE_VERSION\}`;",
            sw_source,
        ), "CACHE_NAME must be built from the prefix and the version"

    def test_precache_list_is_the_app_shell_only(self, sw_source: str) -> None:
        urls = _js_array(sw_source, "PRECACHE_URLS")
        assert urls, "the worker must precache something"
        assert len(urls) == len(set(urls)), "duplicate entry in PRECACHE_URLS"
        for url in urls:
            assert url.startswith("/static/"), url
            assert not url.endswith(".html"), f"HTML is not precacheable: {url}"
            assert (STATIC_DIR / url[len("/static/") :]).is_file(), url
        for asset in SHELL_ASSETS:
            assert asset in urls, f"app shell asset not precached: {asset}"

    def test_precache_list_never_names_the_api_or_a_page(self, sw_source: str) -> None:
        urls = _js_array(sw_source, "PRECACHE_URLS")
        assert _js_array(sw_source, "NEVER_CACHE_PREFIXES") == ["/api/"]
        for url in urls:
            assert not url.startswith("/api/"), url
        assert "/" not in urls and "/dashboard" not in urls

    def test_html_is_not_in_the_cacheable_extension_allow_list(
        self, sw_source: str
    ) -> None:
        extensions = _js_array(sw_source, "CACHEABLE_ASSET_EXTENSIONS")
        assert extensions
        assert ".html" not in extensions and ".htm" not in extensions
        for url in _js_array(sw_source, "PRECACHE_URLS"):
            suffix = "." + url.rsplit(".", 1)[-1]
            assert suffix in extensions, (
                f"{url} is precached but {suffix} is not cacheable"
            )

    def test_the_only_cache_write_is_the_static_asset_branch(
        self, sw_source: str
    ) -> None:
        # Exactly two write sites, both asset-side: cacheFirst's fresh fetch and
        # its stale-while-revalidate refresh.  The refresh is the safety net for
        # a missed CACHE_VERSION bump — without it a deploy could not reach any
        # returning browser that already has the stylesheet cached.
        assert sw_source.count("cache.put(") == 2, (
            "an extra cache-write site needs the asset-only policy re-checked"
        )
        cache_first = _js_function(sw_source, "cacheFirst")
        assert cache_first.count("cache.put(") == 2
        assert "cache.put(request, request_copy)" not in cache_first
        assert "cache.put(" not in _js_function(sw_source, "networkFirst")
        assert "cache.put(" not in _js_function(sw_source, "renderOfflineShell")

    def test_navigation_is_network_first_with_a_cache_fallback(
        self, sw_source: str
    ) -> None:
        network_first = _js_function(sw_source, "networkFirst")
        fetch_at = network_first.index("fetch(request")
        match_at = network_first.index("caches.match(request)")
        assert fetch_at < match_at, "the network must be tried before the cache"
        assert "offlineNotice()" in network_first, "a fallback for no cache at all"
        assert "cache: 'no-store'" in network_first, (
            "KI-025: a navigation must not be answered from the HTTP cache "
            "either, or a stale authenticated page could reach the owner"
        )
        assert "request.mode === 'navigate'" in sw_source
        assert "respondWith(networkFirst(request))" in sw_source
        assert sw_source.index("request.mode === 'navigate'") < sw_source.index(
            "respondWith(networkFirst(request))"
        )

    def test_api_requests_are_handed_straight_to_the_network(
        self, sw_source: str
    ) -> None:
        assert "if (isNeverCached(url.pathname)) return;" in sw_source, (
            "the /api/ guard must live in the fetch listener itself"
        )
        guard = sw_source.index("if (isNeverCached(url.pathname)) return;")
        assert guard < sw_source.index("event.respondWith("), (
            "the /api/ guard must run before anything is answered from a cache"
        )
        assert "if (url.origin !== self.location.origin) return;" in sw_source

    def test_activate_deletes_every_older_shell_cache(self, sw_source: str) -> None:
        activate = sw_source[
            sw_source.index("addEventListener('activate'") : sw_source.index(
                "addEventListener('fetch'"
            )
        ]
        flat = re.sub(r"\s+", "", activate)
        assert "caches.keys()" in flat
        assert "caches.delete(name)" in flat
        assert "name.startsWith(CACHE_PREFIX)" in flat
        assert "name!==CACHE_NAME" in flat

    def test_the_mirrored_policy_rejects_dynamic_html_and_the_api(
        self, sw_source: str
    ) -> None:
        for path in DYNAMIC_PATHS:
            assert not _mirror_policy(sw_source, path, mode="navigate"), path
            assert not _mirror_policy(sw_source, path, mode="cors"), path
        for path in DYNAMIC_PATHS:
            assert not _mirror_policy(
                sw_source, path, mode="no-cors", accept="text/html, */*"
            ), path

    def test_the_mirrored_policy_accepts_shell_assets_and_refuses_stray_html(
        self, sw_source: str
    ) -> None:
        assert _mirror_policy(sw_source, "/static/style.css", accept="text/css")
        assert _mirror_policy(
            sw_source, "/static/icons/icon-192.png", accept="image/png"
        )
        assert _mirror_policy(sw_source, "/static/manifest.webmanifest", accept="*/*")
        # An HTML file that happens to live under /static/ is still not cached,
        # and a navigation is never answered from it.
        assert not _mirror_policy(sw_source, "/static/index.html", accept="text/html")
        assert not _mirror_policy(
            sw_source, "/static/index.html", mode="navigate", accept="text/html"
        )
        assert not _mirror_policy(sw_source, "/static/style.css", mode="navigate")
        assert not _mirror_policy(sw_source, "/api/analytics/tracks", accept="*/*")


class TestManifest:
    """(c) the manifest is real, standalone and fully backed by files."""

    def test_manifest_parses_and_declares_a_name(self, manifest: dict) -> None:
        assert manifest["name"] == "Spotify AI Analytics"
        assert manifest["short_name"] == "Spotify AI"
        assert len(manifest["short_name"]) <= 12, "short_name is the install label"

    def test_manifest_is_standalone_with_a_start_url(self, manifest: dict) -> None:
        assert manifest["display"] == "standalone"
        assert manifest["start_url"] == "/"
        assert manifest["scope"] == "/"

    def test_manifest_declares_theme_and_background_colours(
        self, manifest: dict
    ) -> None:
        hex_colour = re.compile(r"^#[0-9a-fA-F]{6}$")
        assert hex_colour.match(manifest["theme_color"]), manifest["theme_color"]
        assert hex_colour.match(manifest["background_color"]), manifest[
            "background_color"
        ]

    def test_theme_colour_is_the_b1_surface_token(self, manifest: dict) -> None:
        token = re.search(
            r"--color-surface:\s*(#[0-9a-fA-F]{3,8});", TOKENS.read_text()
        )
        assert token, "--color-surface not found in design-tokens.css"
        assert manifest["theme_color"].lower() == token.group(1).lower()

    def test_every_declared_icon_exists_and_matches_its_declared_size(
        self, manifest: dict
    ) -> None:
        icons = manifest["icons"]
        assert len(icons) >= 4
        declared = {(icon["sizes"], icon["type"]) for icon in icons}
        assert ("192x192", "image/png") in declared
        assert ("512x512", "image/png") in declared
        assert any(icon.get("purpose") == "maskable" for icon in icons)
        for icon in icons:
            assert icon["src"].startswith("/static/icons/"), icon["src"]
            path = STATIC_DIR / icon["src"][len("/static/") :]
            assert path.is_file(), icon["src"]
            data = path.read_bytes()
            assert len(data) > 0
            if icon["type"] == "image/png":
                assert data.startswith(PNG_SIGNATURE), icon["src"]
            if icon["sizes"] != "any":
                width, height = (int(part) for part in icon["sizes"].split("x"))
                if icon["type"] == "image/png":
                    actual = struct.unpack(">II", data[16:24])
                    assert actual == (width, height), (icon["src"], actual)
            else:
                assert icon["type"] == "image/svg+xml", icon["src"]

    def test_every_declared_icon_is_served(self, manifest: dict) -> None:
        app = FastAPI()
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
        client = TestClient(app, raise_server_exceptions=False)
        for icon in manifest["icons"]:
            response = client.get(icon["src"])
            assert response.status_code == 200, icon["src"]
            assert response.headers["content-type"].startswith(icon["type"]), (
                icon["src"],
                response.headers["content-type"],
            )
            assert len(response.content) > 0


class TestServedAssets:
    """(c/d) the manifest and the worker are really served off /static/."""

    @pytest.fixture()
    def client(self) -> TestClient:
        app = FastAPI()
        app.state.db_available = False
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
        app.include_router(pages.router)
        return TestClient(app, raise_server_exceptions=False)

    def test_the_manifest_is_served_as_json(self, client: TestClient) -> None:
        response = client.get("/static/manifest.webmanifest")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("application/manifest")
        assert json.loads(response.text)["display"] == "standalone"

    def test_the_worker_is_served_as_javascript(self, client: TestClient) -> None:
        """The file is still on the static mount — it is just no longer the URL
        registrations point at (KI-025)."""
        response = client.get("/static/sw.js")
        assert response.status_code == 200
        assert "javascript" in response.headers["content-type"]
        assert "addEventListener('fetch'" in response.text

    def test_the_precache_list_is_served_end_to_end(
        self, client: TestClient, sw_source: str
    ) -> None:
        for url in _js_array(sw_source, "PRECACHE_URLS"):
            assert client.get(url).status_code == 200, url


#: The scope a worker gets by default: the directory of its script.  Spelled
#: out here so the KI-025 defect is asserted as arithmetic and not as prose.
def _default_scope(script_url: str) -> str:
    directory = posixpath.dirname(script_url)
    return directory if directory.endswith("/") else directory + "/"


class TestTheWorkerIsServedFromTheRoot:
    """(e) KI-025 · registrations point at /sw.js, and the app really serves it."""

    @pytest.fixture(scope="class")
    @staticmethod
    def client() -> TestClient:
        return TestClient(create_app(), raise_server_exceptions=False)

    @pytest.fixture(scope="class")
    @staticmethod
    def registered_url() -> str:
        html = BASE.read_text(encoding="utf-8")
        match = re.search(
            r"navigator\.serviceWorker\.register\('([^']+)'(?:,\s*\{[^}]*\})?\)", html
        )
        assert match, "base.html must register the worker"
        return match.group(1)

    def test_the_worker_is_served_at_the_root(self, client: TestClient) -> None:
        response = client.get("/sw.js")
        assert response.status_code == 200, response.status_code
        assert "javascript" in response.headers["content-type"]
        assert "addEventListener('fetch'" in response.text

    def test_the_response_states_the_root_scope(self, client: TestClient) -> None:
        response = client.get("/sw.js")
        assert response.headers["service-worker-allowed"] == "/", dict(response.headers)

    def test_the_worker_is_never_served_from_a_stale_http_cache(
        self, client: TestClient
    ) -> None:
        """A version bump must be *seen*, so the script revalidates every visit."""
        response = client.get("/sw.js")
        assert "no-cache" in response.headers["cache-control"]

    def test_the_served_body_is_the_file_and_no_rendered_page(
        self, client: TestClient
    ) -> None:
        response = client.get("/sw.js")
        assert response.text == SW.read_text(encoding="utf-8")
        # Nothing user-specific: a page navigation renders the shell, this does not.
        assert "serviceWorker.register" not in response.text

    def test_the_registered_url_is_the_served_one(self, registered_url: str) -> None:
        assert registered_url == "/sw.js"

    def test_the_registered_path_gives_a_scope_that_covers_navigation(
        self, registered_url: str
    ) -> None:
        scope = _default_scope(registered_url)
        assert scope == "/", scope
        for page_path in DYNAMIC_PATHS:
            assert page_path.startswith(scope), page_path
        assert "/static/style.css".startswith(scope)

    def test_the_previous_path_could_not_have_covered_a_navigation(self) -> None:
        """The defect, as arithmetic: /static/ is not an ancestor of a page."""
        scope = _default_scope("/static/sw.js")
        assert scope == "/static/"
        assert not "/chat".startswith(scope)
        assert not "/".startswith(scope)

    def test_a_version_bump_is_what_ships_a_new_cache(
        self, client: TestClient, sw_source: str
    ) -> None:
        """The documented update path, pinned end to end.

        Bumping ``CACHE_VERSION`` is the only thing that changes
        ``CACHE_NAME``; the route serves the script ``Cache-Control: no-cache``
        so a browser revalidates it on the next visit instead of trusting the
        copy it holds; a changed body installs the new worker; and that
        worker's ``activate`` deletes every older ``spotify-ai-shell-*`` cache.
        Nothing cached survives a bump — which is the point of making one the
        documented way to ship.
        """
        version = re.search(r"const\s+CACHE_VERSION\s*=\s*'([^']+)';", sw_source)
        assert version and version.group(1), "the cache name must carry a version"
        assert "caches.delete(name)" in sw_source
        response = client.get("/sw.js")
        assert "no-cache" in response.headers["cache-control"]
        assert response.text == SW.read_text(encoding="utf-8")


class TestBaseTemplateWiring:
    """(d) base.html opts the whole app into the PWA."""

    @pytest.fixture()
    def client(self) -> TestClient:
        app = FastAPI()
        app.state.db_available = False
        app.include_router(pages.router)
        return TestClient(app, raise_server_exceptions=False)

    def test_base_links_the_manifest(self) -> None:
        html = BASE.read_text(encoding="utf-8")
        assert 'rel="manifest"' in html
        assert 'href="/static/manifest.webmanifest"' in html

    def test_base_declares_a_theme_colour_from_the_token_sheet(self) -> None:
        html = BASE.read_text(encoding="utf-8")
        assert 'name="theme-color"' in html
        assert "getPropertyValue('--color-surface')" in html, (
            "the theme colour must come from the B-1 token sheet, not a literal"
        )

    def test_base_registers_the_worker_only_where_it_exists(self) -> None:
        html = BASE.read_text(encoding="utf-8")
        assert (
            "navigator.serviceWorker.register('/sw.js', { updateViaCache: 'none' })"
            in html
        )
        assert "'serviceWorker' in navigator" in html
        guard = html.index("'serviceWorker' in navigator")
        assert guard < html.index("navigator.serviceWorker.register("), (
            "registration must sit behind the feature test"
        )

    def test_base_retires_the_old_static_scoped_registration(self) -> None:
        """KI-025 · a leftover /static/ registration outranks the root scope for
        /static/* requests, so it must be unregistered, not merely ignored."""
        html = BASE.read_text(encoding="utf-8")
        assert "navigator.serviceWorker.getRegistrations()" in html
        assert "unregister()" in html
        assert "worker.scriptURL.indexOf('/static/sw.js')" in html

    def test_a_rendered_page_carries_the_pwa_head(self, client: TestClient) -> None:
        html = client.get("/demo/components").text
        assert 'rel="manifest"' in html
        assert 'name="theme-color"' in html
        assert (
            "navigator.serviceWorker.register('/sw.js', { updateViaCache: 'none' })"
            in html
        )
        assert "navigator.serviceWorker.register('/static/sw.js')" not in html
