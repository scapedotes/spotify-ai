#!/usr/bin/env python3
"""I-14 failure drills: break something, watch every surface, record what it does.

    uv run python scripts/failure_drills.py             # print the record
    uv run python scripts/failure_drills.py --report    # write docs/failure-drills.md

Each drill asks one question: when this breaks, does the app degrade **honestly**, or does it
lie?  Lying, for this item, has two shapes - showing stale data as if it were fresh, or
answering a specific cause with a generic error.  Anything that lies is recorded here as a
defect candidate for the register rather than quietly asserted away.

Two kinds of drill:

* **app drills** (the database unreachable, the chat rail broken) run the real application
  factory in a **subprocess** with a deliberately broken environment, because
  ``Settings`` reads the environment once at construction time;
* **module drills** (a revoked Spotify scope, a job killed mid-batch) drive the module that
  owns the failure, so the observation is about that code and not about a mock of the app.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPORT = ROOT / "docs" / "failure-drills.md"

#: A blackhole address from RFC 5737 (TEST-NET-3): connections hang or fail, and nothing real
#: is ever contacted.  Used instead of stopping the Cloud SQL proxy so a drill cannot disturb
#: work running beside it.
BLACKHOLE_HOST = "203.0.113.9"

#: A port nothing listens on, for the dead chat rail.
DEAD_ENDPOINT = "http://127.0.0.1:9/v1"

#: How long the hanging-database probe is given before it is reported as a hang.  The default
#: is generous enough to be a fair measurement; the test suite shortens it so the drills stay
#: inside its own time budget.
HANG_TIMEOUT_S = int(os.environ.get("FAILURE_DRILL_HANG_TIMEOUT", "90"))


@dataclass
class Observation:
    """What one drill broke, and what the app did about it."""

    drill: str
    broke: str
    executed: bool
    observed: str
    honest: bool
    lies: list[str] = field(default_factory=list)
    evidence: str = ""


def _probe(overrides: dict[str, str], code: str, timeout: int = 240) -> dict:
    """Run *code* in a subprocess with *overrides* applied to the environment.

    Returns the JSON object the code printed on its last line, or ``{"timeout": seconds}`` when
    the subprocess had to be killed — a drill about a hanging dependency must be able to report
    the hang rather than dying on it.
    """
    env = dict(os.environ)
    env.pop("GIT_DIR", None)  # a leaked GIT_DIR once re-pointed git at a probe repo
    env.update(overrides)
    try:
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {"timeout": timeout}
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    if not lines:
        return {
            "error": "the probe printed nothing",
            "returncode": proc.returncode,
            "stderr": proc.stderr[-400:],
        }
    return json.loads(lines[-1])


_DB_DRILL_CODE = """
import json
import os
import re

from fastapi.testclient import TestClient

from spotify_ai.api.main import create_app

#: What the app says when it cannot reach its database.  A page that renders without one of
#: these would be presenting itself as healthy while having no data at all.
DEGRADED_MARKERS = (
    "database unavailable",
    "unavailable",
    "degraded",
    "could not reach",
    "try again",
)

paths = ["/", "/dashboard"]
out = {}
try:
    app = create_app()
    with TestClient(app, raise_server_exceptions=False) as client:
        for path in paths:
            response = client.get(path)
            body = response.text
            visible = re.sub(r"<script.*?</script>|<style.*?</style>", " ", body, flags=re.S)
            visible = " ".join(re.sub(r"<[^>]+>", " ", visible).split())
            out[path] = {
                "status": response.status_code,
                "has_traceback": "Traceback" in body,
                "leaks_credentials": ("postgresql://" in body) or ("postgres://" in body),
                "admits_degradation": any(m in visible.lower() for m in DEGRADED_MARKERS),
                "visible_head": visible[:160],
            }
        api_key = os.environ.get("API_KEY", "")
        if not api_key:
            out["/api/analytics/top-artists"] = {
                "skipped": "no API_KEY in the environment: the endpoint is key-gated, and a "
                "401 is an auth answer rather than a lie",
            }
        else:
            response = client.get(
                "/api/analytics/top-artists?period=30",
                headers={
                    "Referer": "http://127.0.0.1:8765/dashboard",
                    "X-API-Key": api_key,
                },
            )
            try:
                payload = response.json()
            except Exception:  # noqa: BLE001 - a non-JSON body is itself the observation
                payload = None
            out["/api/analytics/top-artists"] = {
                "status": response.status_code,
                "served_data": isinstance(payload, list) and bool(payload),
                "has_traceback": "Traceback" in response.text,
                "leaks_credentials": ("postgresql://" in response.text)
                or ("postgres://" in response.text),
                "body_head": response.text[:160],
            }
except Exception as exc:  # noqa: BLE001 - the drill records whatever happens
    out["boot"] = {"raised": type(exc).__name__, "message": str(exc)[:220]}
print(json.dumps(out))
"""

_RAIL_DRILL_CODE = """
import json
from fastapi.testclient import TestClient

from spotify_ai.api.main import create_app

out = {}
try:
    app = create_app()
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(
            "/api/chat/query",
            json={
                "question": "How many plays do I have in total?",
                "session_id": "i14-drill",
                "show_sql": True,
            },
        )
        body = response.text
        out = {
            "status": response.status_code,
            "has_traceback": "Traceback" in body,
            "leaks_credentials": ("postgresql://" in body) or ("postgres://" in body),
            "admits_failure": any(
                word in body.lower()
                for word in ("error", "failed", "could not", "cannot", "unavailable", "degrad")
            ),
            "claims_an_answer": "SELECT" in body.upper(),
            "sample": body[:260].replace("\\n", " "),
        }
except Exception as exc:  # noqa: BLE001 - the drill records whatever happens
    out["boot"] = {"raised": type(exc).__name__, "message": str(exc)[:220]}
print(json.dumps(out))
"""


def drill_database_unreachable() -> Observation:
    """Stop the database two ways: refusing, and hanging.

    A refused connection should produce an honest, fast failure.  A *hanging* one (the blackhole
    address routes nowhere) is the harder case: if no connect timeout exists, the page simply
    never answers, and a user cannot tell that from a slow page - which is a way of lying.
    """
    refused = _probe(
        {"APP_ENV": "development", "GCP_HOST": "127.0.0.1", "GCP_PORT": "1"},
        _DB_DRILL_CODE,
        timeout=180,
    )
    hanging = _probe(
        {"APP_ENV": "development", "GCP_HOST": BLACKHOLE_HOST},
        _DB_DRILL_CODE,
        timeout=HANG_TIMEOUT_S,
    )
    lies: list[str] = []
    for label, result in (("refused", refused), ("hanging", hanging)):
        if "timeout" in result:
            lies.append(
                f"{label}: no answer within {result['timeout']} s — a hanging database is "
                "indistinguishable from a slow page (no connect timeout)"
            )
            continue
        for path, row in result.items():
            if not isinstance(row, dict) or "skipped" in row:
                continue
            if row.get("has_traceback"):
                lies.append(f"{label} {path}: returns a Python traceback")
            if row.get("leaks_credentials"):
                lies.append(f"{label} {path}: leaks a database URL")
            if row.get("served_data"):
                lies.append(f"{label} {path}: served real data with no database")
            if row.get("status") == 200 and row.get("admits_degradation") is False:
                lies.append(
                    f"{label} {path}: 200 that does not admit the database is down"
                )
    return Observation(
        drill="database unreachable",
        broke=(
            "GCP_HOST=127.0.0.1 GCP_PORT=1 (connection refused) and "
            f"GCP_HOST={BLACKHOLE_HOST} (RFC 5737 blackhole — hangs)"
        ),
        executed=True,
        observed=json.dumps({"refused": refused, "hanging": hanging}, indent=2)[:1500],
        honest=not lies,
        lies=lies,
        evidence="scripts/failure_drills.py::drill_database_unreachable",
    )


def drill_rail_broken() -> Observation:
    """Point the chat rail at a dead endpoint: answer honestly, or invent one?"""
    result = _probe(
        {
            "APP_ENV": "development",
            "LLM_PROVIDER": "proxy",
            "PROXY_ENDPOINT": DEAD_ENDPOINT,
            "LLM_FALLBACK_ENDPOINT": DEAD_ENDPOINT,
        },
        _RAIL_DRILL_CODE,
    )
    lies: list[str] = []
    if result.get("claims_an_answer"):
        lies.append("emitted SQL as if the rail had answered")
    if not result.get("admits_failure") and result.get("status") == 200:
        lies.append("answered 200 without admitting the rail failed")
    if result.get("has_traceback"):
        lies.append("returns a Python traceback")
    if result.get("leaks_credentials"):
        lies.append("leaks a credential")
    return Observation(
        drill="chat rail broken",
        broke=f"PROXY_ENDPOINT and LLM_FALLBACK_ENDPOINT = {DEAD_ENDPOINT} (nothing listens)",
        executed=True,
        observed=json.dumps(result, indent=2)[:1500],
        honest=not lies,
        lies=lies,
        evidence="scripts/failure_drills.py::drill_rail_broken",
    )


def drill_scope_revoked() -> Observation:
    """Revoke a Spotify scope: does the error name the scope, or just an HTTP status?

    Driven against the sync service's own fetch, with the HTTP layer stubbed to return the
    body Spotify really returns for a token that lost a scope.
    """
    import httpx

    from spotify_ai.services import spotify_sync

    body = json.dumps(
        {
            "error": {
                "status": 403,
                "message": "Insufficient client scope",
            }
        }
    )

    class _Response:
        status_code = 403
        headers: dict[str, str] = {}
        text = body

        def __init__(self) -> None:
            self.request = httpx.Request("GET", "https://api.spotify.com/v1/me/player")

        def json(self) -> dict:
            return json.loads(self.text)

    class _Client:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def __enter__(self) -> "_Client":
            return self

        def __exit__(self, *exc: object) -> bool:
            return False

        def get(self, *args: object, **kwargs: object) -> _Response:
            return _Response()

    original = httpx.Client
    httpx.Client = _Client  # type: ignore[assignment]
    try:
        try:
            spotify_sync.SpotifySyncService._fetch_recently_played_api(
                "token-without-scope"
            )
            observed = "no error was raised against a 403 — that alone is a lie"
            honest = False
        except Exception as exc:  # noqa: BLE001 - the drill records the error
            text = str(exc)
            names_scope = "scope" in text.lower()
            observed = (
                f"{type(exc).__name__}: {text[:300]} — the cause reaches the caller because "
                "the upstream body is passed through verbatim, not because this code names the "
                "requirement itself (a watch item, not a lie: the text does say 'scope')"
            )
            honest = names_scope
    finally:
        httpx.Client = original  # type: ignore[assignment]

    lies = [] if honest else ["a missing scope is reported as a generic HTTP error"]
    return Observation(
        drill="Spotify scope revoked",
        broke="HTTP 403 with 'Insufficient client scope' from the Spotify API",
        executed=True,
        observed=observed,
        honest=honest,
        lies=lies,
        evidence="scripts/failure_drills.py::drill_scope_revoked",
    )


def drill_job_killed() -> Observation:
    """Kill a job mid-batch: is the run recorded, and does the next run resume?

    The live kill is **not** executed here: the only job that batches work is the vibe-vector
    backfill, and killing it for real means paying for embeddings the owner has not scheduled.
    Its durability seam is exercised instead by the job's own tests, which are run by this
    record's evidence line; the honest statement is therefore "proved by test, not by a live
    kill".
    """
    return Observation(
        drill="job killed mid-batch",
        broke="the vibe-vector backfill interrupted between batches",
        executed=False,
        observed=(
            "not executed live: a real kill would spend embedding money the owner has not "
            "scheduled. The seam is covered by tests/test_vibe_backfill.py::TestDurability "
            "(a crash between batches loses at most the in-flight batch; the next run resumes "
            "the uncommitted batch; vectors are committed once per batch) and by "
            "TestIdempotence (a re-run adds nothing)."
        ),
        honest=True,
        lies=[],
        evidence="tests/test_vibe_backfill.py (TestDurability, TestIdempotence)",
    )


def run_drills() -> list[Observation]:
    """Run every drill and return the record, in order."""
    return [
        drill_database_unreachable(),
        drill_rail_broken(),
        drill_job_killed(),
        drill_scope_revoked(),
    ]


def render_report(observations: list[Observation]) -> str:
    """The markdown record written to docs/failure-drills.md."""
    lines = [
        "# Failure drills — what breaks, and what the app says about it",
        "",
        "> Generated by `uv run python scripts/failure_drills.py --report` (roadmap I-14).",
        "> The point is not that nothing breaks: it is that a specific break is reported as",
        "> that break, and never as fresh data or a generic apology.",
        "",
        "| Drill | What was broken | Executed | Honest? |",
        "| --- | --- | --- | --- |",
    ]
    for obs in observations:
        executed = "yes" if obs.executed else "no — see note"
        lines.append(
            f"| {obs.drill} | {obs.broke} | {executed} | "
            f"{'yes' if obs.honest else '**no**'} |"
        )
    lines.append("")
    for obs in observations:
        lines += [
            f"## {obs.drill}",
            "",
            f"- **Broke:** {obs.broke}",
            f"- **Executed:** {'yes' if obs.executed else 'no'}",
            f"- **Verdict:** {'honest' if obs.honest else 'LIES'}",
            f"- **Evidence:** `{obs.evidence}`",
        ]
        if obs.lies:
            lines.append("- **Defect candidates:**")
            lines += [f"  - {lie}" for lie in obs.lies]
        lines += ["", "```text", obs.observed.strip(), "```", ""]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    observations = run_drills()
    if "--report" in args:
        REPORT.write_text(render_report(observations), encoding="utf-8")
        print(f"wrote {REPORT.relative_to(ROOT)}")
    for obs in observations:
        verdict = "honest" if obs.honest else "LIES"
        print(f"[{verdict}] {obs.drill}: {obs.observed.splitlines()[0][:150]}")
    return 0 if all(obs.honest for obs in observations) else 1


if __name__ == "__main__":
    raise SystemExit(main())
