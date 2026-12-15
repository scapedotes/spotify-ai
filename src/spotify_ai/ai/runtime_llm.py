"""Runtime provider/model selection for the chat surface.

The app ships with a fixed rail from environment variables, but the chat UI
needs to switch models without a redeploy: the owner types an API key for a
provider, picks a model, and every following chat turn uses it.

Three pieces make that work:

* a **provider registry** describes what each provider is (its LLM abstraction
  kind, default endpoint, default model, and the environment variable a
  deployment can pre-seed a key from);
* a **persisted selection** lives in a small JSON file under
  ``SPOTIFY_RUNTIME_DIR`` so a restart (or a container restart on AWS) keeps the
  choice; API keys are stored there too, with ``0600`` permissions, and are
  never returned by the API — only a ``has_key`` flag is;
* a **context variable** carries a per-request override for one turn, so a
  client can ask for a different model without mutating the shared
  ``LLMClient`` (changing shared state per request would race concurrent chat
  turns).

With no selection and no override the runtime layer is inert and
``LLMClient`` behaves exactly as it did from the environment.
"""

import json
import logging
import os
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from spotify_ai.config.settings import Settings

log = logging.getLogger(__name__)


def _litellm_base_url() -> str:
    """Resolve the LiteLLM gateway URL for this deployment.

    ``LITELLM_BASE_URL`` wins; otherwise the same host/port ``LLM_ENDPOINT``
    already names (local dev serves it on :8000, production on :4000) is used;
    the documented default is :4000.
    """
    explicit = os.environ.get("LITELLM_BASE_URL", "").strip().rstrip("/")
    if explicit:
        return explicit
    endpoint = os.environ.get("LLM_ENDPOINT", "").strip()
    if endpoint:
        base = endpoint.split("/chat/completions", 1)[0].rstrip("/")
        if base.startswith(("http://", "https://")):
            return base
    return "http://127.0.0.1:4000/v1"


#: Provider registry, ordered for the UI.  ``kind`` is the LLMClient provider
#: name the abstraction layer understands.
PROVIDERS: dict[str, dict[str, Any]] = {
    "opencode_go": {
        "label": "OpenCode Go",
        "kind": "openai_compatible",
        "default_base_url": "https://opencode.ai/zen/go/v1",
        "default_model": "deepseek-v4.1-flash",
        "key_env": "OPENCODE_GO_API_KEY",
        "key_env_aliases": ("OPENCODE_API_KEY",),
        "needs_key": True,
        "note": "OpenCode Go router (DeepSeek, GLM, and others).",
        # The OpenCode Go console requires a session header on every chat call
        # (MissingSessionID otherwise); the agent uses the same header.
        "default_headers": {"x-opencode-session": "spotify-ai-chat"},
    },
    "litellm": {
        "label": "LiteLLM gateway",
        "kind": "openai_compatible",
        # Local dev serves LiteLLM on :8000 (the same endpoint LLM_ENDPOINT
        # names); the production host serves it on :4000.  Keep the documented
        # default (pinned by tests) and let a deployment override it with
        # LITELLM_BASE_URL.
        "default_base_url": _litellm_base_url(),
        "default_model": "gemini-fast",
        "key_env": "LLM_API_KEY",
        "key_env_aliases": ("LITELLM_API_KEY", "LITELLM_MASTER_KEY"),
        "needs_key": False,
        "note": "Self-hosted LiteLLM gateway on the app host (port 4000).",
    },
    "9router": {
        "label": "9Router",
        "kind": "openai_compatible",
        "default_base_url": "http://127.0.0.1:20128/v1",
        "default_model": "litellm/gemini-cascade",
        "key_env": "NINEROUTER_API_KEY",
        "key_env_aliases": ("NINEROUTER_KEY", "NINE_ROUTER_API_KEY"),
        "needs_key": True,
        "note": "9Router passthrough with the rotating Gemini pool.",
    },
    "agy": {
        "label": "AGY (Antigravity)",
        "kind": "agy",
        "default_base_url": "agy://cli",
        "default_model": "Gemini 4 Hydrogen (High)",
        "key_env": "",
        "key_env_aliases": (),
        "needs_key": False,
        "note": "Antigravity CLI (agy) local agent — uses the same account as the agy terminal.",
    },
    "hermes": {
        "label": "Hermes Agent",
        "kind": "openai_compatible",
        "default_base_url": "http://127.0.0.1:8642/v1",
        "default_model": "hermes-agent",
        "key_env": "HERMES_API_SERVER_KEY",
        "key_env_aliases": ("API_SERVER_KEY",),
        "needs_key": True,
        "note": "Local Hermes Agent OpenAI-compatible API server (gateway on :8642).",
    },
    "google": {
        "label": "Google Gemini",
        "kind": "google_genai",
        "default_base_url": "",
        "default_model": "gemini-2.5-flash",
        "key_env": "",
        "needs_key": False,
        "note": "Vertex AI via the mounted service account (no API key needed).",
    },
    "vertex_ai": {
        "label": "Vertex AI",
        "kind": "google_vertexai",
        "default_base_url": "",
        "default_model": "gemini-2.5-flash",
        "key_env": "",
        "needs_key": False,
        "note": "Vertex AI generative models via the service account.",
    },
    "openai": {
        "label": "OpenAI",
        "kind": "openai_compatible",
        "default_base_url": "https://api.openai.com/v1",
        "default_model": "gpt-5-mini",
        "key_env": "OPENAI_API_KEY",
        "needs_key": True,
        "note": "OpenAI platform API.",
    },
    "anthropic": {
        "label": "Anthropic Claude",
        "kind": "openai_compatible",
        "default_base_url": "https://api.anthropic.com/v1",
        "default_model": "claude-sonnet-4-5",
        "key_env": "ANTHROPIC_API_KEY",
        "needs_key": True,
        "note": "Anthropic Claude OpenAI-compatible /v1 API with extended thinking.",
        "default_headers": {"anthropic-version": "2023-06-01"},
    },
    "deepseek": {
        "label": "DeepSeek",
        "kind": "openai_compatible",
        "default_base_url": "https://api.deepseek.com/v1",
        "default_model": "deepseek-chat",
        "key_env": "DEEPSEEK_API_KEY",
        "needs_key": True,
        "note": "DeepSeek platform API (deepseek-chat / deepseek-reasoner).",
    },
    "xai": {
        "label": "xAI Grok",
        "kind": "openai_compatible",
        "default_base_url": "https://api.x.ai/v1",
        "default_model": "grok-3-mini",
        "key_env": "XAI_API_KEY",
        "needs_key": True,
        "note": "xAI Grok OpenAI-compatible API.",
    },
    "openrouter": {
        "label": "OpenRouter",
        "kind": "openai_compatible",
        "default_base_url": "https://openrouter.ai/api/v1",
        "default_model": "anthropic/claude-sonnet-4.5",
        "key_env": "OPENROUTER_API_KEY",
        "needs_key": True,
        "note": "OpenRouter multi-provider gateway (100+ models with auto-routing).",
    },
    "custom": {
        "label": "Custom (OpenAI-compatible)",
        "kind": "openai_compatible",
        "default_base_url": "",
        "default_model": "",
        "key_env": "",
        "needs_key": False,
        "note": "Any /v1/chat/completions endpoint.",
    },
}

_STATE_FILE = "llm.json"


@dataclass(frozen=True)
class RuntimeSelection:
    """The provider/model a chat turn should use."""

    provider: str
    model: str
    base_url: str = ""
    api_key: str = ""
    extra_headers: dict[str, str] = field(default_factory=dict)

    @property
    def kind(self) -> str:
        """Return the LLMClient provider name for this selection."""
        spec = PROVIDERS.get(self.provider)
        if spec is None:
            return "openai_compatible"
        return str(spec["kind"])

    def as_public(self) -> dict[str, Any]:
        """Return the selection without the secret, for the UI."""
        return {
            "provider": self.provider,
            "model": self.model,
            "base_url": self.base_url,
            "has_key": bool(self.api_key),
        }


#: Set for the duration of one request by the chat endpoint.
_override: ContextVar[RuntimeSelection | None] = ContextVar(
    "runtime_llm_override", default=None
)


# ── persistence ─────────────────────────────────────────────────────────────


def _state_path(settings: Settings) -> Path:
    base = Path(os.path.expanduser(settings.runtime_dir or "~/.config/spotify-ai"))
    return base / _STATE_FILE


def _read_state(settings: Settings) -> dict[str, Any]:
    path = _state_path(settings)
    try:
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        log.warning("runtime LLM state unreadable (%s); ignoring it", exc)
        return {}
    return data if isinstance(data, dict) else {}


def _write_state(settings: Settings, state: dict[str, Any]) -> None:
    path = _state_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    # `os.open` with 0600 is what keeps a key off other accounts' eyes.
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle, indent=2, sort_keys=True)
    finally:
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _key_for(settings: Settings, provider: str) -> str:
    """The stored/env key for *provider*, following a spec's ``key_alias``.

    ``hermes`` reuses the OpenCode Go key and ``agy`` the LiteLLM key, so a
    rail added to the header does not require a second secret.
    """
    spec = PROVIDERS.get(provider, {})
    stored = _stored_key(settings, provider)
    if stored:
        return stored
    env_key = _env_key(spec)
    if env_key:
        return env_key
    alias = str(spec.get("key_alias") or "")
    if alias and alias in PROVIDERS:
        alias_spec = PROVIDERS[alias]
        return _stored_key(settings, alias) or _env_key(alias_spec)
    return ""


def _stored_key(settings: Settings, provider: str) -> str:
    keys = _read_state(settings).get("keys")
    if not isinstance(keys, dict):
        return ""
    value = keys.get(provider)
    if not isinstance(value, str):
        return ""
    return value


def _env_key(spec: dict[str, Any]) -> str:
    """The provider's key from the environment, trying its documented aliases.

    ``key_env`` is the name we document; deployments in the wild export the same
    secret under a shorter alias (``NINEROUTER_KEY`` for ``NINEROUTER_API_KEY``).
    Reading the aliases is what keeps a rail from looking key-less when it is
    in fact configured.
    """
    names = [str(spec.get("key_env") or "")]
    names.extend(str(name) for name in spec.get("key_env_aliases") or ())
    for name in names:
        if not name:
            continue
        value = os.environ.get(name, "")
        if value:
            return value
    return ""


# ── public API ──────────────────────────────────────────────────────────────


def list_providers(settings: Settings) -> list[dict[str, Any]]:
    """Return the registry plus which providers already have a key."""
    state = _read_state(settings)
    keys = state.get("keys") if isinstance(state.get("keys"), dict) else {}
    rows: list[dict[str, Any]] = []
    for name, spec in PROVIDERS.items():
        rows.append(
            {
                "provider": name,
                "label": spec["label"],
                "kind": spec["kind"],
                "default_base_url": spec["default_base_url"],
                "default_model": spec["default_model"],
                "needs_key": spec["needs_key"],
                "note": spec["note"],
                "has_key": bool(keys.get(name) or _key_for(settings, name)),
            }
        )
    return rows


def get_selection(settings: Settings) -> RuntimeSelection | None:
    """Return the persisted selection resolved with its key, or ``None``."""
    state = _read_state(settings)
    raw = state.get("selection")
    if not isinstance(raw, dict):
        return None
    provider = str(raw.get("provider") or "")
    model = str(raw.get("model") or "")
    if not provider or provider not in PROVIDERS or not model:
        return None
    spec = PROVIDERS[provider]
    base_url = str(raw.get("base_url") or spec["default_base_url"])
    api_key = _key_for(settings, provider)
    return RuntimeSelection(
        provider=provider,
        model=model,
        base_url=base_url,
        api_key=api_key,
        extra_headers=dict(spec.get("default_headers") or {}),
    )


def provider_key(settings: Settings, provider: str) -> str:
    """The stored or environment key for *provider*, or ``""``.

    This is the only public read of a key: it exists so a connectivity probe can
    authenticate.  Callers must never serialise the return value.
    """
    spec = PROVIDERS.get(provider)
    if spec is None:
        return ""
    return _key_for(settings, provider)


def set_selection(
    settings: Settings,
    *,
    provider: str,
    model: str,
    base_url: str = "",
    api_key: str | None = None,
) -> RuntimeSelection:
    """Persist a provider/model choice, optionally storing its key.

    Args:
        settings: Application settings (locates the state file).
        provider: Registry key, e.g. ``"opencode_go"``.
        model: Model id to request from the provider.
        base_url: Override endpoint; empty uses the registry default.
        api_key: When given (and non-empty), replaces the stored key for this
            provider.  ``None`` leaves the existing key untouched.

    Raises:
        ValueError: Unknown provider or empty model.
    """
    if provider not in PROVIDERS:
        raise ValueError(f"Unknown provider: {provider!r}")
    model = model.strip()
    if not model:
        raise ValueError("A model id is required")
    state = _read_state(settings)
    base_url = base_url.strip() or PROVIDERS[provider]["default_base_url"]
    state["selection"] = {
        "provider": provider,
        "model": model,
        "base_url": base_url,
    }
    if api_key:
        keys = state.get("keys")
        if not isinstance(keys, dict):
            keys = {}
        keys[provider] = api_key
        state["keys"] = keys
    _write_state(settings, state)
    chosen = get_selection(settings)
    assert chosen is not None  # just written
    return chosen


def clear_key(settings: Settings, provider: str) -> None:
    """Remove a stored API key for *provider* (no-op when absent)."""
    state = _read_state(settings)
    keys = state.get("keys")
    if isinstance(keys, dict) and keys.pop(provider, None) is not None:
        state["keys"] = keys
        _write_state(settings, state)


def clear_selection(settings: Settings) -> None:
    """Drop the persisted selection so the environment rail applies again."""
    state = _read_state(settings)
    state.pop("selection", None)
    _write_state(settings, state)


# ── per-request override ────────────────────────────────────────────────────


def current_selection(settings: Settings) -> RuntimeSelection | None:
    """Return the override for this request, else the persisted selection."""
    override = _override.get()
    if override is not None:
        return override
    return get_selection(settings)


#: v0.2 · per-request generation controls (temperature / max tokens / effort /
#: persona).  Like the model override these live in a ContextVar so one turn's
#: popover settings never race another request.
_GENERATION_OPTIONS: ContextVar[dict[str, Any] | None] = ContextVar(
    "spotify_generation_options", default=None
)

PERSONA_PROMPTS: dict[str, str] = {
    "analyst": "You are a precise music data analyst. Lead with numbers, cite the window you counted over, and keep the answer tight.",
    "critic": "You are a sharp music critic. Write with taste and specificity, but stay grounded in the listening data you were given.",
    "curator": "You are a playlist curator. Focus on sequencing, mood, and practical listening suggestions grounded in the data.",
    "sql": "You are a SQL-minded analyst. Prefer exact counts over prose and show the query's shape when asked.",
}

_EFFORT_PROMPTS: dict[str, str] = {
    "fast": "Answer as concisely as accuracy allows.",
    "balanced": "",
    "deep": "Think through the evidence carefully before answering; check edge cases and explain the reasoning briefly.",
}


def generation_from_request(
    *,
    temperature: float | None = None,
    max_tokens: int | None = None,
    reasoning_effort: str = "",
    persona: str = "",
) -> dict[str, Any] | None:
    """Build the ContextVar payload from a chat request's generation controls."""
    effort = (reasoning_effort or "").strip().lower()
    if effort not in _EFFORT_PROMPTS:
        effort = "balanced"
    persona_key = (persona or "").strip().lower()
    persona_prompt = PERSONA_PROMPTS.get(persona_key, "")
    effort_prompt = _EFFORT_PROMPTS.get(effort, "")
    extra = "\n".join(part for part in (persona_prompt, effort_prompt) if part) or None
    if temperature is None and max_tokens is None and extra is None:
        return None
    return {
        "temperature": temperature,
        "max_tokens": max_tokens,
        "reasoning_effort": effort,
        "persona": persona_key,
        "persona_prompt": extra,
    }


def set_generation_options(options: dict[str, Any] | None) -> Token:
    """Install per-request generation options; restore with :func:`reset_generation_options`."""
    return _GENERATION_OPTIONS.set(options)


def reset_generation_options(token: Token) -> None:
    """Undo the matching :func:`set_generation_options`."""
    _GENERATION_OPTIONS.reset(token)


def get_generation_options() -> dict[str, Any] | None:
    """Return the active turn's generation options, if any."""
    return _GENERATION_OPTIONS.get()


def set_override(selection: RuntimeSelection | None) -> Token:
    """Install a per-request selection; restore with :func:`reset_override`."""
    return _override.set(selection)


def reset_override(token: Token) -> None:
    """Undo the matching :func:`set_override`."""
    _override.reset(token)


def selection_from_request(
    settings: Settings,
    *,
    provider: str | None,
    model: str | None,
    base_url: str | None = None,
) -> RuntimeSelection | None:
    """Build an override from a chat request, or ``None`` when unspecified.

    The key always comes from the store (or env), never from the request body:
    a browser should not be handing secrets to every turn.
    """
    if not provider and not model:
        return None
    persisted = get_selection(settings)
    provider = provider or (persisted.provider if persisted else "")
    model = model or (persisted.model if persisted else "")
    if not provider or provider not in PROVIDERS or not model:
        return None
    spec = PROVIDERS[provider]
    return RuntimeSelection(
        provider=provider,
        model=model,
        base_url=base_url or spec["default_base_url"],
        api_key=_key_for(settings, provider),
        extra_headers=dict(spec.get("default_headers") or {}),
    )


# ── config translation ──────────────────────────────────────────────────────


def apply_to_config(
    selection: RuntimeSelection, config: dict[str, Any], settings: Settings
) -> dict[str, Any]:
    """Overlay a selection onto an ``LLMClient`` rail config.

    The fallback rail is deliberately left alone: it is the safety net for a
    provider outage, and rewriting it would point both rails at the same place.
    """
    merged = dict(config)
    if selection.kind == "google_genai":
        merged.update(
            {
                "provider": "google_genai",
                "project_id": settings.gcp_vertexai_project_id,
                "location": settings.gcp_genai_location
                or settings.gcp_vertexai_location,
                "model_id": selection.model,
                "model": selection.model,
                "label": selection.provider,
            }
        )
        return merged
    if selection.kind == "google_vertexai":
        merged.update(
            {
                "provider": "google_vertexai",
                "project_id": settings.gcp_vertexai_project_id,
                "location": settings.gcp_vertexai_location,
                "model_id": selection.model,
                "model": selection.model,
                "label": selection.provider,
            }
        )
        return merged
    if selection.kind == "agy":
        merged.update(
            {
                "provider": "agy",
                "model": selection.model,
                "model_id": selection.model,
                "label": selection.provider,
            }
        )
        return merged
    merged.update(
        {
            "provider": "openai_compatible",
            "base_url": selection.base_url,
            "endpoint": f"{selection.base_url.rstrip('/')}/chat/completions",
            "api_key": selection.api_key,
            "model": selection.model,
            "model_id": selection.model,
            "label": selection.provider,
            "extra_headers": {
                **dict(config.get("extra_headers") or {}),
                **dict(selection.extra_headers),
            },
        }
    )
    return merged


def config_signature(selection: RuntimeSelection | None) -> str:
    """Return a stable identity for a selection, for client-cache invalidation."""
    if selection is None:
        return ""
    return "|".join(
        (selection.provider, selection.kind, selection.model, selection.base_url)
    )
