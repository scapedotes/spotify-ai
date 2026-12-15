"""Chatbox streaming polish: fluid render, scroll pinning, stall watchdog, no blank bubbles.

Static contract tests over the shipped ``chat.js`` / ``chat.css`` / ``chat.html``.
The browser suites drive the real stream; these guard the wiring a refactor is
most likely to delete silently:

* render throttling (coalesced timer, synchronous final flush, SQL blocks kept);
* scroll pinning (80 px band, instant programmatic scroll, jump-to-latest pill);
* the 20 s stall watchdog that turns the progress strip into "Still working…";
* a retry action for fetch/reader errors and for done-with-no-text;
* Stop landing any throttled text before the "Stopped." note;
* verbose per-turn delta count + timings.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "src" / "spotify_ai" / "web"
CHAT_HTML = (WEB / "templates" / "chat.html").read_text(encoding="utf-8")
CHAT_JS = (WEB / "static" / "chat.js").read_text(encoding="utf-8")
CHAT_CSS = (WEB / "static" / "css" / "chat.css").read_text(encoding="utf-8")


def _segment(start: str, end: str) -> str:
    """Return the source between two anchors (raises when an anchor vanished)."""
    left = CHAT_JS.index(start)
    right = CHAT_JS.index(end, left + len(start))
    return CHAT_JS[left:right]


class TestIncrementalRender:
    def test_render_is_throttled_between_60_and_100_ms(self) -> None:
        match = re.search(r"var STREAM_RENDER_MS = (\d+);", CHAT_JS)
        assert match is not None, "STREAM_RENDER_MS constant disappeared"
        assert 60 <= int(match.group(1)) <= 100

    def test_text_deltas_coalesce_through_a_single_timer(self) -> None:
        scheduler = _segment(
            "function scheduleContentRender()", "function flushContentRender()"
        )
        assert "renderPending" in scheduler
        assert "window.setTimeout" in scheduler
        assert "STREAM_RENDER_MS" in scheduler
        assert "renderAssistantContent()" in scheduler
        # An in-flight frame short-circuits, so N deltas cost one render.
        assert scheduler.count("if (!current || renderPending) return;") == 1

    def test_text_event_no_longer_rerenders_synchronously(self) -> None:
        text_case = _segment('case "text":', 'case "error":')
        assert "scheduleContentRender();" in text_case
        assert "updateContent(" not in text_case
        assert "markdownToHtml(" not in text_case
        # updateContent must still exist for compatibility, and delegate.
        wrapper = _segment("function updateContent(chunk)", "function insertSqlBlock")
        assert "scheduleContentRender();" in wrapper
        assert "markdownToHtml" not in wrapper

    def test_only_the_flush_parses_markdown_and_keeps_sql_blocks(self) -> None:
        flush = _segment(
            "function renderAssistantContent()", "function scheduleContentRender()"
        )
        assert 'content.querySelectorAll(".chat-sql-block")' in flush
        assert "markdownToHtml(current.assistantText)" in flush
        assert "content.appendChild(blocks[i])" in flush
        assert "current.renderCount" in flush

    def test_final_flush_is_synchronous_on_done_and_after_the_stream(self) -> None:
        assert "function flushContentRender()" in CHAT_JS
        assert "window.clearTimeout(renderTimer)" in CHAT_JS
        done_case = _segment('case "done":', 'recordVerbose("turn"')
        assert "flushContentRender();" in done_case
        finalizer = _segment("clearStallWatchdog();", "updateInputHeight();")
        assert "flushContentRender();" in finalizer

    def test_sql_block_behavior_is_intact(self) -> None:
        body = _segment("function insertSqlBlock(sql)", "function thinkingContainer")
        assert "flushContentRender();" in body
        assert "sqlBlockMarkup(esc(sql))" in body
        assert 'classList.add("typing-cursor")' in body
        assert "current.sawSql && content.trim()" in CHAT_JS
        assert "current.sqlFlushed" in CHAT_JS


class TestScrollPinning:
    def test_near_bottom_band_is_80px(self) -> None:
        assert "var NEAR_BOTTOM_PX = 80;" in CHAT_JS
        at_bottom = _segment("function atBottom()", "function setScrollTopInstant")
        assert "NEAR_BOTTOM_PX" in at_bottom
        assert (
            "scrollHeight - messagesEl.scrollTop - messagesEl.clientHeight" in at_bottom
        )

    def test_scroll_follows_only_when_pinned_unless_forced(self) -> None:
        body = _segment("function scrollToBottom(force)", "var welcomeNode")
        assert "if (!force && !pinned)" in body
        assert "setScrollTopInstant(messagesEl.scrollHeight);" in body
        assert "pinned = atBottom();" in _segment(
            'messagesEl.addEventListener(\n        "scroll"', "function scrollToBottom"
        )

    def test_programmatic_scroll_uses_instant_behavior(self) -> None:
        helper = _segment(
            "function setScrollTopInstant(top)", "function jumpLatestElement"
        )
        assert 'behavior: "instant"' in helper
        # The old smooth-animation bug: direct scrollTop assignment fights the
        # scroll listener mid-animation.  It survives only as a fallback.
        assert "messagesEl.scrollTop = top;" in helper

    def test_jump_to_latest_affordance_exists_and_is_role_addressed(self) -> None:
        assert "function jumpLatestElement()" in CHAT_JS
        assert "function updateJumpLatest()" in CHAT_JS
        assert 'data-chat-role="jump-latest"' in CHAT_JS
        assert 'id = "chat-jump-latest"' in CHAT_JS
        helper = _segment("function updateJumpLatest()", "if (messagesEl) {")
        assert "btn.hidden = true;" in helper
        assert "btn.hidden = false;" in helper
        assert "messagesEl.appendChild(btn)" in helper

    def test_jump_pill_is_styled_sticky_and_hidden_by_default(self) -> None:
        css = CHAT_CSS.split(".chat-messages .chat-jump-latest", 1)[1][:900]
        assert "position: sticky;" in css
        assert "bottom: var(--space-xs);" in css
        assert ".chat-messages .chat-jump-latest[hidden]" in CHAT_CSS
        assert (
            "display: none;"
            in CHAT_CSS.split(".chat-messages .chat-jump-latest[hidden]", 1)[1][:60]
        )


class TestStallWatchdog:
    def test_watchdog_fires_at_20_seconds(self) -> None:
        match = re.search(r"var STALL_MS = (\d+);", CHAT_JS)
        assert match is not None
        assert int(match.group(1)) == 20000
        assert "function armStallWatchdog()" in CHAT_JS
        assert "STALL_MS" in _segment(
            "function armStallWatchdog()", "function noteStreamActivity"
        )

    def test_stall_shows_visible_hint_in_progress_strip(self) -> None:
        assert 'setProgress("Still working\\u2026")' in CHAT_JS
        assert 'progressEl.setAttribute("data-stalled", "true")' in CHAT_JS
        assert '[data-stalled="true"]' in CHAT_CSS
        assert "data-stalled" in _segment(
            "function clearStallWatchdog()", "function armStallWatchdog"
        )

    def test_every_sse_line_rearms_the_watchdog(self) -> None:
        pump = _segment("lines.forEach(function (line)", "return pump();")
        first_line = pump.index("noteStreamActivity();")
        assert first_line < pump.index("handleEvent(JSON.parse(payload), bubble)")
        assert "noteStreamActivity();" in _segment(
            "loadingIndicator();", "var payload = {"
        )

    def test_watchdog_is_disarmed_when_the_turn_ends(self) -> None:
        assert "clearStallWatchdog();" in _segment(
            ".then(function () {\n          clearStallWatchdog", "updateInputHeight();"
        )


class TestNoBlankBubble:
    def test_done_without_text_renders_retry_not_an_empty_bubble(self) -> None:
        assert "function bubbleHasAnswer(bubble)" in CHAT_JS
        assert "function showEmptyAnswer(bubble)" in CHAT_JS
        done_case = _segment('case "done":', 'recordVerbose("turn"')
        assert "if (!bubbleHasAnswer(bubble)) showEmptyAnswer(bubble);" in done_case

    def test_empty_answer_offers_the_existing_retry_path(self) -> None:
        helper = _segment(
            "function showEmptyAnswer(bubble)", "function appendIncompleteNote"
        )
        assert 'data-chat-role", "empty-answer"' in helper
        assert 'data-chat-role", "empty-retry"' in helper
        assert "No answer came back" in helper
        assert 'showError("No answer came back for that question.", true)' in helper
        assert "ask(question);" in helper

    def test_stream_ending_without_done_is_called_out(self) -> None:
        assert "function appendIncompleteNote(bubble)" in CHAT_JS
        finalizer = _segment("clearStallWatchdog();", "updateInputHeight();")
        assert "!turn.doneSeen && !turn.failed && !turn.stopped" in finalizer
        assert "showEmptyAnswer(bubble);" in finalizer
        assert "appendIncompleteNote(bubble);" in finalizer

    def test_fetch_and_reader_errors_show_error_with_retry(self) -> None:
        catch = _segment(
            ".catch(function (err) {",
            ".then(function () {\n          clearStallWatchdog",
        )
        assert "current.failed = true;" in catch
        assert "removeBubble(bubble);" in catch
        assert "Something went wrong" in catch
        # A network failure before any SSE byte is retried automatically.
        assert "current.retryCount < 2" in catch
        assert "ask(trimmed, currentTrack);" in catch
        # showError with retry wires the strip Retry button to ask(lastQuery).
        handler = _segment("function showError(message, retry)", "function hideError()")
        assert "errorRetry.onclick = function ()" in handler
        assert "ask(state.lastQuery);" in handler

    def test_empty_answer_styles_exist(self) -> None:
        assert ".chat-empty-answer" in CHAT_CSS
        assert ".chat-empty-retry" in CHAT_CSS


class TestStopStillWorks:
    def test_stop_button_aborts_the_turn_controller(self) -> None:
        handler = _segment('stopBtn.addEventListener("click"', "// ── L2 · the + menu")
        assert "state.controller.abort();" in handler

    def test_abort_flushes_pending_text_before_marking_stopped(self) -> None:
        abort = _segment(
            'if (err && err.name === "AbortError")',
            "// Network failure before any SSE byte",
        )
        assert abort.index("flushContentRender();") < abort.index(
            'stopped.setAttribute("data-chat-role", "stopped")'
        )
        assert "current.stopped = true;" in abort
        assert "Stopped." in abort
        assert "setProgress(null);" in abort
        # A queued render must never overwrite the stop note afterwards.
        remove = _segment("function removeBubble(bubble)", "function bubbleHasAnswer")
        assert "cancelContentRender();" in remove

    def test_render_is_never_scheduled_after_stop(self) -> None:
        assert "function cancelContentRender()" in CHAT_JS
        schedule = _segment(
            "function scheduleContentRender()", "function flushContentRender()"
        )
        assert "if (!current || renderPending) return;" in schedule


class TestVerboseTurnTiming:
    def test_delta_count_and_timings_are_recorded_per_turn(self) -> None:
        text_case = _segment('case "text":', 'case "error":')
        assert "current.deltas = (current.deltas || 0) + 1;" in text_case
        assert "current.firstDeltaAt = stampMs();" in text_case
        assert "current.lastDeltaAt = stampMs();" in text_case
        assert "function recordTurnTiming(turn)" in CHAT_JS
        timing = _segment("function recordTurnTiming(turn)", "// ── Runtime model")
        assert '" text delta"' in timing
        assert '" render"' in timing
        assert "first delta +" in timing
        assert "last delta +" in timing
        assert 'recordVerbose("timing"' in timing
        assert "recordTurnTiming(turn);" in _segment(
            "clearStallWatchdog();", "updateInputHeight();"
        )


class TestMarkupContract:
    def test_existing_ids_and_roles_are_intact(self) -> None:
        for needle in (
            'id="chat-form"',
            'id="chat-input"',
            'id="chat-messages"',
            'id="chat-error"',
            'id="chat-error-text"',
            'id="chat-error-retry"',
            'id="chat-error-dismiss"',
            'id="chat-stop-btn"',
            'id="chat-send-btn"',
            'data-chat-role="stop"',
            'data-chat-role="progress"',
            'data-chat-role="progress-label"',
            'data-chat-role="messages"',
        ):
            assert needle in CHAT_HTML, f"chat.html lost {needle}"
        for role in (
            'data-chat-role="jump-latest"',
            '"empty-retry"',
            '"empty-answer"',
            '"incomplete"',
        ):
            assert role in CHAT_JS

    def test_chat_js_parses(self) -> None:
        result = subprocess.run(
            ["node", "--check", str(WEB / "static" / "chat.js")],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, result.stderr
