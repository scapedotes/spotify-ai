"""F-1 · the chat layer, driven in a real browser.

This is the half of the item's acceptance that no server-rendered assertion can
reach — *from every page one gesture opens it; it streams; closing it restores
the previous scroll position; a browser test opens it from three different
pages; swiping a track row opens it pre-seeded with that track's context* —
plus the local stand-in for the deploy half (a thread that was there before the
document was).

It runs against ``tests/e2e/chat_sheet_server.py`` on its own port (the shared
dev server on 8765 belongs to the other e2e modules) and stubs ``/api/chat/*``
at the network layer, so what is measured is the client's behaviour: which
request it makes, with which body, and what it draws.  Skipped, loudly, when
there is no Chromium (``tests/e2e/conftest.py``) or when the server cannot
start.
"""

import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Iterator

import pytest
from playwright.sync_api import Page, expect

REPO = Path(__file__).resolve().parents[2]
PORT = 8766
BASE_URL = f"http://127.0.0.1:{PORT}"

#: The three pages the layer is opened from, one per navigation shape: the
#: dashboard, the library grid, and a page with track rows on it.
THREE_PAGES = ("/", "/library", "/history")

#: An SSE answer, in the shape ``/api/chat/query`` really sends.
SSE_ANSWER = (
    'data: {"type": "intent", "content": "query_db"}\n\n'
    'data: {"type": "sql", "content": "SELECT SUM(plays) AS total FROM plays"}\n\n'
    'data: {"type": "text", "content": "You have **1,234** plays in total."}\n\n'
    'data: {"type": "done"}\n\n'
)

#: A thread that "already exists" — the store's answer, before this document.
STORED_THREAD: dict[str, Any] = {
    "thread_id": "owner-probe-20260101T000000000000Z",
    "owner_thread_id": "owner-probe",
    "messages": [
        {"role": "user", "content": "how many plays did I have last week?"},
        {"role": "assistant", "content": "Last week you played 1,234 tracks."},
    ],
    "turn_count": 1,
    "available": True,
}


def _free_port(port: int) -> None:
    """Kill whatever holds *port* — a leftover run of this module, nothing else."""
    try:
        import signal

        pids = subprocess.check_output(
            ["lsof", "-ti", f":{port}"], stderr=subprocess.DEVNULL
        ).decode()
        for pid in pids.split():
            try:
                os.kill(int(pid), signal.SIGKILL)
            except OSError, ValueError:
                pass
        if pids:
            time.sleep(1)
    except subprocess.CalledProcessError, OSError, FileNotFoundError:
        pass


def _env() -> dict[str, str]:
    """The server's environment: this worktree's code, and an open app.

    ``PYTHONPATH`` is the point of this fixture — the editable install points at
    another checkout, so without it the browser would be testing a different
    tree.  The session gate stays off (both halves empty) and the schedulers
    stay quiet, exactly as ``tests/conftest.py`` pins them for the suite.
    """
    env = dict(os.environ)
    env["PYTHONPATH"] = f"{REPO / 'src'}{os.pathsep}{REPO}"
    env["SESSION_SECRET"] = ""
    env["SESSION_PASSWORD"] = ""
    env["API_KEY"] = ""
    env["LEARNING_SCHEDULER_ENABLED"] = "false"
    return env


@pytest.fixture(scope="module")
def layer_server() -> Iterator[str]:
    """The shell on :8766 — see ``tests/e2e/chat_sheet_server.py``."""
    _free_port(PORT)
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "tests.e2e.chat_sheet_server:build",
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            str(PORT),
        ],
        cwd=str(REPO),
        env=_env(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(60):
            try:
                with urllib.request.urlopen(f"{BASE_URL}/library", timeout=3) as resp:
                    if resp.getcode() == 200:
                        break
            except urllib.error.URLError, ConnectionRefusedError, OSError:
                time.sleep(1)
        else:
            proc.kill()
            proc.wait()
            pytest.fail(f"the layer's test server did not come up on :{PORT}")
        yield BASE_URL
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


class _Api:
    """The stubbed ``/api/chat/*``: what was asked, and what comes back.

    ``hold=True`` leaves the query unanswered until :meth:`answer` is called, so
    a test can assert what the surface looks like *while the answer is on the
    wire* (the cursor, the Stop button, the streaming state) instead of racing a
    response that has already arrived.
    """

    def __init__(
        self, page: Page, thread: dict[str, Any] | None = None, hold: bool = False
    ) -> None:
        self.requests: list[dict[str, Any]] = []
        self.pending: list[Any] = []
        self.hold = hold
        self.thread = thread or {
            "thread_id": "probe-owner",
            "owner_thread_id": "probe-owner",
            "messages": [],
            "turn_count": 0,
            "available": True,
        }
        page.route("**/api/chat/query", self._query)
        page.route("**/api/chat/thread", self._thread)
        page.route("**/api/chat/threads", self._threads)
        page.route("**/api/chat/thread/new", self._new_thread)
        page.route("**/api/chat/history?**", self._history)

    def _query(self, route: Any) -> None:
        self.requests.append(json.loads(route.request.post_data or "{}"))
        if self.hold:
            self.pending.append(route)
            return
        route.fulfill(
            status=200,
            content_type="text/event-stream; charset=utf-8",
            body=SSE_ANSWER,
        )

    def answer(self) -> None:
        """Release the held query with the SSE answer."""
        assert self.pending, "no query is waiting to be answered"
        self.pending.pop(0).fulfill(
            status=200,
            content_type="text/event-stream; charset=utf-8",
            body=SSE_ANSWER,
        )

    def _thread(self, route: Any) -> None:
        route.fulfill(
            status=200, content_type="application/json", body=json.dumps(self.thread)
        )

    def _threads(self, route: Any) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(
                [
                    {
                        "session_id": self.thread["thread_id"],
                        "title": None,
                        "turn_count": self.thread["turn_count"],
                        "last_intent": "query_db",
                    }
                ]
            ),
        )

    def _new_thread(self, route: Any) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(
                {
                    "thread_id": "probe-owner-20260102T000000000000Z",
                    "owner_thread_id": "probe-owner",
                    "messages": [],
                    "turn_count": 0,
                    "available": True,
                }
            ),
        )

    def _history(self, route: Any) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(self.thread["messages"]),
        )


def _open(page: Page) -> None:
    page.click("[data-chat-open]")
    expect(page.locator("#chat-sheet")).to_be_visible()


class TestOneGestureOpensIt:
    @pytest.mark.parametrize("path", THREE_PAGES)
    def test_the_layer_opens_from_a_page(
        self, page: Page, layer_server: str, path: str
    ) -> None:
        stub = _Api(page)
        assert stub is not None
        page.goto(layer_server + path)
        _open(page)
        assert page.evaluate("document.body.dataset.chatSheet") == "open"
        assert page.get_attribute("[data-chat-open]", "aria-expanded") == "true"
        # The gesture has one job and a way back: Escape puts it away.
        page.keyboard.press("Escape")
        expect(page.locator("#chat-sheet")).to_be_hidden()
        assert page.get_attribute("[data-chat-open]", "aria-expanded") == "false"

    def test_the_keyboard_opens_it_and_gets_its_caret_back(
        self, page: Page, layer_server: str
    ) -> None:
        _Api(page)
        page.goto(layer_server + "/library")
        page.keyboard.press("Control+k")
        expect(page.locator("#chat-sheet")).to_be_visible()
        expect(page.locator('#chat-sheet [data-chat-role="input"]')).to_be_focused()
        page.keyboard.press("Escape")
        expect(page.locator("#chat-sheet")).to_be_hidden()
        expect(page.locator("[data-chat-open]")).to_be_focused()

    def test_the_layer_names_the_owner_thread_before_a_message_is_sent(
        self, page: Page, layer_server: str
    ) -> None:
        """Whose conversation it is is the server's answer, not the browser's."""
        _Api(page)
        page.goto(layer_server + "/library")
        thread_id = page.get_attribute("#chat-sheet", "data-chat-thread-id")
        assert thread_id, "the shell rendered no thread id"
        _open(page)
        # The store's answer wins once the sheet is open: this owner is in the
        # thread the endpoint resolved.
        expect(page.locator("#chat-sheet")).to_have_attribute(
            "data-chat-thread-id", "probe-owner"
        )


class TestItStreams:
    def test_a_question_streams_into_the_transcript(
        self, page: Page, layer_server: str
    ) -> None:
        stub = _Api(page, hold=True)
        page.goto(layer_server + "/library")
        _open(page)
        page.fill('#chat-sheet [data-chat-role="input"]', "how many plays do I have?")
        page.click('#chat-sheet [data-chat-role="send"]')

        # While the answer is on the wire the surface says so, the cursor is on
        # the message being written, and the turn can be stopped.
        expect(page.locator('#chat-sheet[data-chat-streaming="true"]')).to_be_visible()
        expect(page.locator('#chat-sheet [data-chat-role="stop"]')).to_be_visible()
        expect(
            page.locator("#chat-sheet .chat-msg-content.typing-cursor")
        ).to_have_count(1)
        expect(page.locator('#chat-sheet [data-chat-role="loading"]')).to_be_visible()

        stub.answer()

        content = page.locator(
            '#chat-sheet [data-chat-msg-role="assistant"] .chat-msg-content'
        )
        expect(content).to_contain_text("1,234")
        expect(
            page.locator('#chat-sheet[data-chat-streaming="false"]')
        ).to_be_attached()
        expect(page.locator("#chat-sheet .typing-cursor")).to_have_count(0)
        expect(page.locator('#chat-sheet [data-chat-role="stop"]')).to_be_hidden()

        # The SQL block belongs to the message that carried it...
        expect(page.locator("#chat-sheet .chat-sql-block")).to_have_count(1)
        page.click('#chat-sheet [data-chat-role="sql-toggle"]')
        expect(page.locator("#chat-sheet .chat-sql-body")).to_have_class(
            re.compile(r"chat-sql-body(?!.*collapsed)")
        )
        # ...and the per-message controls are there: copy, and retry.
        assert page.locator('#chat-sheet [data-chat-action="copy"]').count() >= 1
        assert page.locator('#chat-sheet [data-chat-action="retry"]').count() == 1

        # What went on the wire: the question, and the owner's thread — not
        # "default", and not a thread the browser invented.
        assert stub.requests, "no query was posted"
        first = stub.requests[0]
        assert first["question"] == "how many plays do I have?"
        assert first["session_id"] == "probe-owner"
        assert first["show_sql"] is True

    def test_stop_abandons_the_turn_and_keeps_what_arrived(
        self, page: Page, layer_server: str
    ) -> None:
        stub = _Api(page, hold=True)
        page.goto(layer_server + "/library")
        _open(page)
        page.fill('#chat-sheet [data-chat-role="input"]', "an answer I do not want")
        page.click('#chat-sheet [data-chat-role="send"]')
        expect(page.locator('#chat-sheet [data-chat-role="stop"]')).to_be_visible()
        page.click('#chat-sheet [data-chat-role="stop"]')
        expect(page.locator('#chat-sheet [data-chat-role="stopped"]')).to_be_visible()
        expect(
            page.locator('#chat-sheet[data-chat-streaming="false"]')
        ).to_be_attached()
        assert stub.requests, "the turn never reached the server"

    def test_the_session_list_switches_threads(
        self, page: Page, layer_server: str
    ) -> None:
        _Api(page)
        page.goto(layer_server + "/library")
        _open(page)
        select = page.locator('#chat-sheet [data-chat-role="thread-list"]')
        expect(select).to_be_visible()
        assert select.locator("option").first.get_attribute("value") == "probe-owner"


class TestClosingItRestoresTheScroll:
    def test_the_page_comes_back_where_it_was(
        self, page: Page, layer_server: str
    ) -> None:
        _Api(page)
        # The harness serves no /api routes, so the fragments the shell asks for
        # fail and collapse after first paint: the page is ~3000px tall at load
        # and ~1100px once it settles.  Wait for it to settle before scrolling,
        # or "where the page was" is measured against a document that no longer
        # exists by the time the sheet opens.
        page.goto(layer_server + "/history", wait_until="networkidle")
        page.wait_for_timeout(500)
        # The transcript scrolls; the page behind must not.
        page.evaluate("window.scrollTo(0, 600)")
        before = page.evaluate("window.scrollY")
        assert before > 0, "the page was not long enough to scroll — pick another"

        _open(page)
        page.evaluate(
            "document.querySelector('#chat-sheet [data-chat-role=\"messages\"]').scrollTop = 400"
        )
        assert page.get_attribute("#chat-sheet", "data-chat-scroll-at-open") == str(
            before
        )

        page.click('#chat-sheet [data-chat-role="close"]')
        expect(page.locator("#chat-sheet")).to_be_hidden()
        assert page.evaluate("window.scrollY") == before
        assert page.get_attribute("#chat-sheet", "data-chat-scroll-restored") == str(
            before
        )


class TestSwipingATrackRowSeedsIt:
    def test_a_swipe_opens_it_with_that_track(
        self, page: Page, layer_server: str
    ) -> None:
        stub = _Api(page)
        page.goto(layer_server + "/history")
        row = page.locator("[data-track-actions]").first
        row.scroll_into_view_if_needed()
        name = row.get_attribute("data-track-seed-name")
        artist = row.get_attribute("data-track-seed-artist")
        assert name, "the row carries no track context for a swipe to seed"

        box = row.bounding_box()
        assert box is not None
        mid = box["y"] + box["height"] / 2
        page.mouse.move(box["x"] + box["width"] - 4, mid)
        page.mouse.down()
        page.mouse.move(box["x"] + 4, mid, steps=12)
        page.mouse.up()

        expect(page.locator("#chat-sheet")).to_be_visible()
        sheet = page.locator("#chat-sheet")
        expect(sheet).to_have_attribute("data-chat-seed-name", name)
        if artist:
            expect(sheet).to_have_attribute("data-chat-seed-artist", artist)
        seed = page.get_attribute("#chat-sheet", "data-chat-seed")
        assert seed and name in seed, seed
        # Pre-seeded *and asked*: the question on the wire names the track.
        assert stub.requests, "the seeded question was never posted"
        question = stub.requests[0]["question"]
        assert name in question, question

    def test_the_ask_button_does_the_same_thing(
        self, page: Page, layer_server: str
    ) -> None:
        """The swipe's keyboard twin: same act, no pointer required."""
        stub = _Api(page)
        page.goto(layer_server + "/history")
        button = page.locator("[data-track-ask]").first
        name = button.get_attribute("data-track-name")
        assert name
        button.click()
        expect(page.locator("#chat-sheet")).to_be_visible()
        expect(page.locator("#chat-sheet")).to_have_attribute(
            "data-chat-seed-name", name
        )
        assert stub.requests and name in stub.requests[0]["question"]


class TestAThreadFromBeforeTheDeploy:
    def test_the_layer_replays_the_thread_the_store_remembers(
        self, page: Page, layer_server: str
    ) -> None:
        """The local stand-in for the deploy, and what it does *not* prove.

        A deploy replaces the process, not the database; this test replaces the
        *document* (two loads, nothing carried over in the browser) and shows
        the thread and its messages coming back from the store's answer.  The
        deploy itself is the owner's; the store's half is asserted against the
        live database in ``tests/test_chat_thread.py``.
        """
        _Api(page, thread=STORED_THREAD)

        for visit in ("first", "after-the-reload"):
            page.goto(layer_server + "/library")
            _open(page)
            messages = page.locator('#chat-sheet [data-chat-role="messages"]')
            expect(messages).to_contain_text("how many plays did I have last week?")
            expect(messages).to_contain_text("Last week you played 1,234 tracks.")
            assert page.locator('#chat-sheet [data-chat-stored="true"]').count() == 2, (
                visit
            )
            page.keyboard.press("Escape")
            expect(page.locator("#chat-sheet")).to_be_hidden()

    def test_a_new_chat_leaves_the_old_thread_behind(
        self, page: Page, layer_server: str
    ) -> None:
        _Api(page, thread=STORED_THREAD)
        page.goto(layer_server + "/library")
        _open(page)
        expect(page.locator('#chat-sheet [data-chat-role="messages"]')).to_contain_text(
            "how many plays did I have last week?"
        )
        page.click('#chat-sheet [data-chat-role="new-thread"]')
        expect(page.locator("#chat-sheet")).to_have_attribute(
            "data-chat-thread-id", "probe-owner-20260102T000000000000Z"
        )
        assert page.locator("#chat-sheet [data-chat-stored]").count() == 0


class TestTheChipKnowsTheSurface:
    """F-2 · what the sheet is speaking about, driven in a real browser.

    The server-rendered half (the chip names the entity) and the endpoint half
    (the context changes the answer) are asserted in
    ``tests/test_surface_context.py``.  This is the third: the *client* reads
    the chip out of the document it is in, puts it on the wire with the turn,
    and stops putting it there when the owner clears it.  ``_Api.requests`` is
    the evidence — what the page actually sent, not what it meant to.

    ``?period=`` is the surface used here because it needs no row: the window is
    the page's own statement about itself, so the test does not depend on a
    particular playlist or artist existing in the shared database.
    """

    def _open_on(self, page: Page, url: str) -> None:
        page.goto(url)
        _open(page)

    def _ask(self, page: Page) -> None:
        page.fill(
            '#chat-sheet [data-chat-role="input"]',
            "what did I listen to most this period?",
        )
        page.click('#chat-sheet [data-chat-role="send"]')
        expect(
            page.locator(
                '#chat-sheet [data-chat-msg-role="assistant"] .chat-msg-content'
            )
        ).to_contain_text("1,234")

    def test_the_turn_carries_the_entity_the_page_is_about(
        self, page: Page, layer_server: str
    ) -> None:
        stub = _Api(page)
        self._open_on(page, layer_server + "/?period=90d")

        chip = page.locator('#chat-sheet [data-chat-role="context"]')
        expect(chip).to_be_visible()
        expect(
            page.locator('#chat-sheet [data-chat-role="context-name"]')
        ).to_contain_text("90 days")
        assert page.get_attribute("#chat-sheet", "data-chat-context") == "period"

        self._ask(page)
        assert stub.requests, "no query was posted"
        assert stub.requests[-1]["context"] == {
            "kind": "period",
            "label": "90 days",
            "reference": "90",
        }

    def test_clearing_the_chip_stops_sending_it(
        self, page: Page, layer_server: str
    ) -> None:
        stub = _Api(page)
        self._open_on(page, layer_server + "/?period=90d")
        chip = page.locator('#chat-sheet [data-chat-role="context"]')
        expect(chip).to_be_visible()

        page.click('#chat-sheet [data-chat-role="context-clear"]')
        expect(chip).to_be_hidden()
        assert page.get_attribute("#chat-sheet", "data-chat-context") is None
        assert page.evaluate("window.SpotifyChat.sheet().context()") is None

        self._ask(page)
        assert "context" not in stub.requests[-1], stub.requests[-1]

    def test_a_page_that_names_no_entity_claims_none(
        self, page: Page, layer_server: str
    ) -> None:
        """/library is about a grid, not an entity: no chip, and no context sent."""
        stub = _Api(page)
        self._open_on(page, layer_server + "/library")
        expect(page.locator('#chat-sheet [data-chat-role="context"]')).to_be_hidden()
        assert page.evaluate("window.SpotifyChat.sheet().context()") is None

        self._ask(page)
        assert "context" not in stub.requests[-1], stub.requests[-1]

    def test_clearing_is_the_documents_not_the_browsers(
        self, page: Page, layer_server: str
    ) -> None:
        """Nothing is stored, so the *next* page states its own surface again.

        Clearing is not a preference that follows the owner around; it is this
        document's sheet ceasing to claim an entity.  The document after it
        names its own window, because that is where the context comes from.
        """
        _Api(page)
        self._open_on(page, layer_server + "/?period=90d")
        page.click('#chat-sheet [data-chat-role="context-clear"]')
        expect(page.locator('#chat-sheet [data-chat-role="context"]')).to_be_hidden()

        self._open_on(page, layer_server + "/?period=7d")
        expect(page.locator('#chat-sheet [data-chat-role="context"]')).to_be_visible()
        expect(
            page.locator('#chat-sheet [data-chat-role="context-name"]')
        ).to_contain_text("7 days")
        assert page.get_attribute("#chat-sheet", "data-chat-context") == "period"
