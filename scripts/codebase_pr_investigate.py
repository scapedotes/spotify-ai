#!/usr/bin/env python3
"""Stdlib-only read-only PR investigation for GitHub Actions fallback usage."""

import argparse
import json
import os
from pathlib import Path

from spotify_ai.orchestration.analyzer import investigate_pull_request
from spotify_ai.orchestration.github import GitHubClient


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only PR investigation")
    parser.add_argument("--repo", required=True)
    parser.add_argument("--pr", required=True, type=int)
    parser.add_argument("--token", default="")
    parser.add_argument("--output", default="")
    args = parser.parse_args()
    token = args.token or os.getenv("GITHUB_TOKEN", "") or os.getenv("GH_TOKEN", "")
    context = GitHubClient(token=token).fetch_pull_request_context(args.repo, args.pr)
    result = investigate_pull_request(context)
    payload = json.dumps(result, indent=2)
    if args.output:
        Path(args.output).write_text(payload + "\n")
    print(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
