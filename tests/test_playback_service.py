"""F-3 · the Connect read, the controls, and the read-back after every one.

The roadmap's acceptance criterion for this item is specific about the failure
mode real apps get wrong, so that is what is measured here:

* **every transport control issues the real ``user-modify-playback-state`` call
  and then reads the device state back**, so the UI reconciles with reality
  instead of trusting an optimistic update.  Each control's *request sequence*
  is asserted against a fake transport (``httpx.MockTransport``), and the verdict
  the strip renders is asserted to come from the read-back — including the case
  where the device ignores the command, which an optimistic UI would draw as
  success;
* **when no device is active, *transfer playback* is the only control offered**,
  and that path is exercised here (the 204 read, the transfer call, and the
  read-back that follows it).

No test in this file — or in this repository — issues a mutating call against
the owner's real account: the token is a literal and the transport is a fake.
Web Playback SDK is out of scope (it plays only inside an open page), so nothing
here constructs one.
"""

from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from spotify_ai.services import playback as pb

TOKEN = "test-token"
TRACK_ID = "4uLU6hMCjMI75M1A2tKUQC"
READ_AT = datetime(2026, 9, 29, 9, 30, tzinfo=UTC)

DEVICE = {
    "id": "device-1",
    "name": "Pixel 9",
    "type": "Smartphone",
    "is_active": True,
    "volume_percent": 61,
    "is_private_session": False,
    "supports_volume": True,
}
DEVICES = {
    "devices": [
        {"id": "device-1", "name": "Pixel 9", "type": "Smartphone", "is_active": True},
        {"id": "device-2", "name": "MacBook", "type": "Computer", "is_active": False},
    ]
}
ITEM = {
    "id": TRACK_ID,
    "uri": f"spotify:track:{TRACK_ID}",
    "name": "Bohemian Rhapsody",
    "duration_ms": 354_000,
    "artists": [{"name": "Queen"}],
    "album": {
        "name": "A Night at the Opera",
        "images": [{"url": "https://i.scdn.co/image/cover"}],
    },
}


class FakeDevice:
    """A Connect device that answers the API, and can refuse to obey.

    ``obeys`` is the whole point of these tests: with it False the modify call is
    accepted (``204``) and the device state does not change, which is exactly the
    case an optimistic UI draws wrong and a read-back catches.
    """

    def __init__(self, *, obeys: bool = True, active: bool = True) -> None:
        self.obeys = obeys
        self.playing = True
        self.volume = 61
        self.position = 41_000
        self.device_id: str | None = "device-1" if active else None
        self.item: dict[str, Any] | None = ITEM
        self.requests: list[tuple[str, str, str, str]] = []
        self.status = 200
        self.read_status = 200

    # ── the transport ───────────────────────────────────────────────────

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(
            (
                request.method,
                request.url.path,
                request.url.query.decode(),
                request.content.decode() if request.content else "",
            )
        )
        path = request.url.path
        if request.method == "GET" and path == "/v1/me/player":
            if self.read_status != 200:
                return httpx.Response(self.read_status, json={"error": "nope"})
            if self.device_id is None:
                return httpx.Response(204)
            return httpx.Response(self.status, json=self._state())
        if request.method == "GET" and path == "/v1/me/player/devices":
            return httpx.Response(200, json=DEVICES)
        if self.obeys:
            self._apply(request)
        return httpx.Response(204)

    def _state(self) -> dict[str, Any]:
        return {
            "is_playing": self.playing,
            "progress_ms": self.position,
            "device": {**DEVICE, "id": self.device_id, "volume_percent": self.volume},
            "item": self.item,
        }

    def _apply(self, request: httpx.Request) -> None:
        path = request.url.path
        query = dict(request.url.params)
        if path.endswith("/pause"):
            self.playing = False
        elif path.endswith("/play"):
            self.playing = True
        elif path.endswith("/next"):
            self.item = {**ITEM, "name": "Under Pressure", "id": "next-track-id"}
        elif path.endswith("/previous"):
            self.item = {**ITEM, "name": "Radio Ga Ga", "id": "prev-track-id"}
        elif path.endswith("/seek"):
            self.position = int(query.get("position_ms", self.position))
        elif path.endswith("/volume"):
            self.volume = int(query.get("volume_percent", self.volume))
        elif path == "/v1/me/player" and request.method == "PUT":
            body = request.content
            if b"device-2" in body:
                self.device_id = "device-2"
                self.playing = b'"play": true' in body or b'"play":true' in body

    # ── the assertions ──────────────────────────────────────────────────

    @property
    def modifys(self) -> list[tuple[str, str, str, str]]:
        """Every request that was not a read."""
        return [
            entry
            for entry in self.requests
            if not (entry[0] == "GET" and entry[1].startswith("/v1/me/player"))
        ]

    def client(self) -> pb.ConnectPlaybackClient:
        return pb.ConnectPlaybackClient(
            TOKEN, transport=httpx.MockTransport(self.handler)
        )


@pytest.fixture
def device() -> FakeDevice:
    return FakeDevice()


class TestReadingTheDeviceState:
    """The read half: what Spotify's own answer means."""

    def test_a_playing_device_arrives_flattened(self, device: FakeDevice) -> None:
        state = device.client().read_state()

        assert state.available
        assert state.is_playing
        assert state.read_at is not None
        assert state.device is not None
        assert state.device.name == "Pixel 9"
        assert state.device.kind == "Smartphone"
        assert state.device.volume_percent == 61
        assert state.track is not None
        assert state.track.name == "Bohemian Rhapsody"
        assert state.track.artists == "Queen"
        assert state.track.album == "A Night at the Opera"
        assert state.track.image_url == "https://i.scdn.co/image/cover"
        assert state.track.spotify_id == TRACK_ID
        assert state.track.duration_ms == 354_000
        assert state.progress_ms == 41_000

    def test_a_204_is_a_read_that_worked_with_no_device(self) -> None:
        """Spotify's "nothing is active anywhere" is not a failure."""
        fake = FakeDevice(active=False)
        state = fake.client().read_state()

        assert state.available
        assert state.device is None
        assert not state.has_device
        # The device list is read too: a transfer needs somewhere to transfer to.
        assert [entry[1] for entry in fake.requests] == [
            "/v1/me/player",
            "/v1/me/player/devices",
        ]
        assert [entry.id for entry in state.devices] == ["device-1", "device-2"]

    @pytest.mark.parametrize("status", [401, 403, 429, 500])
    def test_an_unexpected_status_is_an_unavailable_read(self, status: int) -> None:
        fake = FakeDevice()
        fake.read_status = status
        state = fake.client().read_state()

        assert not state.available
        assert state.error is not None and str(status) in state.error
        assert state.device is None

    def test_a_transport_fault_is_stated_rather_than_raised(self) -> None:
        def explode(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("no route to host")

        client = pb.ConnectPlaybackClient(TOKEN, transport=httpx.MockTransport(explode))
        state = client.read_state()

        assert not state.available
        assert state.error is not None and "could not be read" in state.error

    def test_a_device_with_no_id_is_not_a_device_the_client_can_aim_at(self) -> None:
        """An id-less payload cannot be a Connect target, so it is not one."""
        payload = {"is_playing": True, "device": {"name": "Ghost", "type": "Computer"}}
        state = pb.state_from_payload(payload)

        assert state.available
        assert state.device is None


class TestWhichControlsExist:
    """The rule: no active device means transfer playback, and nothing else."""

    def test_an_active_device_offers_every_control(self, device: FakeDevice) -> None:
        state = device.client().read_state()

        assert pb.available_controls(state) == (
            "play",
            "pause",
            "next",
            "previous",
            "seek",
            "volume",
            "transfer",
        )

    def test_no_active_device_offers_transfer_alone(self) -> None:
        state = FakeDevice(active=False).client().read_state()

        assert pb.available_controls(state) == ("transfer",)

    def test_an_unreadable_state_offers_transfer_alone(self) -> None:
        """Nothing can be aimed at a device we could not read, so nothing is offered."""
        fake = FakeDevice()
        fake.read_status = 500

        assert pb.available_controls(fake.client().read_state()) == ("transfer",)

    def test_the_strip_offers_only_the_transfer_when_nothing_is_active(self) -> None:
        state = FakeDevice(active=False).client().read_state()
        strip = pb.build_strip(state)

        assert [control.key for control in strip.controls] == ["transfer"]
        assert strip.transfer_only
        assert strip.primary is None
        assert strip.no_device_reason == pb.NO_DEVICE_REASON
        # The device list is what the transfer control offers as targets.
        assert [device.id for device in strip.transfers] == ["device-1", "device-2"]


class TestEveryControlReadsTheStateBack:
    """The acceptance criterion, one case per control."""

    #: Every control, with the argument that control needs.
    CASES: tuple[tuple[str, dict[str, Any]], ...] = (
        ("play", {}),
        ("pause", {}),
        ("next", {}),
        ("previous", {}),
        ("seek", {"position_ms": 12_000}),
        ("volume", {"volume_percent": 30}),
        ("transfer", {"device_id": "device-2"}),
    )

    @pytest.mark.parametrize("key,arguments", CASES)
    def test_the_modify_call_goes_out_and_then_the_state_is_read(
        self, device: FakeDevice, key: str, arguments: dict[str, Any]
    ) -> None:
        result = device.client().command(key, **arguments)

        assert result.control == key
        assert result.issued and result.accepted
        assert result.status_code == 204
        assert result.read_back
        # The order is the item: the modify request, then the read.
        assert device.modifys, "no modify request was sent"
        assert device.requests[-1][:2] == ("GET", "/v1/me/player")
        assert device.requests[-2][0] == device.modifys[-1][0]
        # And the modify call is the real endpoint for this control, not a stub.
        control = pb.CONTROL_BY_KEY[key]
        assert (device.modifys[-1][0], device.modifys[-1][1]) == (
            control.method,
            f"/v1/me/player{control.path.removeprefix('/me/player')}",
        )
        assert result.state.available

    @pytest.mark.parametrize(
        "key,arguments,expected",
        [
            ("seek", {"position_ms": 12_000}, "position_ms=12000"),
            ("volume", {"volume_percent": 30}, "volume_percent=30"),
        ],
    )
    def test_the_control_sends_the_arguments_it_was_given(
        self, device: FakeDevice, key: str, arguments: dict[str, Any], expected: str
    ) -> None:
        """Seek and volume carry their value as the endpoint's own parameter."""
        device.client().command(key, **arguments)

        _, _, query, _ = device.modifys[-1]
        assert expected in query

    @pytest.mark.parametrize("key,playing", [("pause", False), ("play", True)])
    def test_the_play_pause_pair_is_measured_by_the_device_not_by_the_request(
        self, device: FakeDevice, key: str, playing: bool
    ) -> None:
        """Play and pause carry no argument: the state *is* the answer."""
        device.client().command(key)

        method, path, query, body = device.modifys[-1]
        assert (method, path) == ("PUT", f"/v1/me/player/{key}")
        assert query == "" and body == ""
        assert device.playing is playing

    def test_a_transfer_names_the_device_in_the_body(self, device: FakeDevice) -> None:
        device.client().command("transfer", device_id="device-2", start_playing=True)

        method, path, _, body = device.modifys[-1]
        assert (method, path) == ("PUT", "/v1/me/player")
        assert "device_ids" in body and "device-2" in body
        assert '"play": true' in body or '"play":true' in body

    def test_the_verdict_comes_from_the_read_back_not_the_press(self) -> None:
        """A device that ignores the command is *reported as ignoring it*."""
        device = FakeDevice(obeys=False)
        result = device.client().command("pause")

        assert result.accepted  # Spotify took the request…
        assert result.agrees is False  # …and the device state says otherwise
        assert result.state.is_playing is True
        assert "device reports playing=True" in result.detail
        assert "read back" in result.detail

    def test_an_obedient_device_agrees(self, device: FakeDevice) -> None:
        result = device.client().command("pause")

        assert result.agrees is True
        assert result.state.is_playing is False

    def test_a_rejected_command_still_reads_the_state_back(
        self, device: FakeDevice
    ) -> None:
        """The read-back is what makes a refused call honest rather than silent."""

        def refuse(request: httpx.Request) -> httpx.Response:
            if request.method == "GET":
                return device.handler(request)
            device.requests.append((request.method, request.url.path, "", ""))
            return httpx.Response(403, json={"error": {"message": "Premium required"}})

        client = pb.ConnectPlaybackClient(TOKEN, transport=httpx.MockTransport(refuse))
        result = client.command("pause")

        assert result.issued and not result.accepted
        assert result.status_code == 403
        assert result.read_back
        assert result.state.available
        assert "answered 403" in result.detail

    def test_a_skip_is_not_compared_against_a_target(self, device: FakeDevice) -> None:
        """Honest verdicts: a skip has no target, so none is invented."""
        result = device.client().command("next")

        assert result.agrees is None
        assert "no target to compare" in result.detail

    def test_a_seek_is_compared_loosely_and_says_so(self, device: FakeDevice) -> None:
        result = device.client().command("seek", position_ms=12_000)

        assert result.agrees is True
        assert "not compared for equality" in result.detail

    def test_a_seek_needs_a_position(self, device: FakeDevice) -> None:
        with pytest.raises(ValueError):
            device.client().command("seek")
        assert device.modifys == []

    def test_a_transfer_needs_a_device(self, device: FakeDevice) -> None:
        with pytest.raises(ValueError):
            device.client().command("transfer")
        assert device.modifys == []

    def test_the_transfer_is_the_whole_path_with_no_active_device(self) -> None:
        """The acceptance clause's second half, exercised end to end."""
        fake = FakeDevice(active=False)
        client = fake.client()
        state = client.read_state()
        assert pb.available_controls(state) == ("transfer",)

        result = client.command("transfer", device_id="device-2")

        # modify, then the read-back — the last request is the state read.
        assert fake.modifys[-1][1] == "/v1/me/player"
        assert fake.requests[-1][:2] == ("GET", "/v1/me/player")
        assert result.read_back
        assert result.agrees is True
        assert result.state.device is not None
        assert result.state.device.id == "device-2"


class TestTheStrip:
    """The view the template renders — decided here, not in the template."""

    def test_the_toggle_follows_the_read_back_state(self, device: FakeDevice) -> None:
        client = device.client()
        playing = pb.build_strip(client.read_state())
        assert playing.primary is not None and playing.primary.key == "pause"
        assert playing.state_label == "Playing"

        client.command("pause")
        paused = pb.build_strip(client.read_state())
        assert paused.primary is not None and paused.primary.key == "play"
        assert paused.state_label == "Paused"

    def test_the_two_cards_deep_link_into_e_2_and_c_5(self, device: FakeDevice) -> None:
        strip = pb.build_strip(device.client().read_state(), seed_track_id=11213)

        assert strip.similar_href == "/discover/similar?seed=11213"
        assert strip.similar_seeded
        assert strip.history_href == "/history"
        assert strip.track_href == "/track/11213"

    def test_a_track_we_do_not_hold_falls_back_to_e_2s_chooser(
        self, device: FakeDevice
    ) -> None:
        """A seed the catalogue cannot resolve is worse than the chooser."""
        strip = pb.build_strip(device.client().read_state())

        assert strip.similar_href == "/discover/similar"
        assert not strip.similar_seeded
        assert strip.track_href is None

    def test_the_progress_and_the_quarter_marks_are_computed_here(
        self, device: FakeDevice
    ) -> None:
        strip = pb.build_strip(device.client().read_state())

        assert strip.progress_percent == 12  # 41 s of 354 s
        assert strip.progress_label == "0:41"
        assert strip.duration_label == "5:54"
        assert strip.seek_points == (
            (0, "0:00"),
            (88_500, "1:28"),
            (177_000, "2:57"),
            (265_500, "4:25"),
        )

    def test_a_hidden_transport_still_shows_what_is_playing(
        self, device: FakeDevice
    ) -> None:
        """A-11's gate, with B-6's precedent: hidden, with the reason stated."""
        strip = pb.build_strip(
            device.client().read_state(), transport_granted=False, seed_track_id=7
        )

        assert strip.controls == ()
        assert strip.primary is None
        assert strip.transport_reason == pb.TRANSPORT_HIDDEN_REASON
        assert strip.track is not None  # the read needs a different scope
        assert strip.similar_href == "/discover/similar?seed=7"

    def test_the_seek_points_are_empty_when_the_duration_is_unknown(self) -> None:
        state = pb.PlaybackState(
            available=True,
            device=pb.PlaybackDevice(id="d", name="D", kind="Computer"),
            track=pb.TrackInfo(
                spotify_id=None, uri=None, name="Some Track", artists="Someone"
            ),
        )
        strip = pb.build_strip(state)

        assert strip.seek_points == ()
        assert strip.progress_percent == 0
        assert strip.duration_label == "0:00"

    def test_the_poll_interval_is_a_documented_default(self) -> None:
        """A-13 recorded no number, so this is the repository's own 30 s.

        ``docs/cost-ladder.md`` says the now-playing interval "is not set here
        either — it depends on the same measurement", and the dashboard's own
        stats bar already polls at 30 s inside its 300 s cache TTL
        (``docs/caching-strategy.md``, I-10).  When A-13 records its number this
        constant is the one line that changes; ``tests/test_player_routes.py``
        pins the dashboard's trigger to it.
        """
        assert pb.POLL_INTERVAL_SECONDS == 30
        assert pb.POLL_INTERVAL_SECONDS > 0
