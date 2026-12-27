#!/usr/bin/env python3
"""Antigravity PreToolUse safety guardrail hook for spotrecap-mesh.

Reads camelCase protojson hook input from stdin and emits camelCase protojson
decision JSON on stdout (``{"decision": "allow"}`` or
``{"decision": "deny", "reason": "..."}``).

Blocks:
1. Direct pushes to ``master`` or ``main`` (feature branches + PRs only).
2. Destructive operations touching protected ``major-vps`` Nextcloud AIO
   workloads (``nextcloud``, ``mariadb``, ``redis``).
3. Hardcoded secret patterns in file writes or shell commands.
"""

import json
import re
import sys
from typing import Any

_DIRECT_MASTER_PUSH_RE = re.compile(
    r"\bgit\s+push\b[^\n]*\b(?:origin\s+)?(?:HEAD:)?(?:master|main)\b",
    re.IGNORECASE,
)

_PROTECTED_MAJOR_VPS_RE = re.compile(
    r"(?:docker\s+(?:rm|stop|kill|restart|compose\s+down)|systemctl\s+(?:stop|restart|disable))"
    r"[^\n]*(?:nextcloud|mariadb|redis|dokploy)",
    re.IGNORECASE,
)

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"gh[oprsu]_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"sk-[A-Za-z0-9_-]{24,}"),
    re.compile(r"AIza[0-9A-Za-z_-]{20,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)


def evaluate_hook_payload(payload: dict[str, Any]) -> dict[str, str]:
    """Evaluate a PreToolUse hook payload and return an allow/deny decision."""
    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, dict):
        return {"decision": "allow"}

    tool_name = str(tool_call.get("name") or "")
    args = tool_call.get("args")
    serialized = json.dumps(args, ensure_ascii=False) if args is not None else ""

    if tool_name == "run_command":
        cmd = (
            str(args.get("CommandLine") or args.get("command") or "")
            if isinstance(args, dict)
            else serialized
        )
        if _DIRECT_MASTER_PUSH_RE.search(cmd):
            return {
                "decision": "deny",
                "reason": "Blocked direct push to master/main; push a feature branch and open a PR instead.",
            }
        if _PROTECTED_MAJOR_VPS_RE.search(cmd):
            return {
                "decision": "deny",
                "reason": "Blocked destructive command targeting protected major-vps Nextcloud AIO / database / Dokploy workloads.",
            }

    for pattern in _SECRET_PATTERNS:
        if pattern.search(serialized):
            return {
                "decision": "deny",
                "reason": f"Blocked potential hardcoded secret matching {pattern.pattern!r}.",
            }

    return {"decision": "allow"}


def main() -> int:
    """Read hook JSON from stdin and write camelCase decision JSON to stdout."""
    raw = sys.stdin.read().strip()
    if not raw:
        print(json.dumps({"decision": "allow"}))
        return 0
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        print(json.dumps({"decision": "allow"}))
        return 0
    result = evaluate_hook_payload(payload if isinstance(payload, dict) else {})
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
