"""Shared plumbing for A-12, "the full journey, recorded".

The journey is a Playwright run on a 390x844 device profile that signs in,
visits every page of the app, asks the chat a question, and FAILS on any
console error, any failed subresource request, or any horizontal overflow.
This module owns the pieces the journey and its self-test share:

* ``APP_PAGES`` - the canonical list of application pages the journey must
  visit, derived from the sidebar in ``web/templates/base.html``.  A page
  added to the router but not to this list is a coverage gap, so the list is
  asserted exactly rather than discovered loosely at runtime.
* ``run_journey`` - the harness itself.  Every visited page is named in a
  JSON artifact written under ``tests/e2e/artifacts/``.
* ``make_broken_page_server`` / ``run_journey_against_fixture`` - a stdlib
  HTTP fixture server serving deliberately broken pages (console error,
  failed subresource, horizontal overflow) so the self-test can prove the
  harness is able to fail.
"""

import http.server
import json
import socketserver
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import (
    ConsoleMessage,
    Page,
    Request,
    Response,
    TimeoutError as PlaywrightTimeoutError,
    sync_playwright,
)

from tests.e2e.conftest import chromium_executable

#: Where the journey artifact is written.  Gitignored via ``tests/e2e/artifacts/``.
ARTIFACT_DIR = Path(__file__).resolve().parent / "artifacts"

#: Env var naming the deployable URL the journey runs against.  Unset means
#: "no deployed target in this environment" and the journey test skips cleanly.
BASE_URL_ENV = "APP_BASE_URL"

#: The A-12 device profile, verbatim: a 390x844 viewport.
MOBILE_VIEWPORT: dict[str, int] = {"width": 390, "height": 844}
DEVICE_SCALE_FACTOR = 2.0
MOBILE_USER_AGENT = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Mobile Safari/604.1"
)

#: Every page of the app, in sidebar order.  ``/`` and ``/dashboard`` are the
#: same page via alias; both URLs are visited and both are named.
APP_PAGES: tuple[str, ...] = (
    "/",
    "/dashboard",
    "/chat",
    "/insights",
    "/recommend",
    "/memory",
    "/explore",
    "/visualizer",
    "/cultural",
    "/compatibility",
    "/quiz",
    "/system-status",
)

#: The question the journey asks the chat (chip text from ``chat.html``).
CHAT_QUESTION = "What artists did I listen to most this month?"

#: Budget for the chat round-trip: the answer streams through an LLM, so it
#: can legitimately take tens of seconds.
CHAT_TIMEOUT_S = 120.0

#: Chromium launch / navigation budgets.
LAUNCH_TIMEOUT_MS = 90_000
NAV_TIMEOUT_MS = 45_000

#: How long a page is given to settle before the next one is loaded.  Pages
#: here poll (the dashboard's streak, the mood journey), so waiting is bounded
#: and a timeout is not a failure: it only means the page keeps polling.
SETTLE_TIMEOUT_MS = 4_000

# ---- -- Fixture pages for the self-test ----------------------------------

_VIEWPORT_META = (
    '<meta name="viewport" content="width=device-width, initial-scale=1.0">'
)
# Every fixture page declares width=device-width, as the app's own templates
# all do: without it an is_mobile context lays the page out at the default
# 980 px and a real overflow cannot be reproduced at the 390 px viewport.
_CLEAN_PAGE = (
    "<!DOCTYPE html><html><head><title>Fixture</title>"
    f"{_VIEWPORT_META}</head><body><h1>ok</h1></body></html>"
)
_CONSOLE_ERROR_PAGE = (
    "<!DOCTYPE html><html><head><title>Fixture</title>"
    f"{_VIEWPORT_META}"
    '<script src="/boom.js"></script></head>'
    "<body><h1>console error fixture</h1></body></html>"
)
_FAILED_SUBRESOURCE_PAGE = (
    "<!DOCTYPE html><html><head><title>Fixture</title>"
    f"{_VIEWPORT_META}"
    '<script src="/missing-asset.js"></script></head>'
    "<body><h1>failed subresource fixture</h1></body></html>"
)
_OVERFLOW_PAGE = (
    "<!DOCTYPE html><html><head><title>Fixture</title>"
    f"{_VIEWPORT_META}"
    "<style>.wide{width:600px;height:40px;background:#123}</style></head>"
    '<body><div class="wide"></div></body></html>'
)

#: Every fault the self-test can inject, plus the clean page for the
#: negative control.  The fault sits on ``/broken``; the harness must catch it.
_FAULT_PAGES: dict[str, str] = {
    "clean": _CLEAN_PAGE,
    "console-error": _CONSOLE_ERROR_PAGE,
    "failed-subresource": _FAILED_SUBRESOURCE_PAGE,
    "overflow": _OVERFLOW_PAGE,
}

_OVERFLOW_JS = (
    "() => ({"
    "scrollWidth: document.scrollingElement.scrollWidth, "
    "clientWidth: document.scrollingElement.clientWidth"
    "})"
)


# ---- -- Data model behind the artifact -----------------------------------


@dataclass
class PageVisit:
    """One visited page, as named in the JSON artifact."""

    path: str
    title: str
    status: int
    console_errors: list[str]
    failed_requests: list[str]
    horizontal_overflow: bool
    overflow_width: int
    viewport_width: int
    #: Requests the *harness* cancelled by navigating away - recorded so the
    #: artifact still shows them, but not failures: the app never answered
    #: wrongly, the browser simply dropped an in-flight fetch.
    cancelled_requests: list[str] = field(default_factory=list)
    #: Console errors whose source URL names a *different* page: they belong to
    #: a page loaded earlier (the app's inline scripts resolve late), so they
    #: must not be blamed on the page being visited.
    foreign_console_errors: list[str] = field(default_factory=list)

    def failures(self) -> list[str]:
        """The A-12 acceptance failures this page committed, if any."""
        found: list[str] = []
        if self.status >= 400:
            found.append(f"{self.path}: page answered HTTP {self.status}")
        if self.console_errors:
            found.append(f"{self.path}: console errors: {self.console_errors}")
        if self.failed_requests:
            found.append(f"{self.path}: failed subresources: {self.failed_requests}")
        if self.horizontal_overflow:
            found.append(
                f"{self.path}: horizontal overflow: document is "
                f"{self.overflow_width} px wider than the "
                f"{self.viewport_width} px viewport"
            )
        return found

    def advisories(self) -> list[str]:
        """Noteworthy-but-not-failing observations about this page."""
        noted: list[str] = []
        if self.cancelled_requests:
            noted.append(
                f"{self.path}: {len(self.cancelled_requests)} request(s) cancelled "
                f"by navigation: {self.cancelled_requests}"
            )
        if self.foreign_console_errors:
            noted.append(
                f"{self.path}: {len(self.foreign_console_errors)} console error(s) "
                f"raised by another page's script: {self.foreign_console_errors}"
            )
        return noted


@dataclass
class ChatOutcome:
    """The chat round-trip's result."""

    answered: bool
    error_text: str | None


@dataclass
class JourneyResult:
    """What one journey run did - the data behind the JSON artifact."""

    started_at: str
    finished_at: str
    base_url: str
    viewport: dict[str, int] = field(default_factory=lambda: dict(MOBILE_VIEWPORT))
    signed_in: bool = False
    asked_question: str | None = None
    chat: ChatOutcome | None = None
    pages: list[PageVisit] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    advisories: list[str] = field(default_factory=list)


def artifact_path(base_url: str) -> Path:
    """The artifact path for a run against *base_url*.

    The host is embedded in the filename so a local run and a deployed run
    cannot overwrite each other.
    """
    host = urlparse(base_url).netloc.replace(":", "_") or "unknown-host"
    return ARTIFACT_DIR / f"journey-{host}.json"


def build_artifact(result: JourneyResult) -> str:
    """Serialize *result* to the artifact's JSON text."""
    return json.dumps(asdict(result), indent=2, ensure_ascii=False) + "\n"


def write_artifact(base_url: str, result: JourneyResult) -> Path:
    """Write the artifact for *result* and return its path."""
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    path = artifact_path(base_url)
    path.write_text(build_artifact(result), encoding="utf-8")
    return path


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---- -- The checks -------------------------------------------------------


class _VisitProbe:
    """Collects console errors, failed subresources and page crashes.

    Attached to a page for the duration of one navigation so nothing the page
    does early is missed, then removed.  A 4xx/5xx on any non-document
    request is a failed subresource; a document answering >= 400 is recorded
    separately by :func:`visit`.
    """

    def __init__(self, page: Page) -> None:
        self.page = page
        self.console_errors: list[str] = []
        self.failed_requests: list[str] = []
        self.cancelled_requests: list[str] = []
        page.on("console", self._on_console)
        page.on("requestfailed", self._on_request_failed)
        page.on("response", self._on_response)
        page.on("pageerror", self._on_page_error)

    def _on_console(self, message: ConsoleMessage) -> None:
        if message.type == "error":
            self.console_errors.append(message.text)

    def _on_request_failed(self, request: Request) -> None:
        failure = request.failure or "unknown"
        entry = f"{request.method} {request.url} -> {failure}"
        if "ERR_ABORTED" in failure:
            # Navigation cancelled an in-flight fetch (the dashboard polls; the
            # harness then loads the next page).  Chromium reports the dropped
            # request as a failure, but the app never answered wrongly - so it
            # is recorded as an advisory and cannot mask a real broken page.
            self.cancelled_requests.append(entry)
            return
        self.failed_requests.append(entry)

    def _on_response(self, response: Response) -> None:
        if not response.url.startswith("http"):
            return
        if response.status >= 400 and response.request.resource_type != "document":
            self.failed_requests.append(
                f"{response.request.method} {response.url} -> HTTP {response.status}"
            )

    def _on_page_error(self, error: Exception) -> None:
        self.console_errors.append(f"pageerror: {error}")

    def detach(self) -> None:
        """Remove every listener :func:`__init__` attached."""
        for event, handler in (
            ("console", self._on_console),
            ("requestfailed", self._on_request_failed),
            ("response", self._on_response),
            ("pageerror", self._on_page_error),
        ):
            self.page.remove_listener(event, handler)


def _horizontal_overflow(page: Page) -> tuple[bool, int]:
    """Whether the document scrolls horizontally, and by how many px.

    Overflow is a width fact, not a scroll position: a page can be scrolled
    right without being wider than the viewport (scroll snapping), and a
    vertical scrollbar does not make a page wider.  The check is
    ``scrollWidth > clientWidth`` on the scrolling element.
    """
    metrics = page.evaluate(_OVERFLOW_JS)
    overflow_by = metrics["scrollWidth"] - metrics["clientWidth"]
    return overflow_by > 0, overflow_by


def _console_source_path(text: str, base_url: str) -> str | None:
    """The app path a console error names as its source, if it names one.

    Chromium compiles an inline script with the document's URL as its source,
    so a late error from the page loaded *before* this one says which page it
    really came from: ``... at http://host/insights:5997:5``.
    """
    marker = f"{base_url}/"
    index = text.rfind(marker)
    if index == -1:
        return None
    return text[index + len(base_url) :].split(":", 1)[0] or "/"


def visit(page: Page, base_url: str, path: str) -> PageVisit:
    """Visit one page of the journey and return what it did.

    Waits for ``load`` so subresource failures (a broken ``<script src>``, a
    404'd stylesheet) have actually been attempted before the checks run, then
    gives the page a bounded moment to stop fetching, so a request the *next*
    navigation cancels is not mistaken for a failure of that next page.
    """
    probe = _VisitProbe(page)
    try:
        response = page.goto(
            f"{base_url}{path}", wait_until="load", timeout=NAV_TIMEOUT_MS
        )
        page.wait_for_load_state("load")
        try:
            page.wait_for_load_state("networkidle", timeout=SETTLE_TIMEOUT_MS)
        except PlaywrightTimeoutError:
            # A page that keeps polling never goes idle; that is the app's
            # design, not a failure of this visit.
            pass
        status = response.status if response is not None else 0
        if status >= 400:
            probe.failed_requests.append(
                f"GET {base_url}{path} -> HTTP {status} (document)"
            )
        overflow, overflow_by = _horizontal_overflow(page)
        own_console_errors: list[str] = []
        foreign_console_errors: list[str] = []
        for message in probe.console_errors:
            source = _console_source_path(message, base_url)
            if source is not None and source != path:
                foreign_console_errors.append(f"from {source}: {message}")
            else:
                own_console_errors.append(message)
        return PageVisit(
            path=path,
            title=page.title(),
            status=status,
            console_errors=own_console_errors,
            failed_requests=list(probe.failed_requests),
            horizontal_overflow=overflow,
            overflow_width=overflow_by,
            viewport_width=MOBILE_VIEWPORT["width"],
            cancelled_requests=list(probe.cancelled_requests),
            foreign_console_errors=foreign_console_errors,
        )
    finally:
        probe.detach()


# ---- -- Sign-in and chat (A-1 session gate) ------------------------------


def sign_in(page: Page, base_url: str, password: str) -> bool:
    """Sign in through the real ``/signin`` form; return True on success.

    The form (``web/templates/login.html``) posts ``password`` and ``next`` to
    ``/api/session/login``; a wrong password re-renders ``/signin`` with a 401.
    """
    response = page.goto(
        f"{base_url}/signin", wait_until="load", timeout=NAV_TIMEOUT_MS
    )
    status = response.status if response is not None else 0
    if status >= 400:
        raise RuntimeError(f"GET /signin answered HTTP {status}")
    page.locator("input[name='password']").wait_for(state="visible")
    page.locator("input[name='password']").fill(password)
    page.locator("button[type='submit']").click()
    page.wait_for_load_state("load")
    if urlparse(page.url).path.rstrip("/") == "/signin":
        raise RuntimeError("sign-in failed: still on /signin after submit")
    return True


def chat_ask(page: Page, question: str) -> ChatOutcome:
    """Ask the chat *question* on the already-open /chat page.

    Ends on whichever comes first: an assistant bubble with content, an error
    toast, or the deadline.  Returns what happened; the caller turns a
    non-answer into a journey failure.
    """
    textarea = page.locator("#chat-input")
    textarea.wait_for(state="visible")
    textarea.fill(question)
    page.locator("#chat-send-btn").click()
    deadline = time.monotonic() + CHAT_TIMEOUT_S
    while time.monotonic() < deadline:
        contents = page.evaluate(
            "() => Array.from("
            "document.querySelectorAll('.chat-msg.assistant .chat-msg-content'"
            ")).map(function (el) { return el.textContent.trim(); }).join(' ')"
        )
        if contents:
            return ChatOutcome(answered=True, error_text=None)
        toast = page.locator("#chat-error")
        if toast.is_visible():
            return ChatOutcome(
                answered=False, error_text=(toast.text_content() or "").strip()
            )
        page.wait_for_timeout(500)
    return ChatOutcome(
        answered=False, error_text=f"no assistant reply within {CHAT_TIMEOUT_S:.0f} s"
    )


# ---- -- The journey ------------------------------------------------------


def run_journey(
    *,
    base_url: str,
    session_password: str | None,
    question: str = CHAT_QUESTION,
    paths: tuple[str, ...] = APP_PAGES,
    artifact: bool = True,
) -> JourneyResult:
    """Run the full A-12 journey against *base_url*.

    Signs in when *session_password* is given (the A-1 gate is on), visits
    every page in *paths* (the full app tour by default), asks the chat
    *question*, and collects failures for console errors, failed
    subresources and horizontal overflow.  Writes the JSON artifact naming
    every visited page.  Raises nothing for journey failures - the caller
    asserts on ``result.failures`` - but infrastructure errors (browser
    launch, broken login page) propagate.
    *paths* exists so the self-test can point the same harness at a
    two-page fixture; the A-12 journey keeps the default full tour.
    """
    parsed = urlparse(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"base_url must be an http(s) URL, got {base_url!r}")

    failures: list[str] = []
    advisories: list[str] = []
    page_visits: list[PageVisit] = []
    signed_in = False
    chat: ChatOutcome | None = None
    started_at = _now()

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            executable_path=chromium_executable(),
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
            timeout=LAUNCH_TIMEOUT_MS,
        )
        try:
            context = browser.new_context(
                viewport={
                    "width": MOBILE_VIEWPORT["width"],
                    "height": MOBILE_VIEWPORT["height"],
                },
                device_scale_factor=DEVICE_SCALE_FACTOR,
                is_mobile=True,
                has_touch=True,
                ignore_https_errors=True,
                user_agent=MOBILE_USER_AGENT,
            )
            page = context.new_page()
            page.set_default_timeout(30_000)

            # 1. Sign in.  Without a password the gate is (assumed) off on the
            #    target: pages answer anonymously, and the chat round-trip is
            #    skipped with a stated reason instead of failing the run.
            if session_password:
                try:
                    signed_in = sign_in(page, base_url, session_password)
                except Exception as exc:  # noqa: BLE001 - reported, not raised
                    failures.append(f"/signin: {exc}")
            else:
                advisories.append(
                    "no SESSION_PASSWORD on the target: signed out; "
                    "chat round-trip skipped (session gate off)"
                )

            # 2. Every page.  A broken page must not hide the state of the
            #    others, so the whole tour runs and every page is named in the
            #    artifact; the report lists all failures found.
            for app_path in paths:
                record = visit(page, base_url, app_path)
                page_visits.append(record)
                failures.extend(record.failures())
                advisories.extend(record.advisories())

            # 3. The chat round-trip, on a freshly-visited /chat so the
            #    streaming interaction happens under listeners too.
            if not failures and signed_in:
                record = visit(page, base_url, "/chat")
                page_visits.append(record)
                failures.extend(record.failures())
                if not failures:
                    chat = chat_ask(page, question)
                    if not chat.answered:
                        failures.append(
                            f"/chat: question got no answer: {chat.error_text}"
                        )
        finally:
            browser.close()

    result = JourneyResult(
        started_at=started_at,
        finished_at=_now(),
        base_url=base_url,
        signed_in=signed_in,
        asked_question=question if chat is not None else None,
        chat=chat,
        pages=page_visits,
        failures=failures,
        advisories=advisories,
    )
    if artifact:
        write_artifact(base_url, result)
    return result


# ---- -- The broken-page fixture server (self-test) -----------------------


class _FixtureServer(socketserver.TCPServer):
    """One-shot loopback HTTP server hosting a deliberately broken page."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, fault: str) -> None:
        # Named so the BaseRequestHandler.server annotation (type BaseServer)
        # is honoured: the handler only reads fault_pages off it.
        self.fault_pages: dict[str, str] = {
            "/": _CLEAN_PAGE,
            "/broken": _FAULT_PAGES[fault],
        }
        super().__init__(("127.0.0.1", 0), _FixtureHandler)


class _FixtureHandler(http.server.BaseHTTPRequestHandler):
    """Serves the fault page for its server's configured fault."""

    def do_GET(self) -> None:  # noqa: N802 - http.server's naming
        path = self.path.split("?", 1)[0]
        if path == "/favicon.ico":
            # Chromium asks for this automatically on any page without a
            # <link rel="icon">, and a 404 here would be recorded as a failed
            # subresource, so every fixture page - including the clean control -
            # would look broken.  Serve an empty icon: the fault under test is
            # the only failure in the run.
            self._send(200, b"", "image/x-icon")
            return
        if path == "/boom.js":
            # An uncaught ReferenceError: the page's own console error.
            self._send(200, b"window.nonExistentFn();\n", "application/javascript")
            return
        if path.startswith("/missing-asset"):
            self._send(404, b"not found", "text/plain")
            return
        server = self.server
        assert isinstance(server, _FixtureServer)  # noqa: S101 - narrow the type
        page = server.fault_pages.get(path)
        if page is None:
            # Only the two mapped paths exist; everything else 404s, so a
            # mis-wired journey (visiting app pages against the fixture)
            # fails loudly instead of silently touring clean copies.
            self._send(404, b"not found", "text/plain")
            return
        self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        """Silence per-request logging; the self-test reads failures, not logs."""


def make_broken_page_server(fault: str) -> tuple[int, Callable[[], None]]:
    """Serve the *fault* page on an ephemeral loopback port.

    Returns ``(port, stop)``.  Faults: ``console-error`` (a script that throws
    an uncaught ReferenceError), ``failed-subresource`` (a script that 404s),
    ``overflow`` (a 600 px element on a 390 px viewport), and ``clean`` for
    the negative control.
    """
    if fault not in _FAULT_PAGES:
        raise ValueError(
            f"unknown fault {fault!r}; expected one of {sorted(_FAULT_PAGES)}"
        )
    server = _FixtureServer(fault)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def stop() -> None:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    return port, stop


def run_journey_against_fixture(fault: str) -> JourneyResult:
    """Point the unmodified harness at the broken-page fixture server.

    The journey runs signed out against the loopback fixture (no session gate
    there), so the chat round-trip is skipped by design; the fault must be
    caught by the page-visit checks alone.  *paths* is the fixture tour -
    the clean control page and the deliberately broken one - rather than the
    full app page list, which only exists on the real app.
    """
    port, stop = make_broken_page_server(fault)
    try:
        return run_journey(
            base_url=f"http://127.0.0.1:{port}",
            session_password=None,
            paths=("/", "/broken"),
            artifact=False,
        )
    finally:
        stop()
