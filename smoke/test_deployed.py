"""Post-deploy smoke test for the Cloud Run service (roadmap P0-10).

    uv run python smoke/test_deployed.py [--tag <expected-tag>] [--url <service-url>]

Everything this checks failed silently in an earlier session: a stale revision
served for ten hours, the dashboard rendered fine while the chat could not
answer anything, and nothing noticed.  Each check therefore prints its own
PASS/FAIL line and the script exits non-zero if any of them fails.

Authentication is an identity token minted by gcloud for the service URL; the
service stays behind Cloud Run IAM (anonymous requests get 403).
"""

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

import httpx

PROJECT = "project-a6cd5f66-cb83-4cbd-a21"
REGION = "europe-north2"
SERVICE = "spotify-ai"
SERVICE_URL = "https://spotify-ai-rhstl3e6ra-ma.a.run.app"

#: Text that must never appear in a chat answer — both are what a broken rail
#: says instead of answering (KI-001).
FORBIDDEN_ANSWER_TEXT = ("boto3", "NotImplementedError", "Traceback")

#: A dashboard with real data shows a play count in this range; the number
#: itself moves as the owner listens, so the check is a floor, not an equality.
#: The ceiling matters too: a rendered page is full of build hashes and other
#: long digits that are not counts.
MIN_PLAYS = 100_000
MAX_PLAUSIBLE_COUNT = 10_000_000

#: A rendered dashboard is a large document; an error page is not.
MIN_DASHBOARD_BYTES = 20_000

_NUMBER = re.compile(r"\b(\d{1,3}(?:,\d{3})+|\d{6,})\b")


def _counts(body: str) -> list[int]:
    """Every plausible human-scale count in *body*, biggest last.

    Filtered to a plausible range: a dashboard also contains asset hashes and
    other long digit runs that are not counts.
    """
    return sorted(
        number
        for number in (int(match.replace(",", "")) for match in _NUMBER.findall(body))
        if number <= MAX_PLAUSIBLE_COUNT
    )


class Smoke:
    """Runs the checks and records their outcomes."""

    def __init__(self, url: str, tag: str | None, api_key: str) -> None:
        self.url = url.rstrip("/")
        self.tag = tag
        self.api_key = api_key
        self.failures: list[str] = []
        self.token = ""

    # ── plumbing ───────────────────────────────────────────────────────────

    def _identity_token(self) -> str:
        """Mint an ID token for the service URL via the active gcloud identity."""
        result = subprocess.run(
            ["gcloud", "auth", "print-identity-token", f"--audiences={self.url}"],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"gcloud could not mint an identity token: {result.stderr.strip()}"
            )
        return result.stdout.strip()

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def check(self, name: str, ok: bool, detail: str = "") -> None:
        """Record one check's outcome and print it."""
        print(f"{'PASS' if ok else 'FAIL'}  {name}{' — ' + detail if detail else ''}")
        if not ok:
            self.failures.append(name)

    # ── checks ─────────────────────────────────────────────────────────────

    def deployed_image_tag(self) -> str:
        """The image tag the service is actually running."""
        result = subprocess.run(
            [
                "gcloud",
                "run",
                "services",
                "describe",
                SERVICE,
                f"--project={PROJECT}",
                f"--region={REGION}",
                "--format=value(spec.template.spec.containers[0].image)",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"gcloud could not describe the service: {result.stderr.strip()}"
            )
        return result.stdout.strip().rsplit(":", 1)[-1]

    def check_image_tag(self) -> None:
        """The revision must be the one just built."""
        if not self.tag:
            return
        running = self.deployed_image_tag()
        self.check(
            "deployed image tag matches the build",
            running == self.tag,
            f"running {running}, expected {self.tag}",
        )

    def check_health(self, client: httpx.Client) -> None:
        """``/health`` answers 200 and says ok."""
        response = client.get(f"{self.url}/health")
        ok = response.status_code == 200 and '"ok"' in response.text
        self.check("GET /health", ok, f"HTTP {response.status_code}")

    def check_anonymous_is_refused(self) -> None:
        """Anonymous access still fails closed.

        A separate client, because a per-request ``headers={}`` is merged with
        the client's own headers and would silently keep the token.
        """
        with httpx.Client(timeout=60.0, follow_redirects=True) as anonymous:
            response = anonymous.get(f"{self.url}/health")
        self.check(
            "anonymous access is refused",
            response.status_code in (401, 403),
            f"HTTP {response.status_code}",
        )

    def check_dashboard_has_real_numbers(self, client: httpx.Client) -> None:
        """The dashboard renders a page carrying real figures from Cloud SQL."""
        response = client.get(f"{self.url}/dashboard")
        body = response.text
        numbers = _counts(body)
        biggest = numbers[-1] if numbers else 0
        self.check(
            "GET /dashboard renders real figures",
            response.status_code == 200
            and len(body) >= MIN_DASHBOARD_BYTES
            and biggest >= MIN_PLAYS,
            f"HTTP {response.status_code}, {len(body)} bytes, largest number {biggest}",
        )

    def check_chat_round_trip(self, client: httpx.Client) -> None:
        """The chat answers a question with a number from the database."""
        events = []
        with client.stream(
            "POST",
            f"{self.url}/api/chat/query",
            headers={**self._headers(), "X-API-Key": self.api_key},
            json={
                "question": "How many plays do I have in total?",
                "session_id": "smoke-test",
                "show_sql": True,
            },
            timeout=180.0,
        ) as response:
            if response.status_code != 200:
                self.check(
                    "POST /api/chat/query answers",
                    False,
                    f"HTTP {response.status_code}",
                )
                return
            for line in response.iter_lines():
                if line.startswith("data: "):
                    events.append(line[6:])

        answer = " ".join(
            event for event in events if '"type": "text"' in event.replace("'", '"')
        )
        numbers = _counts(answer)
        biggest = numbers[-1] if numbers else 0
        leaked = [needle for needle in FORBIDDEN_ANSWER_TEXT if needle in answer]
        self.check(
            "POST /api/chat/query answers with a real number",
            bool(answer) and biggest >= MIN_PLAYS,
            f"{len(events)} events, largest number in the answer {biggest}",
        )
        self.check(
            "the answer contains no rail error text",
            not leaked,
            f"found {leaked}" if leaked else "",
        )

    # ── entry point ────────────────────────────────────────────────────────

    def run(self) -> int:
        """Run every check; return a shell exit code."""
        try:
            self.token = self._identity_token()
        except RuntimeError as exc:
            print(f"FAIL  could not authenticate — {exc}")
            return 1

        with httpx.Client(
            headers=self._headers(), timeout=60.0, follow_redirects=True
        ) as client:
            self.check_image_tag()
            self.check_health(client)
            self.check_anonymous_is_refused()
            self.check_dashboard_has_real_numbers(client)
            self.check_chat_round_trip(client)

        if self.failures:
            print(f"\n{len(self.failures)} check(s) failed: {', '.join(self.failures)}")
            return 1
        print("\nall checks passed")
        return 0


def _api_key() -> str:
    """The API key the deployed revision expects.

    Read from the environment first, then from the local ``.env`` (the deployed
    secret is the same value).
    """
    key = os.environ.get("API_KEY", "")
    if key:
        return key
    env_file = Path(__file__).resolve().parents[1] / ".env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            if line.startswith("API_KEY="):
                return line.split("=", 1)[1].strip()
    return ""


def main() -> int:
    """Parse arguments and run the smoke test."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", default="", help="expected image tag of the revision")
    parser.add_argument("--url", default=SERVICE_URL, help="service URL to test")
    args = parser.parse_args()

    key = _api_key()
    if not key:
        print("FAIL  no API key: set API_KEY or add it to .env")
        return 1
    return Smoke(args.url, args.tag or None, key).run()


if __name__ == "__main__":
    sys.exit(main())
