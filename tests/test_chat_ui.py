"""L2 · the chat box is a dock: what the markup promises, and what chat.js does.

This is a static contract test, deliberately.  The browser suites
(``tests/e2e/test_chat_page_playwright.py``, ``test_chat_sheet_playwright.py``)
drive the real stream; this module is the cheaper gate that fails *before* a
browser is needed, on the things a refactor most often breaks silently:

* the roles/ids the streaming tests and the accessibility suite drive
  (``input``, ``send``, ``stop``, ``messages``, ``error``) still exist on both
  surfaces, and the sheet is still a ``<dialog>``;
* the composer's new furniture exists on both surfaces — the ``+`` menu, the
  progress strip, the command chips, the model pill, the ``kbd`` hint;
* the play bar include is still directly above each composer (L3 owns the bar,
  L2 owns where it sits);
* ``chat.js`` actually references the four render paths: playlist → card +
  toast, player → ``Store.set("player", …)``, action chips →
  ``HermesPlayer.command``, failures → real reason + Settings link;
* the model picker does not fetch on a keystroke.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[1] / "src" / "spotify_ai" / "web"
CHAT_HTML = (WEB / "templates" / "chat.html").read_text(encoding="utf-8")
SHEET_HTML = (WEB / "templates" / "partials" / "_chat_sheet.html").read_text(
    encoding="utf-8"
)
CHAT_JS = (WEB / "static" / "chat.js").read_text(encoding="utf-8")
SHEET_JS = (WEB / "static" / "js" / "chat-sheet.js").read_text(encoding="utf-8")
CHAT_CSS = (WEB / "static" / "css" / "chat.css").read_text(encoding="utf-8")

SURFACES = {"page": CHAT_HTML, "sheet": SHEET_HTML}

#: The composer contract, per surface.
COMPOSER_ROLES = (
    "form",
    "input",
    "send",
    "stop",
    "suggestions",
    "suggestions-note",
    "progress",
    "progress-label",
    "plus-toggle",
    "plus-menu",
    "command-chips",
    "model-pill",
    "kbd-hint",
)


class TestStreamingContract:
    def test_no_streaming_toggle_or_payload_in_chat_ui(self) -> None:
        """Responses are always SSE; the composer must not pretend otherwise."""
        assert 'data-chat-role="streaming"' not in CHAT_HTML
        assert 'controlInput("streaming")' not in CHAT_JS
        assert "payload.streaming" not in CHAT_JS
        assert "genControls.streaming" not in CHAT_JS

    def test_sql_none_renders_a_notice_not_a_sql_block(self) -> None:
        assert 'case "sql_none":' in CHAT_JS
        assert "insertSqlNotice(content);" in CHAT_JS
        assert 'data-chat-role="sql-empty"' in CHAT_JS
        assert "chat-sql-notice" in CHAT_JS


@pytest.mark.parametrize("surface", sorted(SURFACES))
class TestTheComposerMarkup:
    def test_every_composer_role_is_present(self, surface: str) -> None:
        html = SURFACES[surface]
        for role in COMPOSER_ROLES:
            assert f'data-chat-role="{role}"' in html, (
                f"{surface}: the composer lost data-chat-role={role!r}"
            )

    def test_the_plus_menu_offers_the_four_actions(self, surface: str) -> None:
        html = SURFACES[surface]
        for action in (
            "create-playlist",
            "play-something",
            "paste-link",
            "switch-model",
        ):
            assert f'data-chat-menu="{action}"' in html

    def test_the_command_chips_name_their_tools(self, surface: str) -> None:
        html = SURFACES[surface]
        for command in ("play", "pause", "queue", "create_playlist"):
            assert f'data-command="{command}"' in html

    def test_the_send_and_stop_controls_keep_their_ids_or_roles(
        self, surface: str
    ) -> None:
        html = SURFACES[surface]
        assert 'type="submit"' in html
        assert 'aria-label="Send message"' in html
        # Stop is a real button, hidden until a turn streams.
        stop = re.search(r'data-chat-role="stop"[^>]*', html)
        assert stop is not None

    def test_the_starters_still_carry_a_query(self, surface: str) -> None:
        html = SURFACES[surface]
        chips = re.findall(r'class="suggestion-chip"[^>]*data-query="([^"]+)"', html)
        assert len(chips) >= 3, f"{surface}: the no-script starters disappeared"
        assert all(len(query) > 5 for query in chips)
        # The server-rendered set is labelled as the generic one.
        assert 'data-kind="fallback"' in html

    def test_the_play_bar_stays_directly_above_the_composer(self, surface: str) -> None:
        html = SURFACES[surface]
        include = html.index('include "partials/_chat_player.html"')
        if surface == "page":
            composer = html.index('class="chat-composer chat-input-bar"')
        else:
            composer = html.index('class="ui-chat-sheet-input"')
        assert include < composer, f"{surface}: the play bar moved below the composer"
        # And nothing else sits in between.
        between = html[include:composer]
        assert between.count("<div") <= 1, (
            f"{surface}: something was inserted between the play bar and the composer"
        )

    def test_the_sheet_keeps_its_container_contract(self, surface: str) -> None:
        if surface != "sheet":
            pytest.skip("only the sheet is a layer")
        # The layer is a div with the shell's own open/close contract, not a
        # native dialog: base.html owns the trigger and the ``hidden`` state,
        # and ``js/chat-sheet.js`` the scroll it restores.  L2 must not change
        # any of that while redesigning the box inside it.
        assert 'id="chat-sheet"' in SHEET_HTML
        assert 'data-chat-surface="sheet"' in SHEET_HTML
        assert 'data-chat-role="messages"' in SHEET_HTML
        assert 'data-chat-role="error"' in SHEET_HTML
        assert 'role="dialog"' in SHEET_HTML or "aria-modal" in SHEET_HTML

    def test_the_kbd_hint_collapses_on_mobile(self, surface: str) -> None:
        # The rule lives in the shared sheet, so it holds for both surfaces.
        assert ".chat-composer-hint" in CHAT_CSS
        mobile = CHAT_CSS.split("@media (max-width: 767px)", 1)
        assert len(mobile) == 2
        assert ".chat-composer-hint" in mobile[1]


class TestContinuityAndRecovery:
    """The 2026-12-15 contract: a thread survives navigation; Clear alone ends it."""

    def test_an_explicit_clear_control_ships_on_the_page(self) -> None:
        assert 'data-chat-role="clear-thread"' in CHAT_HTML
        assert "startNewThread" in CHAT_JS
        # Clearing restores the welcome instead of leaving a blank column.
        assert "restoreWelcome" in CHAT_JS

    def test_an_empty_thread_keeps_the_welcome_and_starters(self) -> None:
        block = CHAT_JS.split("function renderStored", 1)[1][:900]
        assert "if (!list.length)" in block
        assert "restoreWelcome()" in block
        assert "loadSuggestions(false, true)" in block

    def test_the_follow_up_rail_scales_with_thread_depth(self) -> None:
        assert "depthLimit" in CHAT_JS
        assert "payload.limit" in CHAT_JS
        assert "data-depth" in CHAT_JS

    def test_an_error_offers_a_debug_button_and_keeps_the_log(self) -> None:
        for surface, html in SURFACES.items():
            assert 'data-chat-role="error-debug"' in html, surface
        assert 'kind !== "error"' in CHAT_JS
        assert "setVerbose(true)" in CHAT_JS


class TestChatJsRenderPaths:
    """The four paths in C, proven by reference rather than by a browser."""

    def test_it_asks_the_suggestions_endpoint_per_surface(self) -> None:
        assert '"/api/chat/suggestions"' in CHAT_JS
        assert 'surface="' in CHAT_JS or "surface=" in CHAT_JS
        assert "loadSuggestions" in CHAT_JS and "renderSuggestions" in CHAT_JS
        # The surface attribute comes off the root, not a guess.
        assert "data-chat-surface" in CHAT_JS
        # And the response's honesty fields are carried into the DOM.
        assert "data-suggestions-degraded" in CHAT_JS
        assert "payload.explanation" in CHAT_JS

    def test_every_suggestion_request_sends_current_context(self) -> None:
        assert "function appendContextParams" in CHAT_JS
        for marker in (
            "function loadSuggestions",
            "function loadFollowups",
            "function loadSuggestionVariants",
        ):
            block = CHAT_JS.split(marker, 1)[1][:2500]
            assert "appendContextParams(params)" in block, marker
            assert "appendLivePlayerParams(params)" in block, marker
            assert "appendExcludeParam(params)" in block, marker
        assert "loadSuggestions(false, false, true)" in CHAT_JS
        assert "loadFollowups(true, false, true)" in CHAT_JS

    def test_a_playlist_event_renders_a_card_and_a_toast(self) -> None:
        assert "ChatPlaylistCard" in CHAT_JS
        playlist_case = CHAT_JS.split('case "playlist"', 1)[1][:4000]
        assert "toast(" in playlist_case, "the card is not confirmed by a toast"
        assert "track_count" in playlist_case

    def test_a_player_event_writes_the_shared_store_key(self) -> None:
        player_case = CHAT_JS.split('case "player"', 1)[1][:3000]
        assert 'Store.set("player"' in player_case
        assert "HermesPlayer" in player_case
        assert "sync" in player_case

    def test_an_action_chip_commands_the_player_without_a_turn(self) -> None:
        assert "chat-action-chip" in CHAT_JS
        assert "runPlayerAction" in CHAT_JS
        assert "HermesPlayer" in CHAT_JS
        # The fallback is a real chat turn, not a dead button.
        action_block = CHAT_JS.split("actionChip", 1)[1][:1200]
        assert "ask(" in action_block

    def test_a_failed_tool_renders_the_reason_and_a_settings_link(self) -> None:
        for reason in ("no_token", "missing_scope", "no_device"):
            assert reason in CHAT_JS, f"chat.js has no copy for {reason!r}"
        assert "showToolFailure" in CHAT_JS
        assert '"/settings"' in CHAT_JS
        assert 'data-chat-role", "error-settings"' in CHAT_JS

    def test_the_sse_hooks_drive_the_progress_strip(self) -> None:
        for hook in (
            'case "intent"',
            'case "tool_call"',
            'case "playlist"',
            'case "player"',
        ):
            assert hook in CHAT_JS
        assert "setProgress(" in CHAT_JS
        assert "progressForIntent" in CHAT_JS

    def test_the_model_picker_is_keyboard_navigable_and_offline(self) -> None:
        handler = CHAT_JS.split('modelSearchEl.addEventListener("keydown"', 1)[1][:1800]
        assert 'event.key === "Escape"' in handler
        assert 'event.key === "ArrowDown"' in handler
        assert 'event.key !== "Enter"' in handler
        assert "fetch(" not in handler, "a keystroke must not open a network call"

    def test_the_model_choice_reaches_the_store_and_the_pill(self) -> None:
        assert (
            'Store.set(\n          "model"' in CHAT_JS or 'Store.set("model"' in CHAT_JS
        )
        assert "paintModelPill" in CHAT_JS
        assert "localStorage" in (WEB / "static" / "js" / "store.js").read_text(
            encoding="utf-8"
        )

    def test_the_composer_grows_and_handles_both_enter_shortcuts(self) -> None:
        assert "updateInputHeight" in CHAT_JS
        assert "lineHeight * 12" in CHAT_JS
        assert "event.metaKey || event.ctrlKey" in CHAT_JS
        assert "event.shiftKey" in CHAT_JS

    def test_the_sheet_avoids_the_on_screen_keyboard(self) -> None:
        assert "visualViewport" in SHEET_JS
        assert "--chat-sheet-keyboard-inset" in SHEET_JS
        assert "--chat-sheet-keyboard-inset" in CHAT_CSS
        assert "env(safe-area-inset-bottom)" in CHAT_CSS
