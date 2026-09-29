#!/usr/bin/env python3
"""Run the image-hygiene scan: pins, secrets, misconfigurations, and image CVEs.

    uv run python scripts/image_scan.py                        # every step
    uv run python scripts/image_scan.py --only static,secrets   # a subset
    uv run python scripts/image_scan.py --app-image spotify-ai:gcp
    uv run python scripts/image_scan.py --strict                # see below

Roadmap item **I-6** — v2's ``S-5`` — asked for "a scan that runs".  This is that
scan, and it is wired into both harnesses: ``scripts/ci.sh`` runs it as the
``scan`` step and ``.github/workflows/tests.yml`` runs it as the ``image-hygiene``
job.  It exists as a script rather than as a CI-only snippet because no Actions
job in this repository has ever started (KI-013), so a scanner that lives only in
the workflow would never have been seen running.

Steps, in order:

``static``
    ``scripts/check_image_hygiene.py`` — base images pinned by digest, service
    images pinned, non-root ``USER``, no credential in any file a Dockerfile
    copies, and ``.env`` excluded from the build context.  Offline, no trivy.
``history``
    ``git log -p --all`` dumped and scanned for secrets: the leaked-secret task
    this item inherits is a question about *history*, and the working tree alone
    cannot answer it.
``secrets``
    ``trivy fs --scanners secret`` over the tree that becomes a build context.
``config``
    ``trivy config --misconfig-scanners dockerfile`` — the Dockerfile checks,
    including DS-0002 (runs as root), which this item's first run reported for
    the root ``Dockerfile``.
``image``
    ``trivy image`` for every base-image reference the Dockerfiles pin, plus any
    ``--app-image`` given.  Needs the vulnerability database (trivy fetches it on
    first use) and, for a reference that is not already local, the registry.

Policy — deliberately narrow, so the gate is a fact rather than a mood:

* **any** secret finding fails the scan;
* **any** misconfiguration at HIGH or CRITICAL fails it;
* a **CRITICAL vulnerability with a fix available** in a *shipped* image (the
  last stage of a Dockerfile, or an ``--app-image``) fails it;
* HIGH findings, unfixed CRITICALs, and every finding in a discarded builder
  stage are counted and reported, not gated.

Gating on a finding nobody can fix just teaches the reader to bypass the gate:
the app image carries dozens of HIGHs from its Debian base (see the item's
record for the exact counts and for the fixable CRITICALs the first run found in
the uv builder image).

A step that cannot run (trivy missing, no database, no network) **skips with the
reason** and the scan passes — except with ``--strict``, which is what CI uses:
there the scan must actually run, so a missing scanner is a failure.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
#: The tree under scan.  ``--root`` moves it: tests point the whole runner at a
#: throwaway fixture tree, which is how the gate is proved to fail on a planted
#: secret rather than merely to say "PASS".
REPO = HERE.parent
CHECKER = HERE / "check_image_hygiene.py"
DEFAULT_REPORT_DIR = REPO / ".image-scan"

#: Severities the trivy scans are asked for.  The gate uses a subset of this.
SEVERITIES = "HIGH,CRITICAL"

#: Directories no step should waste time in.
SKIP_DIRS = (
    ".venv,.venv-bak,node_modules,.ruff_cache,.pytest_cache,.hypothesis,htmlcov,"
    # The scan's own report directory: the history dump lives there, and the
    # secrets step would otherwise re-scan the history it just dumped.
    ".image-scan"
)

STEPS = ("static", "history", "secrets", "config", "image")

#: Stages whose vulnerabilities gate the scan.  Only the stage Docker builds by
#: default ships; an earlier stage's layers are discarded, so a CRITICAL there
#: cannot reach the deployed service (it is still counted and reported — the
#: builder images are where a stale base would otherwise hide).
GATED_ROLES = {"final"}


def pinned_image_refs() -> list[tuple[str, str]]:
    """``(role, reference)`` for every base image the Dockerfiles pin.

    ``role`` is ``final`` for the stage Docker builds by default (the image that
    ships) and ``builder`` for the stages whose layers are discarded.
    """
    out = subprocess.run(
        [sys.executable, str(CHECKER), "--root", str(REPO), "--print-image-refs"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    refs: list[tuple[str, str]] = []
    for line in out.splitlines():
        if not line.strip():
            continue
        role, _, ref = line.partition("\t")
        refs.append((role or "final", ref or role))
    return refs


def summarise_vulnerabilities(report: dict) -> tuple[dict[str, int], list[str]]:
    """``(counts by severity, gateable findings)`` from a trivy image report.

    A gateable finding is a CRITICAL with a fixed version available: a CRITICAL
    nobody has fixed cannot be acted on by this repository, and pretending
    otherwise would make the gate noise.
    """
    counts: dict[str, int] = {}
    gateable: list[str] = []
    for result in report.get("Results") or []:
        for vuln in result.get("Vulnerabilities") or []:
            severity = (vuln.get("Severity") or "UNKNOWN").upper()
            counts[severity] = counts.get(severity, 0) + 1
            if severity == "CRITICAL" and (vuln.get("FixedVersion") or "").strip():
                gateable.append(
                    f"{result.get('Target')}: {vuln.get('VulnerabilityID')} "
                    f"({vuln.get('PkgName')} {vuln.get('InstalledVersion')} -> "
                    f"{vuln.get('FixedVersion')})"
                )
    return counts, gateable


def summarise_config(report: dict) -> list[str]:
    """Misconfigurations at HIGH or CRITICAL, as human lines."""
    findings: list[str] = []
    for result in report.get("Results") or []:
        for misconfig in result.get("Misconfigurations") or []:
            severity = (misconfig.get("Severity") or "").upper()
            if severity in {"HIGH", "CRITICAL"}:
                findings.append(
                    f"{result.get('Target')}: {misconfig.get('ID')} "
                    f"({severity}) {misconfig.get('Title')}"
                )
    return findings


def summarise_secrets(report: dict) -> list[str]:
    """Secret findings, named but never quoted (the report must not leak)."""
    findings: list[str] = []
    for result in report.get("Results") or []:
        for secret in result.get("Secrets") or []:
            findings.append(
                f"{result.get('Target')}:{secret.get('StartLine')} "
                f"{secret.get('RuleID')} ({secret.get('Title')})"
            )
    return findings


def run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, **kwargs)


class Scan:
    """One scan run: the steps it managed to execute, and what they found."""

    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.report_dir = Path(args.report_dir)
        if args.trivy:
            # A path that exists but cannot run is the same as no scanner, and
            # saying so is better than a FileNotFoundError from subprocess.
            runnable = Path(args.trivy).is_file() and os.access(args.trivy, os.X_OK)
            self.trivy: str | None = args.trivy if runnable else None
            self.trivy_reason = (
                "" if runnable else f"{args.trivy} is not an executable file"
            )
        else:
            found = shutil.which("trivy")
            self.trivy = found
            self.trivy_reason = "" if found else "trivy is not installed"
        self.report: dict = {
            "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "policy": {
                "secrets": "any finding fails",
                "misconfig": "HIGH or CRITICAL fails",
                "vulnerabilities": "CRITICAL with a fixed version fails in a "
                "shipped image (last Dockerfile stage, or --app-image); HIGH, "
                "unfixed CRITICAL and builder-stage findings are reported",
            },
            "steps": {},
            "violations": [],
            "skipped": [],
        }

    # ── steps ────────────────────────────────────────────────────────────────

    def step_static(self) -> None:
        result = run([sys.executable, str(CHECKER), "--root", str(REPO)])
        self.report["steps"]["static"] = {"exit_code": result.returncode}
        print(result.stdout.rstrip())
        if result.returncode != 0:
            self.report["violations"].append(
                "static: image-hygiene checks failed (see output above)"
            )

    def step_history(self) -> None:
        if not shutil.which("git"):
            self.skip("history", "git is not installed")
            return
        if not self.trivy:
            self.skip("history")
            return
        history_dir = self.report_dir / "history"
        history_dir.mkdir(parents=True, exist_ok=True)
        dump = history_dir / "git-history.patch"
        log = run(["git", "log", "-p", "--all", "--no-color"], cwd=str(REPO))
        dump.write_text(log.stdout)
        # The commit count is printed because a shallow checkout would quietly
        # reduce this step to "nothing leaked in the last commit" — the CI job
        # therefore fetches the full history (fetch-depth: 0).
        commits = run(
            ["git", "rev-list", "--count", "--all"], cwd=str(REPO)
        ).stdout.strip()
        size_kb = dump.stat().st_size // 1024
        print(
            f"history: {commits} commit(s), {size_kb} KiB of `git log -p --all` "
            f"written to {dump}"
        )
        self.report["steps"]["history_commits"] = commits
        self._trivy_secret_step("history", [str(history_dir)])

    def step_secrets(self) -> None:
        if not self.trivy:
            self.skip("secrets")
            return
        self._trivy_secret_step("secrets", [str(REPO)])

    def _trivy_secret_step(self, name: str, targets: list[str]) -> None:
        report = self._trivy_json(
            ["fs", "--scanners", "secret", "--skip-dirs", SKIP_DIRS, *targets]
        )
        if report is None:
            return
        findings = summarise_secrets(report)
        self.report["steps"][name] = {"findings": findings}
        print(f"{name}: {len(findings)} secret finding(s)")
        for finding in findings:
            print(f"  {finding}")
        self.report["violations"].extend(f"{name}: {f}" for f in findings)

    def step_config(self) -> None:
        if not self.trivy:
            self.skip("config")
            return
        report = self._trivy_json(
            [
                "config",
                "--misconfig-scanners",
                "dockerfile",
                "--skip-dirs",
                SKIP_DIRS,
                str(REPO),
            ]
        )
        if report is None:
            return
        findings = summarise_config(report)
        self.report["steps"]["config"] = {"findings": findings}
        print(f"config: {len(findings)} HIGH/CRITICAL misconfiguration(s)")
        for finding in findings:
            print(f"  {finding}")
        self.report["violations"].extend(f"config: {f}" for f in findings)

    def step_image(self) -> None:
        refs: list[tuple[str, str]] = pinned_image_refs()
        # An --app-image is a built image by construction, so it is always gated.
        refs.extend(("final", ref) for ref in self.args.app_image or [])
        if not refs:
            self.skip("image", "no base-image references found")
            return
        if not self.trivy:
            self.skip("image")
            return
        summaries: dict[str, dict] = {}
        for role, ref in refs:
            report = self._trivy_json(
                [
                    "image",
                    "--scanners",
                    "vuln",
                    "--image-src",
                    "docker,remote",
                    "--severity",
                    SEVERITIES,
                    "--timeout",
                    self.args.timeout,
                    ref,
                ]
            )
            if report is None:
                continue
            counts, fixable = summarise_vulnerabilities(report)
            rendered = (
                ", ".join(f"{k}: {v}" for k, v in sorted(counts.items())) or "none"
            )
            gate = "gated" if role in GATED_ROLES else "reported only"
            print(
                f"image [{role}, {gate}] {ref}: {rendered} — "
                f"fixable CRITICAL: {len(fixable)}"
            )
            summaries[ref] = {
                "role": role,
                "counts": counts,
                "fixable_critical": fixable,
            }
            if role in GATED_ROLES:
                for finding in fixable:
                    print(f"  fixable CRITICAL: {finding}")
                self.report["violations"].extend(
                    f"image {ref}: fixable CRITICAL {f}" for f in fixable
                )
            else:
                for finding in fixable:
                    print(f"  (not gated, builder layer is discarded) {finding}")
            self._write_raw(f"image-{_slug(ref)}.json", report)
        self.report["steps"]["image"] = summaries

    # ── plumbing ─────────────────────────────────────────────────────────────

    def skip(self, step: str, reason: str = "") -> None:
        """Record a step that could not run — a failure under --strict or in CI."""
        reason = reason or self.trivy_reason or "could not run"
        print(f"[skip] {step}: {reason}")
        self.report["skipped"].append(f"{step}: {reason}")
        if self.args.strict:
            self.report["violations"].append(f"{step}: could not run — {reason}")

    def _trivy_json(self, trivy_args: list[str]) -> dict | None:
        """Run one trivy scan, returning its JSON report or ``None`` on failure.

        No ``--no-progress``: ``trivy config`` rejects that flag (it is not a
        scanner subcommand), and the progress meter goes to stderr anyway, which
        ``--quiet`` already keeps off the captured report.
        """
        cmd = [self.trivy, *trivy_args, "--format", "json", "--quiet"]
        result = run(cmd, cwd=str(REPO))
        if result.returncode not in (0, 1):
            self.skip(
                trivy_args[0],
                f"trivy exited {result.returncode}: "
                f"{result.stderr.strip().splitlines()[-1] if result.stderr.strip() else 'no stderr'}",
            )
            return None
        try:
            return json.loads(result.stdout)
        except json.JSONDecodeError:
            self.skip(trivy_args[0], "trivy did not return JSON")
            return None

    def _write_raw(self, name: str, report: dict) -> None:
        self.report_dir.mkdir(parents=True, exist_ok=True)
        (self.report_dir / name).write_text(json.dumps(report, indent=2) + "\n")

    def finish(self) -> int:
        self.report_dir.mkdir(parents=True, exist_ok=True)
        out = self.report_dir / "summary.json"
        out.write_text(json.dumps(self.report, indent=2) + "\n")
        print()
        print(f"report: {out}")
        if self.report["skipped"]:
            print(f"skipped steps: {len(self.report['skipped'])}")
        if self.report["violations"]:
            print(f"RESULT: FAIL — {len(self.report['violations'])} violation(s)")
            for violation in self.report["violations"]:
                print(f"  {violation}")
            return 1
        print("RESULT: PASS")
        return 0


def _slug(ref: str) -> str:
    return "".join(c if c.isalnum() or c in "._-" else "-" for c in ref.split("@")[0])


def main(argv: list[str] | None = None) -> int:
    global REPO

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--only",
        default=",".join(STEPS),
        help=f"comma-separated steps to run (default: {','.join(STEPS)})",
    )
    parser.add_argument(
        "--skip",
        default="",
        help="comma-separated steps to skip (applied after --only)",
    )
    parser.add_argument(
        "--app-image",
        action="append",
        default=[],
        help="an additional image reference to scan, e.g. spotify-ai:gcp (repeatable)",
    )
    parser.add_argument(
        "--report-dir",
        default=str(DEFAULT_REPORT_DIR),
        help=f"where the JSON reports go (default: {DEFAULT_REPORT_DIR})",
    )
    parser.add_argument(
        "--root",
        default=str(REPO),
        help="the tree to scan (default: this script's parent's parent). "
        "tests/test_image_hygiene.py points it at a fixture tree to prove the "
        "gate actually fails on a planted secret.",
    )
    parser.add_argument(
        "--trivy",
        default=None,
        help="trivy binary to use (default: whatever is on PATH)",
    )
    parser.add_argument(
        "--timeout",
        default="20m",
        help="trivy's own timeout per scan (default: 20m; the tool's default of "
        "5m is shorter than a large image scan)",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        default=bool(os.environ.get("CI")),
        help="a step that cannot run is a failure (default: also on when $CI is set)",
    )
    args = parser.parse_args(argv)

    REPO = Path(args.root).resolve()

    wanted = [s for s in args.only.split(",") if s]
    unwanted = {s for s in args.skip.split(",") if s}
    unknown = [s for s in wanted + sorted(unwanted) if s not in STEPS]
    if unknown:
        parser.error(
            f"unknown step(s): {', '.join(unknown)}; known: {', '.join(STEPS)}"
        )

    scan = Scan(args)
    print(f"image scan: steps={' '.join(s for s in wanted if s not in unwanted)}")
    for step in wanted:
        if step in unwanted:
            continue
        getattr(scan, f"step_{step}")()
    return scan.finish()


if __name__ == "__main__":
    sys.exit(main())
