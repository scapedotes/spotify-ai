"""v5 chatbox contract: settings panel, show-all variants, insights and playable rows."""

from __future__ import annotations

from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "src" / "spotify_ai" / "web"
CHAT_HTML = (WEB / "templates" / "chat.html").read_text(encoding="utf-8")
FOLLOWUPS_HTML = (WEB / "templates" / "partials" / "_chat_followups.html").read_text(
    encoding="utf-8"
)
CHAT_JS = (WEB / "static" / "chat.js").read_text(encoding="utf-8")
PAGE_JS = (WEB / "static" / "js" / "chat-page.js").read_text(encoding="utf-8")
CARD_JS = (WEB / "static" / "js" / "chat-playlist-card.js").read_text(encoding="utf-8")
CHAT_CSS = (WEB / "static" / "css" / "chat.css").read_text(encoding="utf-8")


def test_chat_settings_panel_and_all_controls_exist() -> None:
    assert 'data-chat-role="settings-toggle"' in CHAT_HTML
    assert 'id="chat-settings-panel"' in CHAT_HTML
    for key in (
        "parallel_tools",
        "max_parallel_calls",
        "multi_model_mode",
        "response_style",
        "verbose",
        "show_thinking",
        "show_insights",
        "show_suggestions",
        "memory_enabled",
        "hindsight_enabled",
        "learning_enabled",
        "memory_auto_save",
        "memory_top_k",
        "learning_depth",
    ):
        assert f'data-setting="{key}"' in CHAT_HTML, key


def test_preferences_are_loaded_saved_and_sent_with_turns() -> None:
    assert "/api/chat/settings" in CHAT_JS
    assert "loadPreferences" in CHAT_JS
    assert "persistPreferences" in CHAT_JS
    assert "payload.preferences = state.preferences" in CHAT_JS


def test_show_all_opens_fullscreen_variants_with_heavy_and_insights() -> None:
    assert 'data-chat-role="show-all-suggestions"' in CHAT_HTML
    assert 'data-chat-role="show-all-suggestions"' in FOLLOWUPS_HTML
    assert 'data-chat-role="suggestions-modal"' in CHAT_HTML
    assert 'data-chat-role="suggestions-modal-heavy-chips"' in CHAT_HTML
    assert 'data-chat-role="suggestions-modal-insights"' in CHAT_HTML
    assert "openSuggestionsModal" in CHAT_JS
    assert "renderSuggestionVariants" in CHAT_JS
    assert "payload.insights" in CHAT_JS
    assert 'data-chat-role="followup-insight"' in FOLLOWUPS_HTML
    assert ".chat-suggestions-modal" in CHAT_CSS


def test_memory_tab_has_settings_pane_and_raw_examples() -> None:
    assert 'data-hindsight-tab="settings"' in CHAT_HTML
    assert 'data-hindsight-pane="settings"' in CHAT_HTML
    assert 'data-chat-role="memory-settings-save"' in CHAT_HTML
    assert 'data-memory-setting="memory_enabled"' in CHAT_HTML
    assert 'data-chat-role="memory-examples"' in CHAT_HTML
    assert "loadMemoryExamples" in PAGE_JS


def test_every_track_row_offers_play_save_and_spotify_fallback() -> None:
    assert 'data-testid", "track-like-btn"' in CARD_JS
    assert 'data-track-action", "like"' in CARD_JS
    assert 'data-track-action", "play"' in CARD_JS
    assert "togglePreview" in CARD_JS
    assert "spotifyTrackUrl" in CARD_JS
    assert "track-open-spotify" in CARD_JS
    assert "data-track-preview-source" in CARD_JS
    assert "data-needs-player" in CARD_JS
