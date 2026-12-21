#!/usr/bin/env python3
"""Command-line entry point for the Codebase Orchestrator services."""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import uvicorn

from spotify_ai.orchestration.analyzer import investigate_pull_request
from spotify_ai.orchestration.config import OrchestratorSettings
from spotify_ai.orchestration.github import GitHubClient
from spotify_ai.orchestration.mcp_bridge import create_mcp_bridge_app
from spotify_ai.orchestration.store import OrchestratorStore
from spotify_ai.orchestration.webhook import create_orchestrator_app
from spotify_ai.orchestration.worker import OrchestratorWorker


def cmd_serve_webhook(args: argparse.Namespace) -> int:
    settings = OrchestratorSettings.from_env()
    store = OrchestratorStore(args.db or settings.db_path)
    app = create_orchestrator_app(store)
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


def cmd_serve_bridge(args: argparse.Namespace) -> int:
    settings = OrchestratorSettings.from_env()
    store = OrchestratorStore(args.db or settings.db_path)
    app = create_mcp_bridge_app(store=store)
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


def cmd_worker(args: argparse.Namespace) -> int:
    settings = OrchestratorSettings.from_env()
    store = OrchestratorStore(args.db or settings.db_path)
    client = GitHubClient(token=settings.github_token)
    worker = OrchestratorWorker(
        store,
        github_client=client,
        worker_id=args.worker_id or None,
        repo_concurrency=settings.repo_concurrency,
        max_concurrent_jobs=settings.max_concurrent_jobs,
        lease_seconds=settings.lease_seconds,
        retry_backoff_seconds=settings.retry_backoff_seconds,
        cost_budget_units=settings.cost_budget_units,
    )
    if args.once:
        processed = worker.run_once()
        print(json.dumps({"processed": processed}))
        return 0
    processed = worker.run_forever(poll_interval=args.poll_interval)
    print(json.dumps({"processed": processed}))
    return 0


def cmd_investigate(args: argparse.Namespace) -> int:
    settings = OrchestratorSettings.from_env()
    client = GitHubClient(token=settings.github_token)
    context = client.fetch_pull_request_context(args.repo, args.pr)
    result = investigate_pull_request(context)
    payload = json.dumps(result, indent=2)
    if args.output:
        Path(args.output).write_text(payload + "\n")
    print(payload)
    return 0


def cmd_trigger(args: argparse.Namespace) -> int:
    settings = OrchestratorSettings.from_env()
    api_url = (args.api_url or os.getenv("ORCHESTRATOR_API_URL", "")).rstrip("/")
    token = args.token or settings.worker_token
    if api_url:
        if not token:
            print(
                "ORCHESTRATOR_WORKER_TOKEN (or --token) is required for remote control"
            )
            return 1
        headers = {"Authorization": f"Bearer {token}"}
        if args.action == "status":
            request = urllib.request.Request(
                f"{api_url}/api/triggers/github", headers=headers, method="GET"
            )
        else:
            body = json.dumps(
                {
                    "enabled": args.action == "enable",
                    "actor": args.actor,
                }
            ).encode()
            request = urllib.request.Request(
                f"{api_url}/api/triggers/github/state",
                data=body,
                headers={**headers, "Content-Type": "application/json"},
                method="POST",
            )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                print(response.read().decode("utf-8"))
            return 0
        except urllib.error.HTTPError as exc:
            print(exc.read().decode("utf-8")[:1000])
            return 1
    store = OrchestratorStore(args.db or settings.db_path)
    if args.action == "status":
        state: dict[str, Any] = store.get_trigger("github", default_enabled=True)
        state["secret_configured"] = bool(settings.github_webhook_secret)
        print(json.dumps({"trigger": state}, indent=2))
        return 0
    state = store.set_trigger(
        "github",
        args.action == "enable",
        actor=args.actor,
        metadata={"source": "cli"},
    )
    state["secret_configured"] = bool(settings.github_webhook_secret)
    print(json.dumps({"trigger": state}, indent=2))
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    settings = OrchestratorSettings.from_env()
    store = OrchestratorStore(args.db or settings.db_path)
    print(json.dumps(store.stats(), indent=2))
    return 0


def cmd_audit(args: argparse.Namespace) -> int:
    settings = OrchestratorSettings.from_env()
    store = OrchestratorStore(args.db or settings.db_path)
    events: list[dict[str, Any]] = store.list_audit(repo=args.repo, limit=args.limit)
    print(json.dumps(events, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Codebase Orchestrator services")
    sub = parser.add_subparsers(dest="command", required=True)

    webhook = sub.add_parser(
        "serve-webhook", help="Run the GitHub webhook / worker API"
    )
    webhook.add_argument("--host", default="127.0.0.1")
    webhook.add_argument("--port", type=int, default=8090)
    webhook.add_argument("--db", default="")
    webhook.set_defaults(func=cmd_serve_webhook)

    bridge = sub.add_parser(
        "serve-bridge", help="Run the authenticated VS Code MCP bridge"
    )
    bridge.add_argument("--host", default="127.0.0.1")
    bridge.add_argument("--port", type=int, default=8091)
    bridge.add_argument("--db", default="")
    bridge.set_defaults(func=cmd_serve_bridge)

    worker = sub.add_parser("worker", help="Run the external orchestration worker")
    worker.add_argument("--db", default="")
    worker.add_argument("--once", action="store_true")
    worker.add_argument("--poll-interval", type=float, default=1.0)
    worker.add_argument("--worker-id", default="")
    worker.set_defaults(func=cmd_worker)

    investigate = sub.add_parser(
        "investigate", help="Read-only local PR investigation (no writes)"
    )
    investigate.add_argument("--repo", required=True)
    investigate.add_argument("--pr", required=True, type=int)
    investigate.add_argument("--output", default="")
    investigate.set_defaults(func=cmd_investigate)

    trigger = sub.add_parser(
        "trigger", help="Enable, disable, or inspect the GitHub PR trigger"
    )
    trigger.add_argument("action", choices=["status", "enable", "disable"])
    trigger.add_argument("--db", default="")
    trigger.add_argument("--api-url", default="")
    trigger.add_argument("--token", default="")
    trigger.add_argument("--actor", default="cli")
    trigger.set_defaults(func=cmd_trigger)

    stats = sub.add_parser("stats", help="Print queue, knowledge, and audit stats")
    stats.add_argument("--db", default="")
    stats.set_defaults(func=cmd_stats)

    audit = sub.add_parser("audit", help="Print recent audit events")
    audit.add_argument("--repo", default="")
    audit.add_argument("--limit", type=int, default=50)
    audit.add_argument("--db", default="")
    audit.set_defaults(func=cmd_audit)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
