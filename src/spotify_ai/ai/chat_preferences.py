"""Persisted preferences for the chatbox (response style, performance, memory).

The chat UI writes these through ``GET/PUT /api/chat/settings`` and sends the
same object with each turn so a toggle takes effect on the very next request,
even before the file write lands.  Storage is a small JSON document beside the
runtime LLM selection (``chat_preferences.json``), never browser state, so the
settings survive a reload and are shared by every chat surface.
"""

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from spotify_ai.config.settings import Settings

_STATE_FILE = "chat_preferences.json"

DEFAULT_PREFERENCES: dict[str, Any] = {
    # How the answer is written.
    "response_style": "balanced",  # concise | balanced | detailed
    "show_thinking": True,
    "show_insights": True,
    "show_suggestions": True,
    "suggestion_count": 6,
    "verbose": False,
    # Performance / orchestration.
    "parallel_tools": True,
    "max_parallel_calls": 4,
    "multi_model_mode": "auto",  # single | auto | parallel
    # Memory, Hindsight and continuous learning.
    "memory_enabled": True,
    "hindsight_enabled": True,
    "memory_top_k": 5,
    "memory_scope": "all",  # all | global | thread
    "hindsight_disposition": "balanced",  # balanced | analytical | exploratory
    "learning_enabled": True,
    "learning_depth": "balanced",  # light | balanced | deep
    "memory_auto_save": True,
}

_ENUMS: dict[str, tuple[str, ...]] = {
    "response_style": ("concise", "balanced", "detailed"),
    "multi_model_mode": ("single", "auto", "parallel"),
    "learning_depth": ("light", "balanced", "deep"),
    "memory_scope": ("all", "global", "thread"),
    "hindsight_disposition": ("balanced", "analytical", "exploratory"),
}

_BOOL_KEYS = (
    "show_thinking",
    "show_insights",
    "show_suggestions",
    "verbose",
    "parallel_tools",
    "memory_enabled",
    "hindsight_enabled",
    "learning_enabled",
    "memory_auto_save",
)

_RANGES: dict[str, tuple[int, int]] = {
    "suggestion_count": (3, 8),
    "max_parallel_calls": (1, 8),
    "memory_top_k": (1, 15),
}


def _state_path(settings: Settings) -> Path:
    base = Path(
        os.path.expanduser(
            getattr(settings, "runtime_dir", "") or "~/.config/spotify-ai"
        )
    )
    base.mkdir(parents=True, exist_ok=True)
    return base / _STATE_FILE


def normalize_preferences(
    raw: Any, base: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Coerce *raw* into the bounded preference shape.

    Unknown keys are dropped rather than rejected: an older browser cached
    over a newer deploy must not error out a settings save.  Values that are
    present but out of range fall back to the default.
    """
    result = dict(DEFAULT_PREFERENCES if base is None else base)
    if not isinstance(raw, dict):
        return result
    for key, allowed in _ENUMS.items():
        if key in raw and isinstance(raw[key], str):
            value = raw[key].strip().lower()
            if value in allowed:
                result[key] = value
    for key in _BOOL_KEYS:
        if key in raw:
            value = raw[key]
            if isinstance(value, bool):
                result[key] = value
            elif isinstance(value, (int, str)):
                result[key] = str(value).strip().lower() in {"1", "true", "yes", "on"}
    for key, (low, high) in _RANGES.items():
        if key in raw:
            try:
                value = int(raw[key])
            except TypeError, ValueError:
                continue
            result[key] = max(low, min(high, value))
    return normalize_defaults(result)


def normalize_defaults(value: dict[str, Any]) -> dict[str, Any]:
    """Fill missing keys and clamp values on an existing mapping."""
    result = dict(DEFAULT_PREFERENCES)
    for key, item in value.items():
        if key not in DEFAULT_PREFERENCES:
            continue
        if key in _ENUMS:
            if isinstance(item, str) and item in _ENUMS[key]:
                result[key] = item
        elif key in _BOOL_KEYS:
            if isinstance(item, bool):
                result[key] = item
        elif key in _RANGES:
            try:
                low, high = _RANGES[key]
                result[key] = max(low, min(high, int(item)))
            except TypeError, ValueError:
                pass
    return result


def load_preferences(settings: Settings) -> dict[str, Any]:
    path = _state_path(settings)
    try:
        with path.open("r", encoding="utf-8") as handle:
            return normalize_preferences(json.load(handle))
    except OSError, ValueError, TypeError:
        return dict(DEFAULT_PREFERENCES)


def save_preferences(settings: Settings, updates: Any) -> dict[str, Any]:
    current = load_preferences(settings)
    merged = normalize_preferences(updates, base=current)
    path = _state_path(settings)
    try:
        fd, tmp_name = tempfile.mkstemp(prefix=".chat_prefs_", dir=str(path.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(merged, handle, indent=2, sort_keys=True)
        os.replace(tmp_name, path)
    except OSError:
        # A read-only runtime dir must not fail the UI save; the returned
        # object still applies to this process/turn.
        pass
    return merged


def reset_preferences(settings: Settings) -> dict[str, Any]:
    return save_preferences(settings, DEFAULT_PREFERENCES)


def effective_preferences(settings: Settings, override: Any = None) -> dict[str, Any]:
    """Persisted preferences with a validated per-request override on top."""
    base = load_preferences(settings)
    if isinstance(override, dict):
        return normalize_preferences(override, base=base)
    return base


_STYLE_PROMPTS: dict[str, str] = {
    "concise": (
        "Response style: concise. Lead with the direct answer in 1-4 short "
        "paragraphs or a tight list. Skip restating the question and skip "
        "generic caveats."
    ),
    "balanced": "",
    "detailed": (
        "Response style: detailed. Give a thorough, well-structured answer "
        "with the evidence, numbers and musical reasoning behind each point, "
        "while staying scannable with headings and bullets."
    ),
}

_LEARNING_PROMPTS: dict[str, str] = {
    "light": "Learning depth: light — save only explicit, durable preferences.",
    "balanced": "",
    "deep": (
        "Learning depth: deep — notice patterns across this conversation "
        "(repeated artists, moods, eras, constraints) and save at most two "
        "crisp, durable Hindsight memories when they are clearly supported."
    ),
}

_DISPOSITION_PROMPTS: dict[str, str] = {
    "analytical": (
        "Hindsight disposition: analytical & literal — ground every claim in "
        "exact play counts, dates, and explicitly recalled memories; avoid "
        "speculative leaps."
    ),
    "balanced": "",
    "exploratory": (
        "Hindsight disposition: exploratory & conversational — weave recalled "
        "memories, cross-era taste shifts, and unexpected musical connections "
        "into a lively narrative."
    ),
}


def preference_prompt(prefs: dict[str, Any]) -> str:
    """Turn the chatbox preferences into compact system-prompt directives."""
    parts: list[str] = []
    style = _STYLE_PROMPTS.get(str(prefs.get("response_style") or "balanced"), "")
    if style:
        parts.append(style)
    disposition = _DISPOSITION_PROMPTS.get(
        str(prefs.get("hindsight_disposition") or "balanced"), ""
    )
    if disposition and prefs.get("memory_enabled", True):
        parts.append(disposition)
    learning = _LEARNING_PROMPTS.get(str(prefs.get("learning_depth") or "balanced"), "")
    if (
        learning
        and prefs.get("learning_enabled", True)
        and prefs.get("memory_enabled", True)
    ):
        parts.append(learning)
    if prefs.get("parallel_tools", True):
        workers = max(1, int(prefs.get("max_parallel_calls") or 4))
        # The base agent prompt already asks for parallel batching; only add a
        # directive when the owner changed the default worker ceiling, so the
        # default preference set produces no extra prompt text.
        if workers != 4:
            parts.append(
                f"Parallel work: batch up to {workers} independent read tool calls "
                "in one step."
            )
    else:
        parts.append("Parallel work: issue tool calls one at a time, sequentially.")
    mode = str(prefs.get("multi_model_mode") or "auto")
    if mode == "single":
        parts.append(
            "Model routing: stay on the selected model only (no automatic fallback)."
        )
    elif mode == "parallel":
        parts.append(
            "Model routing: automatic fallback is allowed when the primary model "
            "fails or is slow; keep background synthesis on the configured auxiliary rail."
        )
    if not prefs.get("memory_enabled", True):
        parts.append(
            "Memory: saved memory recall and background memory writes are disabled for this turn."
        )
    elif not prefs.get("hindsight_enabled", True):
        parts.append(
            "Hindsight: external Hindsight recall is disabled; use local saved memories only."
        )
    return "\n".join(parts)
