"""Configuration for the Codebase Orchestrator services."""

import os
import shlex
from dataclasses import dataclass


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_command(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    return tuple(shlex.split(raw))


@dataclass(frozen=True, slots=True)
class OrchestratorSettings:
    """Runtime settings loaded from environment variables."""

    db_path: str = "data/orchestrator/orchestrator.db"
    github_token: str = ""
    github_webhook_secret: str = ""
    worker_token: str = ""
    mcp_bridge_token: str = ""
    mcp_command: tuple[str, ...] = (
        "npx",
        "-y",
        "@microsoft/copilot-studio-mcp@latest",
    )
    repo_concurrency: int = 1
    max_concurrent_jobs: int = 2
    lease_seconds: int = 300
    retry_backoff_seconds: int = 60
    cost_budget_units: float = 50.0

    @classmethod
    def from_env(cls) -> "OrchestratorSettings":
        defaults = cls()
        return cls(
            db_path=os.getenv("ORCHESTRATOR_DB_PATH") or defaults.db_path,
            github_token=(os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN") or ""),
            github_webhook_secret=os.getenv("GITHUB_WEBHOOK_SECRET") or "",
            worker_token=os.getenv("ORCHESTRATOR_WORKER_TOKEN") or "",
            mcp_bridge_token=os.getenv("VSCODE_MCP_BRIDGE_TOKEN") or "",
            mcp_command=_env_command("VSCODE_MCP_COMMAND", defaults.mcp_command),
            repo_concurrency=_env_int(
                "ORCHESTRATOR_REPO_CONCURRENCY", defaults.repo_concurrency
            ),
            max_concurrent_jobs=_env_int(
                "ORCHESTRATOR_MAX_CONCURRENT_JOBS", defaults.max_concurrent_jobs
            ),
            lease_seconds=_env_int(
                "ORCHESTRATOR_LEASE_SECONDS", defaults.lease_seconds
            ),
            retry_backoff_seconds=_env_int(
                "ORCHESTRATOR_RETRY_BACKOFF_SECONDS", defaults.retry_backoff_seconds
            ),
            cost_budget_units=_env_float(
                "ORCHESTRATOR_COST_BUDGET_UNITS", defaults.cost_budget_units
            ),
        )
