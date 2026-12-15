"""v4 mobile parity and conversational intelligence tests."""

from pathlib import Path

from spotify_ai.ai.routes import SuggestionFacts, build_suggestions
from spotify_ai.api.security import is_page_surface

REPO = Path(__file__).resolve().parents[1]
WEB = REPO / "src" / "spotify_ai" / "web"


class TestContextualSuggestions:
    def test_context_surface_prefers_memory_and_context(self) -> None:
        facts = SuggestionFacts(
            memories=[
                {"text": "User loves late-night post-punk", "type": "preference"}
            ],
            active_context_kind="artist",
            active_context_label="Swans",
        )
        chips = build_suggestions(facts, surface="context", limit=3, offset=0)
        kinds = [chip["kind"] for chip in chips]
        assert "memory" in kinds
        assert "context" in kinds
        assert any("Swans" in chip["query"] for chip in chips)
        assert any("post-punk" in chip["query"] for chip in chips)
        assert all(chip.get("why") for chip in chips)

    def test_memory_chip_is_skipped_for_tiny_memories(self) -> None:
        facts = SuggestionFacts(memories=[{"text": "ok", "type": "observation"}])
        chips = build_suggestions(facts, surface="context", limit=3, offset=0)
        assert not any(chip["kind"] == "memory" for chip in chips)


class TestFollowupRailMarkup:
    def test_followup_partial_is_included_on_both_chat_surfaces(self) -> None:
        page = (WEB / "templates" / "chat.html").read_text(encoding="utf-8")
        sheet = (WEB / "templates" / "partials" / "_chat_sheet.html").read_text(
            encoding="utf-8"
        )
        assert 'include "partials/_chat_followups.html"' in page
        assert 'include "partials/_chat_followups.html"' in sheet
        assert page.index("_chat_followups.html") < page.index("_chat_player.html")

    def test_followup_rail_has_refresh_and_roles(self) -> None:
        partial = (WEB / "templates" / "partials" / "_chat_followups.html").read_text(
            encoding="utf-8"
        )
        assert 'data-chat-role="followups"' in partial
        assert 'data-chat-role="followup-chips"' in partial
        assert 'data-chat-role="followups-refresh"' in partial


class TestSaveAndPlaylistActions:
    def test_track_row_has_one_tap_save_control(self) -> None:
        macros = (WEB / "templates" / "_macros.html").read_text(encoding="utf-8")
        assert "data-track-save" in macros
        assert 'aria-pressed="false"' in macros
        assert "to Liked Songs" in macros

    def test_top_tracks_has_bulk_save_and_playlist_actions(self) -> None:
        partial = (WEB / "templates" / "partials" / "_top_tracks.html").read_text(
            encoding="utf-8"
        )
        assert "data-save-all" in partial
        assert "data-create-playlist" in partial

    def test_like_endpoints_are_allowed_for_same_origin_pages(self) -> None:
        assert is_page_surface("/api/spotify/like", "PUT")
        assert is_page_surface("/api/spotify/like/bulk", "POST")
        assert is_page_surface("/api/spotify/saved", "GET")

    def test_bulk_like_route_is_registered(self) -> None:
        from spotify_ai.api.player_api import router

        paths = {getattr(route, "path", "") for route in router.routes}
        assert "/api/spotify/like/bulk" in paths


class TestHindsightGraphMarkup:
    def test_memory_page_renders_graph_container(self) -> None:
        html = (WEB / "templates" / "memory.html").read_text(encoding="utf-8")
        assert 'data-testid="hindsight-graph"' in html
        assert 'id="hindsight-graph-svg"' in html
        assert 'id="hindsight-graph-list"' in html
        assert "renderHindsightGraph" in html

    def test_memory_css_has_mobile_safe_insights_grid(self) -> None:
        css = (WEB / "static" / "css" / "memory.css").read_text(encoding="utf-8")
        assert "minmax(min(320px, 100%), 1fr)" in css
        assert ".mem-head" in css
        assert ".hindsight-graph" in css
