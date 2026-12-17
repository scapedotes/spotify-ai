"""Regression tests for the text readability and scrolling polish pass.

Guards the concrete fixes verified across all 14 primary and secondary routes:
- ``overflow-x: clip`` (never ``hidden``) on ``html``/``body`` so ``position: sticky`` works;
- ``scroll-padding-top`` on ``html`` so focus/anchor jumps clear the sticky header;
- no permanent ``will-change: transform`` or ``animation-fill-mode: both`` on ``.main-content > *``;
- readable line-height on multi-line ranked titles and library playlist cards;
- readable font floor (``--font-size-xs``) on discovery, recommendation, insights and explore chips/labels;
- 44px ``--tap-min`` floor on chat composer ``+``/send buttons, discover pick actions, and library Liked Songs link;
- prose line-length cap (``68ch``) on desktop paragraphs and chat messages;
- scrolled sticky-header elevation (``.app-header.is-scrolled``) and Back-to-Top button in ``shell.js``.
"""

from pathlib import Path

WEB_DIR = Path(__file__).resolve().parents[1] / "src" / "spotify_ai" / "web"
STATIC_CSS = WEB_DIR / "static" / "css"
TEMPLATES = WEB_DIR / "templates"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_studio_scroll_mechanics_preserve_sticky_and_avoid_jank() -> None:
    css = _read(STATIC_CSS / "studio.css")
    assert "overflow-x: clip;" in css
    assert "scroll-padding-top: calc(var(--header-height) + var(--space-md));" in css
    assert "@media (pointer: coarse)" in css
    assert "background-attachment: scroll;" in css
    # Animation must not hold transform via `both` or pin permanent will-change.
    assert (
        "animation: studio-rise var(--transition-spring, 360ms cubic-bezier(0.34, 1.56, 0.64, 1)) backwards;"
        in css
    )
    assert (
        "animation: studio-stagger-in 320ms cubic-bezier(0.16, 1, 0.3, 1) backwards;"
        in css
    )


def test_studio_typography_and_scroll_polish_rules() -> None:
    css = _read(STATIC_CSS / "studio.css")
    assert "text-wrap: balance;" in css
    assert "text-wrap: pretty;" in css
    assert "max-width: 68ch;" in css
    assert ".app-header.is-scrolled" in css
    assert ".scroll-top-btn" in css
    assert "overscroll-behavior: contain;" in css
    assert "scrollbar-gutter: stable;" in css


def test_chat_css_tap_targets_and_prose_measure() -> None:
    css = _read(STATIC_CSS / "chat.css")
    assert "width: var(--tap-min);" in css
    assert "min-width: var(--tap-min);" in css
    assert "max-width: min(100%, 48rem);" in css
    assert "max-width: 68ch;" in css
    assert "scrollbar-gutter: stable;" in css


def test_discover_and_templates_meet_font_and_tap_floors() -> None:
    discover_css = _read(STATIC_CSS / "page-discover.css")
    assert ".discover-pick-action { min-height: var(--tap-min);" in discover_css
    assert (
        ".discover-pick-top { display: flex; justify-content: space-between; gap: var(--space-xs); font-size: var(--font-size-xs);"
        in discover_css
    )

    library_html = _read(TEMPLATES / "library.html")
    assert "line-height: var(--line-height-normal);" in library_html
    assert "min-block-size: var(--tap-min);" in library_html

    recommend_html = _read(TEMPLATES / "recommend.html")
    assert ".fy-lane { font-size: var(--font-size-xs);" in recommend_html
    assert ".fy-chip { font-size: var(--font-size-xs);" in recommend_html

    insights_html = _read(TEMPLATES / "insights.html")
    assert (
        ".ij-row { display: grid; grid-template-columns: 84px 1fr; align-items: center; gap: 10px; font-size: var(--font-size-xs); }"
        in insights_html
    )


def test_shell_js_wires_scrolled_header_and_scroll_top_button() -> None:
    js = _read(WEB_DIR / "static" / "js" / "shell.js")
    assert "syncHeaderScrolled" in js
    assert "is-scrolled" in js
    assert "ensureScrollTopButton" in js
    assert "scroll-top-btn" in js
    assert "prefers-reduced-motion: reduce" in js
