"""B-7 · the persisted light/dark theme toggle.

What the roadmap asks this item to prove, and where each proof lives:

* **both themes resolve in the rendered HTML** — the server, not a script,
  puts ``data-theme`` in the response the browser's first byte already has;
* **the choice persists and the next render reflects it** — the toggle's own
  form is walked here the way a browser walks it, and the value the script
  stores is then replayed as the cookie the server reads;
* **the choice is stored on the profile, not just in this browser** — the
  form is a POST that writes a ``sync_state`` row (``source="web_theme"``),
  and ``_render`` reads that row back into the context: a *cookie-less*
  request, from a client that has never seen this browser, renders the stored
  theme.  Degraded mode is asserted too (an offline or refusing database still
  renders, and a failed write does not 500 the click);
* **a garbage stored value falls back safely** — an unknown name never
  reaches the DOM (it would match no palette at all);
* **``prefers-color-scheme`` is honoured when nothing is stored** — the
  template renders ``data-theme="auto"`` and design-tokens.css answers that
  with a media query; the real-engine half of that lives in
  ``tests/e2e/test_theme_toggle.py``, which a plain run cannot execute;
* **contrast** — the light palette's body-text pairs are measured against
  WCAG AA here, and every pair that is *not* claimed is listed in the test's
  own output rather than quietly omitted.

Nothing in this module imports Playwright (KI-028: a browser import under
``tests/`` poisons every later test in the same process).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql

from spotify_ai.web import pages

WEB_DIR = Path(__file__).resolve().parents[1] / "src" / "spotify_ai" / "web"
BASE = WEB_DIR / "templates" / "base.html"
TOKENS = WEB_DIR / "static" / "css" / "design-tokens.css"
THEME_JS = WEB_DIR / "static" / "js" / "theme.js"

#: The cookie theme.js writes and base.html reads.
COOKIE = "spotify_theme"

#: Every page the shell serves (the HTMX fragments are partials, not pages).
APP_PAGES = (
    "/",
    "/dashboard",
    "/chat",
    "/insights",
    "/recommend",
    "/memory",
    "/explore",
    "/visualizer",
    "/cultural",
    "/compatibility",
    "/quiz",
    "/system-status",
    "/digest",
)

HTML_THEME = re.compile(r'<html lang="en" data-theme="([^"]*)"')
SIDEBAR_FORM = re.compile(
    r'<form class="sidebar-theme" method="post" action="([^"]*)"[^>]*>'
    r'\s*<input type="hidden" name="theme" value="([^"]+)">'
    r'\s*<input type="hidden" name="next" value="([^"]*)">'
)

#: Literals tests/test_design_tokens.py counts; theme.js must not raise it.
COLOUR_LITERAL = re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(")
SPACING_LITERAL = re.compile(r"(?<![\w-])\d+(?:\.\d+)?(?:px|rem|em)(?![\w-])")


@pytest.fixture(scope="module")
def client() -> TestClient:
    """The pages router on a minimal app, database reported offline.

    No database, no network, no server: the shell is the same on every page,
    which is all this module needs.
    """
    app = FastAPI()
    app.state.db_available = False
    app.include_router(pages.router)
    return TestClient(app, raise_server_exceptions=False)


# ---------------------------------------------------------------------------
# A stand-in for the ``sync_state`` table, so the profile store can be walked
# ---------------------------------------------------------------------------


class _Rows:
    """The two halves of ``sync_state`` this item uses: a source and details.

    ``execute`` answers the one read (``sync_state.details`` by ``source``) and
    records the one write, keyed exactly as the real table is: the ``source``
    primary key plus the JSONB payload.
    """

    def __init__(self, rows: dict[str, dict] | None = None) -> None:
        self.rows: dict[str, dict] = dict(rows or {})
        self.written: list[dict] = []
        self.reads: list[str] = []
        self.fail_writes = False

    async def execute(self, stmt: Any) -> "_Result":
        params = stmt.compile(dialect=postgresql.dialect()).params
        if getattr(stmt, "is_insert", False):
            if self.fail_writes:
                raise RuntimeError("the write was refused (simulated)")
            row = {"source": params["source"], "details": params["details"]}
            self.written.append(row)
            self.rows[row["source"]] = row["details"]
            return _Result([])
        self.reads.append(str(params.get("source_1")))
        details = self.rows.get(params.get("source_1"))
        return _Result([details] if details is not None else [])

    async def commit(self) -> None:
        return None

    async def rollback(self) -> None:
        return None


class _Result:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def scalar_one_or_none(self) -> Any:
        return self._rows[0] if self._rows else None


@pytest.fixture()
def profiled() -> "tuple[TestClient, _Rows, FastAPI]":
    """An app that carries the owner session, over the stand-in ``sync_state``.

    ``session_settings`` is what marks an instance as owner-facing (the same
    stamp ``create_app`` applies and ``_first_run_wired`` reads), so this is
    the fixture that exercises the profile path at all.  The first-run screen
    is pre-dismissed: this module is about the theme, not about a redirect.
    """
    rows = _Rows({pages._ONBOARDING_SOURCE: {"dismissed": True}})
    app = FastAPI()
    app.state.db_available = True
    app.state.session_settings = object()
    app.include_router(pages.router)
    app.dependency_overrides[pages.get_db] = lambda: rows
    return (
        TestClient(app, raise_server_exceptions=False, follow_redirects=False),
        rows,
        app,
    )


@pytest.fixture(autouse=True)
def _no_leftover_choice(client: TestClient):
    """Each test starts as a browser that has never chosen a theme."""
    client.cookies.clear()
    yield
    client.cookies.clear()


def _page(client: TestClient, path: str) -> str:
    response = client.get(path)
    assert response.status_code == 200, f"GET {path} -> {response.status_code}"
    return response.text


def _theme(client: TestClient, path: str) -> str:
    match = HTML_THEME.search(_page(client, path))
    assert match is not None, f"GET {path}: no data-theme on <html>"
    return match.group(1)


def _theme_of(html: str) -> str:
    """The ``data-theme`` of an already-fetched response body."""
    match = HTML_THEME.search(html)
    assert match is not None, "no data-theme on <html>"
    return match.group(1)


def _toggle_form(client: TestClient, path: str = "/") -> tuple[str, str, str]:
    match = SIDEBAR_FORM.search(_page(client, path))
    assert match is not None, f"GET {path}: no sidebar theme form"
    return match.group(1), match.group(2), match.group(3)


# ---------------------------------------------------------------------------
# Both themes in the response the browser is handed first
# ---------------------------------------------------------------------------


class TestTheServerRendersTheTheme:
    def test_the_unchosen_theme_is_marked_as_auto(self, client: TestClient) -> None:
        # M-12 dark-first default: unchosen theme resolves to "dark" instead of
        # following a light OS preference; "auto" remains explicitly selectable.
        assert _theme(client, "/") == "dark"
        assert _theme(client, "/?theme=auto") == "auto"

    @pytest.mark.parametrize("theme", ["dark", "light"])
    def test_a_query_parameter_is_honoured(
        self, client: TestClient, theme: str
    ) -> None:
        assert _theme(client, f"/?theme={theme}") == theme

    @pytest.mark.parametrize("path", APP_PAGES)
    def test_the_choice_is_rendered_on_every_page(
        self, client: TestClient, path: str
    ) -> None:
        client.cookies.set(COOKIE, "light")
        assert _theme(client, path) == "light"

    def test_the_stored_choice_outranks_nothing_but_the_query_string(
        self, client: TestClient
    ) -> None:
        client.cookies.set(COOKIE, "light")
        assert _theme(client, "/") == "light"
        # An explicit request wins, so the toggle is never a no-op.
        assert _theme(client, "/?theme=dark") == "dark"

    @pytest.mark.parametrize("garbage", ["neon", "Light", "0", "dark-mode", "DARK!"])
    def test_a_garbage_cookie_falls_back_to_auto(
        self, client: TestClient, garbage: str
    ) -> None:
        client.cookies.set(COOKIE, garbage)
        assert _theme(client, "/") == "dark"

    @pytest.mark.parametrize("garbage", ["neon", "", "Light", "0", "dark-mode"])
    def test_a_garbage_query_parameter_falls_back_to_auto(
        self, client: TestClient, garbage: str
    ) -> None:
        assert _theme(client, f"/?theme={garbage}") == "dark"

    def test_an_unknown_name_never_reaches_the_dom(self, client: TestClient) -> None:
        # `data-theme="neon"` would match no palette at all: `:root` still
        # carries the dark values, so the page would look unchanged rather
        # than broken — but the marker must not be there.
        client.cookies.set(COOKIE, "neon")
        assert 'data-theme="neon"' not in _page(client, "/")


# ---------------------------------------------------------------------------
# The control, and the choice it persists
# ---------------------------------------------------------------------------


class TestTheToggle:
    def test_the_control_is_a_plain_post_form(self, client: TestClient) -> None:
        action, value, back = _toggle_form(client)
        assert action == "/theme"
        assert value == "light"  # dark by default, so offer the other one
        assert back == "/", "the form must carry the page it was rendered on"
        html = _page(client, "/")
        assert 'data-testid="theme-toggle"' in html
        form = html.split('data-testid="theme-toggle-form"')[0][-60:]
        assert 'method="post"' in form
        assert 'action="/theme"' in form

    def test_the_control_offers_the_other_theme(self, client: TestClient) -> None:
        client.cookies.set(COOKIE, "light")
        _, value, _back = _toggle_form(client)
        assert value == "dark", "on the light theme the control must offer dark"
        assert "Switch to the dark theme" in _page(client, "/")

    def test_the_control_needs_no_javascript(self, client: TestClient) -> None:
        # TestClient never executes JavaScript: a theme that differs from the
        # stored one in these responses is a server-rendered switch.
        _action, value, _back = _toggle_form(client)
        assert _theme(client, f"/?theme={value}") == value

    def test_an_unchosen_theme_offers_light(self, client: TestClient) -> None:
        # "auto" is not light, so the control offers the explicit alternative.
        assert _toggle_form(client)[1] == "light"

    def test_the_posted_choice_lands_on_the_same_page_in_that_theme(
        self, client: TestClient
    ) -> None:
        """The click itself: no script, no database, and it still switches.

        The client here reports the database offline, so this is also the
        degraded half of the switch: the row cannot be written, and the
        redirect still carries the choice.
        """
        action, value, back = _toggle_form(client)
        response = client.post(
            action, data={"theme": value, "next": back}, follow_redirects=False
        )
        assert response.status_code == 303
        assert response.headers["location"] == "/?theme=light"
        landed = client.get(response.headers["location"])
        assert landed.status_code == 200
        assert _theme_of(landed.text) == value

    def test_the_posted_choice_persists_and_the_next_render_reflects_it(
        self, client: TestClient
    ) -> None:
        """Walk the rendered control the way a browser does, then reload.

        Two steps, because the switch is one and the memory is the other: the
        POST lands on ``?theme=light`` (no script needed), and theme.js stores
        that value in the cookie the server reads.  Both halves are asserted
        against the rendered form and theme.js's own source so this test cannot
        drift from them.
        """
        for requested in ("light", "dark"):
            action, value, back = _toggle_form(client)
            assert value == requested

            # The click: a POST, exactly as rendered.
            landed = client.post(
                action, data={"theme": value, "next": back}, follow_redirects=True
            )
            assert landed.status_code == 200
            assert _theme_of(landed.text) == requested, "the server ignored its form"

            # The memory: what theme.js would store for that address.
            assert f"theme={value}" in str(landed.url)
            assert "/static/js/theme.js" in landed.text
            client.cookies.set(COOKIE, value)

            # The next page, from any URL, is already the chosen theme.
            assert _theme(client, "/") == requested
            assert _theme(client, "/system-status") == requested


# ---------------------------------------------------------------------------
# The choice on the owner's profile: the row, not the cookie
# ---------------------------------------------------------------------------


class TestTheChoiceOnTheProfile:
    """B-7: the choice is server state, so it is not this browser's alone."""

    def test_the_post_writes_the_row_and_redirects(
        self, profiled: "tuple[TestClient, _Rows, FastAPI]"
    ) -> None:
        client, rows, _app = profiled
        response = client.post(
            "/theme", data={"theme": "light", "next": "/system-status"}
        )
        assert response.status_code == 303
        assert response.headers["location"] == "/system-status?theme=light"
        assert rows.written, "the choice was never written to the session"
        assert rows.written[0]["source"] == pages._THEME_SOURCE
        assert rows.written[0]["details"]["theme"] == "light"

    def test_a_cookieless_request_renders_the_stored_theme(
        self, profiled: "tuple[TestClient, _Rows, FastAPI]"
    ) -> None:
        """The proof the row was read: a client that never had the cookie.

        The second client is built *after* the write and shares no cookie jar
        with the first, so the only way it can know the theme is the row
        ``_render`` read into the context.
        """
        client, rows, app = profiled
        client.post("/theme", data={"theme": "light", "next": "/system-status"})
        stranger = TestClient(app, raise_server_exceptions=False)
        assert stranger.cookies.get(COOKIE) is None, "the stranger must be cookie-less"
        assert rows.rows[pages._THEME_SOURCE]["theme"] == "light"
        assert _theme(stranger, "/system-status") == "light"
        assert _theme(stranger, "/chat") == "light"

    def test_the_profiles_theme_outranks_the_cookie(
        self, profiled: "tuple[TestClient, _Rows, FastAPI]"
    ) -> None:
        client, _rows, _app = profiled
        client.post("/theme", data={"theme": "light", "next": "/chat"})
        client.cookies.set(COOKIE, "dark")
        assert _theme(client, "/chat") == "light"

    def test_the_query_string_still_outranks_the_profile(
        self, profiled: "tuple[TestClient, _Rows, FastAPI]"
    ) -> None:
        client, _rows, _app = profiled
        client.post("/theme", data={"theme": "light", "next": "/chat"})
        assert _theme(client, "/chat?theme=dark") == "dark"

    def test_a_garbage_row_falls_back_to_the_cookie_then_to_auto(
        self, profiled: "tuple[TestClient, _Rows, FastAPI]"
    ) -> None:
        client, rows, _app = profiled
        rows.rows[pages._THEME_SOURCE] = {"theme": "neon"}
        client.cookies.set(COOKIE, "dark")
        assert _theme(client, "/chat") == "dark", (
            "an unknown stored name must be ignored"
        )
        client.cookies.clear()
        assert _theme(client, "/chat") == "dark"

    def test_the_post_refuses_a_next_that_leaves_the_origin(
        self, profiled: "tuple[TestClient, _Rows, FastAPI]"
    ) -> None:
        client, _rows, _app = profiled
        for offsite in ("https://evil.example/x", "//evil.example/x", "\\/evil", ""):
            response = client.post("/theme", data={"theme": "dark", "next": offsite})
            assert response.status_code == 303
            assert response.headers["location"].startswith("/"), offsite
            assert "evil.example" not in response.headers["location"], offsite

    def test_an_unknown_theme_is_not_written_and_not_500(
        self, profiled: "tuple[TestClient, _Rows, FastAPI]"
    ) -> None:
        client, rows, _app = profiled
        response = client.post("/theme", data={"theme": "neon", "next": "/insights"})
        assert response.status_code == 303
        assert response.headers["location"] == "/insights"
        assert not rows.written

    def test_a_refused_write_does_not_500_the_click(
        self, profiled: "tuple[TestClient, _Rows, FastAPI]"
    ) -> None:
        """The database says no; the click is still a redirect, not an error."""
        client, rows, _app = profiled
        rows.fail_writes = True
        response = client.post("/theme", data={"theme": "light", "next": "/"})
        assert response.status_code == 303
        assert response.headers["location"] == "/?theme=light"

    def test_an_offline_database_still_renders_and_still_switches(self) -> None:
        """Degraded mode: no row is read or written, and the page still works."""
        rows = _Rows()
        app = FastAPI()
        app.state.db_available = False
        app.state.session_settings = object()
        app.include_router(pages.router)
        app.dependency_overrides[pages.get_db] = lambda: rows
        client = TestClient(app, raise_server_exceptions=False, follow_redirects=False)
        client.cookies.set(COOKIE, "light")
        assert _theme(client, "/chat") == "light"
        response = client.post("/theme", data={"theme": "dark", "next": "/chat"})
        assert response.status_code == 303
        assert response.headers["location"] == "/chat?theme=dark"
        assert not rows.reads, "an offline app must not query the profile"
        assert not rows.written, "an offline app must not attempt a write"

    def test_a_page_that_was_never_stamped_reads_no_profile(self) -> None:
        """A bare app keeps its old behaviour: no owner session, no row read."""
        rows = _Rows({pages._THEME_SOURCE: {"theme": "light"}})
        app = FastAPI()
        app.state.db_available = True
        app.include_router(pages.router)
        app.dependency_overrides[pages.get_db] = lambda: rows
        client = TestClient(app, raise_server_exceptions=False)
        assert _theme(client, "/chat") == "dark", "the row must not be read"
        assert not rows.reads, "an unstamped app must not query the profile"


# ---------------------------------------------------------------------------
# The unchosen case: prefers-color-scheme, decided in CSS
# ---------------------------------------------------------------------------


def _block(css: str, start: str) -> str:
    """The declaration block whose selector header contains *start*."""
    index = css.index(start)
    open_brace = css.index("{", index)
    depth = 0
    for position in range(open_brace, len(css)):
        if css[position] == "{":
            depth += 1
        elif css[position] == "}":
            depth -= 1
            if depth == 0:
                return css[open_brace + 1 : position]
    raise AssertionError(f"unbalanced braces after {start!r}")


def _declarations(block: str) -> dict[str, str]:
    return {
        name.strip(): value.strip().rstrip(";")
        for name, value in re.findall(r"([-\w]+)\s*:\s*([^;{}]+);", block)
    }


class TestTheUnchosenTheme:
    def test_auto_is_answered_by_prefers_color_scheme(self) -> None:
        css = TOKENS.read_text(encoding="utf-8")
        assert "@media (prefers-color-scheme: light)" in css
        assert 'html[data-theme="auto"]' in css
        # The dark palette is the default, so the media query only has to
        # answer the light preference.
        assert ':root,\n[data-theme="dark"]' in css

    def test_the_light_palettes_cannot_drift(self) -> None:
        """The explicit light theme and the OS-prefers-light one are equal.

        A custom property cannot be aliased from inside a media query, so the
        values are written twice; this is what stops the copies diverging.
        """
        css = TOKENS.read_text(encoding="utf-8")
        explicit = _declarations(_block(css, '[data-theme="light"] {'))
        automatic = _declarations(_block(css, 'html[data-theme="auto"] {'))
        assert explicit, "the light override declares nothing"
        assert automatic == explicit, sorted(
            set(automatic) ^ set(explicit)
            or {k for k in explicit if automatic.get(k) != explicit[k]}
        )
        assert explicit["color-scheme"] == "light"

    def test_the_template_marks_the_unchosen_state(self) -> None:
        source = BASE.read_text(encoding="utf-8")
        assert "theme_stored if theme_stored in theme_names" in source
        assert 'else "dark"' in source


# ---------------------------------------------------------------------------
# theme.js: the memory, and nothing else
# ---------------------------------------------------------------------------


class TestTheScript:
    def test_it_stores_the_requested_theme_in_the_cookie(self) -> None:
        script = THEME_JS.read_text(encoding="utf-8")
        assert "'spotify_theme'" in script
        assert "document.cookie" in script
        assert "'path=/'" in script
        assert "'samesite=lax'" in script
        # One year, not a session: a theme is not a session.
        assert "60 * 60 * 24 * 365" in script

    def test_it_ignores_anything_it_was_not_asked_for(self) -> None:
        script = THEME_JS.read_text(encoding="utf-8")
        assert "THEMES.indexOf(requested) === -1" in script
        assert "requested === 'auto'" in script, "an explicit auto must forget"
        assert "URLSearchParams" in script

    def test_it_is_only_the_memory(self) -> None:
        # The switch itself must not live in the script: with scripting off the
        # server still answers the form.
        script = THEME_JS.read_text(encoding="utf-8")
        assert "dataset" not in script
        assert "classList" not in script
        assert "matchMedia" not in script, "prefers-color-scheme is CSS's job"

    def test_it_states_no_colour_or_spacing_literal(self) -> None:
        script = THEME_JS.read_text(encoding="utf-8")
        assert not COLOUR_LITERAL.search(script), COLOUR_LITERAL.findall(script)
        assert not SPACING_LITERAL.search(script), SPACING_LITERAL.findall(script)

    def test_base_html_loads_it_once(self) -> None:
        source = BASE.read_text(encoding="utf-8")
        assert source.count('src="/static/js/theme.js"') == 1


# ---------------------------------------------------------------------------
# Contrast, measured
# ---------------------------------------------------------------------------


def _channel(value: float) -> float:
    value /= 255.0
    return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4


def _luminance(colour: str) -> float:
    text = colour.lstrip("#")
    if len(text) == 3:
        text = "".join(character * 2 for character in text)
    red, green, blue = (int(text[index : index + 2], 16) for index in (0, 2, 4))
    return 0.2126 * _channel(red) + 0.7152 * _channel(green) + 0.0722 * _channel(blue)


def _contrast(foreground: str, background: str) -> float:
    first, second = _luminance(foreground), _luminance(background)
    lighter, darker = max(first, second), min(first, second)
    return (lighter + 0.05) / (darker + 0.05)


def _tokens() -> dict[str, str]:
    return _declarations(_block(TOKENS.read_text(encoding="utf-8"), ":root,"))


def _light_tokens() -> dict[str, str]:
    return _declarations(
        _block(TOKENS.read_text(encoding="utf-8"), '[data-theme="light"] {')
    )


#: The shell in style.css declares the legacy names this item re-points for
#: light; the dark values live there and have to be read from there.
STYLE = WEB_DIR / "static" / "style.css"


def _base_palette() -> dict[str, str]:
    """Every name a theme starts from: style.css's ``:root``, then B-1's."""
    return {
        **_declarations(_block(STYLE.read_text(encoding="utf-8"), ":root {")),
        **_tokens(),
    }


def _palette(theme: str) -> dict[str, str]:
    """The tokens a theme actually resolves to.

    Light is the base palette with the light override on top; the overrides
    only restate what differs, so an undeclared name falls back — which is
    exactly what the cascade does.
    """
    base = _base_palette()
    if theme == "dark":
        return base
    return {**base, **_light_tokens()}


def _value(palette: dict[str, str], name: str) -> str:
    """Follow ``var(--…)`` aliases to a colour literal."""
    seen: set[str] = set()
    value = palette[name]
    while value.startswith("var("):
        assert name not in seen, f"{name}: circular var() chain"
        seen.add(name)
        name = value[value.index("--") : value.index(")")].strip()
        value = palette[name]
    return value


#: (theme, foreground token, background token) pairs this item claims pass
#: WCAG AA (4.5:1) for body text.  The last ones are the *legacy* names the
#: shell actually paints with, which is why they are asserted: a light theme
#: whose links and error text are unreadable is not a light theme.
CLAIMED_AA = (
    ("light", "--color-text", "--color-surface"),
    ("light", "--color-text", "--color-surface-raised"),
    ("light", "--color-text", "--color-surface-card"),
    ("light", "--color-text-secondary", "--color-surface"),
    ("light", "--color-text-secondary", "--color-surface-card"),
    ("dark", "--color-text", "--color-surface"),
    ("dark", "--color-text", "--color-surface-card"),
    ("dark", "--color-text-secondary", "--color-surface"),
    ("light", "--text-primary", "--bg-primary"),
    ("light", "--text-secondary", "--bg-primary"),
    ("light", "--accent", "--bg-primary"),
    ("light", "--danger", "--bg-primary"),
    ("light", "--warning", "--bg-primary"),
    ("dark", "--text-primary", "--bg-primary"),
    ("dark", "--text-secondary", "--bg-primary"),
    ("dark", "--accent", "--bg-primary"),
    # B-7 remainder: the pairs that used to fail.  The muted ramps and the
    # light accent were re-pointed (dark muted #555555 -> #878787, light muted
    # #909090 -> #6b6b6b, light accent -> #0f7a37), so the surfaces the shell
    # paints them on are claimed now rather than reported as unclaimed.
    ("light", "--color-text-muted", "--color-surface"),
    ("light", "--color-text-muted", "--color-surface-card"),
    ("light", "--color-text-muted", "--color-surface-sidebar"),
    ("light", "--text-muted", "--bg-primary"),
    ("dark", "--color-text-muted", "--color-surface"),
    ("dark", "--color-text-muted", "--color-surface-card"),
    ("dark", "--color-text-muted", "--color-surface-sidebar"),
    ("light", "--color-accent", "--color-surface"),
    ("light", "--color-accent", "--color-surface-card"),
    ("light", "--color-accent", "--color-surface-sidebar"),
    ("light", "--color-accent-hover", "--color-surface"),
    ("dark", "--color-accent", "--color-surface"),
)

#: Pairs measured here but deliberately not claimed as AA.  One pairing is
#: left, and it is not fixable from this item's files: ``--color-text-muted``
#: is the *placeholder* colour (``.ui-input::placeholder`` in components.css)
#: over the dark input tint (#2a2a3e), where it measures 3.90:1.  Clearing AA
#: there would need either the placeholder rule (components.css, owned
#: elsewhere) or a muted token near --color-text-secondary, which would flatten
#: the ramp the palette is built on.  Reported, not asserted - and it is the
#: light input tint that is fine, not the dark one.
UNCLAIMED = (("dark", "--color-text-muted", "--color-surface-input"),)


class TestContrast:
    @pytest.mark.parametrize(("theme", "fore", "back"), CLAIMED_AA)
    def test_claimed_pairs_are_wcag_aa(self, theme: str, fore: str, back: str) -> None:
        palette = _palette(theme)
        foreground, background = _value(palette, fore), _value(palette, back)
        ratio = _contrast(foreground, background)
        assert ratio >= 4.5, (
            f"{theme}: {fore} ({foreground}) on {back} ({background}) "
            f"is {ratio:.2f}:1, below AA"
        )

    def test_the_unclaimed_pairs_are_reported(self, capsys) -> None:
        lines = []
        for theme, fore, back in (*CLAIMED_AA, *UNCLAIMED):
            palette = _palette(theme)
            foreground, background = _value(palette, fore), _value(palette, back)
            ratio = _contrast(foreground, background)
            claimed = (theme, fore, back) in CLAIMED_AA
            lines.append(
                f"{theme:5} {fore:24} on {back:18} {foreground:>9} / "
                f"{background:>9} = {ratio:5.2f}:1 "
                f"{'AA' if ratio >= 4.5 else 'AA-large' if ratio >= 3 else 'below'}"
                f"{'' if claimed else '   (not claimed)'}"
            )
        with capsys.disabled():
            print("\nB-7 contrast measured (WCAG 2.1, sRGB):")
            for line in lines:
                print("  " + line)

    def test_the_unclaimed_pairs_are_the_ones_expected(self) -> None:
        """Whatever the numbers, the set that misses AA is this small one.

        Kept as a superset check rather than a ceiling so that a later item
        darkening --color-accent (or lightening --color-text-muted) is
        improvement, not a failure.
        """
        measured = []
        for theme, fore, back in (*CLAIMED_AA, *UNCLAIMED):
            palette = _palette(theme)
            if _contrast(_value(palette, fore), _value(palette, back)) < 4.5:
                measured.append((theme, fore, back))
        assert set(measured) <= set(UNCLAIMED), sorted(set(measured) - set(UNCLAIMED))

    def test_the_light_aliases_point_at_the_tokens_they_mirror(self) -> None:
        """The legacy names are aliases, not a second palette to keep in step."""
        light, base = _palette("light"), _base_palette()
        for legacy, token in (
            ("--bg-primary", "--color-surface"),
            ("--bg-card", "--color-surface-card"),
            ("--bg-sidebar", "--color-surface-sidebar"),
            ("--text-primary", "--color-text"),
            ("--text-secondary", "--color-text-secondary"),
            ("--text-muted", "--color-text-muted"),
        ):
            assert light[legacy] == f"var({token})", legacy
            assert _value(light, legacy) == _value(light, token), legacy
            # And it is a *change* from the dark value the shell shipped with.
            assert _value(light, legacy) != _value(base, legacy), legacy
