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

Selection order (the policy ``get_selection`` implements):

1. **environment selection alias** — an explicit deployment override in
   ``SPOTIFY_LLM_PROVIDER`` / ``SPOTIFY_LLM_MODEL`` (aliases:
   ``RUNTIME_LLM_PROVIDER`` / ``RUNTIME_LLM_MODEL``).  It wins over everything
   so an operator can pin a rail without touching the state file; unknown
   provider names are ignored.
2. **persisted selection** — the owner's choice in ``llm.json`` (what the
   Settings → Model picker writes).
3. **smart default** — when nothing above is set and the OpenCode Go rail has
   a key (``OPENCODE_GO_API_KEY`` or an alias such as ``OPENCODE_API_KEY``,
   or a stored key), the chat defaults to **opencode_go /
   deepseek-v4.1-flash** with the ``x-opencode-session`` header.  This makes
   OpenCode Go the always-primary default rail for a fresh deployment.
4. Otherwise ``get_selection`` returns ``None`` and ``LLMClient`` falls back
   to the deployment's environment rail (``LLM_PROVIDER`` / ``LLM_ENDPOINT``),
   exactly as it did before runtime selection existed.
"""

import json
import logging
import os
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from spotify_ai.ai.chat_preferences import preference_prompt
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
        "note": "OpenCode Go router (DeepSeek V4.1, GLM 5.3, MiMo, Kimi, Qwen).",
        # The OpenCode Go console requires a session header on every chat call
        # (MissingSessionID otherwise); the agent uses the same header.
        "default_headers": {"x-opencode-session": "spotify-ai-chat"},
    },
    "opencode": {
        "label": "OpenCode Zen",
        "kind": "openai_compatible",
        "default_base_url": "https://opencode.ai/zen/v1",
        "default_model": "deepseek-v4.1-flash-free",
        "key_env": "OPENCODE_API_KEY",
        "key_env_aliases": ("OPENCODE_ZEN_API_KEY", "OPENCODE_GO_API_KEY"),
        "needs_key": True,
        "note": "OpenCode Zen / Console curated models.",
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
        # Verified live 2026-12-18 (the previous claude-sonnet-4.5 default was
        # retired/not served for this key); this small Flash model is our
        # cheapest working default and a good cleaner/background tier.
        "default_model": "google/gemini-2.5-flash-lite",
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

#: The rail the chat surface defaults to when no selection is persisted:
#: OpenCode Go's DeepSeek V4.1 Flash (see :func:`default_selection`).
DEFAULT_PROVIDER = "opencode_go"
DEFAULT_MODEL = "deepseek-v4.1-flash"

#: Environment selection aliases, checked before the persisted selection.
_ENV_PROVIDER_NAMES: tuple[str, ...] = (
    "SPOTIFY_LLM_PROVIDER",
    "RUNTIME_LLM_PROVIDER",
)
_ENV_MODEL_NAMES: tuple[str, ...] = (
    "SPOTIFY_LLM_MODEL",
    "RUNTIME_LLM_MODEL",
)
_ENV_BASE_URL_NAMES: dict[str, tuple[str, ...]] = {
    "litellm": ("LITELLM_BASE_URL", "LITELLM_URL"),
    "opencode_go": ("OPENCODE_GO_BASE_URL",),
    "9router": ("NINEROUTER_URL",),
    "deepseek": ("DEEPSEEK_BASE_URL",),
    "hermes": ("HERMES_URL", "HERMES_BASE_URL"),
    "openrouter": ("OPENROUTER_BASE_URL",),
}


def _resolved_base_url(provider: str, explicit: str = "") -> str:
    """Return *explicit*, else the provider's env base URL override, else its registry default."""
    cleaned = explicit.strip().rstrip("/")
    if cleaned:
        return cleaned
    env_override = _first_env(_ENV_BASE_URL_NAMES.get(provider, ())).rstrip("/")
    if env_override:
        return env_override
    spec = PROVIDERS.get(provider) or {}
    return str(spec.get("default_base_url") or "")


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


def _first_env(names: tuple[str, ...]) -> str:
    """Return the first non-empty environment value among *names*."""
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return ""


def _build_selection(
    settings: Settings, provider: str, model: str, base_url: str = ""
) -> RuntimeSelection:
    """Assemble a :class:`RuntimeSelection` for a registry provider."""
    spec = PROVIDERS[provider]
    return RuntimeSelection(
        provider=provider,
        model=model,
        base_url=_resolved_base_url(provider, base_url),
        api_key=_key_for(settings, provider),
        extra_headers=dict(spec.get("default_headers") or {}),
    )


def env_alias_selection(settings: Settings) -> RuntimeSelection | None:
    """The deployment's explicit env selection (``SPOTIFY_LLM_PROVIDER`` etc.).

    Highest precedence in :func:`get_selection`: an operator can pin a rail
    without editing ``llm.json``.  An unknown provider name or an empty model
    (when the rail has no registry default) is ignored so a typo cannot brick
    the chat surface.
    """
    provider = _first_env(_ENV_PROVIDER_NAMES)
    if not provider or provider not in PROVIDERS:
        return None
    spec = PROVIDERS[provider]
    model = _first_env(_ENV_MODEL_NAMES) or str(spec.get("default_model") or "")
    if not model:
        return None
    return _build_selection(settings, provider, model)


def default_selection(settings: Settings) -> RuntimeSelection | None:
    """The smart default rail: OpenCode Go / DeepSeek V4.1 Flash.

    Applies only when the OpenCode Go rail actually has a credential — the
    documented ``OPENCODE_GO_API_KEY``, an alias such as ``OPENCODE_API_KEY``
    (see the registry's ``key_env_aliases``), or a key stored in ``llm.json``.
    With no key there is no default and the deployment's environment rail
    applies again.
    """
    spec = PROVIDERS[DEFAULT_PROVIDER]
    if not _env_key(spec) and not _stored_key(settings, DEFAULT_PROVIDER):
        return None
    return _build_selection(settings, DEFAULT_PROVIDER, DEFAULT_MODEL)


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
    """Return the active selection, in the documented precedence order.

    1. environment selection alias (``env_alias_selection``),
    2. the persisted ``llm.json`` selection,
    3. the smart default (``default_selection``: OpenCode Go / DeepSeek V4.1
       Flash when that rail has a key),
    4. ``None`` — ``LLMClient`` falls back to the deployment env rail.
    """
    from_env = env_alias_selection(settings)
    if from_env is not None:
        return from_env

    state = _read_state(settings)
    raw = state.get("selection")
    if isinstance(raw, dict):
        provider = str(raw.get("provider") or "")
        model = str(raw.get("model") or "")
        if provider and provider in PROVIDERS and model:
            return _build_selection(
                settings,
                provider,
                model,
                base_url=str(raw.get("base_url") or ""),
            )
    return default_selection(settings)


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
    base_url = _resolved_base_url(provider, base_url)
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
    "max": "Use maximum reasoning depth: compare several alternatives, verify every factual claim, and surface the strongest evidence before answering.",
}


def generation_from_request(
    *,
    temperature: float | None = None,
    max_tokens: int | None = None,
    reasoning_effort: str = "",
    persona: str = "",
    preferences: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Build the ContextVar payload from a chat request's generation controls."""
    effort = (reasoning_effort or "").strip().lower()
    if effort not in _EFFORT_PROMPTS:
        effort = "balanced"
    persona_key = (persona or "").strip().lower()
    persona_prompt = PERSONA_PROMPTS.get(persona_key, "")
    effort_prompt = _EFFORT_PROMPTS.get(effort, "")
    pref_prompt = (
        preference_prompt(preferences) if isinstance(preferences, dict) else ""
    )
    extra = (
        "\n".join(part for part in (persona_prompt, effort_prompt, pref_prompt) if part)
        or None
    )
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
        base_url=_resolved_base_url(provider, base_url or ""),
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
