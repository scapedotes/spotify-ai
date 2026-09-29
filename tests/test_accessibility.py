"""B-8 · the accessibility contract that does not need a browser.

B-8's acceptance is measured in a real browser, in two halves:

* ``axe-core`` reports zero critical/serious violations on every page, and
* chat and library are operable keyboard-only, with a recorded walkthrough.

The browser half of that (an axe run per page, and the keyboard walkthrough's
recordings) is NOT in this tree: the harness was measured against a running
server during the item and set aside — see the item's report.  What ships here
is the same contract as text and as rendered HTML, in milliseconds, because the
e2e directory is excluded from the fast suite and a browser-free regression
(an ``<aside role="navigation">`` sneaking back in, the focus ring deleted, a
tap-only affordance added to the library) would otherwise pass review unnoticed:

* the shell's landmarks, skip link and heading, on every page the router serves;
* every affordance on chat and the library pages being reachable without a
  pointer — the static half of the keyboard walkthrough;
* the focus ring and the ``prefers-reduced-motion`` block, and the pins that
  stop the "outline removed, nothing put back" regression from returning;
* the colour pairs the browser audit flagged (the active navigation label, the
  dark secondary ramp, text on a brand fill), as WCAG ratios per palette.

The rendered pages are served by a minimal app with the database reported
offline, exactly as ``tests/test_tab_nav.py`` does it: no database, no network,
no server — the shell is the same shell either way.
"""

import re
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.web import pages

WEB_DIR = Path(__file__).resolve().parents[1] / "src" / "spotify_ai" / "web"
TEMPLATES = WEB_DIR / "templates"
STYLE = WEB_DIR / "static" / "style.css"
COMPONENTS = WEB_DIR / "static" / "css" / "components.css"
TOKENS = WEB_DIR / "static" / "css" / "design-tokens.css"
VISUALIZER = TEMPLATES / "visualizer.html"

#: Every page the router serves (the A-12 journey's list, plus the onboarding
#: gate, which the root redirects to).
PAGE_PATHS: tuple[str, ...] = (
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
    "/onboarding",
    "/jobs",
)

#: The two destinations B-8's second criterion names — chat and library — and
#: the library's other pages, which share its shell.
KEYBOARD_PAGES: tuple[str, ...] = ("/chat", "/insights", "/explore", "/visualizer")

#: Elements that can take focus with no help.  An element that acts on `onclick`
#: but is none of these cannot be operated from the keyboard.
NATIVELY_FOCUSABLE = ("a", "button", "input", "select", "textarea", "summary")

LANDMARK_ROLES = ("main", "navigation", "banner", "contentinfo", "complementary")


@pytest.fixture(scope="module")
def client() -> TestClient:
    """The pages router on a minimal app, with the database reported offline."""
    app = FastAPI()
    app.state.db_available = False
    app.include_router(pages.router)
    return TestClient(app)


def _rendered(client: TestClient, path: str) -> str:
    response = client.get(path)
    assert response.status_code == 200, f"GET {path} -> {response.status_code}"
    return response.text


def _without_comments(text: str) -> str:
    """*text* with HTML and Jinja comments removed — attributes, not prose."""
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    return re.sub(r"\{#.*?#\}", "", text, flags=re.S)


class _ShellParser(HTMLParser):
    """Collects what the accessibility contract needs from a rendered page."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.landmarks: list[tuple[str, str, str]] = []
        self.h1 = 0
        self.anchors = 0
        self.first_anchor_class = ""
        self.handlers: list[tuple[str, str, str]] = []
        self.tabindex: list[tuple[str, str, str]] = []

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {key: (value or "") for key, value in attrs}
        role = attributes.get("role", "")
        label = attributes.get("aria-label", "")
        if (
            tag in ("main", "nav", "aside", "header", "footer")
            or role in LANDMARK_ROLES
        ):
            self.landmarks.append((tag, role, label))
        if tag in ("section", "div") and (label or attributes.get("aria-labelledby")):
            if role == "" or role in ("region", "group"):
                self.landmarks.append((tag, role or "region", label))
        if tag == "h1":
            self.h1 += 1
        if tag == "a":
            self.anchors += 1
            if self.anchors == 1:
                self.first_anchor_class = attributes.get("class", "")
        if "onclick" in attributes:
            self.handlers.append(
                (tag, attributes.get("href", ""), attributes.get("id", ""))
            )
        if "tabindex" in attributes:
            self.tabindex.append(
                (tag, attributes["tabindex"], attributes.get("class", ""))
            )


def _shell(client: TestClient, path: str) -> _ShellParser:
    parser = _ShellParser()
    parser.feed(_rendered(client, path))
    return parser


class TestTheShellHasLandmarks:
    """One main landmark, a named navigation, and a way past it."""

    @pytest.mark.parametrize("path", PAGE_PATHS)
    def test_exactly_one_main_landmark(self, client: TestClient, path: str) -> None:
        shells = _shell(client, path).landmarks
        mains = [tag for tag, role, _ in shells if tag == "main" or role == "main"]
        assert mains == ["main"], f"{path} has {len(mains)} main landmarks"

    @pytest.mark.parametrize("path", PAGE_PATHS)
    def test_the_main_landmark_is_targetable(
        self, client: TestClient, path: str
    ) -> None:
        """`id` + `tabindex="-1"`: the skip link must move focus, not just scroll."""
        html = _rendered(client, path)
        assert re.search(r'<main[^>]*id="main-content"[^>]*tabindex="-1"', html), (
            f"{path}: <main> is not the skip link's target"
        )

    @pytest.mark.parametrize("path", PAGE_PATHS)
    def test_the_skip_link_comes_first(self, client: TestClient, path: str) -> None:
        """A keyboard user must reach it before the twelve sidebar links."""
        shell = _shell(client, path)
        assert shell.first_anchor_class == "skip-link", (
            f"{path}: the first anchor is {shell.first_anchor_class!r}"
        )
        assert '<a class="skip-link" href="#main-content">' in _rendered(client, path)

    @pytest.mark.parametrize("path", PAGE_PATHS)
    def test_no_two_landmarks_share_a_role_and_a_name(
        self, client: TestClient, path: str
    ) -> None:
        """axe's `landmark-unique`: a landmark must be distinguishable by name."""
        by_role = Counter(
            (role or tag, label) for tag, role, label in _shell(client, path).landmarks
        )
        duplicates = {key: count for key, count in by_role.items() if count > 1}
        assert duplicates == {}, f"{path}: duplicate landmarks {duplicates}"

    @pytest.mark.parametrize("path", PAGE_PATHS)
    def test_every_page_has_a_level_one_heading(
        self, client: TestClient, path: str
    ) -> None:
        """axe `page-has-heading-one`; chat's is visually hidden, and still first."""
        shell = _shell(client, path)
        assert shell.h1 >= 1, f"{path} has no <h1>"

    def test_the_sidebar_is_a_named_navigation_landmark(
        self, client: TestClient
    ) -> None:
        """`<aside role="navigation">` is an axe failure (`aria-allowed-role`)."""
        html = _rendered(client, "/")
        assert re.search(
            r'<nav[^>]*class="sidebar"[^>]*aria-label="Main navigation"', html
        ), "the sidebar must be a <nav> with an accessible name"
        assert 'role="navigation"' not in html
        for template in TEMPLATES.glob("**/*.html"):
            # Comments are stripped first: the B-8 comment in base.html *names*
            # the markup it replaced, and prose is not an attribute.
            assert 'role="navigation"' not in _without_comments(template.read_text()), (
                f"{template.name}: use <nav> instead of a role on a plain element"
            )


class TestKeyboardReachability:
    """The static half of the walkthrough: nothing pointer-only, no tab traps."""

    @pytest.mark.parametrize("path", KEYBOARD_PAGES)
    def test_every_handler_sits_on_a_focusable_element(
        self, client: TestClient, path: str
    ) -> None:
        """An `onclick` on a `<div>` is a control no keyboard user can reach."""
        unreachable = [
            (tag, element_id)
            for tag, _href, element_id in _shell(client, path).handlers
            if tag not in NATIVELY_FOCUSABLE
        ]
        assert unreachable == [], f"{path}: pointer-only controls {unreachable}"

    @pytest.mark.parametrize("path", PAGE_PATHS)
    def test_nothing_uses_a_positive_tabindex(
        self, client: TestClient, path: str
    ) -> None:
        """A positive tabindex reorders the whole document's focus order."""
        positive = [
            element
            for element in _shell(client, path).tabindex
            if element[1].lstrip("+").isdigit() and int(element[1]) > 0
        ]
        assert positive == [], f"{path}: positive tabindex {positive}"

    def test_the_composer_is_a_named_textarea(self, client: TestClient) -> None:
        html = _rendered(client, "/chat")
        assert re.search(
            r'<textarea[^>]*id="chat-input"[^>]*aria-label="Message"', html
        ) or re.search(r'<textarea[^>]*aria-label="Message"[^>]*id="chat-input"', html)
        assert '<button class="chat-send-btn" id="chat-send-btn" type="submit"' in html

    def test_the_library_search_is_a_named_input(self, client: TestClient) -> None:
        """The library's free-text control is the catalog search box."""
        html = _rendered(client, "/insights")
        match = re.search(r"<input[^>]*id=\"catalog-search-input\"[^>]*>", html)
        assert match is not None, "the library's search input is gone"
        assert "aria-label=" in match.group(0), "the search box has no accessible name"


class TestFocusAndMotion:
    """The two stylesheet contracts, pinned as text and as a ratchet."""

    def test_the_global_focus_ring_is_declared_once(self) -> None:
        """Without it the four `outline: none` rules leave the keyboard blind."""
        css = COMPONENTS.read_text()
        rule = re.search(
            r":where\((?P<selector>[^)]*)\):focus-visible\s*\{(?P<body>[^}]*)\}", css
        )
        assert rule is not None, "components.css declares no global :focus-visible rule"
        selector = rule.group("selector")
        for element in ("a", "button", "input", "select", "textarea"):
            assert element in [part.strip() for part in selector.split(",")], (
                f"{element} has no focus ring"
            )
        assert "outline: var(--focus-ring) solid var(--color-accent)" in rule.group(
            "body"
        )
        assert "outline-offset" in rule.group("body")

    def test_the_removed_outlines_have_not_grown(self) -> None:
        """A ratchet: `outline: none` may shrink, never grow.

        The legacy sheet removes the ring on four controls (`.chat-input`,
        `.search-input`, `.explore-select`, `.explore-date-input`) and the
        component set on two (`.ui-input`, `.ui-select`/`.ui-textarea`); the
        global rule above is what puts a ring back on all of them.
        """
        removed = STYLE.read_text().count("outline: none")
        removed += COMPONENTS.read_text().count("outline: none")
        assert removed <= 6, f"{removed} rules drop the focus outline"

    def test_the_motion_preference_is_honoured_in_css(self) -> None:
        css = COMPONENTS.read_text()
        block = re.search(
            r"@media \(prefers-reduced-motion: reduce\)\s*\{(?P<body>.*?)\n\}",
            css,
            re.S,
        )
        assert block is not None, "no prefers-reduced-motion block"
        body = block.group("body")
        # The universal selector is what makes this complete: it neutralises
        # every looping animation in either sheet — the skeleton pulse, the
        # chat typing cursor, the six `animation: … infinite` declarations in
        # style.css — without listing them.
        assert "*," in body
        assert "*::before" in body and "*::after" in body
        assert "animation-duration: 0.01ms !important" in body
        assert "animation-iteration-count: 1 !important" in body, (
            "a 0.01ms duration still loops forever without this"
        )
        assert "transition-duration: 0.01ms !important" in body
        assert "scroll-behavior: auto !important" in body

    def test_the_visualizer_stops_its_idle_animation(self) -> None:
        """The canvas drifted on its own clock; the preference stops that loop."""
        script = VISUALIZER.read_text()
        assert "prefers-reduced-motion: reduce" in script
        assert "matchMedia" in script, "the preference must be read, not assumed"
        assert "if (isPlaying || !prefersReducedMotion())" in script, (
            "the idle loop is not gated on the preference"
        )
        assert "scheduleDraw();" in script.split("function draw()")[1]


def _declaration_block(css: str, selector: str) -> str:
    index = css.index(selector)
    open_brace = css.index("{", index)
    depth = 0
    for position in range(open_brace, len(css)):
        if css[position] == "{":
            depth += 1
        elif css[position] == "}":
            depth -= 1
            if depth == 0:
                return css[open_brace + 1 : position]
    raise AssertionError(f"unbalanced braces after {selector!r}")


def _palette(selector: str) -> dict[str, str]:
    """The custom properties a palette block declares, ``--name -> value``."""
    block = _declaration_block(TOKENS.read_text(encoding="utf-8"), selector)
    return {
        name: value.strip().rstrip(";")
        for name, value in re.findall(r"([-\w]+)\s*:\s*([^;{}]+);", block)
    }


def _token(palette: dict[str, str], name: str, depth: int = 0) -> str:
    """Resolve ``name`` through ``var()`` aliases (one palette, up to 4 hops)."""
    value = palette[name]
    alias = re.fullmatch(r"var\((--[\w-]+)\)", value.strip())
    if alias and depth < 4:
        return _token(palette, alias.group(1), depth + 1)
    return value


def _rgba(value: str) -> tuple[int, int, int, float]:
    value = value.strip()
    if value.startswith("#"):
        digits = value.lstrip("#")
        return (
            int(digits[0:2], 16),
            int(digits[2:4], 16),
            int(digits[4:6], 16),
            1.0,
        )
    parts = [float(part) for part in re.findall(r"[\d.]+", value)]
    return (
        int(parts[0]),
        int(parts[1]),
        int(parts[2]),
        parts[3] if len(parts) > 3 else 1.0,
    )


def _over(foreground: str, background: str) -> tuple[int, int, int, float]:
    """*foreground* (possibly translucent) painted over an opaque *background*."""
    red, green, blue, alpha = _rgba(foreground)
    back = _rgba(background)
    return (
        round(red * alpha + back[0] * (1 - alpha)),
        round(green * alpha + back[1] * (1 - alpha)),
        round(blue * alpha + back[2] * (1 - alpha)),
        1.0,
    )


def _contrast(foreground: str, background: str) -> float:
    """WCAG 2.1 relative-luminance ratio, over an already-opaque pair."""

    def luminance(colour: tuple[int, int, int, float]) -> float:
        linear = [
            channel / 255 / 12.92
            if channel / 255 <= 0.03928
            else ((channel / 255 + 0.055) / 1.055) ** 2.4
            for channel in colour[:3]
        ]
        red, green, blue = linear
        return 0.2126 * red + 0.7152 * green + 0.0722 * blue

    front, back = luminance(_rgba(foreground)), luminance(_rgba(background))
    return (max(front, back) + 0.05) / (min(front, back) + 0.05)


#: The palettes the app ships (B-7): the dark default, the explicit light theme
#: and the light palette the ``prefers-color-scheme`` query answers with.
PALETTES: tuple[tuple[str, str], ...] = (
    ("dark", ':root,\n[data-theme="dark"] {'),
    ("light", 'html[data-theme="light"] {'),
    ("auto-light", 'html[data-theme="auto"] {'),
)


class TestTheColourPairsTheBrowserAuditFlagged:
    """The four axe findings this item fixed, held as ratios a text test can check.

    The browser run that found them is not in this tree; these keep the numbers
    themselves from regressing, in every palette the app ships.
    """

    @pytest.mark.parametrize(
        ("theme", "selector"), PALETTES, ids=[p[0] for p in PALETTES]
    )
    def test_the_active_navigation_label_clears_aa_on_its_tint(
        self, theme: str, selector: str
    ) -> None:
        """The label sits on `--accent-dim` painted over the sidebar surface."""
        palette = _palette(selector)
        sidebar = _token(palette, "--color-surface-sidebar")
        tint = _over(_token(palette, "--color-accent-dim"), sidebar)
        foreground = _token(palette, "--nav-active-text")
        ratio = _contrast(
            "#%02x%02x%02x" % tint[:3], "#%02x%02x%02x" % _rgba(foreground)[:3]
        )
        assert ratio >= 4.5, (
            f"{theme}: the active navigation label is {ratio:.2f}:1 on the tint"
        )

    @pytest.mark.parametrize(
        ("theme", "selector"), PALETTES, ids=[p[0] for p in PALETTES]
    )
    def test_the_secondary_ramp_clears_aa_on_the_input_tint(
        self, theme: str, selector: str
    ) -> None:
        """The period pills paint this ramp on `--color-surface-input` at 11.5px."""
        palette = _palette(selector)
        ratio = _contrast(
            _token(palette, "--color-text-secondary"),
            _token(palette, "--color-surface-input"),
        )
        assert ratio >= 4.5, f"{theme}: secondary text is {ratio:.2f}:1 on the input"

    @pytest.mark.parametrize(
        ("theme", "selector"), PALETTES, ids=[p[0] for p in PALETTES]
    )
    @pytest.mark.parametrize("fill", ("--color-accent", "--color-purple"))
    def test_text_on_a_brand_fill_clears_aa(
        self, theme: str, selector: str, fill: str
    ) -> None:
        """Buttons and badges fill with these; the text on them is a token."""
        palette = _palette(selector)
        ratio = _contrast(
            _token(palette, "--color-text-inverse"), _token(palette, fill)
        )
        assert ratio >= 4.5, f"{theme}: text on {fill} is {ratio:.2f}:1"

    def test_no_literal_white_is_left_on_a_brand_fill(self) -> None:
        """The regression itself: `color: #fff` cannot follow the theme."""
        style = STYLE.read_text(encoding="utf-8")
        for match in re.finditer(r"(?m)^([^\n{}]+)\{([^}]*)\}", style):
            selector, body = match.group(1).strip(), match.group(2)
            if not re.search(r"background[^:]*:\s*var\(--(?:color-)?accent\)", body):
                continue
            assert not re.search(r"color:\s*(#fff\b|#ffffff\b|white)", body), selector
        for template in sorted(TEMPLATES.rglob("*.html")):
            text = _without_comments(template.read_text(encoding="utf-8"))
            assert not re.search(
                r"background:\s*var\(--color-(?:accent|purple)\);\s*color:\s*#fff\b",
                text,
            ), f"{template.name} paints white on a brand fill"
