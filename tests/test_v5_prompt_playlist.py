"""v5 prompted playlist, heavy reasoning, refine and LLM suggestions tests."""

import asyncio
import json
from pathlib import Path
from typing import Any

from spotify_ai.services import playlist_creation, prompt_playlist

REPO = Path(__file__).resolve().parents[1]
WEB = REPO / "src" / "spotify_ai" / "web"


class _FakeLLM:
    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.calls: list[dict[str, Any]] = []

    async def invoke(
        self, system_prompt: str, messages: list[dict[str, Any]], **kwargs: Any
    ) -> str:
        self.calls.append(
            {"system": system_prompt, "messages": messages, "kwargs": kwargs}
        )
        return self.reply


class _BrokenDB:
    async def execute(self, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("no catalogue in this unit test")


class TestPlanParsing:
    def test_extract_json_strips_fences(self) -> None:
        parsed = prompt_playlist._extract_json('```json\n{"name": "x"}\n```')
        assert parsed == {"name": "x"}

    def test_extract_json_takes_embedded_object(self) -> None:
        parsed = prompt_playlist._extract_json('Here: {"name": "x", "tracks": []} done')
        assert parsed == {"name": "x", "tracks": []}

    def test_extract_json_rejects_garbage(self) -> None:
        assert prompt_playlist._extract_json("not json at all") is None


class TestGeneratePlan:
    def test_plan_resolves_tracks_and_returns_reasoning(self, monkeypatch: Any) -> None:
        reply = json.dumps(
            {
                "name": "Rainy post-punk",
                "description": "Slow Sunday arc",
                "strategy": "Start sparse, build to bright guitars.",
                "reasoning": "The sequence moves from bass-led to guitar-led.",
                "tracks": [
                    {"name": "Blind", "artist": "Swans", "reason": "slow opener"},
                    {"name": "No Match", "artist": "Nobody", "reason": "not found"},
                ],
            }
        )
        llm = _FakeLLM(reply)

        async def fake_resolve(
            entries: Any, db: Any, token: Any = None
        ) -> list[dict[str, Any]]:
            return [
                {
                    "name": "Blind",
                    "artist": "Swans",
                    "uri": "spotify:track:1",
                    "source": "catalogue",
                },
                {"name": "No Match", "artist": "Nobody", "uri": None, "source": None},
            ]

        monkeypatch.setattr(playlist_creation, "find_track_uris", fake_resolve)
        plan = asyncio.run(
            prompt_playlist.generate_plan(
                llm, prompt="rainy post-punk", db=_BrokenDB(), token="tok"
            )
        )
        assert plan["ok"] is True
        assert plan["name"] == "Rainy post-punk"
        assert plan["resolved_count"] == 1
        assert plan["unresolved_count"] == 1
        assert plan["uris"] == ["spotify:track:1"]
        assert plan["tracks"][0]["reason"] == "slow opener"
        assert llm.calls and "rainy post-punk" in llm.calls[0]["messages"][0]["content"]

    def test_refinement_includes_previous_tracks_and_instruction(
        self, monkeypatch: Any
    ) -> None:
        llm = _FakeLLM(
            json.dumps(
                {
                    "name": "Refined",
                    "strategy": "updated",
                    "reasoning": "changed",
                    "changes": "removed slow tracks",
                    "tracks": [],
                }
            )
        )

        async def fake_resolve(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
            return []

        monkeypatch.setattr(playlist_creation, "find_track_uris", fake_resolve)
        plan = asyncio.run(
            prompt_playlist.generate_plan(
                llm,
                prompt="post-punk",
                db=_BrokenDB(),
                refinement="drop the slow songs",
                previous_tracks=[{"name": "Blind", "artist": "Swans"}],
            )
        )
        assert plan["ok"] is True
        user_content = llm.calls[0]["messages"][0]["content"]
        assert "CURRENT PLAYLIST TRACKS" in user_content
        assert "Blind" in user_content
        assert "drop the slow songs" in user_content
        assert plan["changes"] == "removed slow tracks"

    def test_invalid_llm_output_is_typed_failure(self) -> None:
        plan = asyncio.run(
            prompt_playlist.generate_plan(
                _FakeLLM("no json"), prompt="anything", db=_BrokenDB()
            )
        )
        assert plan == {
            "ok": False,
            "reason": "invalid_llm_output",
            "detail": "The model did not return a usable playlist plan.",
        }


class TestPromptExamples:
    def test_llm_examples_are_parsed(self) -> None:
        llm = _FakeLLM('["A slow Swans evening", "Build a 20-track arc"]')
        examples = asyncio.run(
            prompt_playlist.generate_prompt_examples(llm, _BrokenDB())
        )
        assert examples[0] == "A slow Swans evening"

    def test_examples_fall_back_on_bad_reply(self) -> None:
        llm = _FakeLLM("not a list")
        examples = asyncio.run(
            prompt_playlist.generate_prompt_examples(llm, _BrokenDB())
        )
        assert len(examples) >= 3
        assert all(isinstance(item, str) and item for item in examples)


class TestPromptPlaylistRoutesAndMarkup:
    def test_routes_registered(self) -> None:
        from spotify_ai.api.player_api import router

        paths = {getattr(route, "path", "") for route in router.routes}
        assert "/api/spotify/playlists/prompt" in paths
        assert "/api/spotify/playlists/prompt/examples" in paths
        assert "/api/spotify/playlists/{playlist_id}/refine" in paths
        assert "/api/spotify/playlists/{playlist_id}/rename" in paths

    def test_replace_tracks_without_token_is_typed(self) -> None:
        result = asyncio.run(
            playlist_creation.replace_playlist_tracks(None, "pid", ["spotify:track:1"])
        )
        assert result.get("ok") is False
        assert result["error"]["reason"] == "no_token"

    def test_rename_without_token_is_typed(self) -> None:
        result = asyncio.run(
            playlist_creation.update_playlist_details(None, "pid", "New name")
        )
        assert result.get("ok") is False
        assert result["error"]["reason"] == "no_token"

    def test_prompt_panel_markup_on_both_surfaces(self) -> None:
        page = (WEB / "templates" / "chat.html").read_text(encoding="utf-8")
        sheet = (WEB / "templates" / "partials" / "_chat_sheet.html").read_text(
            encoding="utf-8"
        )
        panel = (WEB / "templates" / "partials" / "_prompt_playlist.html").read_text(
            encoding="utf-8"
        )
        assert 'include "partials/_prompt_playlist.html"' in page
        assert 'include "partials/_prompt_playlist.html"' in sheet
        assert "data-prompt-playlist-open" in page
        assert "data-prompt-playlist-refine-form" in panel
        assert "data-prompt-playlist-input" in panel
        base = (WEB / "templates" / "base.html").read_text(encoding="utf-8")
        assert "/static/js/prompt-playlist.js" in base
        chat_js = (WEB / "static" / "chat.js").read_text(encoding="utf-8")
        assert "llm=1" in chat_js
        assert "lineHeight * 12" in chat_js

    def test_config_bar_and_player_minimize_hooks(self) -> None:
        page = (WEB / "templates" / "chat.html").read_text(encoding="utf-8")
        sheet = (
            WEB / "templates" / "partials" / "_chat_sheet.html"
        ).read_text(encoding="utf-8")
        player = (
            WEB / "templates" / "partials" / "_chat_player.html"
        ).read_text(encoding="utf-8")
        chat_js = (WEB / "static" / "chat.js").read_text(encoding="utf-8")
        player_js = (WEB / "static" / "js" / "chat-player.js").read_text(
            encoding="utf-8"
        )
        for template in (page, sheet):
            assert 'data-chat-role="config-provider"' in template
            assert 'data-chat-role="config-model"' in template
            assert 'data-chat-role="reasoning-quick"' in template
        assert "paintConfigBar" in chat_js
        assert "data-chat-player-role=\"minimize\"" in player
        assert "setMinimized" in player_js
        assert "chat-player--minimized" in player_js

    def test_prompt_result_actions_markup_and_js(self) -> None:
        panel = (
            WEB / "templates" / "partials" / "_prompt_playlist.html"
        ).read_text(encoding="utf-8")
        js = (WEB / "static" / "js" / "prompt-playlist.js").read_text(
            encoding="utf-8"
        )
        assert "data-prompt-playlist-save" in panel
        assert "data-prompt-playlist-play" in panel
        assert "data-prompt-playlist-rename-form" in panel
        assert "/rename" in js
        assert "play_uri" in js
        assert "saveToSpotify" in js
