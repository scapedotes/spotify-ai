"""S1 · the debug console's platform contract, checked without a browser.

Other lanes call ``window.HermesDebug`` and read the panel's test ids, so the
shape of both is an interface, not an implementation detail: this suite pins it
down so a refactor here cannot silently break Chat's SSE logging or an e2e
selector.  ``node --check`` runs where node exists and is skipped (not failed)
where it does not — a syntax error is the one defect worth catching before a
browser is involved, but the suite must stay runnable on a machine without it.

What is asserted, and why each one matters:

* the five categories and the six tabs — the mapping other lanes code against;
* ``__hermesFetchPatched`` — without it a second include double-wraps fetch and
  every request is logged twice;
* ``response.clone()`` — the SSE probe reads a *copy*, so it can never consume
  the stream the chat surface is reading;
* no colour literal in ``debug.css`` — that sheet is outside the token sheets
  and the ad-hoc-CSS ratchet in test_design_tokens.py counts them there.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[1] / "src" / "spotify_ai" / "web"
CONSOLE_JS = WEB / "static" / "js" / "debug-console.js"
SETTINGS_JS = WEB / "static" / "js" / "settings.js"
DEBUG_CSS = WEB / "static" / "css" / "debug.css"
PARTIAL = WEB / "templates" / "partials" / "_debug_console.html"

CATEGORIES = ["api", "ai", "spotify", "hindsight", "error"]
TABS = ["all", *CATEGORIES]


def _read(path: Path) -> str:
    assert path.is_file(), f"missing file: {path}"
    return path.read_text(encoding="utf-8")


@pytest.mark.parametrize("path", [CONSOLE_JS, SETTINGS_JS])
def test_the_scripts_parse(path: Path) -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed, so the syntax check cannot run")
    result = subprocess.run(  # noqa: S603 — a pinned path and a fixed argv
        [node, "--check", str(path)], capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, f"{path.name} does not parse: {result.stderr}"


def test_the_public_surface_is_exactly_the_contract() -> None:
    script = _read(CONSOLE_JS)
    assert "window.HermesDebug = {" in script
    for member in (
        "enabled:",
        "setEnabled:",
        "toggle:",
        "log:",
        "categories:",
        "attachConsole:",
    ):
        assert member in script, f"HermesDebug.{member} is missing"


def test_the_categories_are_the_five_the_other_lanes_log_against() -> None:
    script = _read(CONSOLE_JS)
    match = re.search(r"var CATEGORIES = \[(.*?)\];", script, re.S)
    assert match, "CATEGORIES is not declared as a literal list"
    declared = [
        item.strip().strip("'\"") for item in match.group(1).split(",") if item.strip()
    ]
    assert declared == CATEGORIES


def test_fetch_is_wrapped_once_and_behind_a_flag() -> None:
    script = _read(CONSOLE_JS)
    assert "window.__hermesFetchPatched" in script
    # The flag is set before the assignment, so a second include returns early.
    flag_at = script.index("window.__hermesFetchPatched = true")
    assign_at = script.index("window.fetch = function")
    assert flag_at < assign_at
    assert (
        "if (typeof window.fetch !== 'function' || window.__hermesFetchPatched) return;"
        in script
    )


def test_the_sse_probe_reads_a_clone_and_never_the_real_body() -> None:
    script = _read(CONSOLE_JS)
    assert "response.clone()" in script
    # A single reader over the original response would empty it for the caller.
    assert script.count(".getReader()") == 1
    clone_at = script.index("clone = response.clone()")
    reader_at = script.index(".getReader()")
    assert clone_at < reader_at


def test_event_source_keeps_its_constants() -> None:
    script = _read(CONSOLE_JS)
    for constant in ("Wrapped.CONNECTING", "Wrapped.OPEN", "Wrapped.CLOSED"):
        assert constant in script


def test_an_error_is_recorded_then_rethrown() -> None:
    script = _read(CONSOLE_JS)
    assert script.count("throw error;") >= 2
    assert "'error'" in script


def test_the_three_store_keys_are_the_persisted_ones() -> None:
    script = _read(CONSOLE_JS)
    for key in ("debugEnabled", "debugFilter", "debugPosition"):
        assert key in script, key


def test_the_partial_carries_the_test_ids_other_lanes_select_on() -> None:
    html = _read(PARTIAL)
    assert 'data-testid="debug-console"' in html
    assert 'id="debug-console"' in html
    for key in TABS:
        assert f'data-testid="debug-tab-{key}"' in html, key
    # Rows are the script's, so the container must be there for them.
    assert "data-debug-log" in html
    assert 'aria-live="polite"' in html
    assert " hidden" in html, "the panel must start hidden (enabled defaults to false)"


def test_the_panel_offers_the_controls_the_contract_names() -> None:
    html = _read(PARTIAL)
    for hook in (
        "data-debug-pause",
        "data-debug-clear",
        "data-debug-copy",
        "data-debug-times",
        "data-debug-minimise",
        "data-debug-header",
    ):
        assert hook in html, hook
    # One count chip per category, since the header badge is per category.
    assert html.count("data-debug-count=") == len(CATEGORIES)


def test_debug_css_stays_inside_the_ratchet() -> None:
    css = _read(DEBUG_CSS)
    literals = re.findall(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(", css)
    assert literals == [], f"debug.css introduced colour literals: {literals}"
    assert "var(--glass-bg)" in css, "the panel must use the shell's glass tokens"


def test_settings_js_reads_the_scope_endpoints_and_the_store() -> None:
    script = _read(SETTINGS_JS)
    assert '"/api/spotify/me"' in script
    assert '"/api/spotify/capabilities"' in script
    assert '"debugEnabled"' in script and '"debugFilter"' in script
    # The fallback has to use the same localStorage key the console reads, or
    # the choice is written where nothing looks.
    assert "hermes:debugFilter" in script
    assert "401" in script, "an unauthenticated read must be named as one"
