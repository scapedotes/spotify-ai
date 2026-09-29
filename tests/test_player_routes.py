"""F-3 · the strip's routes: the poll, the transport, and the read-back.

Measured against a minimal app whose playback session is a stand-in and whose
transport is ``httpx.MockTransport`` — so what these tests prove is the route's
own behaviour: that a control POST really provides the modify call *and* the
device-state read that follows it, that the answer carries the read-back rather
than the request, that only *transfer playback* is accepted when no device is
active, and that every scope-gated affordance is hidden (and still refused) when
the token does not carry the scope.

The last class pins the strip to its poll: the dashboard's card is the element
that carries ``hx-trigger``, and the interval it names is
``playback.POLL_INTERVAL_SECONDS`` — one number, in one module (A-13 has not
recorded a measurement of its own, so the repository's own 30 s stands; see
``tests/test_playback_service.py``).
"""

from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.api.main import create_app
from spotify_ai.db.session import get_db
from spotify_ai.services import playback as pb
from spotify_ai.services import spotify_scopes
from spotify_ai.web import pages, player_routes
from spotify_ai.web.player_routes import PlaybackAccess, PlaybackSession, get_playback_session

from tests.test_playback_service import DEVICES, ITEM, FakeDevice

TOKEN = "test-token"
SEED_TRACK_ID = 11213
#: The scopes F-3 needs: the read (the strip's poll) and the write (the transport).
ALL_SCOPES = (
    "user-read-playback-state user-read-currently-playing "
    "user-modify-playback-state user-read-private"
)
READ_ONLY_SCOPES = "user-read-playback-state user-read-currently-playing user-read-private"

WEB_DIR = Path(pages.__file__).resolve().parent
DASHBOARD = WEB_DIR / "templates" / "dashboard.html"

STRIP_URL = "/dashboard/now-playing"


class _Result:
    def __init__(self, value: Any) -> None:
        self._value = value

    def scalar_one_or_none(self) -> Any:
        return self._value


class _Session:
    """The one read the routes make: the playing track's catalogue id."""

    def __init__(self, track_id: int | None = SEED_TRACK_ID) -> None:
        self.track_id = track_id
        self.statements: list[Any] = []

    async def execute(self, statement: Any, *args: Any, **kwargs: Any) -> _Result:
        self.statements.append(statement)
        return _Result(self.track_id)


def _access(
    scopes: str | None = ALL_SCOPES, *, token: str | None = TOKEN
) -> PlaybackAccess:
    return PlaybackAccess(
        token=token,
        report=spotify_scopes.build_report(scopes, source="test"),
    )


def _client(
    *,
    fake: FakeDevice | None = None,
    scopes: str | None = ALL_SCOPES,
    token: str | None = TOKEN,
    db_available: bool = True,
    track_id: int | None = SEED_TRACK_ID,
) -> tuple[TestClient, FakeDevice, _Session]:
    """A minimal app carrying only the player router, with both dependencies stubbed."""
    device = fake if fake is not None else FakeDevice()
    app = FastAPI()
    app.state.db_available = db_available
    app.include_router(player_routes.router)
    access = _access(scopes, token=token)
    client = (
        pb.ConnectPlaybackClient(token, transport=httpx.MockTransport(device.handler))
        if token
        else None
    )
    session = _Session(track_id)
    app.dependency_overrides[get_playback_session] = lambda: PlaybackSession(
        access=access, client=client
    )
    app.dependency_overrides[get_db] = lambda: session
    return TestClient(app), device, session


def _state_of(html: str) -> str:
    import re

    match = re.search(r'data-surface-state="([a-z]+)"', html)
    assert match is not None, "no data-surface-state in the response"
    return match.group(1)


def _text(html: str) -> str:
    """The rendered text with entities resolved, for asserting a stated reason."""
    import html as _html

    return _html.unescape(html)


def _route_paths(app: Any) -> set[str]:
    """Every path the app serves, through its included routers.

    FastAPI wraps each ``include_router`` call in an ``_IncludedRouter`` whose
    own ``path`` is empty, so the walk goes into those too.
    """
    paths: set[str] = set()
    stack: list[Any] = list(getattr(app, "routes", []))
    while stack:
        route = stack.pop()
        path = getattr(route, "path", None)
        if path:
            paths.add(path)
        for nested in (
            getattr(route, "original_router", None),
            getattr(route, "routes", None),
        ):
            stack.extend(getattr(nested, "routes", None) or [])
    return paths


# ---------------------------------------------------------------------------
# The poll
# ---------------------------------------------------------------------------


class TestTheStripFragment:
    def test_what_is_playing_reaches_the_strip(self) -> None:
        client, _, _ = _client()

        response = client.get(STRIP_URL)

        assert response.status_code == 200
        body = response.text
        assert _state_of(body) == "ready"
        assert "Bohemian Rhapsody" in body
        assert "Queen" in body
        assert "Pixel 9" in body
        assert "Playing" in body
        assert 'data-surface="now-playing"' in body
        assert 'data-playing-progress="12"' in body
        assert 'data-playing-progress-label>0:41' in body
        assert 'data-playing-duration-label>5:54' in body

    def test_the_full_transport_row_is_offered_with_an_active_device(self) -> None:
        client, _, _ = _client()

        body = client.get(STRIP_URL).text

        assert (
            'data-controls="play,pause,next,previous,seek,volume,transfer"' in body
        )
        for key in ("pause", "previous", "next", "seek", "volume", "transfer"):
            assert f'data-control="{key}"' in body, key
        # The toggle is Pause while the device is playing.
        assert 'data-control="play"' not in body

    def test_the_two_cards_deep_link_into_e_2_and_c_5(self) -> None:
        client, _, session = _client()

        body = client.get(STRIP_URL).text

        assert 'data-deep-link="e-2" href="/discover/similar?seed=11213"' in body
        assert 'data-deep-link="c-5" href="/history"' in body
        # The seed is looked up in our own catalogue, by Spotify URI.
        assert session.statements, "the seed lookup never ran"

    def test_a_track_the_catalogue_does_not_hold_links_to_e_2s_chooser(self) -> None:
        client, _, _ = _client(track_id=None)

        body = client.get(STRIP_URL).text

        assert 'data-deep-link="e-2" href="/discover/similar"' in body
        assert "seed=11213" not in body

    def test_no_active_device_offers_transfer_alone(self) -> None:
        """The acceptance criterion, in the rendered strip."""
        client, _, _ = _client(fake=FakeDevice(active=False))

        body = _text(client.get(STRIP_URL).text)

        assert _state_of(body) == "ready"
        assert 'data-controls="transfer"' in body
        assert "data-no-device-reason" in body
        assert pb.NO_DEVICE_REASON in body
        for key in ("play", "pause", "previous", "next", "seek", "volume"):
            assert f'data-control="{key}"' not in body, key
        # The transfer control offers the devices that were read.
        for device in DEVICES["devices"]:
            assert f'value="{device["id"]}"' in body, device["id"]

    def test_no_device_anywhere_is_the_empty_state(self) -> None:
        """The read worked and there is nothing at all — that is *empty*."""
        fake = FakeDevice(active=False)
        fake.handler = lambda request: (
            httpx.Response(204)
            if request.url.path == "/v1/me/player"
            else httpx.Response(200, json={"devices": []})
        )
        client, _, _ = _client(fake=fake)

        body = client.get(STRIP_URL).text

        assert _state_of(body) == "empty"
        assert "Nothing is playing right now." in body

    def test_an_unreadable_player_state_is_the_error_state(self) -> None:
        fake = FakeDevice()
        fake.read_status = 500
        client, _, _ = _client(fake=fake)

        body = client.get(STRIP_URL).text

        assert _state_of(body) == "error"
        assert "500" in body
        assert 'role="alert"' in body

    def test_a_database_that_cannot_be_read_is_stated_as_such(self) -> None:
        client, _, _ = _client(db_available=False)

        body = client.get(STRIP_URL).text

        assert _state_of(body) == "error"
        assert "database" in body


# ---------------------------------------------------------------------------
# The gates
# ---------------------------------------------------------------------------


class TestTheScopeGate:
    def test_without_the_read_scope_the_strip_is_hidden_with_the_reason(self) -> None:
        client, _, _ = _client(scopes="user-read-private")

        body = _text(client.get(STRIP_URL).text)

        assert _state_of(body) == "empty"
        capability = _access("user-read-private").now_playing
        assert capability.reason is not None
        assert capability.reason in body
        assert "data-controls" not in body

    def test_an_unmeasured_report_hides_the_strip_too(self) -> None:
        """No measurement is not a grant: A-11's rule, read as code."""
        client, _, _ = _client(scopes=None)

        body = _text(client.get(STRIP_URL).text)

        assert _state_of(body) == "empty"
        assert spotify_scopes.UNMEASURED_REASON in body

    def test_without_the_transport_scope_the_track_is_still_shown(self) -> None:
        """B-6's precedent: the affordance is hidden, with the reason and a way out."""
        client, _, _ = _client(scopes=READ_ONLY_SCOPES)

        body = _text(client.get(STRIP_URL).text)

        assert _state_of(body) == "ready"
        assert pb.TRANSPORT_HIDDEN_REASON in body
        assert "data-open-on-spotify" in body
        assert 'data-spotify-uri="spotify:track:4uLU6hMCjMI75M1A2tKUQC"' in body
        for key in ("play", "pause", "next", "previous", "seek", "volume", "transfer"):
            assert f'data-control="{key}"' not in body, key

    def test_a_control_post_without_the_transport_scope_is_refused(self) -> None:
        client, fake, _ = _client(scopes=READ_ONLY_SCOPES)

        response = client.post(f"{STRIP_URL}/pause", headers={"HX-Request": "true"})

        assert response.status_code == 403
        assert "user-modify-playback-state" in response.json()["detail"]
        # Refused before anything was sent: no modify call left the client.
        assert fake.modifys == []


# ---------------------------------------------------------------------------
# The controls
# ---------------------------------------------------------------------------


class TestTheTransportControls:
    @pytest.mark.parametrize("key", ["play", "pause", "next", "previous"])
    def test_a_control_issues_the_modify_call_and_then_reads_the_state(
        self, key: str
    ) -> None:
        client, fake, _ = _client()

        response = client.post(f"{STRIP_URL}/{key}", headers={"HX-Request": "true"})

        assert response.status_code == 200
        # The real user-modify-playback-state call, then the device-state read
        # that follows it — and nothing else: the strip is rendered from that
        # read-back, so the answer cannot be a third guess at the state.
        assert fake.modifys[-1][:2] == (
            pb.CONTROL_BY_KEY[key].method,
            f"/v1/me/player/{key}",
        )
        assert fake.requests[-2:] == [fake.modifys[-1], ("GET", "/v1/me/player", "", "")]
        assert len(fake.requests) == 3  # the gate read, the modify, the read-back

    def test_the_answer_carries_the_read_back_not_the_press(self) -> None:
        client, fake, _ = _client()

        body = client.post(
            f"{STRIP_URL}/pause", headers={"HX-Request": "true"}
        ).text

        assert 'data-command="pause"' in body
        assert 'data-command-accepted="True"' in body
        assert 'data-command-read-back="True"' in body
        assert 'data-command-agrees="True"' in body
        # …and the strip below it is the device's own new state.
        assert "Paused" in body
        assert 'data-control="play"' in body  # the toggle flipped
        assert fake.obeys  # the fake device was asked, and obeyed

    def test_a_device_that_ignores_the_command_is_reported_as_ignoring_it(self) -> None:
        client, fake, _ = _client(fake=FakeDevice(obeys=False))

        body = client.post(
            f"{STRIP_URL}/pause", headers={"HX-Request": "true"}
        ).text

        assert 'data-command-accepted="True"' in body
        assert 'data-command-agrees="False"' in body
        assert "device reports playing=True" in body
        # The strip shows what the device reports, not what was pressed.
        assert "Playing" in body

    def test_seek_carries_the_position(self) -> None:
        client, fake, _ = _client()

        response = client.post(
            f"{STRIP_URL}/seek",
            headers={"HX-Request": "true"},
            data={"position_ms": "177000"},
        )

        assert response.status_code == 200
        assert "position_ms=177000" in fake.modifys[-1][2]
        assert fake.requests[-1][:2] == ("GET", "/v1/me/player")

    def test_volume_carries_the_level(self) -> None:
        client, fake, _ = _client()

        response = client.post(
            f"{STRIP_URL}/volume",
            headers={"HX-Request": "true"},
            data={"volume_percent": "25"},
        )

        assert response.status_code == 200
        assert "volume_percent=25" in fake.modifys[-1][2]

    def test_transfer_is_the_whole_path_when_no_device_is_active(self) -> None:
        """The acceptance clause's second half, through the route."""
        client, fake, _ = _client(fake=FakeDevice(active=False))

        body = client.post(
            f"{STRIP_URL}/transfer",
            headers={"HX-Request": "true"},
            data={"device_id": "device-2"},
        ).text

        assert fake.modifys[-1][:2] == ("PUT", "/v1/me/player")
        assert "device-2" in fake.modifys[-1][3]
        assert fake.requests[-1][:2] == ("GET", "/v1/me/player")
        assert 'data-command="transfer"' in body
        assert 'data-command-read-back="True"' in body

    def test_play_is_refused_when_no_device_is_active(self) -> None:
        """Only transfer is offered with no device, and the endpoint agrees."""
        client, fake, _ = _client(fake=FakeDevice(active=False))

        response = client.post(f"{STRIP_URL}/play", headers={"HX-Request": "true"})

        assert response.status_code == 409
        assert "needs an active Connect device" in response.json()["detail"]
        assert pb.NO_DEVICE_REASON in response.json()["detail"]
        assert fake.modifys == []

    def test_a_transfer_with_no_device_to_transfer_to_is_refused(self) -> None:
        client, fake, _ = _client(fake=FakeDevice(active=False))

        response = client.post(
            f"{STRIP_URL}/transfer",
            headers={"HX-Request": "true"},
            data={"device_id": ""},
        )

        assert response.status_code == 400
        assert fake.modifys == []

    def test_an_unknown_control_is_a_404(self) -> None:
        client, fake, _ = _client()

        response = client.post(f"{STRIP_URL}/shuffle", headers={"HX-Request": "true"})

        assert response.status_code == 404
        assert fake.modifys == []

    def test_a_post_without_script_lands_on_the_dashboard(self) -> None:
        client, _, _ = _client()

        response = client.post(f"{STRIP_URL}/pause", follow_redirects=False)

        assert response.status_code == 303
        assert response.headers["location"] == f"/#{player_routes.CARD_ID}"


# ---------------------------------------------------------------------------
# The poll interval, and the wiring
# ---------------------------------------------------------------------------


class TestTheStripIsPolledOnItsStatedInterval:
    def test_the_dashboard_polls_on_the_modules_interval(self) -> None:
        assert pages._jinja_env.globals["now_playing_poll"] == pb.POLL_INTERVAL_SECONDS

        source = DASHBOARD.read_text(encoding="utf-8")

        assert 'hx-get="/dashboard/now-playing"' in source
        assert "hx-trigger=\"load, every {{ now_playing_poll }}s" in source
        # A-13's constraint: a hidden tab must not wake the instance.
        assert "document.visibilityState === 'visible'" in source
        # The card, not the fragment's root, carries the trigger — so `load`
        # fires once and the interval is never re-seeded by its own response.
        assert 'hx-target="#now-playing-card"' in source
        assert 'hx-swap="innerHTML"' in source

    def test_the_dashboard_renders_the_strip_as_a_loading_placeholder(self) -> None:
        """Filled by ``hx-get``: the server says so rather than claiming "empty"."""
        env = pages._jinja_env
        html = env.get_template("partials/_now_playing.html").render()

        assert _state_of(html) == "loading"

    def test_the_two_routes_are_mounted_on_the_real_app(self) -> None:
        paths = _route_paths(create_app())

        assert STRIP_URL in paths
        assert f"{STRIP_URL}/{{control}}" in paths
