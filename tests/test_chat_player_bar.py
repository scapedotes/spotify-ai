"""L3 · the chat play bar's platform contract, checked without a browser.

The bar is a *surface*, not a page: one partial included directly above the
composer on both chat surfaces, one script mounted on both, one ``Store`` key
between them.  That shape is what other lanes and the critic code against, so
this suite pins it down:

* both include sites still include it, immediately above their composer — the
  page copy and the sheet copy are the same element, and moving the include
  hides the play system on one surface only;
* every ``data-testid`` the e2e suite drives exists in the partial;
* ``chat-player.js`` parses, subscribes to ``Store`` key ``player`` (it must not
  own a second read of the state), exposes ``window.HermesChatPlayer``, routes
  every press through ``HermesPlayer.command`` and schedules **no** interval —
  a second poll loop would put two readers on one Spotify budget;
* the sheet states no colour literal of its own (the B-1 ratchet counts them),
  and it keeps play/pause visible in the compact state.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
WEB = REPO / "src" / "spotify_ai" / "web"
PARTIAL = WEB / "templates" / "partials" / "_chat_player.html"
CHAT_PAGE = WEB / "templates" / "chat.html"
CHAT_SHEET = WEB / "templates" / "partials" / "_chat_sheet.html"
SCRIPT = WEB / "static" / "js" / "chat-player.js"
STYLE = WEB / "static" / "css" / "chat-player.css"
BASE = WEB / "templates" / "base.html"

INCLUDE_TAG = '{% include "partials/_chat_player.html" %}'

TEST_IDS = (
    "chat-player",
    "chat-player-title",
    "chat-player-artist",
    "chat-player-play",
    "chat-player-next",
    "chat-player-prev",
    "chat-player-progress",
    "chat-player-state",
    "chat-player-expand",
)

#: Every transport verb the bar can send, as spelled in the 1.1 contract.
ACTIONS = (
    "play",
    "pause",
    "previous",
    "next",
    "shuffle",
    "repeat",
    "volume",
    "transfer",
)

COLOUR_LITERAL = re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(")
SPACING_LITERAL = re.compile(r"(?<![\w-])\d+(?:\.\d+)?(?:px|rem|em)(?![\w-])")


def _read(path: Path) -> str:
    assert path.is_file(), f"missing file: {path}"
    return path.read_text(encoding="utf-8")


@pytest.mark.parametrize("path", [CHAT_PAGE, CHAT_SHEET])
def test_both_chat_surfaces_still_include_the_bar(path: Path) -> None:
    assert INCLUDE_TAG in _read(path), f"{path.name} no longer includes the play bar"


@pytest.mark.parametrize(
    "path, composer",
    [
        (CHAT_PAGE, '<div class="chat-composer'),
        (CHAT_SHEET, '<div class="ui-chat-sheet-input'),
    ],
)
def test_the_bar_is_the_last_block_above_the_composer(
    path: Path, composer: str
) -> None:
    html = _read(path)
    start = html.index(INCLUDE_TAG)
    end = html.index(composer)
    assert start < end, "the play bar is not above the composer"
    between = html[start + len(INCLUDE_TAG) : end].strip()
    # Only whitespace or a Jinja comment may sit between the two: anything else
    # is chrome the brief did not ask for, wedged under the bar.
    assert between == "" or (between.startswith("{#") and between.endswith("#}")), (
        f"unexpected markup between the bar and the composer: {between[:80]!r}"
    )


@pytest.mark.parametrize("test_id", TEST_IDS)
def test_the_partial_carries_every_test_id(test_id: str) -> None:
    assert f'data-testid="{test_id}"' in _read(PARTIAL)


def test_the_partial_states_the_three_gates() -> None:
    partial = _read(PARTIAL)
    # The three refusals the API can answer with all have a home in the markup.
    assert "chat-player-state" in partial
    script = _read(SCRIPT)
    for reason in ("no_token", "no_device", "missing_scope"):
        assert reason in script, f"{reason} is not handled"
    assert "/settings#spotify" in script, "no_token must link to the Spotify settings"
    assert "Connect Spotify to play here" in script
    assert "No active Spotify device" in script


def test_the_script_parses() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed, so the syntax check cannot run")
    result = subprocess.run(  # noqa: S603 — a pinned path and a fixed argv
        [node, "--check", str(SCRIPT)], capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, f"chat-player.js does not parse: {result.stderr}"


def test_the_bar_reads_and_never_writes_a_second_state() -> None:
    script = _read(SCRIPT)
    assert 'var STORE_KEY = "player";' in script
    assert "Store.subscribe(STORE_KEY" in script
    assert "Store.get(STORE_KEY)" in script
    # It paints from the shared key; it must not publish a rival copy of it.
    assert "Store.set(" not in script


def test_no_polling_timer_of_its_own() -> None:
    script = _read(SCRIPT)
    assert "setInterval" not in script, "the bar must not poll: player.js already does"
    assert "requestAnimationFrame" not in script


def test_every_press_goes_through_the_player_contract() -> None:
    script = _read(SCRIPT)
    assert "HermesPlayer.command" in script
    for action in ACTIONS:
        assert f'"{action}"' in script, f"the bar never sends the {action!r} action"
    assert 'HermesDebug.log("spotify"' in script, (
        "actions are not logged to the console"
    )
    assert "HermesPlayer.open" in script, "the drawer's Open full player is unwired"


def test_the_public_surface_is_the_documented_one() -> None:
    script = _read(SCRIPT)
    assert "window.HermesChatPlayer = {" in script
    for member in ("mount:", "destroy:", "paint:", "busy:"):
        assert member in script, f"HermesChatPlayer.{member} is missing"


def test_the_style_uses_tokens_and_keeps_play_visible() -> None:
    style = _read(STYLE)
    assert not COLOUR_LITERAL.findall(style), "chat-player.css states a colour literal"
    for token in ("--glass-bg-strong", "--color-accent", "--tap-min", "--radius-lg"):
        assert f"var({token})" in style, f"{token} is not used"
    # The ratchet is repo-wide and nearly spent: this sheet adds nothing to it,
    # in either currency.
    assert not SPACING_LITERAL.findall(style), "chat-player.css states a length literal"
    compact = style[
        style.index(".chat-player--compact:not(.chat-player--wide)") : style.index(
            "@media (prefers-reduced-motion"
        )
    ]
    assert ".chat-player-progress-line" in compact
    # Compact gives height back, never the pause button: the transport stays,
    # and so does the chevron — it is the only route to the drawer.
    assert ".chat-player-transport" not in compact
    assert ".chat-player-chevron" not in compact
    assert "safe-area-inset-bottom" in style


def test_the_drawer_can_name_the_connected_account_without_polling() -> None:
    script = _read(SCRIPT)
    # L4's /api/spotify/connection is optional: read once per mount, never on a
    # timer, and a 404 simply leaves the line hidden.
    assert '/api/spotify/connection"' in script
    assert "loadConnection" in script
    assert "Connected as " in script


def test_the_shell_loads_both_assets() -> None:
    base = _read(BASE)
    assert "/static/css/chat-player.css" in base
    assert "/static/js/chat-player.js" in base
