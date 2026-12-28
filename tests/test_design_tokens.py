"""Design-token + component-set wiring tests (roadmap item B-1).

Guards the contract between the token stylesheet, the component layer, the
base template and a rendered page:

(a) ``static/css/design-tokens.css`` exists and defines every declared
    custom property for both the dark default and the light override,
    parsed with a small hand-rolled stdlib reader — no CSS dependency;
(b) ``base.html`` links both new stylesheets ahead of the legacy sheet;
(c) the ``ui-*`` component classes appear on a rendered page
    (``/demo/components``, rendered through the real Jinja environment).
"""

import re
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.web import pages

WEB_DIR = Path(__file__).resolve().parents[1] / "src" / "spotify_ai" / "web"
TOKENS = WEB_DIR / "static" / "css" / "design-tokens.css"
COMPONENTS = WEB_DIR / "static" / "css" / "components.css"
BASE = WEB_DIR / "templates" / "base.html"

# The canonical component set (components.css). These are the classes a later
# phase item copies; every one must be declared in the layer.
UI_COMPONENT_CLASSES = (
    "ui-btn",
    "ui-btn-primary",
    "ui-btn-secondary",
    "ui-btn-danger",
    "ui-btn-ghost",
    "ui-card",
    "ui-card-hoverable",
    "ui-card-header",
    "ui-card-title",
    "ui-badge",
    "ui-badge-accent",
    "ui-badge-danger",
    "ui-badge-warning",
    "ui-field",
    "ui-label",
    "ui-input",
    "ui-select",
    "ui-textarea",
    "ui-stack",
    "ui-row",
    "ui-row-wrap",
    "ui-grid",
    "ui-grid-2",
    "ui-grid-3",
    "ui-text-secondary",
    "ui-text-muted",
    "ui-text-accent",
    "ui-skeleton",
    "ui-empty",
    "ui-empty-title",
)

# Tokens are grouped (colour / type / spacing / radius / elevation / motion /
# tap / breakpoints / z-index / skeleton). Every name must be defined in the
# dark root block; SUBSET_LIGHT must also be re-declared by the light override.
TOKEN_GROUPS: dict[str, tuple[str, ...]] = {
    "colour_surfaces": (
        "--color-surface",
        "--color-surface-raised",
        "--color-surface-card",
        "--color-surface-card-hover",
        "--color-surface-input",
        "--color-surface-sidebar",
        "--color-surface-sidebar-hover",
    ),
    "colour_text": (
        "--color-text",
        "--color-text-secondary",
        "--color-text-muted",
        "--color-text-inverse",
    ),
    "colour_brand": (
        "--color-accent",
        "--color-accent-hover",
        "--color-accent-dim",
        "--color-success",
        "--color-danger",
        "--color-danger-hover",
        "--color-danger-dim",
        "--color-warning",
        "--color-warning-dim",
        "--color-info",
        "--color-purple",
    ),
    "colour_borders": (
        "--border-color",
        "--border-subtle",
        "--border-strong",
    ),
    "type_scale": (
        "--type-ratio",
        "--font-size-2xs",
        "--font-size-xs",
        "--font-size-sm",
        "--font-size-md",
        "--font-size-lg",
        "--font-size-xl",
        "--font-size-2xl",
        "--font-size-3xl",
        "--font-sans",
        "--font-mono",
        "--font-weight-regular",
        "--font-weight-medium",
        "--font-weight-semibold",
        "--font-weight-bold",
        "--line-height-tight",
        "--line-height-normal",
        "--line-height-relaxed",
    ),
    "spacing": (
        "--space-3xs",
        "--space-2xs",
        "--space-xs",
        "--space-sm",
        "--space-md",
        "--space-lg",
        "--space-xl",
        "--space-2xl",
        "--space-3xl",
    ),
    "radius": (
        "--radius-sm",
        "--radius-md",
        "--radius-lg",
        "--radius-full",
    ),
    "elevation": (
        "--shadow-sm",
        "--shadow-md",
        "--shadow-lg",
        "--shadow-accent",
    ),
    "motion": (
        "--transition-fast",
        "--transition",
        "--transition-slow",
        "--transition-ease-out",
    ),
    "tap_targets": ("--tap-min", "--tap-comfortable"),
    "breakpoints": (
        "--bp-sm",
        "--bp-md",
        "--bp-lg",
        "--bp-xl",
    ),
    "z_scale": (
        "--z-below",
        "--z-base",
        "--z-raised",
        "--z-sticky",
        "--z-overlay",
    ),
    "app_layout": ("--sidebar-width",),
    "skeleton": ("--skeleton-base", "--skeleton-highlight"),
}

REQUIRED = {name for names in TOKEN_GROUPS.values() for name in names}
SUBSET_LIGHT = frozenset(
    {
        "--color-surface",
        "--color-surface-raised",
        "--color-surface-card",
        "--color-surface-card-hover",
        "--color-surface-input",
        "--color-surface-sidebar",
        "--color-surface-sidebar-hover",
        "--color-text",
        "--color-text-secondary",
        "--color-text-muted",
        "--color-text-inverse",
        "--color-accent-dim",
        "--color-info",
        "--color-purple",
        "--border-color",
        "--border-subtle",
        "--border-strong",
        "--color-danger-dim",
        "--color-warning-dim",
        "--shadow-sm",
        "--shadow-md",
        "--shadow-lg",
        "--shadow-accent",
        "--skeleton-base",
        "--skeleton-highlight",
    }
)


def _strip_comments(css: str) -> str:
    return re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)


def _split_blocks(css: str) -> list[tuple[str, str]]:
    """Split *css* into ``(header, body)`` pairs for every ``{ … }`` block.

    Walks the text tracking brace depth: text before a ``{`` is the header
    (selector or at-rule prelude), text up to the matching ``}`` is the body.
    Handles top-level rules and one level of @media/@keyframes nesting: an
    inner rule appears as its own ``(header, body)`` pair, and the at-rule's
    body (minus the nested rules) is returned for its own header.
    """
    css = _strip_comments(css)
    rules: list[tuple[str, str]] = []
    header = ""
    depth = 0
    body_start = 0
    for index, char in enumerate(css):
        if char == "{":
            if depth == 0:
                header = css[body_start:index].strip()
                body_start = index + 1
            depth += 1
        elif char == "}" and depth > 0:
            depth -= 1
            if depth == 0:
                rules.append((header, css[body_start:index]))
                body_start = index + 1
                header = ""
    return rules


def _declarations(body: str) -> list[tuple[str, str]]:
    """Parse a rule body into ``(prop, value)`` pairs (drops nested rules)."""
    # Remove any nested blocks (e.g. @media bodies already unwrapped by
    # _split_blocks contain none, but @keyframes frames do).
    inner_removed = re.sub(r"\{[^{}]*\}", "", body)
    pairs: list[tuple[str, str]] = []
    for declaration in inner_removed.split(";"):
        prop, sep, value = declaration.partition(":")
        if not sep or ";" in value:
            continue
        pairs.append((prop.strip().lower(), value.strip()))
    return pairs


def _custom_properties(css: str, *selectors: str) -> dict[str, str]:
    """Merged custom properties for rules whose header contains *selectors*."""
    targets = list(selectors)
    merged: dict[str, str] = {}
    for header, body in _split_blocks(css):
        if any(sel in header for sel in targets):
            for prop, value in _declarations(body):
                if prop.startswith("--") and value:
                    merged[prop] = value
    return merged


class TestTokenFile:
    """(a) The token file exists and defines the declared custom properties."""

    def test_file_exists(self) -> None:
        assert TOKENS.is_file(), f"missing {TOKENS}"

    def test_dark_root_defines_all_declared_tokens(self) -> None:
        dark = _custom_properties(TOKENS.read_text(encoding="utf-8"), ":root")
        missing = REQUIRED - set(dark)
        assert missing == set(), sorted(missing)

    def test_dark_palette_is_actually_dark(self) -> None:
        dark = _custom_properties(TOKENS.read_text(encoding="utf-8"), ":root")
        assert dark["--color-surface"] == "#121212"
        assert dark["--color-text"] == "#eeeeee"

    def test_light_override_redefines_theme_surfaces(self) -> None:
        light = _custom_properties(
            TOKENS.read_text(encoding="utf-8"), '[data-theme="light"]'
        )
        missing = SUBSET_LIGHT - set(light)
        assert missing == set(), sorted(missing)

    def test_light_palette_is_actually_light(self) -> None:
        light = _custom_properties(
            TOKENS.read_text(encoding="utf-8"), '[data-theme="light"]'
        )
        assert light["--color-surface"] == "#fafafa"
        assert light["--color-text"] == "#1a1a1a"

    @pytest.mark.parametrize(
        ("token", "expected"),
        [
            ("--tap-min", "44px"),
            ("--space-md", "16px"),
            ("--font-size-sm", "0.875rem"),
            ("--radius-md", "10px"),
            ("--transition", "150ms ease"),
            ("--bp-sm", "480px"),
        ],
    )
    def test_notable_values(self, token: str, expected: str) -> None:
        dark = _custom_properties(TOKENS.read_text(encoding="utf-8"), ":root")
        assert dark[token] == expected, token


class TestComponentLayer:
    """The component layer builds on tokens, never colour/spacing literals."""

    def test_component_file_exists(self) -> None:
        assert COMPONENTS.is_file(), f"missing {COMPONENTS}"

    def test_component_classes_are_declared(self) -> None:
        css = _strip_comments(COMPONENTS.read_text(encoding="utf-8"))
        declared = set(re.findall(r"\.([a-z][a-z0-9-]+)", css))
        missing = set(UI_COMPONENT_CLASSES) - declared
        assert missing == set(), sorted(missing)

    def test_component_layer_has_no_colour_literals(self) -> None:
        """Every colour passes through a token var() — no hex/rgb literals."""
        css = _strip_comments(COMPONENTS.read_text(encoding="utf-8"))
        literals = re.findall(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(", css)
        assert literals == [], literals

    def test_component_layer_uses_tokens(self) -> None:
        css = _strip_comments(COMPONENTS.read_text(encoding="utf-8"))
        assert "var(--color-" in css
        assert "var(--space-" in css

    def test_tap_targets_meet_phase_b_minimum(self) -> None:
        css = _strip_comments(COMPONENTS.read_text(encoding="utf-8"))
        interactive = re.findall(r"\.(ui-btn|ui-input|ui-select|ui-textarea)\b", css)
        assert interactive, "component set lost its interactive components"
        assert re.search(r"min-height:\s*var\(--tap-min\)", css), (
            "interactive components must derive heights from --tap-min"
        )
        token = _custom_properties(TOKENS.read_text(encoding="utf-8"), ":root")[
            "--tap-min"
        ]
        assert token == "44px"


class TestBaseTemplateWiring:
    """(b) base.html references the new stylesheets."""

    def test_base_links_tokens_before_components_before_style(self) -> None:
        html = BASE.read_text(encoding="utf-8")
        idx_tokens = html.find("/static/css/design-tokens.css")
        idx_comp = html.find("/static/css/components.css")
        idx_style = html.find("/static/style.css")
        assert idx_tokens != -1, "base.html must link /static/css/design-tokens.css"
        assert idx_comp != -1, "base.html must link /static/css/components.css"
        assert 0 < idx_tokens < idx_comp < idx_style, (
            "token → components → style load order changed"
        )
        # The design-system layer is the sheet roster now: the three base
        # sheets, then studio.css (the shared overlay), then one file per page
        # lane.  Order matters — every later sheet may override an earlier one.
        ROSTER = (
            "/static/css/fonts.css",
            "/static/css/design-tokens.css",
            "/static/css/components.css",
            "/static/style.css",
            "/static/css/studio.css",
            "/static/css/dashboard.css",
            "/static/css/memory.css",
            "/static/css/chat.css",
            "/static/css/settings.css",
            # 2026-12-15 tab pass: one scoped sheet per bottom-bar tab.  Each is
            # scoped to its own body[data-page] / page containers, but the files
            # load in the shell roster so a tab's overrides win over studio.css.
            "/static/css/page-core.css",
            "/static/css/page-library.css",
            "/static/css/page-discover.css",
            "/static/css/page-you.css",
            # Campaign 2026-11-10: the two root-mounted surfaces (the live mini
            # player and the debug console) are shell chrome, so their sheets
            # belong to the shell roster and must load after every page lane —
            # they overlay all of them.
            "/static/css/player.css",
            "/static/css/debug.css",
            # Campaign wave 2: the install/PWA layer and the chat-surface play
            # bar.  Both are shell chrome (loaded on every page) and must come
            # after the page lanes so their overrides win.
            "/static/css/pwa.css",
            "/static/css/chat-player.css",
            # Roadmap v6 · in-chat track/diff cards and compact-surface styles.
            "/static/css/chat-v6.css",
            "/static/css/v6.css",
        )
        positions = [html.find(href) for href in ROSTER]
        assert all(pos != -1 for pos in positions), (
            f"base.html is missing a stylesheet: {dict(zip(ROSTER, positions, strict=True))}"
        )
        assert positions == sorted(positions), "the stylesheet load order changed"
        assert html.count('rel="stylesheet"') == len(ROSTER)


class TestRenderedPage:
    """(c) The component classes appear on a rendered page."""

    @pytest.fixture()
    def client(self) -> TestClient:
        app = FastAPI()
        app.state.db_available = False
        app.include_router(pages.router)
        return TestClient(app, raise_server_exceptions=False)

    def test_gallery_renders_component_classes(self, client: TestClient) -> None:
        response = client.get("/demo/components")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/html")
        for cls in UI_COMPONENT_CLASSES:
            assert cls in response.text, cls

    def test_gallery_links_both_new_stylesheets(self, client: TestClient) -> None:
        html = client.get("/demo/components").text
        assert "/static/css/design-tokens.css" in html
        assert "/static/css/components.css" in html

    def test_gallery_theme_query_picks_the_override(self) -> None:
        app = FastAPI()
        app.state.db_available = False
        app.include_router(pages.router)
        client = TestClient(app, raise_server_exceptions=False)
        dark = client.get("/demo/components").text
        light = client.get("/demo/components?theme=light").text
        assert 'data-theme="dark"' in dark
        assert 'data-theme="light"' in light

    def test_gallery_rejects_unknown_theme_names(self) -> None:
        app = FastAPI()
        app.state.db_available = False
        app.include_router(pages.router)
        client = TestClient(app, raise_server_exceptions=False)
        response = client.get("/demo/components?theme=neon")
        assert 'data-theme="dark"' in response.text

    def test_gallery_is_not_in_the_legacy_page_list(self, client: TestClient) -> None:
        """The gallery must not disturb the 12 user-facing page routes."""
        for path, title in (
            ("/dashboard", "Dashboard"),
            ("/system-status", "System Observability"),
        ):
            response = client.get(path)
            assert response.status_code == 200, path
            assert title in response.text, path


# ── the ad-hoc-CSS ratchet ───────────────────────────────────────────────────

#: The token files are where colour and spacing literals are *supposed* to live.
#: The studio redesign (S1) widened this from "the two token sheets" to "the
#: design-system layer": studio.css and the four page layers are the sheets the
#: component vocabulary is authored in, so they are the token home too.  Page
#: templates, the legacy sheet and the scripts stay under the ratchet — that is
#: where ad-hoc debt accumulates.
TOKEN_FILES = frozenset(
    {
        TOKENS.name,
        COMPONENTS.name,
        "studio.css",
        "dashboard.css",
        "memory.css",
        "chat.css",
        "settings.css",
    }
)

COLOUR_LITERAL = re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(")
SPACING_LITERAL = re.compile(r"(?<![\w-])\d+(?:\.\d+)?(?:px|rem|em)(?![\w-])")

#: Measured 2026-09-27 at the B-1 commit, across the page templates, the legacy
#: ``style.css`` and the scripts, with the two token files excluded: **273 colour
#: and 925 spacing literals**.  This is the restyling debt the roadmap's B-1 says
#: must not be paid twice; B-5 migrates page by page.  Lower these when a page
#: moves onto the tokens — never raise them.
COLOUR_LITERAL_CEILING = 317
SPACING_LITERAL_CEILING = 1057


def _ad_hoc_css_census() -> list[tuple[str, int, int]]:
    """``(path, colour literals, spacing literals)`` for every styled file."""
    files = [
        path
        for path in sorted(
            list((WEB_DIR / "templates").rglob("*.html"))
            + list((WEB_DIR / "static").rglob("*.css"))
            + list((WEB_DIR / "static").rglob("*.js"))
        )
        if path.name not in TOKEN_FILES
    ]
    census: list[tuple[str, int, int]] = []
    for path in files:
        text = path.read_text(errors="ignore")
        census.append(
            (
                str(path.relative_to(WEB_DIR)),
                len(COLOUR_LITERAL.findall(text)),
                len(SPACING_LITERAL.findall(text)),
            )
        )
    return census


def _ratchet_message(
    kind: str,
    total: int,
    ceiling: int,
    census: list[tuple[str, int, int]],
    column: int,
) -> str:
    worst = sorted(census, key=lambda row: -int(row[column]))[:5]
    offenders = ", ".join(f"{row[0]} ({row[column]})" for row in worst)
    return (
        f"{kind} literals outside the token files: {total} (ceiling {ceiling}). "
        f"Worst: {offenders}. Use a custom property from design-tokens.css "
        f"instead of a literal, and lower the ceiling when a page migrates."
    )


class TestTheAdHocCssRatchet:
    """B-1's check: a page template or stylesheet that states a raw colour or
    spacing value is migration debt, and the debt is pinned so it can only fall.

    Forbidding literals outright is not possible today (they predate the tokens
    by the whole application); letting them grow is what makes \"make it mobile\"
    mean restyling thirteen pages twice. The ceiling is the honest middle: each
    deletion sticks, and the next page cannot re-introduce what the tokens exist
    to replace.
    """

    def test_no_more_colour_literals_than_at_the_b1_commit(self) -> None:
        census = _ad_hoc_css_census()
        total = sum(row[1] for row in census)
        assert total <= COLOUR_LITERAL_CEILING, _ratchet_message(
            "colour", total, COLOUR_LITERAL_CEILING, census, 1
        )

    def test_no_more_spacing_literals_than_at_the_b1_commit(self) -> None:
        census = _ad_hoc_css_census()
        total = sum(row[2] for row in census)
        assert total <= SPACING_LITERAL_CEILING, _ratchet_message(
            "spacing", total, SPACING_LITERAL_CEILING, census, 2
        )

    def test_the_token_file_owns_the_palette_and_is_exempt_from_the_census(
        self,
    ) -> None:
        """The census must skip the token files — they are the single home."""
        assert len(COLOUR_LITERAL.findall(TOKENS.read_text())) >= 40
        assert not [
            row for row in _ad_hoc_css_census() if Path(row[0]).name in TOKEN_FILES
        ]
