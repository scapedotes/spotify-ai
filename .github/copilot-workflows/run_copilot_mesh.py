#!/usr/bin/env python3
"""Run the editable Copilot Mesh workflow from .github/copilot-workflows/copilot-mesh.json.

Usage:
  python3 .github/copilot-workflows/run_copilot_mesh.py "Your objective"
  python3 .github/copilot-workflows/run_copilot_mesh.py "objective" --approve-implement
  python3 .github/copilot-workflows/run_copilot_mesh.py "objective" --with-studio
"""

import argparse
import json
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG = Path(__file__).resolve().parent / "copilot-mesh.json"


def dependency_order(steps: dict[str, dict]) -> list[str]:
    order: list[str] = []

    def visit(sid: str, seen: set[str] | None = None) -> None:
        seen = seen or set()
        if sid in seen:
            return
        seen.add(sid)
        for dep in steps[sid].get("depends_on", []):
            visit(dep, seen)
        if sid not in order:
            order.append(sid)

    for sid in steps:
        visit(sid)
    return order


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("objective")
    parser.add_argument("--approve-implement", action="store_true")
    parser.add_argument("--with-studio", action="store_true")
    parser.add_argument("--output", default="/tmp/copilot-mesh-run.json")
    args = parser.parse_args()

    cfg = json.loads(CONFIG.read_text())
    steps = {s["id"]: s for s in cfg["steps"]}
    order = dependency_order(steps)
    print("ORDER", order)

    results: dict[str, dict] = {}
    for sid in order:
        step = steps[sid]
        agent = step["agent"]
        if agent == "copilot-studio" and not args.with_studio:
            print(f"--- {sid}: SKIPPED (use --with-studio to run Copilot Studio step)")
            results[sid] = {"status": "skipped_requires_with_studio", "agent": agent}
            continue
        if step.get("approval_required") and not args.approve_implement:
            print(
                f"--- {sid}: BLOCKED at approval gate (use --approve-implement to proceed)"
            )
            results[sid] = {"status": "blocked_by_approval_gate", "agent": agent}
            continue
        deps = step.get("depends_on", [])
        if any(results.get(d, {}).get("status") != "ok" for d in deps):
            print(f"--- {sid}: SKIPPED (dependency blocked)")
            results[sid] = {"status": "skipped_dependency", "agent": agent}
            continue
        prompt = f"{step['task']} Objective: {args.objective}"
        for dep in deps:
            excerpt = " ".join(results[dep].get("output", "").split())[:350]
            prompt += f" Context from {dep}: {excerpt}"
        started = time.time()
        proc = subprocess.run(
            ["copilot", "--agent", agent, "--allow-all", "-p", prompt],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=180,
        )
        lines = [
            line
            for line in (proc.stdout or "").splitlines()
            if not line.strip().startswith(
                ("Changes", "Duration", "Tokens", "Resume", "MCP servers")
            )
        ]
        clean = "\n".join(lines[-25:]).strip()
        status = "ok" if proc.returncode == 0 else f"rc{proc.returncode}"
        results[sid] = {
            "status": status,
            "agent": agent,
            "model": step.get("model"),
            "seconds": round(time.time() - started, 1),
            "output": clean,
        }
        print(f"--- {sid} agent={agent} status={status} {results[sid]['seconds']}s")
        print(clean[:900])
        print()

    Path(args.output).write_text(
        json.dumps({"objective": args.objective, "results": results}, indent=2)
    )
    print("Saved", args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
