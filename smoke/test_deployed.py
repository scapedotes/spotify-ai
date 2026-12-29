"""Post-deploy smoke test for the Cloud Run service (roadmap A-10).

    uv run python smoke/test_deployed.py [--tag <expected-tag>] [--url <service-url>]

Everything this checks failed silently in an earlier session: a stale revision
served for ten hours, the dashboard rendered fine while the chat could not
answer anything, and nothing noticed.  Each check therefore prints its own
PASS/FAIL line and the script exits non-zero if any of them fails.

The checks, verbatim from the roadmap's A-10 acceptance row:

1. ``GET /health`` answers 200.
2. A page (the dashboard) renders real numbers from the database.
3. A chat round-trip whose answer carries the number.
4. The deployed image tag equals HEAD's short SHA.
5. A response rendered at 380 px with no horizontal scroll (headless
   Chromium; checks 1-4 exercise the same HTTP surface a phone gets, this one
   measures layout, which HTML alone cannot).

Authentication is an identity token minted by gcloud for the service URL; the
service stays behind Cloud Run IAM (anonymous requests get 403).  The browser
drives the same service URL the HTTP checks use (``--url``), so a deployed
target is exercised exactly as a phone reaches it.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx

PROJECT = "project-fd9154a1-b4b1-47b5-8d2"
REGION = "europe-north2"
SERVICE = "spotify-ai"
SERVICE_URL = "https://spotify-ai-rhstl3e6ra-ma.a.run.app"

#: The viewport A-10 mandates, verbatim from the roadmap: "a response rendered
#: at 380 px with no horizontal scroll".
MOBILE_VIEWPORT_WIDTH = 380
MOBILE_VIEWPORT_HEIGHT = 844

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

#: An empty ``sql`` event's content — the pipeline erroring instead of naming
#: its query — must fail the SQL check, not pass vacuously.
_EMPTY_SQL_MARKERS = ("", "null")


def _parse_sse_events(stream_text: str) -> list[dict[str, Any]]:
    """Every ``data: {…}`` payload of an /api/chat/query SSE stream."""
    events: list[dict[str, Any]] = []
    for line in stream_text.splitlines():
        if not line.startswith("data: "):
            continue
        try:
            events.append(json.loads(line[6:]))
        except json.JSONDecodeError:
            events.append({"type": "unparseable", "content": line[6:]})
    return events


def _types_of(events: list[dict[str, Any]]) -> list[str]:
    return [event.get("type", "") for event in events]


def _event_content_of_type(events: list[dict[str, Any]], event_type: str) -> str:
    """Concatenate the ``content`` of every event of *event_type*."""
    return " ".join(
        event.get("content", "") for event in events if event.get("type") == event_type
    )


def _leaked_forbidden_text(events: list[dict[str, Any]]) -> list[str]:
    """Rail error text hidden anywhere in the stream — any event, not just text.

    A regression can surface inside ``tool_call`` or ``memory`` payloads too
    (KI-001 originally died inside a JSON payload); scanning every serialised
    event is what makes this check load-bearing for A-10.
    """
    leaked: list[str] = []
    for event in events:
        serialized = json.dumps(event)
        for needle in FORBIDDEN_ANSWER_TEXT:
            if needle in serialized and needle not in leaked:
                leaked.append(needle)
    return leaked


def _sql_shape_ok(sql_text: str) -> bool:
    """Does the ``sql`` event name an executable, read-only query?

    The SQL need not match a canonical string — the deployed model writes its
    own query every time.  What matters is that it names a source table
    (``FROM``), and reads rather than writes.
    """
    stripped = (sql_text or "").strip()
    if stripped.lower() in _EMPTY_SQL_MARKERS:
        return False
    # Collapse whitespace first: the deployed model writes its own query and
    # puts a newline before ``FROM`` (``SELECT … \nFROM daily_listening;``),
    # which a literal ``" FROM "`` search rejected as "names no source" — a
    # false failure on a perfectly valid read.
    upper = " ".join(stripped.split()).upper()
    return upper.startswith(("SELECT", "WITH")) and " FROM " in upper


def _sql_writes(sql_text: str) -> bool:
    """True when the SQL carries a write verb — the checker must refuse it."""
    upper = (sql_text or "").upper()
    return bool(
        re.search(
            r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|MERGE|EXECUTE|CALL)\b",
            upper,
        )
    )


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
        #: Testing seam: the transport the 380 px layout check drives Chromium
        #: through.  ``None`` in production — the browser fetches the real
        #: service URL — but the offline assertion tests point it at a local
        #: fake target so the layout criterion is measured, not skipped.
        self.layout_transport: httpx.BaseTransport | None = None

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

    def _client(self) -> httpx.Client:
        """The authenticated client the HTTP checks share.

        A seam (like ``_anonymous_client``) so the offline assertion tests can
        substitute a transport that reaches a local fake target while the
        production path still talks to the real service URL.
        """
        return httpx.Client(
            headers=self._headers(), timeout=60.0, follow_redirects=True
        )

    def _anonymous_client(self) -> httpx.Client:
        """A client carrying no auth at all, for the refusal check.

        A separate client, because a per-request ``headers={}`` is merged with
        the client's own headers and would silently keep the token.  (A seam
        rather than an inline constructor so the offline assertion tests can
        substitute a transport that reaches a local fake target.)
        """
        return httpx.Client(timeout=60.0, follow_redirects=True)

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
        """The revision must be the one just built — HEAD's short SHA.

        A first-class A-10 assertion, not a side effect: the tag comes from
        ``git rev-parse --short HEAD`` in the caller (scripts/deploy.sh) and is
        compared against the image Cloud Run is actually serving, so a deploy
        that silently left the previous revision live fails here with both
        tags named.
        """
        if not self.tag:
            return
        running = self.deployed_image_tag()
        self.check(
            "deployed image tag matches HEAD's short SHA",
            running == self.tag,
            f"running tag {running!r}, expected {self.tag!r} (git rev-parse --short HEAD)",
        )

    def check_health(self, client: httpx.Client) -> None:
        """``/health`` answers 200 and says ok."""
        response = client.get(f"{self.url}/health")
        ok = response.status_code == 200 and '"ok"' in response.text
        self.check("GET /health", ok, f"HTTP {response.status_code}")

    def check_anonymous_is_refused(self) -> None:
        """Anonymous access still fails closed."""
        with self._anonymous_client() as anonymous:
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
        status_code = None
        raw_text = ""
        try:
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
                status_code = response.status_code
                # A streaming response's ``.text`` raises ``ResponseNotRead``
                # until the body has been read — and ``ResponseNotRead`` is a
                # ``StreamError``, not an ``HTTPError``, so it escaped this
                # handler entirely and failed the whole smoke run with a
                # traceback instead of one named check.  Read, then parse.
                response.read()
                raw_text = response.text
        except (httpx.HTTPError, httpx.StreamError) as exc:
            self.check("POST /api/chat/query answers", False, f"transport: {exc}")
            return

        events = _parse_sse_events(raw_text)
        types = _types_of(events)

        if status_code != 200:
            self.check(
                "POST /api/chat/query answers",
                False,
                f"HTTP {status_code}, events {types}",
            )
            return

        # The answer still carries a real number (the original criterion).
        answer = _event_content_of_type(events, "text")
        numbers = _counts(answer)
        biggest = numbers[-1] if numbers else 0
        self.check(
            "POST /api/chat/query answers with a real number",
            bool(answer) and biggest >= MIN_PLAYS,
            f"{len(events)} events, largest number in the answer {biggest}",
        )

        # And the stream names the SQL that produced it (A-6's own criterion,
        # with show_sql=true in the request body).
        sql_text = _event_content_of_type(events, "sql")
        self.check(
            "the stream names the SQL that produced the answer",
            _sql_shape_ok(sql_text) and not _sql_writes(sql_text),
            f"sql event: {sql_text[:80] + '…' if len(sql_text) > 80 else sql_text!r}",
        )

        # And no broken-rail text hides anywhere in the stream.
        leaked = _leaked_forbidden_text(events)
        self.check(
            "the stream contains no rail error text",
            not leaked,
            f"found {leaked}" if leaked else "",
        )

    # ── entry point ────────────────────────────────────────────────────────

    def check_mobile_no_horizontal_scroll(
        self, transport: httpx.BaseTransport | None = None
    ) -> None:
        """A-10's fifth criterion: 380 px rendering with no horizontal scroll.

        Layout is measured, not guessed: a real headless Chromium is opened at
        the 380 px viewport and ``scrollWidth > clientWidth`` on the document's
        scrolling element is exactly what a horizontal scrollbar is.  When the
        browser or the page is unavailable the check fails loudly with the
        reason — a smoke test that skips quietly is the failure mode this
        script exists to end.

        *transport* is a testing seam: it carries the Chromium's document
        requests (which go through the same URL, headers and redirects as the
        checks above), so the offline assertion tests can point the browser at
        a local fake target without touching the network path of the real run.
        """
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            self.check(
                "dashboard renders at 380px with no horizontal scroll",
                False,
                f"Playwright is not installed, layout cannot be measured: {exc}",
            )
            return

        pairs: dict[str, int] = {}
        status = 0
        error: str | None = None
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch(
                    headless=True,
                    args=["--no-sandbox", "--disable-dev-shm-usage"],
                )
                context = browser.new_context(
                    viewport={
                        "width": MOBILE_VIEWPORT_WIDTH,
                        "height": MOBILE_VIEWPORT_HEIGHT,
                    },
                    device_scale_factor=3.0,
                    is_mobile=True,
                    has_touch=True,
                    ignore_https_errors=True,
                    user_agent=(
                        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/120.0.0.0 Mobile Safari/604.1"
                    ),
                )
                page = context.new_page()
                if transport is None and self.token:
                    # The service stays behind Cloud Run IAM: a browser that
                    # sends no identity token is answered 403 at the edge and
                    # renders nothing to measure (measured 2026-09-30).  The
                    # HTTP checks above carry the same token, minted for this
                    # same URL; the browser's requests carry it too.
                    context.set_extra_http_headers(
                        {"Authorization": f"Bearer {self.token}"}
                    )
                if transport is None:
                    response = page.goto(
                        f"{self.url}/dashboard", wait_until="load", timeout=60_000
                    )
                    status = response.status if response is not None else 0
                else:
                    # Route the document request through the injected
                    # transport: the browser renders exactly the bytes the
                    # target serves for /dashboard at the 380 px viewport.
                    from playwright.sync_api import Route

                    def _fulfil(route: Route) -> None:
                        try:
                            up = httpx.Request(
                                "GET",
                                route.request.url,
                                headers=dict(route.request.headers),
                            )
                            resp = transport.handle_request(up)
                        except Exception as exc:  # noqa: BLE001 — any fetch error renders as the failure it is
                            route.abort("failed")
                            raise RuntimeError(f"document fetch failed: {exc}") from exc
                        body = resp.content
                        route.fulfill(
                            status=resp.status_code,
                            content_type=resp.headers.get(
                                "content-type", "text/html; charset=utf-8"
                            ),
                            body=body,
                        )
                        nonlocal status
                        status = resp.status_code

                    page.route("**/dashboard", _fulfil)
                    page.goto(
                        f"{self.url}/dashboard", wait_until="load", timeout=60_000
                    )
                pairs = page.evaluate(
                    "() => ({"
                    "scrollWidth: document.scrollingElement.scrollWidth, "
                    "clientWidth: document.scrollingElement.clientWidth"
                    "})"
                )
                context.close()
                browser.close()
        except Exception as exc:  # noqa: BLE001 — any browser failure is a FAIL
            error = f"{type(exc).__name__}: {exc}"

        if error is not None:
            self.check(
                "dashboard renders at 380px with no horizontal scroll",
                False,
                f"browser run failed: {error}",
            )
            return
        overflow_by = pairs.get("scrollWidth", 0) - pairs.get("clientWidth", 0)
        self.check(
            "dashboard renders at 380px with no horizontal scroll",
            status == 200 and overflow_by <= 0,
            f"HTTP {status}, document {pairs.get('scrollWidth')}px wide in a "
            f"{pairs.get('clientWidth')}px viewport"
            + (f" — overflows by {overflow_by}px" if overflow_by > 0 else ""),
        )

    def run(self) -> int:
        """Run every check; return a shell exit code."""
        try:
            self.token = self._identity_token()
        except RuntimeError as exc:
            print(f"FAIL  could not authenticate — {exc}")
            return 1

        with self._client() as client:
            self.check_image_tag()
            self.check_health(client)
            self.check_anonymous_is_refused()
            self.check_dashboard_has_real_numbers(client)
            self.check_chat_round_trip(client)
        self.check_mobile_no_horizontal_scroll(self.layout_transport)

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
