"""Tests for SpotRecap Chat Orchestrator, Multi-LLM Gateway & Long-Conversation Resilience."""

import pytest

from spotify_ai.ai.agent import TOOL_SCHEMAS, ToolCallingAgent
from spotify_ai.ai.context import ConversationManager
from spotify_ai.ai.runtime_llm import PROVIDERS, RuntimeSelection, apply_to_config


def test_multi_provider_gateway_registry_includes_all_major_providers():
    required = {
        "opencode_go",
        "litellm",
        "9router",
        "google",
        "openai",
        "anthropic",
        "deepseek",
        "xai",
        "openrouter",
        "custom",
    }
    missing = required - set(PROVIDERS.keys())
    assert not missing, f"Missing LLM providers: {missing}"
    assert PROVIDERS["anthropic"]["kind"] == "openai_compatible"
    assert PROVIDERS["anthropic"]["default_base_url"] == "https://api.anthropic.com/v1"
    assert PROVIDERS["xai"]["default_base_url"] == "https://api.x.ai/v1"
    assert PROVIDERS["openrouter"]["default_base_url"] == "https://openrouter.ai/api/v1"

    from spotify_ai.config import Settings

    # Verify apply_to_config works cleanly for every registered provider
    settings = Settings()
    for name, spec in PROVIDERS.items():
        if not spec.get("default_model"):
            continue
        sel = RuntimeSelection(
            provider=name,
            model=spec["default_model"],
            base_url=spec["default_base_url"],
            api_key="test-key",
        )
        cfg = apply_to_config(sel, {}, settings)
        assert cfg["model"] == spec["default_model"]
        assert cfg["provider"] in (
            "openai_compatible",
            "google_genai",
            "google_vertexai",
            "agy",
        )


def test_long_conversation_25_turn_compaction_and_token_budget():
    mgr = ConversationManager(enable_persistence=False)
    for i in range(1, 26):
        mgr.add_turn(
            "stress-thread",
            f"Turn {i}: tell me about artist Artist_{i} and track Track_{i} "
            + ("x" * 200),
            f"Answer {i}: you played Artist_{i} {i * 3} times in 2026 " + ("y" * 240),
        )

    compacted, usage = mgr.get_compacted_context(
        "stress-thread", keep_recent_turns=8, max_chars=24000
    )
    assert usage["turns"] == 25
    assert usage["compacted"] is True
    assert usage["estimated_tokens"] <= usage["max_tokens"]
    assert 0 <= usage["pct"] <= 100
    # Rolling summary pair at head + 8 recent turns (16 msgs) = 18 messages
    assert len(compacted) <= 18
    assert "[Rolling summary" in compacted[0]["content"]
    # Most recent turn preserved verbatim
    assert "Turn 25" in compacted[-2]["content"]


@pytest.mark.asyncio
async def test_orchestrate_app_tool_actions_and_validation():
    names = {t["name"] for t in TOOL_SCHEMAS}
    assert "orchestrate_app" in names
    assert "create_or_update_playlist" in names
    assert "control_playback" in names
    assert "toggle_liked_song" in names

    agent = ToolCallingAgent.__new__(ToolCallingAgent)
    state: dict = {
        "session_id": "test-s",
        "artifacts": {},
        "artifact_order": [],
        "tool_calls": [],
    }

    nav = await agent._tool_orchestrate_app(
        {"action": "navigate", "route": "/recommend"}, state
    )
    assert nav["ok"] is True and nav["route"] == "/recommend"

    bad_nav = await agent._tool_orchestrate_app(
        {"action": "navigate", "route": "/admin/evil"}, state
    )
    assert bad_nav["ok"] is False

    rec = await agent._tool_orchestrate_app(
        {"action": "adjust_recommend", "novelty": 85, "diversity": 70}, state
    )
    assert rec["ok"] is True and rec["novelty"] == 85 and rec["diversity"] == 70
    assert "/recommend?novelty=85&diversity=70" == rec["route"]

    seed = await agent._tool_orchestrate_app(
        {"action": "seed_track_lookup", "seed_query": "Burn The Cure"}, state
    )
    assert seed["ok"] is True and "seed=Burn" in seed["route"]

    theme = await agent._tool_orchestrate_app(
        {"action": "set_theme", "theme": "light"}, state
    )
    assert theme["ok"] is True and theme["theme"] == "light"
    assert "app_action" in state["artifacts"]
