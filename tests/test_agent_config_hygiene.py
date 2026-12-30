"""Static hygiene checks for custom agent / workflow definitions.

Runs under pytest, or directly: ``python tests/test_agent_config_hygiene.py``.
Catches the issues found in the 2026-12-30 agent health check: duplicate
agent names, agent files without name/description, and unparseable JSON
config for workflows, plugins and MCP servers.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENT_GLOBS = (".github/agents/*.agent.md", ".agents/agents/*.md")
JSON_GLOBS = (
    ".github/copilot-workflows/*.json",
    ".agents/plugins/**/*.json",
    ".github/codebase-orchestrator-app-manifest.json",
    ".mcp.json.example",
)
FRONT_MATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.S)


def _agent_files() -> list[Path]:
    return sorted(p for g in AGENT_GLOBS for p in ROOT.glob(g))


def _front_matter(path: Path) -> dict[str, str]:
    m = FRONT_MATTER.match(path.read_text(encoding="utf-8"))
    if not m:
        return {}
    out = {}
    for line in m.group(1).splitlines():
        k, sep, v = line.partition(":")
        if sep and not line.startswith((" ", "\t", "-")):
            out[k.strip()] = v.strip().strip("'\"")
    return out


def test_agent_files_have_name_and_description():
    missing = [
        str(p.relative_to(ROOT))
        for p in _agent_files()
        if not (_front_matter(p).get("name") and _front_matter(p).get("description"))
    ]
    assert not missing, f"agent files missing name/description: {missing}"


def test_agent_names_are_unique():
    by_name: dict[str, list[str]] = defaultdict(list)
    for p in _agent_files():
        name = _front_matter(p).get("name")
        if name:
            by_name[name].append(str(p.relative_to(ROOT)))
    dupes = {n: f for n, f in by_name.items() if len(f) > 1}
    assert not dupes, f"duplicate agent names: {dupes}"


def test_agent_json_configs_parse():
    bad = []
    for g in JSON_GLOBS:
        for p in ROOT.glob(g):
            try:
                json.loads(p.read_text(encoding="utf-8"))
            except ValueError as exc:
                bad.append(f"{p.relative_to(ROOT)}: {exc}")
    assert not bad, "invalid JSON:\n" + "\n".join(bad)


if __name__ == "__main__":
    for fn in (test_agent_files_have_name_and_description, test_agent_names_are_unique, test_agent_json_configs_parse):
        fn()
        print("PASS", fn.__name__)
