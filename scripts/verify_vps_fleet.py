#!/usr/bin/env python3
"""Verify the public surfaces and SSH service health of the Replica VPS fleet.

Stdlib only. Exits 0 only when every probe passes.
"""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from typing import Any, Callable

FLEET_MANIFEST_PATH = (
    Path(__file__).resolve().parents[1] / "config" / "fleet" / "vps-fleet.json"
)


def load_fleet_manifest(path: Path = FLEET_MANIFEST_PATH) -> dict[str, Any]:
    """Load the canonical 3-VPS fleet manifest from disk."""
    return json.loads(path.read_text(encoding="utf-8"))


@dataclass(frozen=True)
class CheckResult:
    """One fleet probe outcome."""

    name: str
    ok: bool
    detail: str


@dataclass(frozen=True)
class HttpProbe:
    """A public or localhost URL that must answer with one exact status."""

    name: str
    url: str
    expected: int = 200


HTTP_PROBES: tuple[HttpProbe, ...] = (
    HttpProbe("spotrecap.com health", "https://spotrecap.com/health"),
    HttpProbe("spotrecap.cloud health", "https://spotrecap.cloud/health"),
    HttpProbe("vscode.domenode.cloud", "https://vscode.domenode.cloud/"),
    HttpProbe(
        "onecom n8n healthz",
        "https://n8nwithpostgrescs2456083nyf3a3-n8nwithpo-5733bd-164-37-124-101.sslip.io/healthz",
    ),
    HttpProbe(
        "cloudy n8n healthz",
        "https://n8nwithpostgrescs2459327jvkc4a-n8nwithpo-045ed2-164-37-124-45.sslip.io/healthz",
    ),
    HttpProbe(
        "cloudy n8n fleet-status",
        "https://n8nwithpostgrescs2459327jvkc4a-n8nwithpo-045ed2-164-37-124-45.sslip.io/webhook/fleet-status",
    ),
    HttpProbe(
        "cloudy n8n ai-stack-health",
        "https://n8nwithpostgrescs2459327jvkc4a-n8nwithpo-045ed2-164-37-124-45.sslip.io/webhook/ai-stack-health",
    ),
    HttpProbe("ec2-origin mirror health", "http://52.23.169.220/health"),
    HttpProbe("local spotrecap health", "http://127.0.0.1:8770/health"),
    HttpProbe("local vscode web", "http://127.0.0.1:8458/"),
    HttpProbe("local copilot bridge", "http://127.0.0.1:4097/health"),
)

SSH_PROBES: tuple[tuple[str, str], ...] = (
    (
        "onecom-vps",
        "systemctl --user is-active spotify-ai vscode-web copilot-model-bridge",
    ),
    (
        "new-vps",
        "systemctl --user is-active copilot-mobile copilot-model-bridge hermes-gateway "
        "litellm opencode-serve t3code vscode-web && systemctl is-active docker",
    ),
    (
        "major-vps",
        "systemctl is-active docker",
    ),
)


def http_status(url: str, timeout: float = 12.0) -> int | None:
    """Return the HTTP status code for ``url`` or ``None`` when unreachable."""
    request = urllib.request.Request(
        url, method="GET", headers={"User-Agent": "vps-fleet-check"}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return int(response.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)
    except Exception:
        return None


def evaluate_http(probe: HttpProbe, status: int | None) -> CheckResult:
    """Turn an HTTP status into a fleet check result."""
    shown = "unreachable" if status is None else str(status)
    return CheckResult(probe.name, status == probe.expected, f"{probe.url} -> {shown}")


def evaluate_ssh(
    host: str, proc: subprocess.CompletedProcess[str] | None
) -> CheckResult:
    """Turn an SSH command outcome into a fleet check result."""
    if proc is None:
        return CheckResult(f"ssh {host} units", False, "ssh command failed to run")
    detail = (proc.stdout or proc.stderr or "").strip().replace("\n", ", ")
    return CheckResult(f"ssh {host} units", proc.returncode == 0, detail or "no output")


def run_checks(
    status_fn: Callable[[str], int | None] = http_status,
    ssh_runner: Callable[[str, str], subprocess.CompletedProcess[str] | None]
    | None = None,
    include_ssh: bool = True,
) -> list[CheckResult]:
    """Run every HTTP probe and optional SSH probe."""
    results = [evaluate_http(probe, status_fn(probe.url)) for probe in HTTP_PROBES]
    if include_ssh and ssh_runner is not None:
        results.extend(
            evaluate_ssh(host, ssh_runner(host, command))
            for host, command in SSH_PROBES
        )
    return results


def run_ssh(host: str, command: str) -> subprocess.CompletedProcess[str] | None:
    """Run a short command on a fleet host with batch SSH."""
    try:
        return subprocess.run(
            [
                "ssh",
                "-o",
                "BatchMode=yes",
                "-o",
                "ConnectTimeout=6",
                host,
                command,
            ],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except OSError, subprocess.TimeoutExpired:
        return None


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--json", action="store_true", help="Emit machine-readable JSON"
    )
    parser.add_argument(
        "--skip-ssh", action="store_true", help="Probe HTTP surfaces only"
    )
    args = parser.parse_args(argv)

    results = run_checks(ssh_runner=run_ssh, include_ssh=not args.skip_ssh)
    if args.json:
        print(json.dumps([asdict(result) for result in results], indent=2))
    else:
        for result in results:
            marker = "PASS" if result.ok else "FAIL"
            print(f"[{marker}] {result.name}: {result.detail}")
    return 0 if all(result.ok for result in results) else 1


if __name__ == "__main__":
    sys.exit(main())
