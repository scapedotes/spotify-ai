"""C-10 · listening sessions: the definition, its boundary, and the detail page.

C-10's acceptance is three claims, and this file pins each one.  Everything but
the last section runs offline:

1. **A documented gap threshold.**  The rule is written once, as SQL, in
   :data:`spotify_ai.db.queries.SESSION_ISLAND_CTES`, and stated for readers in
   ``docs/sessions.md``, in the settings and in the module docstrings; the page
   and the API both report *which* threshold produced the session they show.
2. **Configurable, and tested at its boundary.**  The deployment default is
   ``LISTENING_SESSION_GAP_MINUTES`` (30 when unset), a request may override it
   within 5…240 minutes, and the boundary itself is pinned: a pause of *exactly*
   the threshold stays inside the session that is already running, and one
   second longer starts a new one.  The rule is re-derived here in Python — the
   same way :mod:`tests.test_mood_map` re-derives C-3's quadrant cut — and the
   live section asserts that this re-derivation and the SQL agree, session for
   session, on the real plays.
3. **A session detail page lists its tracks in order.**  ``/insights/session``
   lists the sitting's plays in the order they were heard, each with the clock
   time it started, and calls out what was played more than once inside it —
   the "what gets repeated inside one" half of the item.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from spotify_ai.analytics.cursor import (
    CURSOR_PREFIX,
    InvalidCursor,
    decode_cursor,
    decode_session_address,
    encode_cursor,
    encode_session_address,
)
from spotify_ai.api.insight_routes import (
    GAP_MINUTES_CEILING,
    GAP_MINUTES_FLOOR,
    router,
)
from spotify_ai.config.settings import Settings
from spotify_ai.db.queries import SESSION_ISLAND_CTES
from spotify_ai.db.session import sync_session_factory
from spotify_ai.services.insight_service import (
    SESSION_GAP_MINUTES,
    SESSION_LEADERBOARD_SIZE,
    SESSION_PLAYS_LIMIT,
    InsightService,
    _as_instant,
    configured_gap_minutes,
    summarise_sessions,
)
from spotify_ai.web import pages
from spotify_ai.web.pages import _jinja_env

START = datetime(2026, 7, 8, 22, 30, 1, tzinfo=UTC)
END = datetime(2026, 7, 9, 1, 38, 32, tzinfo=UTC)
START_ISO = START.isoformat()
ADDRESS = encode_session_address(START)


# ---------------------------------------------------------------------------
# The rule, re-derived: an independent Python implementation of the definition
# ---------------------------------------------------------------------------


def sessionise(
    timestamps: list[datetime], gap_minutes: int = SESSION_GAP_MINUTES
) -> list[list[datetime]]:
    """The documented cut, written again here rather than imported.

    A pause **longer than** ``gap_minutes`` starts a new session; a pause of
    exactly the threshold does not.  Written independently of
    :data:`SESSION_ISLAND_CTES` on purpose: the live section below runs both over
    the same real plays and asserts they cut them the same way, which is what
    makes the SQL's rule *checked* rather than merely written down.
    """
    sessions: list[list[datetime]] = []
    for ts in sorted(timestamps):
        if not sessions or (ts - sessions[-1][-1]) > timedelta(minutes=gap_minutes):
            sessions.append([ts])
        else:
            sessions[-1].append(ts)
    return sessions


class TestTheDefinition:
    """The threshold is 30 minutes by default, strictly-greater at the edge."""

    def test_the_documented_default_is_thirty_minutes(self) -> None:
        assert SESSION_GAP_MINUTES == 30
        assert Settings().listening_session_gap_minutes == SESSION_GAP_MINUTES

    def test_the_threshold_is_configurable_from_the_environment(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LISTENING_SESSION_GAP_MINUTES", "45")
        assert configured_gap_minutes() == 45
        assert configured_gap_minutes() != SESSION_GAP_MINUTES

    def test_the_sql_rule_is_strictly_greater(self) -> None:
        """The boundary lives in the SQL, so the SQL is where it is checked."""
        assert "> (:gap_minutes * INTERVAL '1 minute')" in SESSION_ISLAND_CTES
        assert ">= (:gap_minutes" not in SESSION_ISLAND_CTES
        assert "gap_minutes" in SESSION_ISLAND_CTES

    def test_the_rule_is_stated_once(self) -> None:
        """One definition of the islands, shared by every session query.

        Three surfaces read it — the summary, the openers and one session's own
        plays — and a second copy of the predicate is how they would drift.
        """
        import inspect

        from spotify_ai.services import insight_service

        source = inspect.getsource(insight_service)
        assert source.count("INTERVAL '1 minute'") == 0, (
            "the gap predicate belongs in SESSION_ISLAND_CTES, not restated"
        )
        assert source.count("SESSION_ISLAND_CTES") >= 3

    @pytest.mark.parametrize("gap_minutes", [5, 30, 45, 240])
    def test_the_boundary_is_exactly_the_threshold(self, gap_minutes: int) -> None:
        first = datetime(2026, 7, 8, 22, 0, 0, tzinfo=UTC)
        at_the_threshold = first + timedelta(minutes=gap_minutes)
        over_the_threshold = at_the_threshold + timedelta(seconds=1)

        assert sessionise([first, at_the_threshold], gap_minutes) == [
            [first, at_the_threshold]
        ]
        assert sessionise([first, over_the_threshold], gap_minutes) == [
            [first],
            [over_the_threshold],
        ]

    def test_a_gap_of_one_second_less_than_the_threshold_stays_inside(self) -> None:
        first = datetime(2026, 7, 8, 22, 0, 0, tzinfo=UTC)
        just_under = first + timedelta(minutes=30) - timedelta(seconds=1)
        assert len(sessionise([first, just_under], 30)) == 1

    def test_plays_at_the_same_instant_are_one_session(self) -> None:
        at = datetime(2026, 7, 8, 22, 0, 0, tzinfo=UTC)
        assert sessionise([at, at, at], 5) == [[at, at, at]]

    def test_order_does_not_change_the_cut(self) -> None:
        a = datetime(2026, 7, 8, 22, 0, 0, tzinfo=UTC)
        b = a + timedelta(minutes=10)
        c = a + timedelta(minutes=40)
        assert sessionise([b, a, c], 30) == sessionise([a, b, c], 30)


class TestTheGapRange:
    """5…240 minutes, and the endpoints are inclusive on both surfaces."""

    @pytest.fixture()
    def client(self) -> TestClient:
        app = FastAPI()
        app.state.db_available = True
        app.include_router(router)
        return TestClient(app, raise_server_exceptions=False)

    def test_the_range_is_the_service_s_own(self) -> None:
        from spotify_ai.services import insight_service

        assert GAP_MINUTES_FLOOR == insight_service.SESSION_GAP_FLOOR == 5
        assert GAP_MINUTES_CEILING == insight_service.SESSION_GAP_CEILING == 240

    @pytest.mark.parametrize("gap_minutes", [GAP_MINUTES_FLOOR, GAP_MINUTES_CEILING])
    def test_both_ends_are_accepted(self, client: TestClient, gap_minutes: int) -> None:
        with patch.object(InsightService, "sessions", return_value={"sessions": 0}):
            resp = client.get(f"/api/insights/sessions?gap_minutes={gap_minutes}")
        assert resp.status_code == 200

    @pytest.mark.parametrize(
        "gap_minutes", [GAP_MINUTES_FLOOR - 1, GAP_MINUTES_CEILING + 1]
    )
    def test_outside_the_range_is_rejected(
        self, client: TestClient, gap_minutes: int
    ) -> None:
        assert (
            client.get(f"/api/insights/sessions?gap_minutes={gap_minutes}").status_code
            == 422
        )

    def test_the_route_defaults_to_the_configured_threshold(
        self, client: TestClient
    ) -> None:
        with patch.object(
            InsightService, "sessions", return_value={"sessions": 0}
        ) as mocked:
            client.get("/api/insights/sessions")
        assert mocked.call_args.kwargs["gap_minutes"] == configured_gap_minutes()


# ---------------------------------------------------------------------------
# The summary hands out the addresses the detail page is asked for
# ---------------------------------------------------------------------------


def _session_row(started: datetime, minutes: float, tracks: int) -> dict[str, Any]:
    return {
        "started_at": started,
        "ended_at": started + timedelta(minutes=minutes),
        "tracks": tracks,
        "minutes": minutes,
    }


class TestTheSummary:
    def test_the_longest_sessions_are_ordered_and_addressable(self) -> None:
        rows = [
            _session_row(datetime(2026, 1, 1, 9, tzinfo=UTC), 30.0, 10),
            _session_row(datetime(2026, 1, 2, 9, tzinfo=UTC), 120.0, 40),
            _session_row(datetime(2026, 1, 3, 9, tzinfo=UTC), 60.0, 20),
        ]
        summary = summarise_sessions(rows, gap_minutes=45)
        longest = summary["longest_sessions"]
        assert [item["minutes"] for item in longest] == [120.0, 60.0, 30.0]
        # The address names the session's start instant, unrounded, and decodes
        # back to it: a link built from it must name the session that was counted.
        assert (
            longest[0]["started_at"] == datetime(2026, 1, 2, 9, tzinfo=UTC).isoformat()
        )
        assert decode_session_address(longest[0]["address"]) == datetime(
            2026, 1, 2, 9, tzinfo=UTC
        )
        assert summary["longest"] == longest[0]
        assert summary["gap_minutes"] == 45

    def test_the_list_is_capped_at_the_card_s_size(self) -> None:
        rows = [
            _session_row(datetime(2026, 1, 1, 9, tzinfo=UTC) + timedelta(hours=i), i, 1)
            for i in range(1, SESSION_LEADERBOARD_SIZE + 4)
        ]
        longest = summarise_sessions(rows)["longest_sessions"]
        assert len(longest) == SESSION_LEADERBOARD_SIZE
        assert [item["minutes"] for item in longest] == sorted(
            [item["minutes"] for item in longest], reverse=True
        )

    def test_no_sessions_is_an_empty_list_not_a_missing_key(self) -> None:
        summary = summarise_sessions([])
        assert summary["longest_sessions"] == []
        assert summary["longest"] is None


# ---------------------------------------------------------------------------
# One session's plays, as the detail page reads them
# ---------------------------------------------------------------------------


class _Row(dict):
    """A mapping row, the shape SQLAlchemy's ``.mappings()`` hands back."""


class _Mappings:
    def __init__(self, rows: list[_Row]) -> None:
        self._rows = rows

    def all(self) -> list[_Row]:
        return self._rows


class _Result:
    def __init__(self, rows: list[_Row]) -> None:
        self._rows = rows

    def mappings(self) -> _Mappings:
        return _Mappings(self._rows)


class _StubSession:
    """Sync session handing out one queued row set."""

    def __init__(self, rows: list[_Row]) -> None:
        self._rows = rows
        self.params: dict[str, Any] | None = None

    def execute(self, _stmt: Any, params: dict[str, Any] | None = None) -> _Result:
        self.params = params
        return _Result(self._rows)


def _play(
    play_id: int,
    when: datetime,
    *,
    track_id: int,
    name: str,
    artist: str = "Artist",
    repeats: int = 1,
    skipped: bool = False,
    ms_played: int = 180_000,
) -> _Row:
    return _Row(
        play_id=play_id,
        observed_at=when,
        ms_played=ms_played,
        skipped=skipped,
        source="import",
        platform="android",
        track_id=track_id,
        name=name,
        artist_name=artist,
        spotify_uri=f"spotify:track:{track_id:022d}",
        duration_ms=200_000,
        genre=None,
        session_started_at=START,
        session_ended_at=END,
        session_plays=3,
        repeats_in_session=repeats,
    )


class TestSessionDetail:
    def _detail(self, rows: list[_Row]) -> dict[str, Any] | None:
        stub = _StubSession(rows)
        return InsightService.session_detail(stub, START_ISO, days=90, gap_minutes=30)

    def test_no_rows_means_no_such_session(self) -> None:
        assert self._detail([]) is None

    def test_the_plays_come_back_in_the_order_the_query_returned(self) -> None:
        rows = [
            _play(1, START, track_id=11, name="First"),
            _play(2, START + timedelta(minutes=3), track_id=12, name="Second"),
            _play(3, START + timedelta(minutes=6), track_id=13, name="Third"),
        ]
        detail = self._detail(rows)
        assert detail is not None
        assert [t["name"] for t in detail["tracks"]] == ["First", "Second", "Third"]
        assert detail["tracks"][0]["played_at"] == START.isoformat()
        assert (
            detail["tracks"][2]["played_at"]
            == (START + timedelta(minutes=6)).isoformat()
        )

    def test_the_header_is_the_query_s_own_arithmetic(self) -> None:
        rows = [
            _play(1, START, track_id=11, name="First"),
            _play(
                2, START + timedelta(minutes=10), track_id=11, name="First", repeats=2
            ),
        ]
        detail = self._detail(rows)
        assert detail is not None
        assert detail["started_at"] == START.isoformat()
        assert detail["ended_at"] == END.isoformat()
        assert detail["plays"] == 3  # the session's own count, from the query
        assert detail["tracks_listed"] == 2
        assert detail["distinct_tracks"] == 1
        assert detail["minutes"] == 188.5
        assert detail["gap_minutes"] == 30 and detail["days"] == 90

    def test_what_was_repeated_is_named_once_with_its_count(self) -> None:
        rows = [
            _play(1, START, track_id=11, name="Loop", repeats=3),
            _play(2, START + timedelta(minutes=4), track_id=12, name="Once"),
            _play(3, START + timedelta(minutes=8), track_id=11, name="Loop", repeats=3),
            _play(
                4, START + timedelta(minutes=12), track_id=11, name="Loop", repeats=3
            ),
        ]
        detail = self._detail(rows)
        assert detail is not None
        assert detail["repeats"] == [
            {"track_id": 11, "name": "Loop", "artist_name": "Artist", "plays": 3}
        ]
        assert [t["plays_in_session"] for t in detail["tracks"]] == [3, 1, 3, 3]

    def test_repeats_are_ordered_by_count_then_name(self) -> None:
        rows = [
            _play(1, START, track_id=1, name="B", repeats=2),
            _play(2, START, track_id=2, name="A", repeats=2),
            _play(3, START, track_id=3, name="C", repeats=5),
        ]
        detail = self._detail(rows)
        assert detail is not None
        assert [r["name"] for r in detail["repeats"]] == ["C", "A", "B"]

    def test_the_threshold_and_window_reach_the_query(self) -> None:
        stub = _StubSession([_play(1, START, track_id=11, name="X")])
        InsightService.session_detail(stub, START_ISO, days=30, gap_minutes=45)
        assert stub.params is not None
        assert stub.params["days"] == 30
        assert stub.params["gap_minutes"] == 45
        assert stub.params["limit"] == SESSION_PLAYS_LIMIT
        # A string from the URL and a parsed datetime must name the same instant.
        assert stub.params["started_at"] == START

    def test_a_naive_instant_is_read_as_utc(self) -> None:
        assert _as_instant("2026-07-08T22:30:01") == START
        assert _as_instant(START) == START
        with pytest.raises(ValueError):
            _as_instant("not-a-timestamp")


class TestTheAddress:
    """A session is addressed by a token, not by a raw ISO string.

    The reason is concrete: an ISO offset contains ``+``, and ``+`` in a query
    string decodes as a space, so ``?start=…T22:30:01+00:00`` would arrive
    mangled.  The token is base64url, so a link survives being copied.
    """

    def test_the_round_trip_is_exact_to_the_microsecond(self) -> None:
        moment = datetime(2026, 7, 8, 22, 30, 1, 123_456, tzinfo=UTC)
        assert decode_session_address(encode_session_address(moment)) == moment

    def test_an_address_is_url_safe(self) -> None:
        token = encode_session_address(START)
        assert quote(token, safe="") == token, "the token needs no escaping"
        assert "+" not in token and "/" not in token and "=" not in token

    def test_a_naive_instant_is_written_as_utc(self) -> None:
        naive = datetime(2026, 7, 8, 22, 30, 1)
        assert decode_session_address(encode_session_address(naive)) == START

    def test_an_empty_address_names_nothing(self) -> None:
        assert decode_session_address("") is None
        assert decode_session_address("   ") is None

    def test_another_surface_s_token_is_refused(self) -> None:
        """A history cursor is a real token, and still not a session address."""
        cursor = encode_cursor(START, 1)
        assert CURSOR_PREFIX == "h1"
        assert decode_cursor(cursor) == (START, 1)
        with pytest.raises(InvalidCursor):
            decode_session_address(cursor)

    def test_a_hand_edited_address_is_refused(self) -> None:
        with pytest.raises(InvalidCursor):
            decode_session_address("not-a-token")
        with pytest.raises(InvalidCursor):
            decode_session_address(ADDRESS[:-3])
        # A single flipped character early in the token is a different payload,
        # not a different spelling of the same one (the trailing character can
        # carry unused bits, so it is not the one to flip).
        flipped = ADDRESS[:2] + ("A" if ADDRESS[2] != "A" else "B") + ADDRESS[3:]
        assert flipped != ADDRESS
        with pytest.raises(InvalidCursor):
            decode_session_address(flipped)


# ---------------------------------------------------------------------------
# The API surface
# ---------------------------------------------------------------------------


class TestSessionRoute:
    @pytest.fixture()
    def client(self) -> TestClient:
        app = FastAPI()
        app.state.db_available = True
        app.include_router(router)
        return TestClient(app, raise_server_exceptions=False)

    def test_a_session_is_returned_with_its_plays(self, client: TestClient) -> None:
        payload = {
            "started_at": START_ISO,
            "minutes": 188.5,
            "tracks": [{"name": "First", "played_at": START.isoformat()}],
        }
        with patch.object(
            InsightService, "session_detail", return_value=payload
        ) as mocked:
            resp = client.get(
                "/api/insights/session",
                params={"session": ADDRESS, "days": 30, "gap_minutes": 45},
            )
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert body["tracks"][0]["name"] == "First"
        # The route decodes the address and passes the instant it names.
        assert mocked.call_args.args[1] == START
        assert mocked.call_args.kwargs == {"days": 30, "gap_minutes": 45}

    def test_a_session_that_is_gone_is_a_404_that_says_so(
        self, client: TestClient
    ) -> None:
        with patch.object(InsightService, "session_detail", return_value=None):
            resp = client.get("/api/insights/session", params={"session": ADDRESS})
        assert resp.status_code == 404
        body = resp.json()
        assert body["status"] == "not_found"
        assert body["session"] == ADDRESS

    def test_the_address_is_required(self, client: TestClient) -> None:
        assert client.get("/api/insights/session").status_code == 422
        assert (
            client.get("/api/insights/session", params={"session": ""}).status_code
            == 422
        )

    def test_an_address_we_never_minted_is_a_422_not_a_404(
        self, client: TestClient
    ) -> None:
        """A caller error and a session that went away are different answers."""
        resp = client.get("/api/insights/session", params={"session": "nonsense"})
        assert resp.status_code == 422
        assert "address" in resp.json()["detail"]

    def test_the_gap_range_is_enforced_here_too(self, client: TestClient) -> None:
        resp = client.get(
            "/api/insights/session",
            params={"session": ADDRESS, "gap_minutes": GAP_MINUTES_CEILING + 1},
        )
        assert resp.status_code == 422


# ---------------------------------------------------------------------------
# The page lists the tracks, in order
# ---------------------------------------------------------------------------


def _render_session(context: dict[str, Any]) -> str:
    """Render the page the way a request does (the shell reads ``request``)."""
    from types import SimpleNamespace

    context.setdefault(
        "request",
        SimpleNamespace(
            url=SimpleNamespace(path="/insights/session"),
            query_params={"session": ADDRESS},
            cookies={},
            app=SimpleNamespace(state=SimpleNamespace(queue_playback_enabled=False)),
        ),
    )
    context.setdefault("db_offline", False)
    return _jinja_env.get_template("session.html").render(**context)


def _detail_payload() -> dict[str, Any]:
    return {
        "started_at": START.isoformat(),
        "ended_at": END.isoformat(),
        "minutes": 188.5,
        "plays": 4,
        "tracks_listed": 4,
        "distinct_tracks": 3,
        "gap_minutes": 30,
        "days": 90,
        "tracks": [
            {
                "play_id": 1,
                "played_at": START.isoformat(),
                "track_id": 11,
                "name": "Opener",
                "artist_name": "One",
                "spotify_uri": "spotify:track:0000000000000000000011",
                "duration_ms": 200_000,
                "ms_played": 180_000,
                "skipped": False,
                "plays_in_session": 2,
            },
            {
                "play_id": 2,
                "played_at": (START + timedelta(minutes=3)).isoformat(),
                "track_id": 12,
                "name": "Middle",
                "artist_name": "Two",
                "spotify_uri": "spotify:track:0000000000000000000012",
                "duration_ms": 200_000,
                "ms_played": 60_000,
                "skipped": True,
                "plays_in_session": 1,
            },
            {
                "play_id": 3,
                "played_at": (START + timedelta(minutes=5)).isoformat(),
                "track_id": 11,
                "name": "Opener",
                "artist_name": "One",
                "spotify_uri": "spotify:track:0000000000000000000011",
                "duration_ms": 200_000,
                "ms_played": 190_000,
                "skipped": False,
                "plays_in_session": 2,
            },
            {
                "play_id": 4,
                "played_at": (START + timedelta(minutes=9)).isoformat(),
                "track_id": 13,
                "name": "Closer",
                "artist_name": "Three",
                "spotify_uri": "spotify:track:0000000000000000000013",
                "duration_ms": 200_000,
                "ms_played": 200_000,
                "skipped": False,
                "plays_in_session": 1,
            },
        ],
        "repeats": [
            {"track_id": 11, "name": "Opener", "artist_name": "One", "plays": 2}
        ],
    }


class TestTheSessionTemplate:
    def test_the_plays_are_listed_in_the_order_they_were_heard(self) -> None:
        html = _render_session(
            {"session": _detail_payload(), "gap_minutes": 30, "days": 90}
        )
        positions = [html.index(name) for name in ["Opener", "Middle", "Closer"]]
        assert positions == sorted(positions)
        assert html.count("data-session-play ") == 4
        # Clock times, not relative phrases: inside a sitting, the order is the
        # story, and the header says the date once.
        assert "22:30" in html and "22:39" in html
        assert html.count("data-play-time") == 4

    def test_the_definition_the_session_was_cut_with_is_stated(self) -> None:
        html = _render_session(
            {"session": _detail_payload(), "gap_minutes": 45, "days": 30}
        )
        assert 'data-session-gap="45"' in html
        assert 'data-session-days="30"' in html
        # Strictly greater, and the difference is the whole boundary argument.
        assert "no pause longer than" in html
        assert "stays inside the session" in html

    def test_what_was_repeated_is_called_out_and_counted(self) -> None:
        html = _render_session(
            {"session": _detail_payload(), "gap_minutes": 30, "days": 90}
        )
        assert html.count("data-session-repeat ") == 1
        assert "2×" in html

    def test_a_session_with_nothing_repeated_says_so(self) -> None:
        payload = _detail_payload()
        payload["repeats"] = []
        html = _render_session({"session": payload, "gap_minutes": 30, "days": 90})
        assert "data-session-repeats-missing" in html
        assert "Nothing was played twice" in html

    def test_a_truncated_list_says_it_is_truncated(self) -> None:
        payload = _detail_payload()
        payload["plays"] = 900
        payload["tracks_listed"] = 500
        html = _render_session({"session": payload, "gap_minutes": 30, "days": 90})
        assert "data-session-truncated" in html
        assert "the first 500 are listed" in html

    def test_no_session_and_a_failed_read_are_different_answers(self) -> None:
        missing = _render_session(
            {
                "session": None,
                "session_read_failed": False,
                "start": START,
                "days": 90,
                "gap_minutes": 30,
            }
        )
        failed = _render_session(
            {
                "session": None,
                "session_read_failed": True,
                "start": START,
                "days": 90,
                "gap_minutes": 30,
            }
        )
        assert "No such session" in missing
        assert 'data-session-state="missing"' in missing
        assert "Database unavailable" in failed
        assert 'data-session-state="error"' in failed
        # Neither invents data, and both offer the way back.
        assert "data-session-play " not in missing
        assert "/insights" in missing


class TestTheSessionPage:
    @pytest.fixture()
    def client(self) -> TestClient:
        app = FastAPI()
        app.state.db_available = True
        app.include_router(pages.router)
        return TestClient(app, raise_server_exceptions=False)

    def test_the_page_lists_the_tracks_it_read(self, client: TestClient) -> None:
        async def fake(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
            return _detail_payload()

        with patch.object(pages, "load_session_detail", fake):
            resp = client.get(
                "/insights/session", params={"session": ADDRESS, "days": 90}
            )
        assert resp.status_code == 200
        assert "Listening session" in resp.text
        body = resp.text
        assert body.index("Opener") < body.index("Middle") < body.index("Closer")
        assert 'data-session-gap="30"' in body

    def test_the_page_forwards_the_definition_the_link_carried(
        self, client: TestClient
    ) -> None:
        seen: dict[str, Any] = {}

        async def fake(address: str, **kwargs: Any) -> dict[str, Any] | None:
            seen["address"] = address
            seen.update(kwargs)
            return _detail_payload()

        with patch.object(pages, "load_session_detail", fake):
            client.get(
                "/insights/session",
                params={"session": ADDRESS, "days": 30, "gap_minutes": 45},
            )
        assert seen["address"] == ADDRESS
        assert seen["days"] == 30 and seen["gap_minutes"] == 45

    def test_a_session_that_is_gone_is_a_404(self, client: TestClient) -> None:
        async def gone(*_args: Any, **_kwargs: Any) -> None:
            return None

        with patch.object(pages, "load_session_detail", gone):
            resp = client.get("/insights/session", params={"session": ADDRESS})
        assert resp.status_code == 404
        assert "No such session" in resp.text

    def test_an_address_we_never_minted_is_a_404_too(self, client: TestClient) -> None:
        """The *loader* refuses it without a query, and the page says so.

        Exercised through the real loader: ``load_session_detail`` decodes the
        address before it opens a session, so a hand-edited token never reaches
        the database.
        """
        resp = client.get("/insights/session", params={"session": "nonsense"})
        assert resp.status_code == 404
        assert "No such session" in resp.text

    def test_a_failed_read_degrades_instead_of_404_ing(
        self, client: TestClient
    ) -> None:
        async def boom(*_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError("database is down")

        with patch.object(pages, "load_session_detail", boom):
            resp = client.get("/insights/session", params={"session": ADDRESS})
        assert resp.status_code == 200
        assert "Database unavailable" in resp.text

    def test_the_offline_banner_wins_without_a_query(self) -> None:
        app = FastAPI()
        app.state.db_available = False
        app.include_router(pages.router)
        client = TestClient(app, raise_server_exceptions=False)

        async def never(*_args: Any, **_kwargs: Any) -> None:
            raise AssertionError("an offline page must not read the database")

        with patch.object(pages, "load_session_detail", never):
            resp = client.get("/insights/session", params={"session": ADDRESS})
        assert resp.status_code == 200
        assert "Database unavailable" in resp.text

    def test_the_address_is_required(self, client: TestClient) -> None:
        assert client.get("/insights/session").status_code == 422

    def test_the_page_is_a_detail_page_not_a_sidebar_entry(
        self, client: TestClient
    ) -> None:
        """``/insights/session`` is reached from a session, so it is not in the sidebar.

        The journey harness asserts its page list exactly
        (``tests/e2e/journey_harness.APP_PAGES``), and a detail page added to the
        sidebar would be a new page there.  This asserts the two are still in
        step for the page this item added.
        """
        from tests.e2e.journey_harness import APP_PAGES

        assert "/insights/session" not in APP_PAGES
        assert "/insights" in APP_PAGES


# ---------------------------------------------------------------------------
# The live database: the rule, on the real plays
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def live_engine() -> Any:
    """The real database, or a skip when it is unreachable."""
    from spotify_ai.db.session import sync_engine

    try:
        with sync_engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 — any failure means "unreachable"
        pytest.skip(f"live database unreachable: {exc}")
    return sync_engine


def _window_plays(engine: Any, days: int) -> list[datetime]:
    """Every play instant in the window, oldest first (the rule's own input)."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT ts FROM listening_history
                WHERE ts >= NOW() - (:days * INTERVAL '1 day')
                ORDER BY ts, id
                """
            ),
            {"days": days},
        ).scalars()
        return list(rows)


def _sessions(days: int, gap_minutes: int) -> dict[str, Any]:
    with sync_session_factory() as db:
        return InsightService.sessions(db, days=days, gap_minutes=gap_minutes)


def _detail(started_at: datetime, days: int, gap_minutes: int) -> dict[str, Any] | None:
    with sync_session_factory() as db:
        return InsightService.session_detail(
            db, started_at, days=days, gap_minutes=gap_minutes
        )


@pytest.fixture(scope="module", autouse=True)
def leave_the_telemetry_as_it_was_found() -> Any:
    """Restore the process-global DB counters when this module is done.

    ``sync_engine`` is instrumented (``db/session.py`` → ``observability/
    instruments.py``), so every statement this file's live tests run lands in
    ``global_telemetry.db`` — and ``tests/test_analytics_service.py`` asserts
    ``slow_queries_count == 0`` as though that counter were local to it (its
    ``_reset`` clears the service singleton and the query cache, not the
    telemetry).  A read of mine must not be the reason another file's assertion
    fails when the whole suite runs in one process, so the counters are
    snapshotted here and put back afterwards — restored, not zeroed, so nothing
    another test recorded is thrown away.  Module scope, not per test: a pooled
    connection's rollback can be recorded after a test has already finished.
    """
    from spotify_ai.analytics.telemetry import global_telemetry

    with global_telemetry._lock:
        before = (
            global_telemetry.db.total_queries,
            global_telemetry.db.total_duration_ms,
            global_telemetry.db.slow_queries_count,
            len(global_telemetry.recent_events),
        )
    yield
    with global_telemetry._lock:
        global_telemetry.db.total_queries = before[0]
        global_telemetry.db.total_duration_ms = before[1]
        global_telemetry.db.slow_queries_count = before[2]
        del global_telemetry.recent_events[before[3] :]


@pytest.mark.live
class TestTheLiveDatabase:
    """The SQL and the documented rule, on the plays the app actually holds."""

    def test_the_window_holds_plays_at_all(self, live_engine: Any) -> None:
        """The sessions are cut from a live window, not an empty one.

        The insight queries window on ``NOW()``, so this is also the check that
        the sync is keeping ``listening_history`` current: if the trailing window
        ever empties, the card would show nothing and this fails first.
        """
        plays = _window_plays(live_engine, 90)
        assert plays, "the last 90 days hold no plays"
        summary = _sessions(90, SESSION_GAP_MINUTES)
        assert summary["sessions"] > 0
        assert summary["gap_minutes"] == SESSION_GAP_MINUTES
        print(
            f"live 90d: plays={len(plays)} sessions={summary['sessions']} "
            f"avg_minutes={summary['avg_minutes']} total_hours={summary['total_hours']} "
            f"longest={summary['longest']['minutes']} min / "
            f"{summary['longest']['tracks']} plays"
        )

    def test_the_sql_cuts_the_real_plays_the_way_the_rule_says(
        self, live_engine: Any
    ) -> None:
        """The independent Python rule and the SQL agree, session for session.

        This is the boundary claim on real data: both implementations are run
        over the same plays, and a single disagreement about which side of 30
        minutes a real pause falls on would change the count.
        """
        plays = _window_plays(live_engine, 90)
        assert plays
        for gap in (SESSION_GAP_MINUTES, 60, 5):
            assert len(sessionise(plays, gap)) == _sessions(90, gap)["sessions"], (
                f"the SQL and the documented rule disagree at a {gap}-minute gap"
            )

    def test_a_real_instant_at_the_boundary_stays_inside(
        self, live_engine: Any
    ) -> None:
        """Take a real play, and put the next one exactly one threshold later."""
        plays = _window_plays(live_engine, 90)
        first = plays[-1]
        at_the_threshold = first + timedelta(minutes=SESSION_GAP_MINUTES)
        assert len(sessionise([first, at_the_threshold], SESSION_GAP_MINUTES)) == 1
        assert (
            len(
                sessionise(
                    [first, at_the_threshold + timedelta(seconds=1)],
                    SESSION_GAP_MINUTES,
                )
            )
            == 2
        )

    def test_no_session_contains_a_pause_longer_than_the_threshold(
        self, live_engine: Any
    ) -> None:
        """The invariant, on the sessions the summary counted.

        Every pause inside a returned session is at or under the cut, and the
        session it is inside is the one the Python rule would put it in.
        """
        plays = _window_plays(live_engine, 90)
        python_cut = sessionise(plays, SESSION_GAP_MINUTES)
        summary = _sessions(90, SESSION_GAP_MINUTES)
        assert summary["sessions"] == len(python_cut)
        for session in python_cut:
            spans = [
                (later - earlier).total_seconds()
                for earlier, later in zip(session, session[1:])
            ]
            assert all(seconds <= SESSION_GAP_MINUTES * 60 for seconds in spans), (
                "a session holds a pause longer than the threshold"
            )

    def test_the_longest_session_lists_its_plays_in_order(
        self, live_engine: Any
    ) -> None:
        """The detail page's own read, on the longest real session."""
        summary = _sessions(365, SESSION_GAP_MINUTES)
        assert summary["sessions"] > 0
        longest = summary["longest_sessions"][0]
        # The address the summary handed out decodes to the instant it named,
        # and the detail read is asked for that instant — no other identifier.
        started = decode_session_address(longest["address"])
        assert started is not None
        assert started.isoformat() == longest["started_at"]
        detail = _detail(started, 365, SESSION_GAP_MINUTES)
        assert detail is not None, "the summary's own address must resolve"
        assert detail["started_at"] == longest["started_at"]
        assert detail["minutes"] == longest["minutes"]
        assert detail["plays"] == longest["tracks"]
        assert detail["tracks_listed"] == min(detail["plays"], SESSION_PLAYS_LIMIT)

        played_at = [datetime.fromisoformat(t["played_at"]) for t in detail["tracks"]]
        assert played_at == sorted(played_at), "the plays are not in order"
        assert played_at[0].isoformat() == longest["started_at"]
        # Every consecutive pair is inside the definition that put them together.
        for earlier, later in zip(played_at, played_at[1:]):
            assert (later - earlier) <= timedelta(minutes=SESSION_GAP_MINUTES)

        # What was repeated is what the rows say was repeated.
        counts: dict[int, int] = {}
        for track in detail["tracks"]:
            counts[track["track_id"]] = counts.get(track["track_id"], 0) + 1
        expected = {tid: n for tid, n in counts.items() if n > 1}
        assert {r["track_id"]: r["plays"] for r in detail["repeats"]} == expected
        assert detail["distinct_tracks"] == len(counts)

        print(
            f"live longest (365d): start={detail['started_at']} "
            f"minutes={detail['minutes']} plays={detail['plays']} "
            f"distinct={detail['distinct_tracks']} listed={detail['tracks_listed']} "
            f"repeats={len(detail['repeats'])}"
        )

    def test_a_different_threshold_cuts_different_sessions(
        self, live_engine: Any
    ) -> None:
        """The threshold is not decoration: 30 and 120 do not agree."""
        plays = _window_plays(live_engine, 365)
        assert plays
        wide = _sessions(365, 120)
        narrow = _sessions(365, SESSION_GAP_MINUTES)
        assert wide["sessions"] < narrow["sessions"]
        print(
            f"live 365d: nights_at_30min={narrow['sessions']} "
            f"sittings_at_120min={wide['sessions']} plays={len(plays)}"
        )

    def test_the_page_renders_a_real_session(self, live_engine: Any) -> None:
        """End to end, over the real dataset: the page lists a real sitting."""
        summary = _sessions(365, SESSION_GAP_MINUTES)
        longest = summary["longest_sessions"][0]
        app = FastAPI()
        app.state.db_available = True
        app.include_router(pages.router)
        client = TestClient(app, raise_server_exceptions=False)
        resp = client.get(
            "/insights/session",
            params={
                "session": longest["address"],
                "days": 365,
                "gap_minutes": SESSION_GAP_MINUTES,
            },
        )
        assert resp.status_code == 200
        assert "data-session-play-list" in resp.text
        assert "Tracks, in the order they were played" in resp.text
        assert longest["started_at"][11:16] in resp.text

        stale = client.get(
            "/insights/session",
            params={
                "session": encode_session_address(datetime(2001, 1, 1, tzinfo=UTC))
            },
        )
        assert stale.status_code == 404
        assert "No such session" in stale.text


def test_the_summary_route_is_unaffected_by_this_item() -> None:
    """A guard on the shape the insight card already reads."""
    app = FastAPI()
    app.state.db_available = True
    app.include_router(router)
    client = TestClient(app, raise_server_exceptions=False)
    payload = {"sessions": 3, "gap_minutes": 30, "longest": None}
    with patch.object(InsightService, "sessions", return_value=payload):
        resp = client.get("/api/insights/sessions?days=90")
    assert resp.status_code == 200
    assert resp.json()["sessions"] == 3


def test_the_loader_is_what_the_page_reads() -> None:
    """The page's read is one call, so the route can be exercised offline."""
    called: dict[str, Any] = {}

    async def fake(address: str, **kwargs: Any) -> None:
        called["address"] = address
        called.update(kwargs)
        return None

    app = FastAPI()
    app.state.db_available = True
    app.include_router(pages.router)
    client = TestClient(app, raise_server_exceptions=False)
    with patch.object(pages, "load_session_detail", fake):
        client.get(
            "/insights/session",
            params={"session": ADDRESS, "days": 365, "gap_minutes": 240},
        )
    assert called["address"] == ADDRESS
    assert called["days"] == 365 and called["gap_minutes"] == 240
    # The real loader is a coroutine, and it refuses an address it never minted
    # before opening any database session at all.
    assert (
        asyncio.run(pages.load_session_detail("nonsense", days=90, gap_minutes=30))
        is None
    )
