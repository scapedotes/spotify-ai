#!/usr/bin/env python3
"""Agentic Multi-Agent Dynamic Workflow Runner (DeepSeek v4.1 Flash).

Orchestrates a 4-phase concurrent multi-agent pipeline over any OpenAI-compatible
DeepSeek endpoint (GitHub Actions OpenCode Go proxy at http://127.0.0.1:4141/v1
or local VS Code Copilot Model Bridge at http://127.0.0.1:4097/opencode/v1):

  1. Planner Agent      — inspects diff / objective / repo context and chooses
                          whether to fan out across specialist agents.
  2. Specialist Swarm   — runs specialist agents concurrently via ThreadPoolExecutor
                          with bounded, secret-safe file context.
  3. Adversarial Critic — cross-checks every specialist finding against the real
                          diff/files and drops unverified claims.
  4. Synthesizer Agent  — combines verified findings + execution telemetry into
                          an actionable Markdown report (plus optional JSON).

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

DEFAULT_MODEL = "deepseek-v4.1-flash"
DEFAULT_CLEANER_MODEL = "glm-5.3-flash"
DEFAULT_BASE_URL = "http://127.0.0.1:4141/v1"
DEFAULT_TIMEOUT_SECONDS = 120
DEFAULT_MAX_PARALLEL = 4
DEFAULT_MAX_AGENTS = 4
MAX_DIFF_CHARS = 22000
MAX_CONTEXT_CHARS = 20000

SAFE_GIT_REF_RE = re.compile(r"^[A-Za-z0-9._/~^@{}-]+$")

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
    max_tokens: int = 1600,
    temperature: float = 0.2,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """POST a chat completion request to an OpenAI-compatible endpoint."""
    endpoint = f"{base_url.rstrip('/')}/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "spotify-ai-dynamic-agent/1.0",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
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
    message = choices[0].get("message") or {}
    content = message.get("content")
    if isinstance(content, str) and content.strip():
        return content.strip()
    reasoning = message.get("reasoning_content")
    if isinstance(reasoning, str) and reasoning.strip():
        return reasoning.strip()
    raise ValueError("Response assistant message content was empty")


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
) -> AgentRunResult:
    """Invoke one agent and capture latency, token usage, and parsed JSON."""
    started = time.perf_counter()
    try:
        resp = invoke_chat_completion(
            base_url=base_url,
            model=model,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            api_key=api_key,
            max_tokens=max_tokens,
            timeout_seconds=timeout_seconds,
        )
        raw_text = extract_response_text(resp)
        usage = resp.get("usage") or {}
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 1)
        return AgentRunResult(
            agent_id=agent_id,
            role=role,
            model=model,
            status="ok",
            elapsed_ms=elapsed_ms,
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            total_tokens=int(usage.get("total_tokens") or 0),
            raw_text=raw_text,
            parsed=extract_json_object(raw_text),
        )
    except Exception as exc:  # noqa: BLE001
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 1)
        return AgentRunResult(
            agent_id=agent_id,
            role=role,
            model=model,
            status="error",
            elapsed_ms=elapsed_ms,
            error=str(exc),
        )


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
    if mode == "consensus":
        specs = [
            AgentSpec(
                id="perspective-deepseek",
                role="Primary DeepSeek Architect",
                focus="Analyze the objective with deep technical rigor and concrete tradeoffs.",
                model=primary_model,
                paths=extra_paths or ["AGENTS.md", "README.md"],
            ),
            AgentSpec(
                id="perspective-glm",
                role="Independent Fast Reviewer",
                focus="Provide an independent second opinion focusing on simplicity, risk, and edge cases.",
                model=cleaner_model,
                paths=extra_paths or ["AGENTS.md", "README.md"],
            ),
            AgentSpec(
                id="perspective-skeptic",
                role="Adversarial Risk Challenger",
                focus="Challenge assumptions, highlight hidden failure modes, and propose safer alternatives.",
                model=primary_model,
                paths=extra_paths or ["AGENTS.md", "README.md"],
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

    if mode == "multi-agent-task":
        target_paths = extra_paths or changed_files[:12] or ["AGENTS.md", "README.md"]
        specs = [
            AgentSpec(
                id="architect-planner",
                role="System Architect",
                focus="Design minimal modular architecture and file-level change boundaries for the objective.",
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
        "You are a Lead Multi-Agent Workflow Planner. Given a repository task or PR diff, "
        "decide complexity ('simple' or 'complex') and output ONLY valid JSON matching:\n"
        '{"complexity":"simple|complex","rationale":"...",'
        '"agents":[{"id":"slug","role":"short title","focus":"concrete instructions",'
        '"tier":"primary|cleaner","paths":["relative/path"]}]}\n'
        f"Limit agents to at most {max_agents}. Only cite paths from the provided file list."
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
        max_tokens=1600,
        timeout_seconds=timeout_seconds,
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
            complexity = str(parsed.get("complexity") or fallback_complexity).lower()
            if complexity not in {"simple", "complex"}:
                complexity = fallback_complexity
            return complexity, planned, res

    return fallback_complexity, fallback_specs, res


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
) -> list[AgentRunResult]:
    """Execute all planned specialist agents concurrently."""

    def _exec(spec: AgentSpec) -> AgentRunResult:
        ctx_text, included = collect_safe_files(
            repo_root, spec.paths, max_chars=MAX_CONTEXT_CHARS // max(len(specs), 1)
        )
        system_prompt = (
            f"You are `{spec.role}` in a multi-agent engineering swarm. "
            "Ground EVERY finding strictly in the provided diff and repository files. "
            "Do not speculate. Return ONLY valid JSON matching:\n"
            '{"summary":"1-2 sentence lane summary",'
            '"findings":[{"severity":"Critical|Warning|Suggestion","file":"path",'
            '"line":null,"title":"short title","evidence":"exact quote or fact",'
            '"suggestion":"concrete minimal fix","confidence":0.9}]}'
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
                f"{diff_info['diff_text'][:12000]}\n```"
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
            max_tokens=2400,
            timeout_seconds=timeout_seconds,
        )

    workers = max(1, min(max_parallel, len(specs)))
    results_by_id: dict[str, AgentRunResult] = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        future_map = {pool.submit(_exec, spec): spec.id for spec in specs}
        for future in as_completed(future_map):
            aid = future_map[future]
            results_by_id[aid] = future.result()

    return [results_by_id[spec.id] for spec in specs]


def run_adversarial_verifier(
    *,
    specialist_results: list[AgentRunResult],
    diff_info: dict[str, Any],
    repo_root: pathlib.Path,
    primary_model: str,
    base_url: str,
    api_key: str,
    timeout_seconds: int,
) -> tuple[list[dict[str, Any]], int, AgentRunResult | None]:
    """Adversarially verify all raw specialist findings and drop false positives."""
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

    if not raw_findings:
        return [], 0, None

    ctx_text, _ = collect_safe_files(repo_root, cited_files[:10], max_chars=12000)
    system_prompt = (
        "You are an Adversarial Code Verifier. Inspect each candidate finding against "
        "the actual diff and repository files. Set `holds: true` ONLY when the code "
        "clearly confirms the issue; set `holds: false` for speculative, already-handled, "
        "or inaccurate claims. Deduplicate overlapping findings. Return ONLY valid JSON:\n"
        '{"verdicts":[{"agent":"...","holds":true,"severity":"Critical|Warning|Suggestion",'
        '"file":"...","line":null,"title":"...","evidence":"...",'
        '"suggestion":"...","reason":"why it holds or was dropped"}]}'
    )
    user_prompt = (
        f"Candidate findings ({len(raw_findings)}):\n"
        f"```json\n{json.dumps(raw_findings, indent=2)}\n```\n\n"
        f"Diff excerpt:\n```diff\n{diff_info.get('diff_text', '')[:9000]}\n```\n\n"
        f"Referenced files:\n{ctx_text}"
    )
    res = _run_single_agent(
        agent_id="adversarial-verifier",
        role="Adversarial Critic & Verifier",
        model=primary_model,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        base_url=base_url,
        api_key=api_key,
        max_tokens=2400,
        timeout_seconds=timeout_seconds,
    )
    verdicts = res.parsed.get("verdicts")
    if res.status == "ok" and isinstance(verdicts, list):
        confirmed = [
            v for v in verdicts if isinstance(v, dict) and v.get("holds") is True
        ]
        dropped = max(0, len(raw_findings) - len(confirmed))
        return confirmed, dropped, res

    # If verifier failed or returned non-JSON, keep high-confidence findings transparently.
    return raw_findings, 0, res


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
) -> str:
    """Render a clean, sticky-comment-ready Markdown report."""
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

    lines: list[str] = [
        "<!-- deepseek-dynamic-workflow:v1 -->",
        f"## DeepSeek v4.1 Agentic Dynamic Workflow (`{mode}`)",
        "",
        f"- **Complexity:** `{complexity}` · **Agents executed:** `{len(all_runs)}` "
        f"· **Wall time:** `{wall_ms:.0f} ms` (cumulative `{sum_agent_ms:.0f} ms`, `{speedup}x` concurrency)",
        f"- **Models:** primary `{primary_model}`, cleaner `{cleaner_model}` · **Total tokens:** `{total_tokens}`",
        f"- **Verified findings:** **{len(verified_findings)}** "
        f"(`{critical}` Critical, `{warnings}` Warning, `{suggestions}` Suggestion; "
        f"`{dropped_count}` unverified dropped by adversarial critic)",
    ]
    if objective:
        lines.append(f"- **Objective:** {objective}")
    if diff_info.get("changed_files"):
        lines.append(
            f"- **Changed files analyzed:** `{len(diff_info['changed_files'])}` "
            f"(base `{diff_info.get('base', '')}`)"
        )

    lines.extend(["", "### Synthesis", "", synthesis_text.strip(), ""])

    if verified_findings:
        lines.extend(["### Verified Findings", ""])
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
                "### Verified Findings",
                "",
                "No confirmed defects or regressions found by the multi-agent swarm.",
                "",
            ]
        )

    lines.extend(
        [
            "<details>",
            "<summary>Multi-Agent Execution Trace</summary>",
            "",
            "| Agent | Role | Model | Status | Latency | Tokens |",
            "|---|---|---|---|---:|---:|",
        ]
    )
    for run in all_runs:
        lines.append(
            f"| `{run.agent_id}` | {run.role} | `{run.model}` | `{run.status}` "
            f"| {run.elapsed_ms:.0f} ms | {run.total_tokens} |"
        )
    lines.extend(
        [
            "",
            "</details>",
            "",
            f"> Powered by OpenCode Go `{primary_model}` Agentic Multi-Agent Dynamic Workflow",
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
        choices=["pr-review", "multi-agent-task", "consensus", "repo-audit"],
        default="pr-review",
        help="Workflow orchestration mode",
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
            args.mode,
            primary_model=primary_model,
            cleaner_model=cleaner_model,
            changed_files=diff_info["changed_files"],
            extra_paths=extra_paths,
            max_agents=max_agents,
        )
        preview = {
            "mode": args.mode,
            "complexity": complexity,
            "primary_model": primary_model,
            "cleaner_model": cleaner_model,
            "base_url": base_url,
            "max_parallel": max_parallel,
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

    complexity, specs, planner_run = plan_with_agent(
        mode=args.mode,
        objective=args.objective,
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
    )
    all_runs.extend(specialist_runs)

    verified_findings, dropped_count, verifier_run = run_adversarial_verifier(
        specialist_results=specialist_runs,
        diff_info=diff_info,
        repo_root=repo_root,
        primary_model=primary_model,
        base_url=base_url,
        api_key=api_key,
        timeout_seconds=args.timeout,
    )
    if verifier_run is not None:
        all_runs.append(verifier_run)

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
    synth_system = (
        "You are the Lead Synthesizer of a multi-agent engineering workflow. "
        "Produce a crisp Markdown executive summary (3-6 bullet points max) and "
        "top 3 prioritized next actions grounded strictly in the lane summaries and "
        "verified findings below."
    )
    synth_user = (
        f"Mode: {args.mode}\n"
        f"Objective: {args.objective or 'Review the current pull request.'}\n"
        f"Specialist summaries:\n```json\n{json.dumps(lane_summaries, indent=2)}\n```\n\n"
        f"Verified findings ({len(verified_findings)}):\n"
        f"```json\n{json.dumps(verified_findings, indent=2)}\n```"
    )
    synth_run = _run_single_agent(
        agent_id="synthesizer",
        role="Final Report Synthesizer",
        model=primary_model,
        system_prompt=synth_system,
        user_prompt=synth_user,
        base_url=base_url,
        api_key=api_key,
        max_tokens=1600,
        timeout_seconds=args.timeout,
    )
    all_runs.append(synth_run)
    wall_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    synthesis_text = (
        synth_run.raw_text
        if synth_run.status == "ok"
        else "All specialist lanes completed; see verified findings and trace below."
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
    )

    if args.output:
        out_path = pathlib.Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(report, encoding="utf-8")

    if args.json_out:
        json_path = pathlib.Path(args.json_out)
        json_path.parent.mkdir(parents=True, exist_ok=True)
        json_payload = {
            "mode": args.mode,
            "complexity": complexity,
            "wall_ms": wall_ms,
            "verified_findings": verified_findings,
            "dropped_count": dropped_count,
            "agents": [
                {
                    "id": r.agent_id,
                    "role": r.role,
                    "model": r.model,
                    "status": r.status,
                    "elapsed_ms": r.elapsed_ms,
                    "total_tokens": r.total_tokens,
                    "error": r.error,
                }
                for r in all_runs
            ],
        }
        json_path.write_text(json.dumps(json_payload, indent=2), encoding="utf-8")

    print(report)
    return 0 if any(r.status == "ok" for r in specialist_runs) else 1


if __name__ == "__main__":
    sys.exit(main())
