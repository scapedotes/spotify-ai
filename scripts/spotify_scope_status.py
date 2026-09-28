#!/usr/bin/env python3
"""A-11 · refresh the owner's Spotify scope table from a running service.

    uv run python scripts/spotify_scope_status.py                       # local service
    uv run python scripts/spotify_scope_status.py --url https://…        # deployed service
    uv run python scripts/spotify_scope_status.py --no-write             # check only
    uv run python scripts/spotify_scope_status.py --json                 # machine output

Roadmap A-11's acceptance is that the granted/missing table for all eleven
required scopes is "refreshed by a machine check (``/api/spotify/broker-status``
plus a scope probe), not by hand".  This script *is* that machine check: it calls
both endpoints on a running service — the same service the owner uses — renders
the eleven rows, and rewrites only the block between the markers

    <!-- A-11:scope-table:start -->
    <!-- A-11:scope-table:end -->

in ``docs/deployment-status.md``.  Nothing outside those markers is touched, and
the table's content (which scope unlocks what, for which roadmap item) comes from
the service's own report, so the document cannot drift from the code that made
the measurement.

The probe is read-only: ``/api/spotify/scope-probe`` reads the owner's token,
refreshes it only when it has to, and calls Spotify's ``/v1/me``.  No token value
is ever printed — only whether the call succeeded, the display name it returned,
and the scope string's two halves (granted / missing).  The API key, when the
service wants one, is read from ``$API_KEY`` (or ``--api-key``) and never echoed.

Exit codes:

* ``0`` — the table was refreshed; the printed summary names what is granted and
  what is missing (missing scopes are a *finding*, not a script failure: the
  degrade they cause is written into the table).
* ``2`` — the service could not be measured at all (unreachable, unauthorised, or
  no token anywhere).  The document is left exactly as it was: a check that could
  not measure has nothing new to say.
* ``3`` — the document is missing, or carries no A-11 marker block to rewrite.
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DOC = ROOT / "docs" / "deployment-status.md"
DEFAULT_URL = "http://127.0.0.1:8765"
START_MARKER = "<!-- A-11:scope-table:start -->"
END_MARKER = "<!-- A-11:scope-table:end -->"


def build_parser() -> argparse.ArgumentParser:
    """The command line, built on demand so this module stays importable."""
    parser = argparse.ArgumentParser(
        description="Refresh the A-11 Spotify scope table from a running service."
    )
    parser.add_argument(
        "--url", default=DEFAULT_URL, help=f"service base URL (default {DEFAULT_URL})"
    )
    parser.add_argument("--doc", default=str(DEFAULT_DOC), help="document to refresh")
    parser.add_argument(
        "--api-key", default=None, help="X-API-Key to send (default: $API_KEY)"
    )
    parser.add_argument(
        "--no-write", action="store_true", help="measure and report only"
    )
    parser.add_argument(
        "--json", action="store_true", help="print the measurement as JSON"
    )
    parser.add_argument(
        "--timeout", type=float, default=60.0, help="per-request timeout in seconds"
    )
    return parser


def _decode(body: str) -> Any:
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        return body


def get(
    base_url: str, path: str, *, api_key: str = "", timeout: float = 60.0
) -> tuple[int, Any]:
    """GET ``<base_url><path>``; return the status and the decoded body."""
    request = urllib.request.Request(f"{base_url.rstrip('/')}{path}")
    if api_key:
        request.add_header("X-API-Key", api_key)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, _decode(response.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, _decode(exc.read().decode(errors="replace"))
    except urllib.error.URLError as exc:
        return 0, {"detail": f"{type(exc.reason).__name__}: {exc.reason}"}


def measure(
    base_url: str, *, api_key: str = "", timeout: float = 60.0
) -> dict[str, Any]:
    """The machine check: broker status plus the live scope probe."""
    status_code, status = get(
        base_url, "/api/spotify/broker-status", api_key=api_key, timeout=timeout
    )
    probe_code, probe = get(
        base_url, "/api/spotify/scope-probe", api_key=api_key, timeout=timeout
    )
    report = status.get("scope_report") if isinstance(status, dict) else None
    probe_report = probe.get("scope_report") if isinstance(probe, dict) else None
    probe_summary = probe.get("probe") if isinstance(probe, dict) else None
    # The probe's report is the measured one — it is the call that refreshed the
    # token; broker-status is the second opinion A-11's acceptance asks for.
    return {
        "url": base_url.rstrip("/"),
        "broker_status_code": status_code,
        "probe_status_code": probe_code,
        "broker_status": status if isinstance(status, dict) else {"detail": status},
        "probe": probe_summary
        if isinstance(probe_summary, dict)
        else {"detail": probe},
        "scope_report": probe_report or report or {},
    }


def rows(report: dict[str, Any]) -> list[dict[str, Any]]:
    """The eleven scope rows the service reported (empty when it measured none)."""
    value = report.get("scope_rows")
    return value if isinstance(value, list) else []


def _state_cell(row: dict[str, Any]) -> str:
    state = str(row.get("state", "not measured"))
    return {"granted": "granted", "missing": "**missing**"}.get(state, f"_{state}_")


def render(measurement: dict[str, Any]) -> str:
    """The markdown block, generated from the measurement alone."""
    report = measurement.get("scope_report") or {}
    probe = measurement.get("probe") or {}
    scope_rows = rows(report)
    granted = [row["scope"] for row in scope_rows if row.get("granted")]
    missing = [row["scope"] for row in scope_rows if not row.get("granted")]
    degrade = report.get("degrade") or {}
    reconsent = degrade.get("reconsent") or {}
    checked_at = report.get("checked_at") or probe.get("probed_at") or "unknown"

    if probe.get("ok"):
        outcome = (
            f"probe ok (Spotify `/v1/me` answered {probe.get('status_code')} for "
            f'"{probe.get("display_name")}"'
            + (f", product `{probe.get('product')}`" if probe.get("product") else "")
            + ")"
        )
    else:
        outcome = f"probe **failed** — {probe.get('error')}"

    lines = [
        START_MARKER,
        "<!-- Generated by `scripts/spotify_scope_status.py` — do not edit by hand. -->",
        "",
        f"Machine check `{checked_at}`, against `{measurement.get('url')}`: {outcome}.",
        f"Token source `{report.get('source', 'none')}`; scope string measured: "
        f"{'yes' if report.get('measured') else 'no'}; token refreshed by this check: "
        f"{'yes' if probe.get('refreshed') else 'no'}.",
        "",
        "| # | Scope | Unlocks | Roadmap | State |",
        "|---|---|---|---|---|",
    ]
    for index, row in enumerate(scope_rows, 1):
        roadmap = ", ".join(str(item) for item in row.get("roadmap", []))
        lines.append(
            f"| {index} | `{row['scope']}` | {row.get('capability_label', '')} "
            f"| {roadmap} | {_state_cell(row)} |"
        )
    if not scope_rows:
        lines.append("| — | _no measurement was returned_ | — | — | _not measured_ |")

    lines.append("")
    lines.append(
        f"**{len(granted)} of {len(scope_rows)} required scopes granted**"
        + (
            " — missing: " + ", ".join(f"`{scope}`" for scope in missing) + "."
            if missing
            else "."
        )
    )
    lines.append("")
    degrade_line = (
        "Plan degrade while this table stands: "
        f"D-9 write affordances {degrade.get('d9_write_affordances', 'unknown')}, "
        f"G-2 {degrade.get('g2_archive_automations', 'unknown')}"
    )
    if reconsent:
        degrade_line += f"; one re-consent {reconsent.get('state', 'unknown')}"
        if reconsent.get("missing"):
            degrade_line += " for " + ", ".join(
                f"`{scope}`" for scope in reconsent["missing"]
            )
        if reconsent.get("state") not in (None, "granted"):
            degrade_line += f" — {reconsent.get('action')}"
    lines.append(degrade_line + ".")
    lines.append(END_MARKER)
    return "\n".join(lines)


def refresh_document(doc_path: Path, block: str) -> str:
    """Replace the marked block in *doc_path*; return ``written``/``missing``/``unmarked``."""
    if not doc_path.exists():
        return "missing"
    text = doc_path.read_text()
    if START_MARKER not in text or END_MARKER not in text:
        return "unmarked"
    head, _, rest = text.partition(START_MARKER)
    _, _, tail = rest.partition(END_MARKER)
    doc_path.write_text(head + block + tail)
    return "written"


def main(argv: list[str] | None = None) -> int:
    """Run the check; see the module docstring for the exit codes."""
    args = build_parser().parse_args(argv)
    api_key = (
        args.api_key if args.api_key is not None else os.environ.get("API_KEY", "")
    )
    measurement = measure(args.url, api_key=api_key, timeout=args.timeout)
    report = measurement["scope_report"]
    scope_rows = rows(report)
    granted = [row["scope"] for row in scope_rows if row.get("granted")]
    missing = [row["scope"] for row in scope_rows if not row.get("granted")]

    if args.json:
        print(json.dumps(measurement, indent=2, sort_keys=True, default=str))

    if not scope_rows:
        print(
            f"RESULT: could not measure — broker-status HTTP {measurement['broker_status_code']}"
            f", probe HTTP {measurement['probe_status_code']}, "
            f"probe error {measurement['probe'].get('error')!r}"
        )
        print("RESULT: document left unchanged.")
        return 2

    print(
        f"RESULT: {len(granted)}/{len(scope_rows)} required scopes granted "
        f"(source={report.get('source')}, measured={report.get('measured')}, "
        f"probe_ok={measurement['probe'].get('ok')})"
    )
    print(f"granted: {', '.join(granted) or '(none)'}")
    print(f"missing: {', '.join(missing) or '(none)'}")

    if args.no_write:
        print("RESULT: --no-write — document untouched.")
        return 0

    outcome = refresh_document(Path(args.doc), render(measurement))
    if outcome == "unmarked":
        print(f"RESULT: {args.doc} carries no {START_MARKER} … {END_MARKER} block.")
        return 3
    if outcome == "missing":
        print(f"RESULT: {args.doc} does not exist.")
        return 3
    print(f"RESULT: refreshed the A-11 scope table in {args.doc}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
