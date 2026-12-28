"""Automated Mobile QA & Workflow Hygiene Gate (Roadmap v5 Phase 6)."""

from pathlib import Path

import yaml

from spotify_ai.ai.mcp_client import RuntimeMCPRegistry
from spotify_ai.ai.memory.write_back import (
    live_playback_candidate,
    prompt_feedback_candidate,
)
from spotify_ai.ai.rail_circuit import RailCircuitBreaker
from spotify_ai.api.session import is_spotify_user_allowed, redact_internal_url
from spotify_ai.services.playback_poller import build_live_poller

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
STATIC = ROOT / "src" / "spotify_ai" / "web" / "static"
TEMPLATES = ROOT / "src" / "spotify_ai" / "web" / "templates"


def test_all_github_workflows_are_valid_yaml_and_mirror_is_guarded() -> None:
    """Every workflow file parses cleanly as YAML and gitlab-mirror guards missing tokens."""
    yml_files = sorted(WORKFLOWS.glob("*.yml"))
    assert len(yml_files) > 0
    for wf in yml_files:
        parsed = yaml.safe_load(wf.read_text(encoding="utf-8"))
        assert isinstance(parsed, dict), f"{wf.name} did not parse to a mapping"
        assert "jobs" in parsed, f"{wf.name} is missing 'jobs'"

    mirror_path = WORKFLOWS / "gitlab-mirror.yml"
    if mirror_path.exists():
        mirror = mirror_path.read_text(encoding="utf-8")
        assert "steps.token.outputs.configured == 'true'" in mirror
        assert "GITLAB_MIRROR_TOKEN is not configured" in mirror


def test_mobile_chat_qa_invariants_390_and_375() -> None:
    """Enforce Roadmap v5 mobile QA invariants: bottom nav, 0px overflow, 44px touch targets, non-occluded composer."""
    chat_css = (STATIC / "css" / "chat.css").read_text(encoding="utf-8")
    chat_html = (TEMPLATES / "chat.html").read_text(encoding="utf-8")
    comp_css = (STATIC / "css" / "components.css").read_text(encoding="utf-8")

    # 1. Bottom nav remains visible on mobile `/` and `←` points to `/dashboard`
    assert (
        '@media (min-width: 768px) {\n  body[data-chat-page="true"] .tabbar' in chat_css
    )
    assert 'class="chat-home-link" href="/dashboard"' in chat_html

    # 2. Assistant tables/SQL cannot blow out mobile viewport width
    assert "max-width: min(100%, 900px);" in chat_css
    assert "overflow-wrap: anywhere;" in chat_css

    # 3. Primary mobile touch targets meet --tap-min (44x44)
    assert (
        '#chat-verbose-btn,\n  body[data-chat-page="true"] .chat-followup-refresh'
        in chat_css
    )
    assert "min-height: var(--tap-min);" in chat_css

    # 4. Composer is never occluded by toasts and premature actions stay hidden while streaming
    assert 'body[data-chat-page="true"] .chat-toast {\n  top:' in chat_css
    assert ".chat-msg:has(.typing-cursor) .ui-chat-msg-actions" in chat_css

    # 5. Memory tab sticky header is opaque and hides chat footers
    header_block = chat_css.split(".chat-memory-header-bar {", 1)[1].split("}", 1)[0]
    assert "background: var(--color-surface);" in header_block
    assert '.chat-layout[data-chat-view="memory"] .chat-followups' in comp_css


def test_roadmap_v5_phases_1_through_5_surfaces_wired() -> None:
    """Smoke-check that all Roadmap v5 core subsystems (P1-P5) are importable and wired."""
    assert callable(is_spotify_user_allowed)
    assert (
        redact_internal_url("http://127.0.0.1:4000/v1", authenticated=False)
        == "[local-gateway]"
    )

    poller = build_live_poller()
    assert poller._reader is not None and poller._on_event is not None

    assert live_playback_candidate("repeat", "Track", "Artist") is not None
    assert (
        prompt_feedback_candidate("click", "Late night", "Build a late night mix")
        is not None
    )

    cb = RailCircuitBreaker()
    cb.record_failure("google", "HTTP 403", status_code=403)
    assert cb.is_open("google_vertexai") is True

    reg = RuntimeMCPRegistry()
    assert reg.list_servers() == []
