"""F-1 · whose thread is it, and does it survive the process that started it.

The roadmap's acceptance for the chat layer ends on the hard half:

    *a thread started before a deploy is still present, with its messages,
    after the deploy*

A deploy is a new process: the old one is gone, its memory with it.  So the
only thread id that can pass that test is one derived from something that
outlives the process — the owner's identity — and the only place the thread and
its messages can live is the durable store.

This module measures both halves, and is explicit about which is which:

**(a) identity, no database.**  ``owner_thread_id`` is deterministic in
``SESSION_SECRET``; the same secret gives the same id *in a fresh interpreter*
(``subprocess`` — a genuinely new process, no shared memory), a rotated secret
gives a different one, and an unconfigured gate keeps the legacy ``default``
thread so turns already stored under it stay reachable.

**(b) the thread itself, live database.**  A turn is written under an owner-keyed
thread, and then *a second app instance* — a second revision, in as much as this
host can have one — resolves the owner's thread out of ``chat_sessions`` and
replays the messages.  Nothing in the request carries the thread id: it is
resolved from the owner's identity and the store.  The one thing this cannot do
locally is run the deploy, which is the owner's; see the item's report.
"""

import os
import re
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from spotify_ai.config.settings import Settings
from spotify_ai.services.chat_store import ChatStore
from spotify_ai.services.chat_thread import (
    LEGACY_THREAD_ID,
    belongs_to_owner,
    new_thread_id,
    owner_thread_id,
    owner_sessions,
    resolve_thread,
)
from tests.conftest import run_live

REPO = Path(__file__).resolve().parents[1]

THREAD_ATTR = re.compile(r'data-chat-thread-id="([^"]*)"')


def _fresh_process_owner_id(secret: str) -> str:
    """``owner_thread_id`` computed by a new interpreter.

    The shortest honest stand-in for "another revision": no state of any kind
    is carried over except the environment the two processes share.
    """
    code = (
        "from spotify_ai.config.settings import Settings\n"
        "from spotify_ai.services.chat_thread import owner_thread_id\n"
        f"print(owner_thread_id(Settings(session_secret={secret!r})))\n"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO / "src")
    completed = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return completed.stdout.strip()


def _app_client(monkeypatch: pytest.MonkeyPatch, secret: str) -> TestClient:
    """The real application, built with *secret* as the session secret.

    ``SESSION_SECRET`` alone is the configured half that does **not** close the
    app (``session_gate_enabled`` needs the password too), so this is an open
    app whose owner identity is the secret — exactly the production shape for
    the id, without a login.
    """
    monkeypatch.setenv("SESSION_SECRET", secret)
    monkeypatch.delenv("SESSION_PASSWORD", raising=False)
    from spotify_ai.api.main import create_app

    return TestClient(create_app())


# ---------------------------------------------------------------------------
# (a) identity — no database
# ---------------------------------------------------------------------------


class TestTheOwnerThreadId:
    def test_the_same_secret_is_the_same_thread_in_a_fresh_process(self) -> None:
        """Not a process value: a new interpreter answers the same id."""
        secret = "f1-identity-secret"
        here = owner_thread_id(Settings(session_secret=secret))
        there = _fresh_process_owner_id(secret)
        assert here == there, (
            "the owner thread id changed between processes: "
            f"{here!r} != {there!r} — a deploy would lose the thread"
        )

    def test_it_is_stable_within_the_process_too(self) -> None:
        settings = Settings(session_secret="f1-stable")
        assert owner_thread_id(settings) == owner_thread_id(settings)

    def test_a_rotated_secret_is_a_different_thread(self) -> None:
        """The id is *derived*, not remembered: rotating the secret moves it."""
        first = owner_thread_id(Settings(session_secret="f1-secret-one"))
        second = owner_thread_id(Settings(session_secret="f1-secret-two"))
        assert first != second

    def test_an_unconfigured_gate_keeps_the_legacy_thread(self) -> None:
        """Local development must not orphan the turns already in the store."""
        assert owner_thread_id(Settings(session_secret="")) == LEGACY_THREAD_ID
        assert owner_thread_id(Settings()) == LEGACY_THREAD_ID

    def test_the_id_carries_no_secret_material(self) -> None:
        secret = "f1-super-secret-value"
        thread_id = owner_thread_id(Settings(session_secret=secret))
        assert secret not in thread_id
        assert thread_id.startswith("owner-")
        assert re.fullmatch(r"owner-[0-9a-f]{20}", thread_id), thread_id

    def test_the_id_is_not_a_random_value(self) -> None:
        """Two guesses in a row would differ if this were a uuid4 or a counter."""
        secret = "f1-not-random"
        candidates = {
            owner_thread_id(Settings(session_secret=secret)) for _ in range(5)
        }
        assert len(candidates) == 1


class TestTheOwnersKeyspace:
    def test_a_new_thread_is_inside_the_owners_keyspace(self) -> None:
        owner = owner_thread_id(Settings(session_secret="f1-new-thread"))
        thread = new_thread_id(owner)
        assert belongs_to_owner(thread, owner)
        assert thread.startswith(owner + "-")

    def test_two_new_chats_are_two_threads(self) -> None:
        owner = LEGACY_THREAD_ID
        assert new_thread_id(owner) != new_thread_id(owner)

    def test_the_owner_thread_itself_belongs_to_the_owner(self) -> None:
        assert belongs_to_owner("default", "default")
        assert belongs_to_owner("owner-abc", "owner-abc")

    def test_a_foreign_session_is_not_the_owners(self) -> None:
        """A shared table holds other people's fixtures; they are not resumed."""
        assert not belongs_to_owner("a6-end-to-end-probe", "owner-abc")
        assert not belongs_to_owner("owner-abcd", "owner-abc")
        assert not belongs_to_owner("", "owner-abc")
        assert not belongs_to_owner("owner-abc-20260101T000000000000Z", "")


# ---------------------------------------------------------------------------
# (b) the thread is in the store — live database
# ---------------------------------------------------------------------------


class TestTheThreadOutlivesTheAppThatStartedIt:
    """The deploy half, measured against the real database.

    Skipped when the Cloud SQL proxy is not reachable (``live_engine``), which
    is the honest outcome on a host with no database: the identity half above
    still ran, and this says why it did not.

    The database work goes through ``run_live`` — the process-wide loop
    ``tests/conftest.py`` owns, which is the only loop the asyncpg pool may be
    used from.  The HTTP half is a different loop, so the pool is handed over
    (``dispose(close=False)``) before each request; without that the request
    cannot read the database at all, and ``resolve_thread`` would degrade to
    "empty thread" — the very failure this test exists to catch.
    """

    @pytest.fixture()
    def secret(self) -> str:
        """A secret unique to this test, so its thread cannot collide."""
        return f"f1-durability-{uuid.uuid4().hex[:12]}"

    def test_a_thread_and_its_messages_come_back_in_a_later_revision(
        self, live_engine: Any, monkeypatch: pytest.MonkeyPatch, secret: str
    ) -> None:
        owner = owner_thread_id(Settings(session_secret=secret))
        thread_id = new_thread_id(owner)
        question = "How many plays did I have in total?"
        answer = "The query returned 271613 plays."

        async def _write() -> None:
            await ChatStore.ensure_session(thread_id, title="F-1 durability probe")
            await ChatStore.append_turn(
                thread_id, question, answer, intent="query_db", provider="probe"
            )

        run_live(_write())

        try:
            # Resolution, on the loop that wrote the turn: the owner's identity
            # finds the thread in the store.
            first = run_live(resolve_thread(Settings(session_secret=secret)))
            assert first["owner_thread_id"] == owner
            assert first["thread_id"] == thread_id
            contents = [(m["role"], m["content"]) for m in first["messages"]]
            assert ("user", question) in contents
            assert ("assistant", answer) in contents

            # …and again, as the *next* revision would: a second resolution,
            # a second settings object, nothing carried over between them.
            after = run_live(resolve_thread(Settings(session_secret=secret)))
            assert after["thread_id"] == thread_id
            assert [m["content"] for m in after["messages"]] == [
                m["content"] for m in first["messages"]
            ]

            # The HTTP endpoint the sheet opens with answers the same thing.
            run_live(live_engine.dispose(close=False))
            client = _app_client(monkeypatch, secret)
            body = client.get("/api/chat/thread").json()
            assert body["thread_id"] == thread_id
            assert body["owner_thread_id"] == owner
            assert any(m["content"] == question for m in body["messages"])

            # And the shell's sheet carries the owner's thread id in its first
            # byte — the identity, resolved without a database read, so a page
            # renders with the store down.  Which *thread* the owner is in is
            # decided when the sheet opens, against the endpoint above, from
            # the store (that is the half that survives a deploy).
            run_live(live_engine.dispose(close=False))
            page = client.get("/")
            assert page.status_code == 200
            match = THREAD_ATTR.search(page.text)
            assert match is not None, "the shell's chat sheet renders no thread id"
            assert match.group(1) == owner
            assert belongs_to_owner(match.group(1), owner)
        finally:

            async def _cleanup() -> None:
                await ChatStore.delete(thread_id)

            run_live(live_engine.dispose(close=False))
            run_live(_cleanup())

    def test_a_session_outside_the_owners_keyspace_is_never_resumed(
        self, live_engine: Any, secret: str
    ) -> None:
        """Another item's fixture must not appear as the owner's conversation."""
        foreign = f"f1-foreign-{uuid.uuid4().hex[:12]}"

        async def _write() -> None:
            await ChatStore.ensure_session(foreign, title="not the owner's")
            await ChatStore.append_turn(
                foreign, "a foreign question", "a foreign answer", intent="query_db"
            )

        run_live(_write())

        try:
            resolved = run_live(resolve_thread(Settings(session_secret=secret)))
            assert resolved["thread_id"] != foreign
            assert all(
                m["content"] != "a foreign question" for m in resolved["messages"]
            )
        finally:

            async def _cleanup() -> None:
                await ChatStore.delete(foreign)

            run_live(_cleanup())


class TestTheThreadListIsTheOwners:
    def test_the_switcher_lists_only_owned_threads(
        self, live_engine: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SESSION_SECRET", "f1-session-list")
        settings = Settings(session_secret="f1-session-list")
        owner = owner_thread_id(settings)

        sessions = run_live(owner_sessions(settings, limit=50))

        assert isinstance(sessions, list)
        for session in sessions:
            assert belongs_to_owner(session["session_id"], owner), session

    def test_resolving_a_thread_with_no_store_is_an_owner_id_and_no_messages(
        self, live_engine: Any
    ) -> None:
        """A brand-new owner gets their id and an empty transcript, not an error."""
        settings = Settings(session_secret=f"f1-empty-{uuid.uuid4().hex[:12]}")
        resolved = run_live(resolve_thread(settings))
        assert resolved["thread_id"] == owner_thread_id(settings)
        assert resolved["messages"] == []
        assert resolved["available"] is True
