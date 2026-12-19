#!/usr/bin/env python3
"""Agentic Multi-Agent Dynamic Workflow Runner (DeepSeek v4.1 Flash).

Orchestrates a 5-phase concurrent multi-agent pipeline over any OpenAI-compatible
DeepSeek endpoint (GitHub Actions OpenCode Go proxy at http://127.0.0.1:4141/v1
or local VS Code Copilot Model Bridge at http://127.0.0.1:4097/opencode/v1):

  1. Planner Agent      — inspects diff / objective / repo context and chooses
                          how to fan out across specialist agents (unique IDs).
  2. Specialist Swarm   — runs specialist agents concurrently via ThreadPoolExecutor
                          with bounded, secret-safe file context and retries/fallback.
  3. Peer Dialogue      — agents read each other's findings & questions on a shared
                          message bus, challenge contradictions, answer peer questions,
                          and refine findings across domains.
  4. Adversarial Critic — cross-checks every candidate finding + peer dialogue against
                          the real diff/files and marks verification status honestly.
  5. Auto-Solve & Synth — in `auto-solve` mode, runs an iterative Coder <-> Reviewer
                          <-> Test-Runner feedback loop (plan-only or `--apply`), then
                          synthesizes an actionable Markdown + JSON report.

Zero third-party runtime dependencies (stdlib only), compatible with Python 3.12+.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
import fnmatch
import json
import os
import pathlib
import re
import subprocess
import sys
import time
from typing import Any
import urllib.error
import urllib.request
import uuid

DEFAULT_MODEL = "deepseek-v4.1-flash"
DEFAULT_CLEANER_MODEL = "glm-5.3-flash"
DEFAULT_BASE_URL = "http://127.0.0.1:4141/v1"
DEFAULT_TIMEOUT_SECONDS = 120
DEFAULT_MAX_PARALLEL = 4
DEFAULT_MAX_AGENTS = 4
DEFAULT_PLANNER_MAX_TOKENS = 4096
DEFAULT_SPECIALIST_MAX_TOKENS = 6144
DEFAULT_DIALOGUE_MAX_TOKENS = 4096
DEFAULT_VERIFIER_MAX_TOKENS = 6144
DEFAULT_SYNTH_MAX_TOKENS = 4096
DEFAULT_CODER_MAX_TOKENS = 6144
MAX_RETRY_TOKENS = 8192
MAX_DIFF_CHARS = 22000
MAX_CONTEXT_CHARS = 20000

SAFE_GIT_REF_RE = re.compile(r"^[A-Za-z0-9._/~^@{}-]+$")
_RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({408, 429, 500, 502, 503, 504})

SENSITIVE_NAME_PATTERNS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*secret*",
    "*token*",
    "*credential*",
    "*.db",
    "*.sqlite*",
    "id_rsa*",
    "id_ed25519*",
)
SAFE_EXEMPT_NAMES: frozenset[str] = frozenset({".env.example"})


@dataclass
class AgentSpec:
    """One specialist worker lane scheduled by the Planner."""

    id: str
    role: str
    focus: str
    model: str
    paths: list[str] = field(default_factory=list)


@dataclass
class AgentRunResult:
    """Execution record for a single agent call."""

    agent_id: str
    role: str
    model: str
    status: str
    elapsed_ms: float
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    raw_text: str = ""
    parsed: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    attempts: int = 1
    fallback_used: bool = False


@dataclass
class SwarmMessage:
    """One inter-agent message exchanged on the shared swarm message bus."""

    phase: str
    from_agent: str
    to_agent: str
    stance: str
    message: str


def is_sensitive_path(path: pathlib.Path) -> bool:
    """Return True if a path looks like a secret, credential, or binary store."""
    name = path.name.lower()
    if name in SAFE_EXEMPT_NAMES:
        return False
    for part in path.parts:
        if part.lower() in {".git", ".venv", "__pycache__", "node_modules"}:
            return True
    return any(fnmatch.fnmatch(name, pat) for pat in SENSITIVE_NAME_PATTERNS)


def validate_git_ref(ref: str) -> str:
    """Validate a git ref string to prevent option injection."""
    cleaned = ref.strip()
    if not cleaned:
        return ""
    if cleaned.startswith("-") or not SAFE_GIT_REF_RE.match(cleaned):
        raise ValueError(f"Unsafe git ref: {ref!r}")
    return cleaned


def run_git(repo_root: pathlib.Path, args: list[str]) -> tuple[int, str]:
    """Run a read-only git command inside repo_root and return (rc, stdout)."""
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode, proc.stdout


def collect_safe_files(
    repo_root: pathlib.Path,
    path_patterns: list[str],
    max_chars: int = MAX_CONTEXT_CHARS,
) -> tuple[str, list[str]]:
    """Collect bounded, secret-safe file excerpts matching path_patterns."""
    root_resolved = repo_root.resolve()
    resolved_files: list[pathlib.Path] = []
    seen: set[pathlib.Path] = set()

    for pattern in path_patterns:
        candidate = repo_root / pattern
        if candidate.is_file():
            matches = [candidate]
        else:
            matches = sorted(repo_root.glob(pattern))
        for match in matches:
            if not match.is_file():
                continue
            resolved = match.resolve()
            if not resolved.is_relative_to(root_resolved):
                continue
            rel = resolved.relative_to(root_resolved)
            if is_sensitive_path(rel) or resolved in seen:
                continue
            seen.add(resolved)
            resolved_files.append(resolved)

    chunks: list[str] = []
    included: list[str] = []
    remaining = max_chars
    per_file_cap = max(1400, max_chars // max(len(resolved_files), 1))

    for file_path in resolved_files:
        if remaining <= 200:
            break
        rel_str = file_path.relative_to(root_resolved).as_posix()
        try:
            text = file_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        budget = min(per_file_cap, remaining - 80)
        excerpt = text[:budget]
        if len(text) > budget:
            excerpt = f"{excerpt}\n... [truncated {len(text) - budget} chars]"
        block = f"### File: `{rel_str}`\n```\n{excerpt}\n```"
        chunks.append(block)
        included.append(rel_str)
        remaining -= len(block) + 2

    return "\n\n".join(chunks), included


def collect_pr_diff_context(
    repo_root: pathlib.Path,
    base_ref: str,
    max_diff_chars: int = MAX_DIFF_CHARS,
) -> dict[str, Any]:
    """Gather changed files, diff stat, and bounded unified diff safely."""
    safe_base = validate_git_ref(base_ref) if base_ref.strip() else ""
    if not safe_base:
        rc, origin_head = run_git(
            repo_root, ["rev-parse", "--verify", "--quiet", "origin/master"]
        )
        if rc == 0 and origin_head.strip():
            rc_mb, mb = run_git(repo_root, ["merge-base", "HEAD", origin_head.strip()])
            safe_base = mb.strip() if rc_mb == 0 and mb.strip() else "HEAD~1"
        else:
            safe_base = "HEAD~1"

    rc_names, names_out = run_git(repo_root, ["diff", "--name-only", safe_base])
    tracked = [
        line.strip()
        for line in names_out.splitlines()
        if line.strip() and not is_sensitive_path(pathlib.Path(line.strip()))
    ]
    if rc_names != 0:
        tracked = []

    _, untracked_out = run_git(
        repo_root, ["ls-files", "--others", "--exclude-standard"]
    )
    untracked = [
        line.strip()
        for line in untracked_out.splitlines()
        if line.strip() and not is_sensitive_path(pathlib.Path(line.strip()))
    ]
    changed_files = list(dict.fromkeys([*tracked, *untracked]))

    _, diff_stat = run_git(repo_root, ["diff", "--stat", safe_base])
    diff_args = ["diff", "--unified=3", safe_base]
    if tracked:
        diff_args.extend(["--", *tracked[:40]])
    _, diff_raw = run_git(repo_root, diff_args)
    if len(diff_raw) > max_diff_chars:
        diff_text = (
            f"{diff_raw[:max_diff_chars]}\n"
            f"... [diff truncated: {len(diff_raw) - max_diff_chars} chars omitted]"
        )
    else:
        diff_text = diff_raw

    return {
        "base": safe_base,
        "changed_files": changed_files,
        "diff_stat": diff_stat.strip(),
        "diff_text": diff_text.strip(),
    }


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """Extract the first JSON object from model text (handles fenced blocks)."""
    text = raw_text.strip()
    if not text:
        return {}
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    candidates = [fenced.group(1)] if fenced else []
    candidates.append(text)
    first_brace = text.find("{")
    last_brace = text.rfind("}")
    if first_brace != -1 and last_brace > first_brace:
        candidates.append(text[first_brace : last_brace + 1])

    for candidate in candidates:
        try:
            loaded = json.loads(candidate)
            if isinstance(loaded, dict):
                return loaded
        except ValueError:
            continue
    return {}


def invoke_chat_completion(
    base_url: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    *,
    api_key: str = "",
    max_tokens: int = DEFAULT_SPECIALIST_MAX_TOKENS,
    temperature: float = 0.2,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    extra_headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    """POST a chat completion request to an OpenAI-compatible endpoint."""
    endpoint = f"{base_url.rstrip('/')}/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "spotify-ai-dynamic-agent/2.0",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if extra_headers:
        headers.update(extra_headers)
    payload = {
        "model": model,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw)
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(
            f"Model endpoint HTTP {exc.code} from {endpoint}: {err_body}"
        ) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(
            f"Failed to reach model endpoint {endpoint}: {exc.reason}"
        ) from exc


def extract_response_text(response: dict[str, Any]) -> str:
    """Extract assistant content (or reasoning_content fallback) from response."""
    choices = response.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ValueError("Response contained no choices")
    choice = choices[0] or {}
    message = choice.get("message") or {}
    content = message.get("content")
    if isinstance(content, str) and content.strip():
        return content.strip()
    reasoning = message.get("reasoning_content")
    if isinstance(reasoning, str) and reasoning.strip():
        # If reasoning hit max_tokens with zero final content, fail so caller can retry
        # with a higher token budget instead of feeding truncated thought text as JSON.
        if choice.get("finish_reason") == "length":
            raise ValueError(
                "Reasoning exhausted max_tokens before emitting assistant content"
            )
        return reasoning.strip()
    raise ValueError("Response assistant message content was empty")


_CODE_ACTION_WORDS: frozenset[str] = frozenset(
    {"code", "fix", "repair", "solve", "implement", "patch", "build", "autofix"}
)


def parse_github_command(comment_body: str) -> dict[str, str]:
    """Parse a GitHub PR/Issue comment into {trigger, job, mode, objective}.

    Supports natural mentions (@deepseek, @deepseek-v4, @replica) and slash
    commands (/autoagent, /auoagent, /auoagemt, /automated, /auto, /autosolve,
    /swarm, /dynamic-workflow, /debate, /triage-ci).
    """
    body = (comment_body or "").strip()
    if not body:
        return {"trigger": "", "job": "none", "mode": "pr-review", "objective": ""}

    # 1. Explicit autonomous coding commands (including common typo aliases)
    m_auto = re.search(
        r"(?i)(?:@copilot\s+)?(?P<cmd>/autoagent|/auoagent|/auoagemt|/auto-agent|/autosolve)(?![-\w])\s*(?P<rest>.*)",
        body,
        re.S,
    )
    if m_auto:
        cmd = m_auto.group("cmd").lower()
        rest = m_auto.group("rest").strip()
        return {
            "trigger": cmd,
            "job": "autonomous-code",
            "mode": "auto-solve",
            "objective": rest
            or "Autonomously diagnose, fix, and verify the issue or pull request.",
        }

    # 2. /automated or /auto (or @copilot /auto)
    m_automated = re.search(
        r"(?i)(?:@copilot\s+)?(?P<cmd>/automated|/auto)(?![-\w])\s*(?P<rest>.*)",
        body,
        re.S,
    )
    if m_automated:
        cmd = m_automated.group("cmd").lower()
        rest = m_automated.group("rest").strip()
        first_word = (rest.split()[0].lower() if rest else "").strip(".,:;!?")
        if first_word in {"review", "pr-review"}:
            return {
                "trigger": cmd,
                "job": "multi-agent-workflow",
                "mode": "pr-review",
                "objective": " ".join(rest.split()[1:]).strip(),
            }
        if first_word in {"audit", "repo-audit", "health"}:
            return {
                "trigger": cmd,
                "job": "multi-agent-workflow",
                "mode": "repo-audit",
                "objective": " ".join(rest.split()[1:]).strip(),
            }
        return {
            "trigger": cmd,
            "job": "autonomous-code",
            "mode": "auto-solve",
            "objective": rest
            or "Run automated triage, repair any issues or failing checks, and verify.",
        }

    # 3. Direct @deepseek / @deepseek-v4 / @replica mention (disjoint from @deepseek-cr)
    m_mention = re.search(
        r"(?i)(?P<cmd>@deepseek-v4|@deepseek|@replica)(?![-\w])[:,]?\s*(?P<rest>.*)",
        body,
        re.S,
    )
    if m_mention:
        cmd = m_mention.group("cmd").lower()
        rest = m_mention.group("rest").strip()
        first_word = (rest.split()[0].lower() if rest else "").strip(".,:;!?")
        if first_word in _CODE_ACTION_WORDS:
            return {
                "trigger": cmd,
                "job": "autonomous-code",
                "mode": "auto-solve",
                "objective": rest,
            }
        if first_word in {"review", "pr-review"}:
            return {
                "trigger": cmd,
                "job": "multi-agent-workflow",
                "mode": "pr-review",
                "objective": " ".join(rest.split()[1:]).strip(),
            }
        if first_word in {"debate", "consensus", "audit"}:
            mapped = "repo-audit" if first_word == "audit" else first_word
            return {
                "trigger": cmd,
                "job": "multi-agent-workflow",
                "mode": mapped,
                "objective": " ".join(rest.split()[1:]).strip(),
            }
        return {
            "trigger": cmd,
            "job": "multi-agent-workflow",
            "mode": "ask",
            "objective": rest
            or "Summarize the current pull request or issue and recommend next steps.",
        }

    # 4. /debate & /triage-ci
    m_debate = re.search(r"(?i)/debate(?![-\w])\s*(.*)", body, re.S)
    if m_debate:
        return {
            "trigger": "/debate",
            "job": "multi-agent-workflow",
            "mode": "debate",
            "objective": m_debate.group(1).strip(),
        }

    m_triage = re.search(r"(?i)/triage-ci(?![-\w])\s*(.*)", body, re.S)
    if m_triage:
        extra = m_triage.group(1).strip()
        return {
            "trigger": "/triage-ci",
            "job": "multi-agent-workflow",
            "mode": "multi-agent-task",
            "objective": extra
            or "Diagnose failing CI checks, identify root causes, and propose minimal fixes.",
        }

    # 5. /dynamic-workflow, @dynamic-workflow, /swarm
    m_cmd = re.search(
        r"(?i)(?P<cmd>/dynamic-workflow|@dynamic-workflow|/swarm)(?![-\w])\s*(?P<rest>.*)",
        body,
        re.S,
    )
    if m_cmd:
        cmd = m_cmd.group("cmd").lower()
        rest_full = (m_cmd.group("rest") or "").strip()
        parts = rest_full.split(None, 1)
        token = parts[0].lower().strip(".,:;!?") if parts else ""
        rest = parts[1].strip() if len(parts) > 1 else ""
        if token in _CODE_ACTION_WORDS:
            return {
                "trigger": f"{cmd} {token}",
                "job": "autonomous-code",
                "mode": "auto-solve",
                "objective": rest or f"Autonomous {token} requested via {cmd}.",
            }
        mode_map = {
            "review": "pr-review",
            "pr-review": "pr-review",
            "task": "multi-agent-task",
            "multi-agent-task": "multi-agent-task",
            "consensus": "consensus",
            "debate": "debate",
            "audit": "repo-audit",
            "repo-audit": "repo-audit",
            "ask": "ask",
        }
        if token in mode_map:
            return {
                "trigger": f"{cmd} {token}",
                "job": "multi-agent-workflow",
                "mode": mode_map[token],
                "objective": rest,
            }
        return {
            "trigger": cmd,
            "job": "multi-agent-workflow",
            "mode": "multi-agent-task" if rest_full else "pr-review",
            "objective": rest_full,
        }

    return {"trigger": "", "job": "none", "mode": "pr-review", "objective": ""}


def query_replica_vps_hub(
    *,
    replica_base_url: str,
    replica_token: str,
    mode: str,
    prompt: str,
    repo: str = "",
    context: str = "",
    model: str = DEFAULT_MODEL,
    timeout_seconds: int = 45,
    fallback_base_urls: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Dispatch a request to the Replica VPS n8n GitHub Agent Hub with dual-VPS failover.

    Tries ``replica_base_url`` first, then any ``fallback_base_urls`` (or
    ``CLOUDY_N8N_BASE_URL`` from env when not already in the candidate list).
    Returns a dict with ``ok: True`` and ``reply``/``replica_host``/``hindsight_status``
    when reachable, or ``ok: False`` + ``error`` so callers can fall back cleanly.
    """
    candidates: list[str] = []
    env_cloudy = os.environ.get("CLOUDY_N8N_BASE_URL", "").strip().rstrip("/")
    for raw in (replica_base_url, *fallback_base_urls, env_cloudy):
        cleaned = raw.strip().rstrip("/")
        if cleaned and cleaned not in candidates:
            candidates.append(cleaned)
    if not candidates or not replica_token.strip():
        return {"ok": False, "error": "Replica VPS Hub not configured"}

    payload = {
        "mode": mode,
        "prompt": prompt,
        "repo": repo or os.environ.get("GITHUB_REPOSITORY", "spotify-ai"),
        "context": context[:6000],
        "model": model,
    }
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-Replica-Token": replica_token.strip(),
        "User-Agent": "spotify-ai-dynamic-agent/2.2",
    }
    errors: list[str] = []
    t0 = time.perf_counter()
    for base in candidates:
        endpoint = (
            base
            if base.endswith("/webhook/github-agent-hub")
            else f"{base}/webhook/github-agent-hub"
        )
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
                raw_body = resp.read().decode("utf-8", errors="replace")
                data = json.loads(raw_body) if raw_body.strip() else {}
                if not isinstance(data, dict):
                    errors.append(f"{endpoint}: non-dict response")
                    continue
                if data.get("ok") is False:
                    errors.append(
                        f"{endpoint}: {data.get('error', 'hub returned ok=false')}"
                    )
                    continue
                data["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
                data.setdefault("hub_endpoint", endpoint)
                return data
        except (
            urllib.error.HTTPError,
            urllib.error.URLError,
            ValueError,
            OSError,
        ) as exc:
            errors.append(f"{endpoint}: {str(exc)[:200]}")

    return {
        "ok": False,
        "error": " | ".join(errors)[:300] or "Replica VPS Hub unreachable",
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def _run_single_agent(
    *,
    agent_id: str,
    role: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    base_url: str,
    api_key: str,
    max_tokens: int,
    timeout_seconds: int,
    fallback_model: str = "",
    expect_json: bool = True,
    max_retries: int = 1,
) -> AgentRunResult:
    """Invoke one agent with retry/backoff, reasoning-budget bump, and optional fallback."""
    started = time.perf_counter()
    models_to_try: list[tuple[str, int, bool]] = []
    current_budget = max_tokens
    for attempt_idx in range(max_retries + 1):
        models_to_try.append((model, current_budget, False))
        current_budget = min(MAX_RETRY_TOKENS, int(current_budget * 1.5))
    if fallback_model and fallback_model != model:
        models_to_try.append((fallback_model, max_tokens, True))

    last_error = ""
    attempts = 0
    for idx, (candidate_model, token_budget, is_fallback) in enumerate(models_to_try):
        attempts += 1
        if idx > 0:
            time.sleep(min(2.0, 0.4 * idx))
        session_tag = f"ses_swarm_{agent_id}_{uuid.uuid4().hex[:8]}"
        try:
            resp = invoke_chat_completion(
                base_url=base_url,
                model=candidate_model,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                api_key=api_key,
                max_tokens=token_budget,
                timeout_seconds=timeout_seconds,
                extra_headers={"x-opencode-session": session_tag},
            )
            raw_text = extract_response_text(resp)
            parsed = extract_json_object(raw_text) if expect_json else {}
            if expect_json and not parsed and idx < len(models_to_try) - 1:
                last_error = "Model returned non-JSON content"
                continue
            usage = resp.get("usage") or {}
            elapsed_ms = round((time.perf_counter() - started) * 1000.0, 1)
            return AgentRunResult(
                agent_id=agent_id,
                role=role,
                model=candidate_model,
                status="ok",
                elapsed_ms=elapsed_ms,
                prompt_tokens=int(usage.get("prompt_tokens") or 0),
                completion_tokens=int(usage.get("completion_tokens") or 0),
                total_tokens=int(usage.get("total_tokens") or 0),
                raw_text=raw_text,
                parsed=parsed,
                attempts=attempts,
                fallback_used=is_fallback,
            )
        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)

    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 1)
    return AgentRunResult(
        agent_id=agent_id,
        role=role,
        model=model,
        status="error",
        elapsed_ms=elapsed_ms,
        error=last_error,
        attempts=attempts,
    )


def deduplicate_agent_specs(specs: list[AgentSpec]) -> list[AgentSpec]:
    """Ensure every AgentSpec has a unique, non-empty slug ID."""
    seen: dict[str, int] = {}
    unique: list[AgentSpec] = []
    for idx, spec in enumerate(specs, start=1):
        base_id = (
            re.sub(r"[^a-z0-9-]+", "-", spec.id.lower()).strip("-") or f"agent-{idx}"
        )
        count = seen.get(base_id, 0) + 1
        seen[base_id] = count
        final_id = base_id if count == 1 else f"{base_id}-{count}"
        unique.append(
            AgentSpec(
                id=final_id,
                role=spec.role,
                focus=spec.focus,
                model=spec.model,
                paths=list(spec.paths),
            )
        )
    return unique


def build_default_specialist_plan(
    mode: str,
    *,
    primary_model: str,
    cleaner_model: str,
    changed_files: list[str],
    extra_paths: list[str],
    max_agents: int,
) -> tuple[str, list[AgentSpec]]:
    """Deterministic fallback specialist plan when planner JSON is unavailable or dry-run."""
    if mode in {"consensus", "debate"}:
        target_paths = extra_paths or changed_files[:8] or ["AGENTS.md", "README.md"]
        specs = [
            AgentSpec(
                id="perspective-architect",
                role="Primary DeepSeek Architect",
                focus="Propose the strongest, cleanest technical design with explicit tradeoffs and evidence.",
                model=primary_model,
                paths=target_paths,
            ),
            AgentSpec(
                id="perspective-challenger",
                role="Adversarial Risk Challenger",
                focus="Challenge assumptions, expose failure modes, security risks, and hidden coupling.",
                model=primary_model,
                paths=target_paths,
            ),
            AgentSpec(
                id="perspective-pragmatist",
                role="Fast Simplicity & Hygiene Reviewer",
                focus="Argue for the simplest minimal implementation, lowest maintenance cost, and cleanest tests.",
                model=cleaner_model,
                paths=target_paths,
            ),
        ]
        return "complex", specs[:max_agents]

    if mode == "repo-audit":
        specs = [
            AgentSpec(
                id="architecture-auditor",
                role="Architecture & Runtime Auditor",
                focus="Audit app entrypoint, runtime LLM rails, and settings boundaries.",
                model=primary_model,
                paths=extra_paths
                or [
                    "src/spotify_ai/api/main.py",
                    "src/spotify_ai/ai/runtime_llm.py",
                    "src/spotify_ai/config/settings.py",
                ],
            ),
            AgentSpec(
                id="ci-workflow-auditor",
                role="CI & Copilot Workflow Auditor",
                focus="Audit GitHub Actions workflows, Copilot agents/prompts, MCP config, and secret isolation.",
                model=primary_model,
                paths=[
                    ".github/workflows/*.yml",
                    ".vscode/mcp.json",
                    ".vscode/settings.json",
                ],
            ),
            AgentSpec(
                id="cleaner-scout",
                role="Low-Cost Mechanical Cleaner",
                focus="Spot dead code, duplicate configs, doc drift, and low-risk tidy-ups.",
                model=cleaner_model,
                paths=["AGENTS.md", "README.md", ".github/deepseek-tasks.yml"],
            ),
        ]
        return "complex", specs[:max_agents]

    if mode in {"multi-agent-task", "auto-solve"}:
        target_paths = extra_paths or changed_files[:12] or ["AGENTS.md", "README.md"]
        specs = [
            AgentSpec(
                id="architect-planner",
                role="System Architect",
                focus="Design minimal modular file-level edits and interfaces for the objective.",
                model=primary_model,
                paths=target_paths,
            ),
            AgentSpec(
                id="security-and-edge-cases",
                role="Security & Edge-Case Analyst",
                focus="Identify security boundaries, failure modes, secret-safety, and regression hazards.",
                model=primary_model,
                paths=target_paths,
            ),
            AgentSpec(
                id="test-and-ci-strategist",
                role="Verification & Test Strategist",
                focus="Define exact unit/integration test cases, mocks, and CI validation commands.",
                model=primary_model,
                paths=target_paths,
            ),
            AgentSpec(
                id="cleaner-scout",
                role="Doc & Hygiene Scout",
                focus="Check naming consistency, documentation updates, and mechanical lint/formatting impacts.",
                model=cleaner_model,
                paths=target_paths,
            ),
        ]
        return "complex", specs[:max_agents]

    # Default: pr-review
    complexity = "complex" if len(changed_files) >= 4 else "simple"
    code_files = [
        f
        for f in changed_files
        if f.endswith((".py", ".ts", ".js", ".html", ".css", ".sql"))
    ]
    workflow_files = [
        f for f in changed_files if f.startswith((".github/", ".vscode/", ".opencode/"))
    ]
    test_files = [f for f in changed_files if f.startswith("tests/")]

    specs = [
        AgentSpec(
            id="correctness-reviewer",
            role="Correctness & Regression Specialist",
            focus="Inspect logic bugs, contract breaks, error handling, edge cases, and Python 3.12/3.14 compatibility.",
            model=primary_model,
            paths=(code_files or changed_files)[:10],
        ),
        AgentSpec(
            id="security-workflow-auditor",
            role="Security & Workflow Specialist",
            focus="Audit GitHub Actions expression injection, secret exposure, permissions, shell quoting, and MCP/proxy loopback isolation.",
            model=primary_model,
            paths=(workflow_files or changed_files)[:10],
        ),
    ]
    if complexity == "complex" and max_agents >= 3:
        specs.append(
            AgentSpec(
                id="tests-ci-verifier",
                role="Test & CI Coverage Specialist",
                focus="Check whether new behavior has adequate tests, whether existing assertions will break, and whether CI gates will pass.",
                model=primary_model,
                paths=(test_files or changed_files)[:10],
            )
        )
    if complexity == "complex" and max_agents >= 4:
        specs.append(
            AgentSpec(
                id="cleaner-hygiene",
                role="Mechanical Hygiene & Doc Scout",
                focus="Check formatting, stale comments, doc drift, and duplicate configuration with zero speculative noise.",
                model=cleaner_model,
                paths=changed_files[:10],
            )
        )
    return complexity, specs[:max_agents]


def discover_repo_files(repo_root: pathlib.Path, limit: int = 45) -> list[str]:
    """Discover key non-sensitive repository files for non-diff workflow modes."""
    patterns = (
        "README.md",
        "AGENTS.md",
        "pyproject.toml",
        ".vscode/*.json",
        ".github/deepseek-tasks.yml",
        ".github/copilot-instructions.md",
        ".github/workflows/*.yml",
        ".github/workflows/*.md",
        ".github/agents/*.agent.md",
        ".github/prompts/*.prompt.md",
        ".opencode/workflows/ai-tools/*.ts",
        "src/*/api/main.py",
        "src/*/ai/runtime_llm.py",
        "src/*/config/settings.py",
    )
    root_resolved = repo_root.resolve()
    found: list[str] = []
    seen: set[str] = set()
    for pat in patterns:
        candidate = repo_root / pat
        matches = [candidate] if candidate.is_file() else sorted(repo_root.glob(pat))
        for match in matches:
            if not match.is_file():
                continue
            resolved = match.resolve()
            if not resolved.is_relative_to(root_resolved):
                continue
            rel = resolved.relative_to(root_resolved)
            if is_sensitive_path(rel):
                continue
            rel_str = rel.as_posix()
            if rel_str not in seen:
                seen.add(rel_str)
                found.append(rel_str)
            if len(found) >= limit:
                return found
    return found


def plan_with_agent(
    *,
    mode: str,
    objective: str,
    diff_info: dict[str, Any],
    repo_root: pathlib.Path,
    primary_model: str,
    cleaner_model: str,
    base_url: str,
    api_key: str,
    max_agents: int,
    extra_paths: list[str],
    timeout_seconds: int,
) -> tuple[str, list[AgentSpec], AgentRunResult]:
    """Use DeepSeek v4.1 Planner Agent to dynamically decompose the work."""
    candidate_files = (
        diff_info.get("changed_files") or extra_paths or discover_repo_files(repo_root)
    )
    fallback_complexity, fallback_specs = build_default_specialist_plan(
        mode,
        primary_model=primary_model,
        cleaner_model=cleaner_model,
        changed_files=diff_info.get("changed_files", []),
        extra_paths=extra_paths,
        max_agents=max_agents,
    )
    system_prompt = (
        "You are a Lead Multi-Agent Workflow Planner. Keep reasoning concise. "
        "Given a repository task or PR diff, decide complexity ('simple' or 'complex') "
        "and output ONLY valid JSON matching:\n"
        '{"complexity":"simple|complex","rationale":"...",'
        '"agents":[{"id":"unique-slug","role":"short title","focus":"concrete instructions",'
        '"tier":"primary|cleaner","paths":["relative/path"]}]}\n'
        f"Limit agents to at most {max_agents}. Every agent id MUST be unique. "
        "Only cite paths from the provided file list."
    )
    changed_preview = "\n".join(f"- {p}" for p in candidate_files[:45])
    user_prompt = (
        f"Mode: {mode}\n"
        f"Objective: {objective or 'Review the current pull request thoroughly.'}\n"
        f"Max agents: {max_agents}\n"
        f"Available repository files ({len(candidate_files)}):\n"
        f"{changed_preview or '(none)'}\n\n"
        f"Diff stat:\n{diff_info.get('diff_stat', '(none)')[:2500]}\n"
    )
    res = _run_single_agent(
        agent_id="planner",
        role="Dynamic Workflow Planner",
        model=primary_model,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        base_url=base_url,
        api_key=api_key,
        max_tokens=DEFAULT_PLANNER_MAX_TOKENS,
        timeout_seconds=timeout_seconds,
        fallback_model=cleaner_model,
    )
    parsed = res.parsed
    raw_agents = parsed.get("agents")
    if res.status == "ok" and isinstance(raw_agents, list) and raw_agents:
        planned: list[AgentSpec] = []
        root_resolved = repo_root.resolve()
        for idx, item in enumerate(raw_agents[:max_agents], start=1):
            if not isinstance(item, dict):
                continue
            aid = re.sub(
                r"[^a-z0-9-]+", "-", str(item.get("id") or f"agent-{idx}").lower()
            ).strip("-")
            role = str(item.get("role") or f"Specialist {idx}").strip()
            focus = str(item.get("focus") or "").strip()
            if not focus:
                continue
            tier = str(item.get("tier") or "primary").strip().lower()
            model = cleaner_model if tier == "cleaner" else primary_model
            raw_paths = item.get("paths")
            paths: list[str] = []
            if isinstance(raw_paths, list):
                for p in raw_paths:
                    if not isinstance(p, str) or not p.strip():
                        continue
                    ps = p.strip()
                    cand = (repo_root / ps).resolve()
                    if (
                        cand.is_file()
                        and cand.is_relative_to(root_resolved)
                        and not is_sensitive_path(cand.relative_to(root_resolved))
                    ):
                        paths.append(cand.relative_to(root_resolved).as_posix())
            if not paths:
                paths = extra_paths or candidate_files[:8] or ["AGENTS.md"]
            planned.append(
                AgentSpec(
                    id=aid or f"agent-{idx}",
                    role=role,
                    focus=focus,
                    model=model,
                    paths=paths[:10],
                )
            )
        if planned:
            deduped = deduplicate_agent_specs(planned)
            complexity = str(parsed.get("complexity") or fallback_complexity).lower()
            if complexity not in {"simple", "complex"}:
                complexity = fallback_complexity
            return complexity, deduped, res

    return fallback_complexity, deduplicate_agent_specs(fallback_specs), res


def run_specialist_swarm(
    *,
    specs: list[AgentSpec],
    mode: str,
    objective: str,
    diff_info: dict[str, Any],
    repo_root: pathlib.Path,
    base_url: str,
    api_key: str,
    max_parallel: int,
    timeout_seconds: int,
    cleaner_model: str = DEFAULT_CLEANER_MODEL,
) -> list[AgentRunResult]:
    """Execute all planned specialist agents concurrently, indexed safely by position."""
    unique_specs = deduplicate_agent_specs(specs)

    def _exec(spec: AgentSpec) -> AgentRunResult:
        ctx_text, included = collect_safe_files(
            repo_root,
            spec.paths,
            max_chars=MAX_CONTEXT_CHARS // max(len(unique_specs), 1),
        )
        system_prompt = (
            f"You are `{spec.role}` in a collaborative multi-agent engineering swarm. "
            "Keep internal reasoning brief and focused. "
            "Ground EVERY finding strictly in the provided diff and repository files. "
            "If another specialist should double-check an adjacent risk, add it to "
            "`questions_for_peers` so peers can respond in the dialogue round. "
            "Return ONLY valid JSON matching:\n"
            '{"summary":"1-2 sentence lane summary",'
            '"findings":[{"severity":"Critical|Warning|Suggestion","file":"path",'
            '"line":null,"title":"short title","evidence":"exact quote or fact",'
            '"suggestion":"concrete minimal fix","confidence":0.9}],'
            '"questions_for_peers":["optional targeted question for another specialist"],'
            '"handoff_notes":"optional note for peer agents or auto-coder"}'
        )
        parts = [
            f"Workflow Mode: {mode}",
            f"Specialist Focus: {spec.focus}",
        ]
        if objective:
            parts.append(f"Overall Objective: {objective}")
        if diff_info.get("diff_text"):
            parts.append(
                f"Git Diff (base `{diff_info.get('base', '')}`):\n```diff\n"
                f"{diff_info['diff_text'][:10000]}\n```"
            )
        if ctx_text:
            parts.append(f"Scoped Files ({len(included)}):\n\n{ctx_text}")
        return _run_single_agent(
            agent_id=spec.id,
            role=spec.role,
            model=spec.model,
            system_prompt=system_prompt,
            user_prompt="\n\n".join(parts),
            base_url=base_url,
            api_key=api_key,
            max_tokens=DEFAULT_SPECIALIST_MAX_TOKENS,
            timeout_seconds=timeout_seconds,
            fallback_model=cleaner_model if spec.model != cleaner_model else "",
        )

    workers = max(1, min(max_parallel, len(unique_specs)))
    results_by_index: dict[int, AgentRunResult] = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        future_map = {
            pool.submit(_exec, spec): idx for idx, spec in enumerate(unique_specs)
        }
        for future in as_completed(future_map):
            idx = future_map[future]
            results_by_index[idx] = future.result()

    return [results_by_index[idx] for idx in range(len(unique_specs))]


def run_peer_dialogue(
    *,
    specs: list[AgentSpec],
    specialist_results: list[AgentRunResult],
    mode: str,
    objective: str,
    base_url: str,
    api_key: str,
    max_parallel: int,
    timeout_seconds: int,
    cleaner_model: str = DEFAULT_CLEANER_MODEL,
) -> tuple[list[SwarmMessage], list[dict[str, Any]], list[AgentRunResult]]:
    """Phase 3: Specialists read each other's findings & questions and exchange peer messages."""
    ok_pairs = [
        (spec, res)
        for spec, res in zip(specs, specialist_results)
        if res.status == "ok" and res.parsed
    ]
    if len(ok_pairs) < 2:
        return [], [], []

    board_entries: list[dict[str, Any]] = []
    for spec, res in ok_pairs:
        findings = res.parsed.get("findings")
        compact_findings = []
        if isinstance(findings, list):
            for item in findings[:6]:
                if isinstance(item, dict) and item.get("title"):
                    compact_findings.append(
                        {
                            "severity": item.get("severity", "Suggestion"),
                            "file": item.get("file", ""),
                            "title": item.get("title", ""),
                            "evidence": str(item.get("evidence", ""))[:240],
                        }
                    )
        questions = res.parsed.get("questions_for_peers")
        board_entries.append(
            {
                "agent": spec.id,
                "role": spec.role,
                "summary": str(res.parsed.get("summary") or "")[:300],
                "findings": compact_findings,
                "questions_for_peers": [
                    str(q)[:200]
                    for q in (questions if isinstance(questions, list) else [])[:4]
                ],
                "handoff_notes": str(res.parsed.get("handoff_notes") or "")[:300],
            }
        )

    def _discuss(spec: AgentSpec, own_res: AgentRunResult) -> AgentRunResult:
        peers = [entry for entry in board_entries if entry["agent"] != spec.id]
        system_prompt = (
            f"You are `{spec.role}` (`{spec.id}`) in the Inter-Agent Peer Dialogue round. "
            "Keep reasoning concise. Read your peer agents' findings and questions on the "
            "shared message board, respond directly to peers (agree, challenge false positives, "
            "answer questions, or hand off cross-cutting risks), and optionally propose any "
            "newly discovered cross-domain finding. Return ONLY valid JSON:\n"
            '{"messages":[{"to":"peer-agent-id-or-all","stance":"agree|challenge|refine|answer|handoff",'
            '"message":"concise 1-2 sentence peer message"}],'
            '"refined_findings":[{"severity":"Critical|Warning|Suggestion","file":"path",'
            '"line":null,"title":"short title","evidence":"exact fact","suggestion":"minimal fix","confidence":0.9}]}'
        )
        user_prompt = (
            f"Mode: {mode}\n"
            f"Objective: {objective or 'Collaborate with peers to sharpen the review.'}\n"
            f"Your prior summary: {str(own_res.parsed.get('summary') or '')[:300]}\n\n"
            f"Peer Message Board:\n```json\n{json.dumps(peers, indent=2)[:8000]}\n```"
        )
        return _run_single_agent(
            agent_id=f"peer:{spec.id}",
            role=f"Peer Dialogue ({spec.role})",
            model=spec.model,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            base_url=base_url,
            api_key=api_key,
            max_tokens=DEFAULT_DIALOGUE_MAX_TOKENS,
            timeout_seconds=timeout_seconds,
            fallback_model=cleaner_model if spec.model != cleaner_model else "",
        )

    # Cap peer dialogue participants to at most 3 lanes for fast turnaround.
    active_pairs = ok_pairs[:3]
    workers = max(1, min(max_parallel, len(active_pairs)))
    dialogue_by_index: dict[int, AgentRunResult] = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        future_map = {
            pool.submit(_discuss, spec, res): idx
            for idx, (spec, res) in enumerate(active_pairs)
        }
        for future in as_completed(future_map):
            idx = future_map[future]
            dialogue_by_index[idx] = future.result()

    dialogue_runs = [dialogue_by_index[i] for i in range(len(active_pairs))]
    messages: list[SwarmMessage] = []
    refined_findings: list[dict[str, Any]] = []
    for (spec, _), d_run in zip(active_pairs, dialogue_runs):
        if d_run.status != "ok" or not d_run.parsed:
            continue
        raw_msgs = d_run.parsed.get("messages")
        if isinstance(raw_msgs, list):
            for item in raw_msgs[:4]:
                if not isinstance(item, dict):
                    continue
                body = str(item.get("message") or "").strip()
                if not body:
                    continue
                messages.append(
                    SwarmMessage(
                        phase="peer-dialogue",
                        from_agent=spec.id,
                        to_agent=str(item.get("to") or "all").strip() or "all",
                        stance=str(item.get("stance") or "refine").strip().lower(),
                        message=body,
                    )
                )
        raw_refined = d_run.parsed.get("refined_findings")
        if isinstance(raw_refined, list):
            for item in raw_refined[:4]:
                if (
                    not isinstance(item, dict)
                    or not str(item.get("title") or "").strip()
                ):
                    continue
                refined_findings.append(
                    {
                        "agent": f"{spec.id} (peer-refined)",
                        "severity": str(item.get("severity") or "Suggestion"),
                        "file": str(item.get("file") or ""),
                        "line": item.get("line"),
                        "title": str(item.get("title") or "").strip(),
                        "evidence": str(item.get("evidence") or "").strip(),
                        "suggestion": str(item.get("suggestion") or "").strip(),
                        "confidence": item.get("confidence", 0.8),
                    }
                )

    return messages, refined_findings, dialogue_runs


def run_adversarial_verifier(
    *,
    specialist_results: list[AgentRunResult],
    diff_info: dict[str, Any],
    repo_root: pathlib.Path,
    primary_model: str,
    base_url: str,
    api_key: str,
    timeout_seconds: int,
    cleaner_model: str = DEFAULT_CLEANER_MODEL,
    extra_findings: list[dict[str, Any]] | None = None,
    peer_messages: list[SwarmMessage] | None = None,
) -> tuple[list[dict[str, Any]], int, str, AgentRunResult | None]:
    """Adversarially verify all raw specialist findings and track verification status honestly."""
    raw_findings: list[dict[str, Any]] = []
    cited_files: list[str] = []
    for res in specialist_results:
        findings = res.parsed.get("findings")
        if not isinstance(findings, list):
            continue
        for item in findings:
            if not isinstance(item, dict):
                continue
            enriched = {
                "agent": res.agent_id,
                "severity": str(item.get("severity") or "Suggestion"),
                "file": str(item.get("file") or ""),
                "line": item.get("line"),
                "title": str(item.get("title") or "").strip(),
                "evidence": str(item.get("evidence") or "").strip(),
                "suggestion": str(item.get("suggestion") or "").strip(),
                "confidence": item.get("confidence", 0.7),
            }
            if enriched["title"]:
                raw_findings.append(enriched)
                if enriched["file"] and enriched["file"] not in cited_files:
                    cited_files.append(enriched["file"])

    for item in extra_findings or []:
        if isinstance(item, dict) and str(item.get("title") or "").strip():
            raw_findings.append(item)
            fpath = str(item.get("file") or "")
            if fpath and fpath not in cited_files:
                cited_files.append(fpath)

    if not raw_findings:
        return [], 0, "skipped", None

    ctx_text, _ = collect_safe_files(repo_root, cited_files[:10], max_chars=12000)
    dialogue_summary = [
        {
            "from": m.from_agent,
            "to": m.to_agent,
            "stance": m.stance,
            "message": m.message,
        }
        for m in (peer_messages or [])[:12]
    ]
    system_prompt = (
        "You are an Adversarial Code Verifier. Keep reasoning concise. "
        "Inspect each candidate finding against the actual diff, peer dialogue, and "
        "repository files. Set `holds: true` ONLY when the code clearly confirms the issue; "
        "set `holds: false` for speculative, already-handled, or inaccurate claims. "
        "Deduplicate overlapping findings. Return ONLY valid JSON:\n"
        '{"verdicts":[{"agent":"...","holds":true,"severity":"Critical|Warning|Suggestion",'
        '"file":"...","line":null,"title":"...","evidence":"...",'
        '"suggestion":"...","reason":"why it holds or was dropped"}]}'
    )
    user_parts = [
        f"Candidate findings ({len(raw_findings)}):\n```json\n{json.dumps(raw_findings, indent=2)}\n```",
    ]
    if dialogue_summary:
        user_parts.append(
            f"Inter-Agent Peer Dialogue:\n```json\n{json.dumps(dialogue_summary, indent=2)}\n```"
        )
    if diff_info.get("diff_text"):
        user_parts.append(
            f"Diff excerpt:\n```diff\n{diff_info.get('diff_text', '')[:9000]}\n```"
        )
    if ctx_text:
        user_parts.append(f"Referenced files:\n{ctx_text}")

    res = _run_single_agent(
        agent_id="adversarial-verifier",
        role="Adversarial Critic & Verifier",
        model=primary_model,
        system_prompt=system_prompt,
        user_prompt="\n\n".join(user_parts),
        base_url=base_url,
        api_key=api_key,
        max_tokens=DEFAULT_VERIFIER_MAX_TOKENS,
        timeout_seconds=timeout_seconds,
        fallback_model=cleaner_model,
    )
    verdicts = res.parsed.get("verdicts")
    if res.status == "ok" and isinstance(verdicts, list):
        confirmed = [
            v for v in verdicts if isinstance(v, dict) and v.get("holds") is True
        ]
        dropped = max(0, len(raw_findings) - len(confirmed))
        return confirmed, dropped, "verified", res

    # Honest fail-open transparency: keep raw findings explicitly tagged as unverified.
    unverified = [{**f, "verified": False} for f in raw_findings]
    return unverified, 0, "unverified", res


def apply_search_replace_edits(
    repo_root: pathlib.Path,
    edits: list[dict[str, Any]],
    *,
    apply_changes: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Validate and optionally apply exact search/replace edits strictly inside repo_root."""
    root_resolved = repo_root.resolve()
    applied: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []

    for edit in edits:
        if not isinstance(edit, dict):
            continue
        rel_raw = str(edit.get("file") or "").strip()
        search = edit.get("search")
        replace = edit.get("replace")
        rationale = str(edit.get("rationale") or "").strip()

        if not rel_raw or not isinstance(search, str) or not isinstance(replace, str):
            rejected.append({"file": rel_raw, "reason": "missing file/search/replace"})
            continue

        candidate = (repo_root / rel_raw).resolve()
        if not candidate.is_relative_to(root_resolved):
            rejected.append({"file": rel_raw, "reason": "path escapes repository root"})
            continue
        rel_path = candidate.relative_to(root_resolved)
        if is_sensitive_path(rel_path):
            rejected.append(
                {"file": rel_path.as_posix(), "reason": "sensitive path blocked"}
            )
            continue
        if not candidate.is_file():
            rejected.append(
                {"file": rel_path.as_posix(), "reason": "target file does not exist"}
            )
            continue

        original = candidate.read_text(encoding="utf-8")
        occurrences = original.count(search)
        if occurrences != 1:
            rejected.append(
                {
                    "file": rel_path.as_posix(),
                    "reason": f"search block matched {occurrences} time(s); exact unique match required",
                }
            )
            continue

        updated = original.replace(search, replace, 1)
        if apply_changes:
            candidate.write_text(updated, encoding="utf-8")
        applied.append(
            {
                "file": rel_path.as_posix(),
                "applied": apply_changes,
                "rationale": rationale,
            }
        )

    return applied, rejected


def run_auto_solve_loop(
    *,
    objective: str,
    target_paths: list[str],
    verified_findings: list[dict[str, Any]],
    peer_messages: list[SwarmMessage],
    repo_root: pathlib.Path,
    primary_model: str,
    cleaner_model: str,
    base_url: str,
    api_key: str,
    timeout_seconds: int,
    apply_changes: bool,
    verify_cmd: str,
    max_rounds: int,
) -> tuple[dict[str, Any], list[SwarmMessage], list[AgentRunResult]]:
    """Phase 5 (auto-solve): Iterative Coder <-> Reviewer <-> Verifier loop."""
    loop_runs: list[AgentRunResult] = []
    loop_messages: list[SwarmMessage] = []
    applied_history: list[dict[str, Any]] = []
    rejected_history: list[dict[str, Any]] = []
    reviewer_feedback = ""
    verify_output = ""
    verify_passed: bool | None = None
    final_verdict = "pending"

    rounds = max(1, min(max_rounds, 3))
    for round_idx in range(1, rounds + 1):
        ctx_text, included = collect_safe_files(
            repo_root, target_paths, max_chars=16000
        )
        coder_system = (
            "You are `auto-coder` in a verified multi-agent Coder <-> Reviewer swarm. "
            "Keep reasoning concise. Produce minimal, exact, convention-matching search/replace "
            "edits grounded strictly in the provided files. Return ONLY valid JSON:\n"
            '{"summary":"what changed and why",'
            '"edits":[{"file":"relative/path","search":"exact existing snippet",'
            '"replace":"exact replacement snippet","rationale":"why"}],'
            '"message_to_reviewer":"brief handoff note for code-reviewer"}'
        )
        coder_parts = [
            f"Round: {round_idx}/{rounds}",
            f"Objective: {objective}",
            f"Files in scope ({len(included)}):\n\n{ctx_text}",
        ]
        if verified_findings:
            coder_parts.append(
                f"Prior swarm findings:\n```json\n{json.dumps(verified_findings[:8], indent=2)}\n```"
            )
        if reviewer_feedback:
            coder_parts.append(
                f"Reviewer critique from previous round:\n{reviewer_feedback}"
            )
        if verify_output:
            coder_parts.append(
                f"Verification command output:\n```\n{verify_output[:3000]}\n```"
            )

        coder_run = _run_single_agent(
            agent_id=f"auto-coder-r{round_idx}",
            role=f"Autonomous Coder (Round {round_idx})",
            model=primary_model,
            system_prompt=coder_system,
            user_prompt="\n\n".join(coder_parts),
            base_url=base_url,
            api_key=api_key,
            max_tokens=DEFAULT_CODER_MAX_TOKENS,
            timeout_seconds=timeout_seconds,
            fallback_model=cleaner_model,
        )
        loop_runs.append(coder_run)

        raw_edits = coder_run.parsed.get("edits") if coder_run.status == "ok" else []
        edits_list = raw_edits if isinstance(raw_edits, list) else []
        applied, rejected = apply_search_replace_edits(
            repo_root, edits_list, apply_changes=apply_changes
        )
        applied_history.extend(applied)
        rejected_history.extend(rejected)

        handoff_msg = str(
            coder_run.parsed.get("message_to_reviewer")
            or coder_run.parsed.get("summary")
            or coder_run.error
            or "No edits produced."
        ).strip()
        loop_messages.append(
            SwarmMessage(
                phase=f"auto-solve-r{round_idx}",
                from_agent=f"auto-coder-r{round_idx}",
                to_agent=f"code-reviewer-r{round_idx}",
                stance="handoff",
                message=f"{handoff_msg[:260]} (applied={len(applied)}, rejected={len(rejected)})",
            )
        )

        if apply_changes and verify_cmd.strip():
            proc = subprocess.run(
                verify_cmd,
                cwd=str(repo_root),
                shell=True,
                capture_output=True,
                text=True,
                check=False,
            )
            verify_passed = proc.returncode == 0
            verify_output = (proc.stdout + "\n" + proc.stderr).strip()
            loop_messages.append(
                SwarmMessage(
                    phase=f"auto-solve-r{round_idx}",
                    from_agent="verification-gate",
                    to_agent=f"code-reviewer-r{round_idx}",
                    stance="agree" if verify_passed else "challenge",
                    message=(
                        f"Command `{verify_cmd}` exited {proc.returncode}."
                        + ("" if verify_passed else f" Tail: {verify_output[-220:]}")
                    ),
                )
            )

        _, diff_preview = run_git(repo_root, ["diff", "--unified=3"])
        reviewer_system = (
            "You are `code-reviewer` in a Coder <-> Reviewer auto-solve loop. "
            "Keep reasoning concise. Inspect the coder's edits, rejected edits, diff, and "
            "verification output. Return ONLY valid JSON:\n"
            '{"verdict":"approve|request-changes","feedback":"concise critique or approval",'
            '"issues":["optional concrete defect to fix in next round"]}'
        )
        reviewer_user = (
            f"Objective: {objective}\n"
            f"Round: {round_idx}/{rounds}\n"
            f"Proposed edits ({len(edits_list)}):\n```json\n{json.dumps(edits_list, indent=2)[:5000]}\n```\n"
            f"Applied: {json.dumps(applied)}\n"
            f"Rejected: {json.dumps(rejected)}\n"
            f"Verification passed: {verify_passed}\n"
            f"Verification output:\n```\n{verify_output[:2000]}\n```\n"
            f"Current working tree diff:\n```diff\n{diff_preview[:5000]}\n```"
        )
        reviewer_run = _run_single_agent(
            agent_id=f"code-reviewer-r{round_idx}",
            role=f"Adversarial Reviewer (Round {round_idx})",
            model=primary_model,
            system_prompt=reviewer_system,
            user_prompt=reviewer_user,
            base_url=base_url,
            api_key=api_key,
            max_tokens=DEFAULT_DIALOGUE_MAX_TOKENS,
            timeout_seconds=timeout_seconds,
            fallback_model=cleaner_model,
        )
        loop_runs.append(reviewer_run)

        verdict = str(reviewer_run.parsed.get("verdict") or "request-changes").lower()
        feedback = str(
            reviewer_run.parsed.get("feedback") or reviewer_run.error or ""
        ).strip()
        issues = reviewer_run.parsed.get("issues")
        if isinstance(issues, list) and issues:
            feedback = f"{feedback}\nIssues: " + "; ".join(str(x) for x in issues[:5])
        reviewer_feedback = feedback
        final_verdict = verdict

        done_early = (
            verdict == "approve" and (verify_passed is not False) and not rejected
        )
        loop_messages.append(
            SwarmMessage(
                phase=f"auto-solve-r{round_idx}",
                from_agent=f"code-reviewer-r{round_idx}",
                to_agent="synthesizer"
                if done_early or round_idx >= rounds
                else f"auto-coder-r{round_idx + 1}",
                stance="agree" if verdict == "approve" else "challenge",
                message=feedback[:280] or verdict,
            )
        )

        if done_early:
            break

    summary = {
        "apply_changes": apply_changes,
        "rounds_executed": sum(
            1 for r in loop_runs if r.agent_id.startswith("auto-coder-")
        ),
        "applied_edits": applied_history,
        "rejected_edits": rejected_history,
        "verify_cmd": verify_cmd,
        "verify_passed": verify_passed,
        "final_verdict": final_verdict,
    }
    return summary, loop_messages, loop_runs


def render_markdown_report(
    *,
    mode: str,
    complexity: str,
    objective: str,
    primary_model: str,
    cleaner_model: str,
    diff_info: dict[str, Any],
    all_runs: list[AgentRunResult],
    verified_findings: list[dict[str, Any]],
    dropped_count: int,
    wall_ms: float,
    synthesis_text: str,
    verifier_status: str = "verified",
    peer_messages: list[SwarmMessage] | None = None,
    auto_solve_summary: dict[str, Any] | None = None,
    replica_info: dict[str, Any] | None = None,
    replica_vscode_url: str = "",
) -> str:
    """Render a rich, sticky-comment-ready GitHub Markdown report."""
    sum_agent_ms = round(sum(r.elapsed_ms for r in all_runs), 1)
    total_tokens = sum(r.total_tokens for r in all_runs)
    speedup = round(sum_agent_ms / wall_ms, 2) if wall_ms > 0 else 1.0

    critical = sum(
        1 for f in verified_findings if str(f.get("severity", "")).lower() == "critical"
    )
    warnings = sum(
        1 for f in verified_findings if str(f.get("severity", "")).lower() == "warning"
    )
    suggestions = len(verified_findings) - critical - warnings

    if mode == "ask":
        verdict_badge = "🤖 `@deepseek` Direct Answer"
    elif critical > 0:
        verdict_badge = f"❌ Action Required (`{critical}` Critical)"
    elif warnings > 0:
        verdict_badge = f"⚠️ Review Suggestions (`{warnings}` Warning)"
    elif verifier_status == "unverified":
        verdict_badge = "⚠️ Completed (Verifier Degraded)"
    else:
        verdict_badge = "✅ Ready / No Blocking Defects"

    if replica_info and replica_info.get("ok"):
        host_label = replica_info.get("replica_host") or "cloud-server-replica-main"
        hs_label = replica_info.get("hindsight_status") or "ok"
        rep_ms = replica_info.get("elapsed_ms", 0)
        backend_line = (
            f"- **Primary Backend:** ⚡ **Replica VPS** (`{host_label}` · "
            f"Hindsight `{hs_label}` · `{rep_ms} ms`)"
        )
    else:
        backend_line = f"- **Execution Backend:** OpenCode Go Proxy (`{primary_model}`)"
    if replica_vscode_url.strip():
        backend_line += (
            f" · [💻 Open in Replica VS Code Web]({replica_vscode_url.strip()})"
        )

    if verifier_status == "unverified":
        findings_bullet = (
            f"- **Findings (UNVERIFIED — adversarial verifier failed):** "
            f"**{len(verified_findings)}** raw specialist finding(s) "
            f"(`{critical}` Critical, `{warnings}` Warning, `{suggestions}` Suggestion; "
            "not adversarially verified)"
        )
        findings_heading = (
            "### Unverified Specialist Findings (Adversarial Verifier Failed)"
        )
    elif verifier_status == "skipped":
        findings_bullet = (
            "- **Verified findings:** **0** (`0` Critical, `0` Warning, `0` Suggestion; "
            "no raw findings required verification)"
        )
        findings_heading = "### Verified Findings"
    else:
        findings_bullet = (
            f"- **Verified findings:** **{len(verified_findings)}** "
            f"(`{critical}` Critical, `{warnings}` Warning, `{suggestions}` Suggestion; "
            f"`{dropped_count}` unverified dropped by adversarial critic)"
        )
        findings_heading = "### Verified Findings"

    lines: list[str] = [
        "<!-- deepseek-dynamic-workflow:v1 -->",
        f"## DeepSeek v4.1 Agentic Dynamic Workflow (`{mode}`) — {verdict_badge}",
        "",
        backend_line,
        f"- **Complexity:** `{complexity}` · **Agents executed:** `{len(all_runs)}` "
        f"· **Wall time:** `{wall_ms:.0f} ms` (cumulative `{sum_agent_ms:.0f} ms`, `{speedup}x` concurrency)",
        f"- **Models:** primary `{primary_model}`, cleaner `{cleaner_model}` · **Total tokens:** `{total_tokens}`",
    ]
    if mode != "ask":
        lines.append(findings_bullet)
    if peer_messages:
        lines.append(
            f"- **Inter-agent peer messages exchanged:** `{len(peer_messages)}`"
        )
    if objective:
        lines.append(f"- **Objective:** {objective}")
    if diff_info.get("changed_files"):
        lines.append(
            f"- **Changed files analyzed:** `{len(diff_info['changed_files'])}` "
            f"(base `{diff_info.get('base', '')}`)"
        )

    section_title = "### Answer" if mode == "ask" else "### Synthesis"
    lines.extend(["", section_title, "", synthesis_text.strip(), ""])

    if (
        replica_info
        and replica_info.get("ok")
        and replica_info.get("reply")
        and mode != "ask"
    ):
        lines.extend(
            [
                "<details>",
                "<summary>⚡ Replica VPS Hub Pre-Briefing (Model Bridge + Hindsight)</summary>",
                "",
                str(replica_info["reply"]).strip()[:2500],
                "",
                "</details>",
                "",
            ]
        )

    if auto_solve_summary:
        lines.extend(
            [
                "### Auto-Solve Coder ↔ Reviewer Loop",
                "",
                f"- **Mode:** `{'apply' if auto_solve_summary.get('apply_changes') else 'dry-plan'}` "
                f"· **Rounds:** `{auto_solve_summary.get('rounds_executed', 0)}` "
                f"· **Reviewer verdict:** `{auto_solve_summary.get('final_verdict', 'pending')}`",
                f"- **Edits validated/applied:** `{len(auto_solve_summary.get('applied_edits') or [])}` "
                f"· **Rejected:** `{len(auto_solve_summary.get('rejected_edits') or [])}`",
            ]
        )
        if auto_solve_summary.get("verify_cmd"):
            lines.append(
                f"- **Verification command:** `{auto_solve_summary['verify_cmd']}` "
                f"→ `{'PASS' if auto_solve_summary.get('verify_passed') else 'FAIL'}`"
            )
        lines.append("")

    if mode != "ask":
        if verified_findings:
            lines.extend([findings_heading, ""])
            for idx, item in enumerate(verified_findings, start=1):
                sev = item.get("severity", "Suggestion")
                fpath = item.get("file", "")
                line_no = item.get("line")
                loc = (
                    f"`{fpath}:{line_no}`"
                    if fpath and line_no
                    else (f"`{fpath}`" if fpath else "`repo`")
                )
                lines.append(
                    f"{idx}. **[{sev}] {item.get('title', 'Finding')}** — {loc} *(by `{item.get('agent', 'swarm')}`)*"
                )
                if item.get("evidence"):
                    lines.append(f"   - **Evidence:** {item['evidence']}")
                if item.get("suggestion"):
                    lines.append(f"   - **Suggested fix:** {item['suggestion']}")
            lines.append("")
        else:
            lines.extend(
                [
                    findings_heading,
                    "",
                    "No confirmed defects or regressions found by the multi-agent swarm.",
                    "",
                ]
            )

    if peer_messages:
        lines.extend(
            [
                "<details>",
                f"<summary>💬 Inter-Agent Dialogue Bus ({len(peer_messages)} messages)</summary>",
                "",
                "| Phase | From | To | Stance | Message |",
                "|---|---|---|---|---|",
            ]
        )
        for msg in peer_messages:
            safe_msg = msg.message.replace("|", "\\|").replace("\n", " ")
            lines.append(
                f"| `{msg.phase}` | `{msg.from_agent}` | `{msg.to_agent}` | `{msg.stance}` | {safe_msg} |"
            )
        lines.extend(["", "</details>", ""])

    lines.extend(
        [
            "<details>",
            "<summary>🔍 Multi-Agent Execution Trace</summary>",
            "",
            "| Agent | Role | Model | Status | Attempts | Latency | Tokens |",
            "|---|---|---|---|---:|---:|---:|",
        ]
    )
    for run in all_runs:
        model_label = f"{run.model} (fb)" if run.fallback_used else run.model
        lines.append(
            f"| `{run.agent_id}` | {run.role} | `{model_label}` | `{run.status}` "
            f"| {run.attempts} | {run.elapsed_ms:.0f} ms | {run.total_tokens} |"
        )
    lines.extend(
        [
            "",
            "</details>",
            "",
            "---",
            "**Quick commands:** `@deepseek <question>` · `/autoagent <task>` · `/automated` · `/swarm review` · `/debate <topic>` · `/autosolve <fix>`",
            "",
            f"> Powered by Replica VPS + OpenCode Go `{primary_model}` Agentic Multi-Agent Dynamic Workflow",
            "",
        ]
    )
    return "\n".join(lines)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the DeepSeek v4.1 Agentic Multi-Agent Dynamic Workflow."
    )
    parser.add_argument(
        "--mode",
        choices=[
            "ask",
            "pr-review",
            "multi-agent-task",
            "consensus",
            "debate",
            "repo-audit",
            "auto-solve",
        ],
        default="pr-review",
        help="Workflow orchestration mode",
    )
    parser.add_argument(
        "--parse-comment",
        default="",
        help="Parse a GitHub comment command and print JSON routing info, then exit",
    )
    parser.add_argument(
        "--objective",
        default="",
        help="Task objective, focus area, or question",
    )
    parser.add_argument(
        "--base",
        default="",
        help="Git base ref for pr-review diff (defaults to merge-base with origin/master)",
    )
    parser.add_argument(
        "--paths",
        default="",
        help="Optional comma-separated extra file paths or globs",
    )
    parser.add_argument(
        "--repo-root",
        default=".",
        help="Repository root directory",
    )
    parser.add_argument(
        "--base-url",
        default="",
        help="OpenAI-compatible base URL (overrides DEEPSEEK_TASK_BASE_URL)",
    )
    parser.add_argument(
        "--replica-url",
        default="",
        help="Primary Replica VPS n8n base URL (overrides REPLICA_N8N_BASE_URL)",
    )
    parser.add_argument(
        "--model",
        default="",
        help="Primary DeepSeek model (default: deepseek-v4.1-flash)",
    )
    parser.add_argument(
        "--cleaner-model",
        default="",
        help="Fast cleaner/secondary model (default: glm-5.3-flash)",
    )
    parser.add_argument(
        "--max-parallel",
        type=int,
        default=DEFAULT_MAX_PARALLEL,
        help="Max concurrent specialist workers",
    )
    parser.add_argument(
        "--max-agents",
        type=int,
        default=DEFAULT_MAX_AGENTS,
        help="Max specialist agents planned",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="HTTP timeout per agent call in seconds",
    )
    parser.add_argument(
        "--no-peer-dialogue",
        action="store_true",
        help="Skip the Phase 3 inter-agent peer discussion round",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="In auto-solve mode, write validated search/replace edits to disk",
    )
    parser.add_argument(
        "--verify-cmd",
        default="",
        help="Optional shell command executed after applying edits in auto-solve mode",
    )
    parser.add_argument(
        "--max-rounds",
        type=int,
        default=2,
        help="Max Coder <-> Reviewer iterations in auto-solve mode (1-3)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Assemble diff/context and print planned specialist swarm without calling models",
    )
    parser.add_argument(
        "--output",
        default="",
        help="Optional path to write the rendered Markdown report",
    )
    parser.add_argument(
        "--json-out",
        default="",
        help="Optional path to write structured JSON telemetry and findings",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.parse_comment:
        print(json.dumps(parse_github_command(args.parse_comment)))
        return 0

    repo_root = pathlib.Path(args.repo_root).resolve()
    extra_paths = [p.strip() for p in args.paths.split(",") if p.strip()]

    primary_model = (
        args.model.strip()
        or os.environ.get("DEEPSEEK_TASK_MODEL", "").strip()
        or DEFAULT_MODEL
    )
    cleaner_model = (
        args.cleaner_model.strip()
        or os.environ.get("DEEPSEEK_CLEANER_MODEL", "").strip()
        or DEFAULT_CLEANER_MODEL
    )
    base_url = (
        args.base_url.strip()
        or os.environ.get("DEEPSEEK_TASK_BASE_URL", "").strip()
        or DEFAULT_BASE_URL
    )
    api_key = (
        os.environ.get("DEEPSEEK_TASK_API_KEY", "").strip()
        or os.environ.get("OPENCODE_API_KEY", "").strip()
    )
    replica_enabled = os.environ.get(
        "REPLICA_PRIMARY_ENABLED", "true"
    ).strip().lower() not in {"0", "false", "no", "off"}
    replica_url = (
        args.replica_url.strip() or os.environ.get("REPLICA_N8N_BASE_URL", "").strip()
    )
    replica_token = os.environ.get("REPLICA_WEBHOOK_TOKEN", "").strip()
    replica_vscode_url = os.environ.get("REPLICA_VSCODE_URL", "").strip()

    max_parallel = max(1, min(args.max_parallel, 8))
    max_agents = max(1, min(args.max_agents, 6))

    diff_info: dict[str, Any] = {
        "base": "",
        "changed_files": [],
        "diff_stat": "",
        "diff_text": "",
    }
    if args.mode == "pr-review" or args.base.strip():
        diff_info = collect_pr_diff_context(repo_root, args.base)

    if args.dry_run:
        complexity, specs = build_default_specialist_plan(
            "multi-agent-task" if args.mode == "ask" else args.mode,
            primary_model=primary_model,
            cleaner_model=cleaner_model,
            changed_files=diff_info["changed_files"],
            extra_paths=extra_paths,
            max_agents=1 if args.mode == "ask" else max_agents,
        )
        preview = {
            "mode": args.mode,
            "complexity": "simple" if args.mode == "ask" else complexity,
            "primary_model": primary_model,
            "cleaner_model": cleaner_model,
            "base_url": base_url,
            "replica_hub_configured": bool(
                replica_enabled and replica_url and replica_token
            ),
            "max_parallel": max_parallel,
            "peer_dialogue_enabled": False
            if args.mode == "ask"
            else (not args.no_peer_dialogue),
            "changed_files_count": len(diff_info["changed_files"]),
            "base": diff_info["base"],
            "planned_agents": [
                {
                    "id": s.id,
                    "role": s.role,
                    "model": s.model,
                    "paths_count": len(s.paths),
                }
                for s in specs
            ],
        }
        print(json.dumps(preview, indent=2))
        return 0

    t0 = time.perf_counter()
    all_runs: list[AgentRunResult] = []
    all_peer_messages: list[SwarmMessage] = []
    replica_info: dict[str, Any] | None = None

    # Fast direct `@deepseek` ask mode: hit Replica VPS primary hub first, fallback to direct proxy.
    if args.mode == "ask":
        ctx_paths = (
            extra_paths
            or diff_info.get("changed_files")[:8]
            or ["README.md", "AGENTS.md"]
        )
        ctx_text, _ = collect_safe_files(repo_root, ctx_paths, max_chars=5500)
        prompt_text = args.objective or "Summarize the current PR/issue and next steps."
        full_ctx = (
            f"Diff stat:\n{diff_info.get('diff_stat', '(none)')[:1200]}\n\n{ctx_text}"
            if diff_info.get("diff_stat")
            else ctx_text
        )
        answer_text = ""
        if replica_enabled and replica_url and replica_token:
            replica_info = query_replica_vps_hub(
                replica_base_url=replica_url,
                replica_token=replica_token,
                mode="ask",
                prompt=prompt_text,
                context=full_ctx,
                model=primary_model,
                timeout_seconds=min(args.timeout, 60),
            )
            if replica_info.get("ok") and str(replica_info.get("reply") or "").strip():
                answer_text = str(replica_info["reply"]).strip()
                all_runs.append(
                    AgentRunResult(
                        agent_id="replica-deepseek",
                        role="Replica VPS @deepseek Primary",
                        model=str(replica_info.get("model") or primary_model),
                        status="ok",
                        elapsed_ms=float(replica_info.get("elapsed_ms") or 0.0),
                        raw_text=answer_text,
                    )
                )
        if not answer_text:
            ask_run = _run_single_agent(
                agent_id="deepseek-direct",
                role="@deepseek Direct Specialist",
                model=primary_model,
                system_prompt=(
                    "You are @deepseek, a concise, evidence-first software engineering assistant. "
                    "Cite exact repo paths/lines when relevant and provide actionable answers."
                ),
                user_prompt=f"Question:\n{prompt_text}\n\nRepository context:\n{full_ctx}",
                base_url=base_url,
                api_key=api_key,
                max_tokens=DEFAULT_SYNTH_MAX_TOKENS,
                timeout_seconds=args.timeout,
                fallback_model=cleaner_model,
                expect_json=False,
            )
            all_runs.append(ask_run)
            answer_text = (
                ask_run.raw_text
                if ask_run.status == "ok"
                else f"Error: {ask_run.error}"
            )

        wall_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        report = render_markdown_report(
            mode="ask",
            complexity="simple",
            objective=args.objective,
            primary_model=primary_model,
            cleaner_model=cleaner_model,
            diff_info=diff_info,
            all_runs=all_runs,
            verified_findings=[],
            dropped_count=0,
            wall_ms=wall_ms,
            synthesis_text=answer_text,
            verifier_status="skipped",
            replica_info=replica_info,
            replica_vscode_url=replica_vscode_url,
        )
        if args.output:
            out_path = pathlib.Path(args.output)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(report, encoding="utf-8")
        if args.json_out:
            json_path = pathlib.Path(args.json_out)
            json_path.parent.mkdir(parents=True, exist_ok=True)
            json_path.write_text(
                json.dumps(
                    {
                        "mode": "ask",
                        "wall_ms": wall_ms,
                        "replica_hub": replica_info,
                        "agents": [
                            {
                                "id": r.agent_id,
                                "role": r.role,
                                "model": r.model,
                                "status": r.status,
                                "elapsed_ms": r.elapsed_ms,
                            }
                            for r in all_runs
                        ],
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
        print(report)
        return 0 if any(r.status == "ok" for r in all_runs) else 1

    # For multi-agent modes, pull a fast primary briefing from Replica VPS (Bridge + Hindsight) when configured.
    effective_objective = args.objective
    if replica_enabled and replica_url and replica_token:
        brief_ctx = (
            f"Changed files ({len(diff_info.get('changed_files', []))}): "
            + ", ".join(diff_info.get("changed_files", [])[:20])
            + f"\nDiff stat:\n{diff_info.get('diff_stat', '')[:1500]}"
        )
        replica_info = query_replica_vps_hub(
            replica_base_url=replica_url,
            replica_token=replica_token,
            mode="brief",
            prompt=(
                f"Provide a 3-bullet high-signal risk & focus briefing for mode `{args.mode}` "
                f"with objective: {args.objective or 'Review the current pull request.'}"
            ),
            context=brief_ctx,
            model=primary_model,
            timeout_seconds=25,
        )
        if replica_info.get("ok") and str(replica_info.get("reply") or "").strip():
            all_runs.append(
                AgentRunResult(
                    agent_id="replica-vps-hub",
                    role="Replica VPS Primary Briefing (Bridge + Hindsight)",
                    model=str(replica_info.get("model") or primary_model),
                    status="ok",
                    elapsed_ms=float(replica_info.get("elapsed_ms") or 0.0),
                    raw_text=str(replica_info["reply"]).strip(),
                )
            )
            all_peer_messages.append(
                SwarmMessage(
                    phase="replica-hub",
                    from_agent="replica-vps-hub",
                    to_agent="planner",
                    stance="handoff",
                    message=str(replica_info["reply"]).strip()[:280],
                )
            )

    complexity, specs, planner_run = plan_with_agent(
        mode=args.mode,
        objective=effective_objective,
        diff_info=diff_info,
        repo_root=repo_root,
        primary_model=primary_model,
        cleaner_model=cleaner_model,
        base_url=base_url,
        api_key=api_key,
        max_agents=max_agents,
        extra_paths=extra_paths,
        timeout_seconds=args.timeout,
    )
    all_runs.append(planner_run)

    specialist_runs = run_specialist_swarm(
        specs=specs,
        mode=args.mode,
        objective=args.objective,
        diff_info=diff_info,
        repo_root=repo_root,
        base_url=base_url,
        api_key=api_key,
        max_parallel=max_parallel,
        timeout_seconds=args.timeout,
        cleaner_model=cleaner_model,
    )
    all_runs.extend(specialist_runs)

    refined_findings: list[dict[str, Any]] = []
    if not args.no_peer_dialogue:
        peer_msgs, refined_findings, dialogue_runs = run_peer_dialogue(
            specs=specs,
            specialist_results=specialist_runs,
            mode=args.mode,
            objective=args.objective,
            base_url=base_url,
            api_key=api_key,
            max_parallel=max_parallel,
            timeout_seconds=args.timeout,
            cleaner_model=cleaner_model,
        )
        all_peer_messages.extend(peer_msgs)
        all_runs.extend(dialogue_runs)

    verified_findings, dropped_count, verifier_status, verifier_run = (
        run_adversarial_verifier(
            specialist_results=specialist_runs,
            diff_info=diff_info,
            repo_root=repo_root,
            primary_model=primary_model,
            base_url=base_url,
            api_key=api_key,
            timeout_seconds=args.timeout,
            cleaner_model=cleaner_model,
            extra_findings=refined_findings,
            peer_messages=all_peer_messages,
        )
    )
    if verifier_run is not None:
        all_runs.append(verifier_run)

    auto_solve_summary: dict[str, Any] | None = None
    if args.mode == "auto-solve":
        solve_paths = (
            extra_paths
            or diff_info.get("changed_files")
            or [p for s in specs for p in s.paths][:10]
        )
        auto_solve_summary, solve_msgs, solve_runs = run_auto_solve_loop(
            objective=args.objective or "Resolve verified findings cleanly.",
            target_paths=solve_paths,
            verified_findings=verified_findings,
            peer_messages=all_peer_messages,
            repo_root=repo_root,
            primary_model=primary_model,
            cleaner_model=cleaner_model,
            base_url=base_url,
            api_key=api_key,
            timeout_seconds=args.timeout,
            apply_changes=args.apply,
            verify_cmd=args.verify_cmd,
            max_rounds=args.max_rounds,
        )
        all_peer_messages.extend(solve_msgs)
        all_runs.extend(solve_runs)

    lane_summaries = [
        {
            "agent": r.agent_id,
            "role": r.role,
            "status": r.status,
            "summary": r.parsed.get("summary")
            or (r.raw_text[:300] if r.status == "ok" else r.error),
        }
        for r in specialist_runs
    ]
    dialogue_digest = [
        {
            "phase": m.phase,
            "from": m.from_agent,
            "to": m.to_agent,
            "stance": m.stance,
            "message": m.message,
        }
        for m in all_peer_messages[:16]
    ]
    synth_system = (
        "You are the Lead Synthesizer of a multi-agent engineering workflow. "
        "Keep reasoning brief. Produce a crisp Markdown executive summary (3-6 bullets max) "
        "and top 3 prioritized next actions grounded strictly in the lane summaries, "
        "inter-agent peer dialogue, verification status, and findings below. "
        "Never claim unverified findings are verified."
    )
    synth_user = (
        f"Mode: {args.mode}\n"
        f"Verifier status: {verifier_status}\n"
        f"Objective: {args.objective or 'Review the current pull request.'}\n"
        f"Specialist summaries:\n```json\n{json.dumps(lane_summaries, indent=2)}\n```\n\n"
        f"Inter-agent peer dialogue:\n```json\n{json.dumps(dialogue_digest, indent=2)}\n```\n\n"
        f"Findings ({len(verified_findings)}, status={verifier_status}):\n"
        f"```json\n{json.dumps(verified_findings, indent=2)}\n```"
    )
    if auto_solve_summary:
        synth_user += f"\n\nAuto-solve summary:\n```json\n{json.dumps(auto_solve_summary, indent=2)}\n```"

    synth_run = _run_single_agent(
        agent_id="synthesizer",
        role="Final Report Synthesizer",
        model=primary_model,
        system_prompt=synth_system,
        user_prompt=synth_user,
        base_url=base_url,
        api_key=api_key,
        max_tokens=DEFAULT_SYNTH_MAX_TOKENS,
        timeout_seconds=args.timeout,
        fallback_model=cleaner_model,
        expect_json=False,
    )
    all_runs.append(synth_run)
    wall_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    synthesis_text = (
        synth_run.raw_text
        if synth_run.status == "ok"
        else "All specialist lanes completed; see findings, dialogue bus, and trace below."
    )
    report = render_markdown_report(
        mode=args.mode,
        complexity=complexity,
        objective=args.objective,
        primary_model=primary_model,
        cleaner_model=cleaner_model,
        diff_info=diff_info,
        all_runs=all_runs,
        verified_findings=verified_findings,
        dropped_count=dropped_count,
        wall_ms=wall_ms,
        synthesis_text=synthesis_text,
        verifier_status=verifier_status,
        peer_messages=all_peer_messages,
        auto_solve_summary=auto_solve_summary,
        replica_info=replica_info,
        replica_vscode_url=replica_vscode_url,
    )

    if args.output:
        out_path = pathlib.Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(report, encoding="utf-8")

    if args.json_out:
        json_path = pathlib.Path(args.json_out)
        json_path.parent.mkdir(parents=True, exist_ok=True)
        json_payload: dict[str, Any] = {
            "mode": args.mode,
            "complexity": complexity,
            "wall_ms": wall_ms,
            "verifier_status": verifier_status,
            "replica_hub": replica_info,
            "verified_findings": verified_findings,
            "dropped_count": dropped_count,
            "peer_messages": [
                {
                    "phase": m.phase,
                    "from": m.from_agent,
                    "to": m.to_agent,
                    "stance": m.stance,
                    "message": m.message,
                }
                for m in all_peer_messages
            ],
            "agents": [
                {
                    "id": r.agent_id,
                    "role": r.role,
                    "model": r.model,
                    "status": r.status,
                    "attempts": r.attempts,
                    "fallback_used": r.fallback_used,
                    "elapsed_ms": r.elapsed_ms,
                    "total_tokens": r.total_tokens,
                    "error": r.error,
                }
                for r in all_runs
            ],
        }
        if auto_solve_summary is not None:
            json_payload["auto_solve"] = auto_solve_summary
        json_path.write_text(json.dumps(json_payload, indent=2), encoding="utf-8")

    print(report)
    return 0 if any(r.status == "ok" for r in specialist_runs) else 1


if __name__ == "__main__":
    sys.exit(main())
