#!/usr/bin/env python3
"""Configured DeepSeek Task Runner for any repository.

Loads named tasks from `.github/deepseek-tasks.yml`, collects bounded,
secret-safe repository context, and executes them against an OpenAI-compatible
DeepSeek endpoint (e.g. local OpenCode Go proxy at http://127.0.0.1:4141/v1 or
the local VS Code Copilot model bridge at http://127.0.0.1:4097/opencode/v1).
"""

import argparse
import fnmatch
import json
import os
import pathlib
import sys
import urllib.error
import urllib.request
from typing import Any

import yaml

DEFAULT_CONFIG_PATH = ".github/deepseek-tasks.yml"
DEFAULT_TIMEOUT_SECONDS = 120
DEFAULT_TASK_NAME = "repo-health-audit"
#: Candidate files for an unconfigured `--task custom` run.  Only existing files
#: are included, so the same runner works in Python, Node, Go, Android, or a
#: static-site repository without editing the script.
CUSTOM_CONTEXT_CANDIDATES: tuple[str, ...] = (
    "AGENTS.md",
    "README.md",
    ".github/copilot-instructions.md",
    "pyproject.toml",
    "package.json",
    "Cargo.toml",
    "go.mod",
    "build.gradle",
    "build.gradle.kts",
    "settings.gradle",
    "settings.gradle.kts",
    "Makefile",
)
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


def is_sensitive_path(path: pathlib.Path) -> bool:
    """Return True if a file path looks like a secret or binary store."""
    name = path.name.lower()
    if name in SAFE_EXEMPT_NAMES:
        return False
    for part in path.parts:
        lowered = part.lower()
        if lowered in {".git", ".venv", "__pycache__", "node_modules"}:
            return True
    return any(fnmatch.fnmatch(name, pat) for pat in SENSITIVE_NAME_PATTERNS)


def default_task_name(registry: dict[str, Any]) -> str:
    """Pick a sensible default task for any repository's registry."""
    tasks = registry.get("tasks") or {}
    if DEFAULT_TASK_NAME in tasks:
        return DEFAULT_TASK_NAME
    if "spotify-health-audit" in tasks:
        return "spotify-health-audit"
    if tasks:
        return str(sorted(tasks)[0])
    return DEFAULT_TASK_NAME


def _custom_context_paths(repo_root: pathlib.Path) -> list[str]:
    """Auto-detect the repository files worth sending for a custom task."""
    found = [
        candidate
        for candidate in CUSTOM_CONTEXT_CANDIDATES
        if (repo_root / candidate).is_file()
    ]
    return found or ["README.md"]


def load_task_registry(config_path: pathlib.Path) -> dict[str, Any]:
    """Load and validate the YAML task registry."""
    if not config_path.is_file():
        raise FileNotFoundError(f"DeepSeek task config not found: {config_path}")
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("Task registry root must be a YAML mapping")
    tasks = raw.get("tasks")
    if not isinstance(tasks, dict) or not tasks:
        raise ValueError("Task registry must define a non-empty 'tasks' mapping")
    for task_name, spec in tasks.items():
        if not isinstance(spec, dict):
            raise ValueError(f"Task '{task_name}' must be a mapping")
        if not str(spec.get("prompt", "")).strip():
            raise ValueError(f"Task '{task_name}' is missing a non-empty 'prompt'")
        if not str(spec.get("description", "")).strip():
            raise ValueError(f"Task '{task_name}' is missing a 'description'")
    return raw


def collect_context(
    repo_root: pathlib.Path,
    path_patterns: list[str],
    max_chars: int,
) -> tuple[str, list[str]]:
    """Collect bounded, secret-safe file excerpts matching path_patterns."""
    resolved_files: list[pathlib.Path] = []
    seen: set[pathlib.Path] = set()
    root_resolved = repo_root.resolve()

    for pattern in path_patterns:
        candidate = repo_root / pattern
        matches: list[pathlib.Path]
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
    per_file_cap = max(1500, max_chars // max(len(resolved_files), 1))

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


def build_chat_payload(
    registry: dict[str, Any],
    task_name: str,
    repo_root: pathlib.Path,
    custom_prompt: str = "",
    model_override: str = "",
    max_tokens_override: int | None = None,
    extra_paths: list[str] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Build an OpenAI-compatible chat/completions request payload."""
    tasks: dict[str, Any] = registry["tasks"]
    if task_name == "custom":
        if not custom_prompt.strip():
            raise ValueError("--prompt is required when --task custom is selected")
        spec: dict[str, Any] = {
            "description": "Custom DeepSeek task",
            "prompt": custom_prompt.strip(),
            "paths": extra_paths or _custom_context_paths(repo_root),
        }
    else:
        if task_name not in tasks:
            available = ", ".join(sorted(tasks))
            raise KeyError(f"Unknown task '{task_name}'. Available: {available}")
        spec = dict(tasks[task_name])

    paths = list(spec.get("paths", []))
    if extra_paths:
        paths.extend(extra_paths)

    max_chars = int(registry.get("max_context_chars", 24000))
    context_text, included_files = collect_context(repo_root, paths, max_chars)

    task_prompt = str(spec["prompt"]).strip()
    if task_name != "custom" and custom_prompt.strip():
        task_prompt = f"{task_prompt}\n\nAdditional focus:\n{custom_prompt.strip()}"

    user_parts = [
        f"Configured DeepSeek Task: `{task_name}`",
        f"Objective:\n{task_prompt}",
    ]
    if context_text:
        user_parts.append(f"Repository Context:\n\n{context_text}")

    model = (
        model_override.strip()
        or os.environ.get("DEEPSEEK_TASK_MODEL", "").strip()
        or str(
            spec.get("model") or registry.get("default_model", "deepseek-v4.1-flash")
        )
    )
    max_tokens = (
        max_tokens_override
        if max_tokens_override is not None
        else int(spec.get("max_tokens") or registry.get("default_max_tokens", 1800))
    )
    temperature = float(
        spec.get("temperature", registry.get("default_temperature", 0.2))
    )
    system_prompt = str(
        spec.get("system_prompt")
        or registry.get(
            "system_prompt",
            "You are a senior software engineer analyzing this repository.",
        )
    ).strip()

    payload: dict[str, Any] = {
        "model": model,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": "\n\n".join(user_parts)},
        ],
    }
    return payload, included_files


def invoke_chat_completion(
    base_url: str,
    payload: dict[str, Any],
    api_key: str = "",
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """POST payload to `{base_url}/chat/completions` and return parsed JSON."""
    endpoint = f"{base_url.rstrip('/')}/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "ai-deepseek-task-runner/1.0",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw)
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(
            f"DeepSeek endpoint HTTP {exc.code} from {endpoint}: {err_body}"
        ) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(
            f"Failed to reach DeepSeek endpoint {endpoint}: {exc.reason}"
        ) from exc


def extract_response_content(response: dict[str, Any]) -> str:
    """Extract assistant message text from an OpenAI chat completion response."""
    choices = response.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ValueError("Response contained no choices")
    message = choices[0].get("message") or {}
    raw_content = message.get("content")
    if isinstance(raw_content, str) and raw_content.strip():
        return raw_content.strip()
    reasoning = message.get("reasoning_content")
    if isinstance(reasoning, str) and reasoning.strip():
        return reasoning.strip()
    raise ValueError("Response assistant message content was empty")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run a configured DeepSeek task against the repository."
    )
    parser.add_argument(
        "--config",
        default=DEFAULT_CONFIG_PATH,
        help="Path to deepseek-tasks.yml",
    )
    parser.add_argument(
        "--repo-root",
        default=".",
        help="Repository root directory",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="List all configured tasks and exit",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON for --list or --dry-run",
    )
    parser.add_argument(
        "--task",
        default="",
        help=(
            "Configured task name (or 'custom' with --prompt). Defaults to "
            "'repo-health-audit' when present, otherwise the first configured task."
        ),
    )
    parser.add_argument(
        "--prompt",
        default="",
        help="Custom prompt (required for --task custom; appended otherwise)",
    )
    parser.add_argument(
        "--paths",
        default="",
        help="Optional comma-separated extra file paths or globs",
    )
    parser.add_argument(
        "--base-url",
        default="",
        help="OpenAI-compatible base URL (overrides DEEPSEEK_TASK_BASE_URL)",
    )
    parser.add_argument(
        "--model",
        default="",
        help="Model override (overrides DEEPSEEK_TASK_MODEL and config)",
    )
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=None,
        help="Max completion tokens override",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="HTTP timeout in seconds",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Build context and payload without calling the remote model",
    )
    parser.add_argument(
        "--output",
        default="",
        help="Optional path to write the rendered Markdown report",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    repo_root = pathlib.Path(args.repo_root).resolve()
    config_path = pathlib.Path(args.config)
    if not config_path.is_absolute():
        config_path = repo_root / config_path

    registry = load_task_registry(config_path)

    if args.list:
        summary = [
            {
                "name": name,
                "model": spec.get("model", registry.get("default_model")),
                "description": spec.get("description", ""),
                "paths": spec.get("paths", []),
            }
            for name, spec in sorted(registry["tasks"].items())
        ]
        if args.json:
            print(json.dumps(summary, indent=2))
        else:
            for item in summary:
                print(f"- {item['name']} ({item['model']}): {item['description']}")
        return 0

    task_name = args.task.strip() or default_task_name(registry)
    extra_paths = [p.strip() for p in args.paths.split(",") if p.strip()]
    payload, included_files = build_chat_payload(
        registry=registry,
        task_name=task_name,
        repo_root=repo_root,
        custom_prompt=args.prompt,
        model_override=args.model,
        max_tokens_override=args.max_tokens,
        extra_paths=extra_paths,
    )

    base_url = (
        args.base_url.strip()
        or os.environ.get("DEEPSEEK_TASK_BASE_URL", "").strip()
        or str(registry.get("default_base_url", "http://127.0.0.1:4141/v1"))
    )
    api_key = (
        os.environ.get("DEEPSEEK_TASK_API_KEY", "").strip()
        or os.environ.get("OPENCODE_API_KEY", "").strip()
    )

    if args.dry_run:
        preview = {
            "task": task_name,
            "model": payload["model"],
            "base_url": base_url,
            "max_tokens": payload["max_tokens"],
            "included_files": included_files,
            "user_prompt_chars": len(payload["messages"][1]["content"]),
        }
        print(json.dumps(preview, indent=2))
        return 0

    response = invoke_chat_completion(
        base_url=base_url,
        payload=payload,
        api_key=api_key,
        timeout_seconds=args.timeout,
    )
    content = extract_response_content(response)
    usage = response.get("usage", {})
    usage_note = (
        f"tokens={usage.get('total_tokens', 'n/a')} "
        f"(prompt={usage.get('prompt_tokens', 'n/a')}, "
        f"completion={usage.get('completion_tokens', 'n/a')})"
    )
    rendered = (
        f"## DeepSeek Configured Task: `{task_name}`\n\n"
        f"- **Model:** `{payload['model']}`\n"
        f"- **Context files ({len(included_files)}):** "
        f"{', '.join(f'`{f}`' for f in included_files) or 'none'}\n"
        f"- **Usage:** {usage_note}\n\n"
        f"{content}\n"
    )
    if args.output:
        out_path = pathlib.Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered, encoding="utf-8")
    print(rendered)
    return 0


if __name__ == "__main__":
    sys.exit(main())
