"""D-9 · write-back to Spotify, behind A-11's scope check — the tests.

The roadmap's row is three clauses and this module is organised around them:

1. *"with the scope present, a created playlist is visible in the owner's Spotify
   account (verified by re-reading it through the API)"* — the plan shapes, the
   engine's calls and the read-back verdicts;
2. *"with it absent, every write affordance is hidden with a stated reason and the
   export path is offered instead"* — the gate, on the plans and on the page;
3. *"nothing claims success without a read-back"* — a run reports ``ok`` only when
   a re-read of the playlist confirms the plan, and says ``unconfirmed``
   otherwise.

The real HTTP shapes are proven against ``httpx.MockTransport``; the engine runs
against a recording fake; the routes run against a ``TestClient`` with the
playlist read stubbed, so **no test in this file touches the owner's account**.
"""

import asyncio
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.bulk_sync import ops as bulk_ops
from spotify_ai.bulk_sync.preview import PlaylistSyncRead
from spotify_ai.db.session import get_db
from spotify_ai.web import pages
from spotify_ai.writeback import client as wb_client
from spotify_ai.writeback import engine as wb_engine
from spotify_ai.writeback import ops as wb_ops
from spotify_ai.writeback import verify as wb_verify

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def row(position: int, uri: str | None, title: str, artist: str) -> bulk_ops.SyncRow:
    """One membership row, shaped exactly as the playlist read yields them."""
    return bulk_ops.SyncRow(
        playlist_track_id=position,
        position=position,
        track_id=position,
        title=title,
        artist_id=position,
        artist_name=artist,
        track_uri=uri,
        artist_uri=f"spotify:artist:{position}",
        artist_spotify_id=f"artist-{position}",
        liked=False,
        followed=False,
    )


#: Three rows, one of them a duplicate — the shape every default rule is about.
ROWS: tuple[bulk_ops.SyncRow, ...] = (
    row(1, "spotify:track:a", "Alpha", "Aardvark"),
    row(2, "spotify:track:b", "Beta", "Bison"),
    row(3, "spotify:track:a", "Alpha", "Aardvark"),
)

#: A row Spotify has never heard of: it can take part in no call.
ROWS_WITH_A_GAP: tuple[bulk_ops.SyncRow, ...] = (
    *ROWS,
    row(4, None, "No Uri", "Nobody"),
)

GRANTED: dict[str, Any] = {
    "capabilities": {
        "playlist_write": {"enabled": True, "measured": True, "reason": None}
    }
}
REFUSED: dict[str, Any] = {
    "capabilities": {
        "playlist_write": {
            "enabled": False,
            "measured": True,
            "reason": "the token does not carry playlist-modify-public / "
            "playlist-modify-private",
        }
    }
}


def plan(op: str, rows: Any = ROWS, report: Any = GRANTED, **kwargs: Any) -> Any:
    """One plan with the fixture defaults filled in."""
    return wb_ops.plan(
        op,
        rows,
        playlist_id=7,
        playlist_name="Scratch",
        spotify_id="sp-7",
        report=report,
        **kwargs,
    )


def plans(
    report: Any = GRANTED,
    rows: Any = ROWS,
    spotify_id: str | None = "sp-7",
    **kwargs: Any,
) -> tuple[Any, ...]:
    """All six plans with the fixture defaults filled in."""
    return wb_ops.plan_all(
        rows,
        playlist_id=7,
        playlist_name="Scratch",
        spotify_id=spotify_id,
        report=report,
        **kwargs,
    )


# ---------------------------------------------------------------------------
# The vocabulary
# ---------------------------------------------------------------------------


class TestTheVocabulary:
    def test_the_six_are_the_roadmap_row_s_own_and_in_its_order(self) -> None:
        assert wb_ops.WRITEBACK_OPS == (
            "create_playlist",
            "rename_playlist",
            "reorder_playlist",
            "delete_playlist",
            "add_tracks",
            "remove_tracks",
        )

    def test_every_operation_states_its_sentence_target_and_capability(self) -> None:
        for op in wb_ops.WRITEBACK_OPS:
            assert wb_ops.OP_TEXT[op].strip()
            assert wb_ops.OP_TARGET[op] == "playlist"
        assert set(wb_ops.OP_TEXT) == set(wb_ops.WRITEBACK_OPS)
        assert set(wb_ops.OP_TARGET) == set(wb_ops.WRITEBACK_OPS)

    def test_the_capability_is_a11_s_and_pinned_to_this_item(self) -> None:
        """The gate is A-11's own key, whose roadmap pin names D-9."""
        from spotify_ai.services import spotify_scopes

        capability = spotify_scopes.CAPABILITY_BY_KEY[wb_ops.CAPABILITY]
        assert wb_ops.CAPABILITY == "playlist_write"
        assert "D-9" in capability.roadmap
        assert capability.scopes == (
            "playlist-modify-public",
            "playlist-modify-private",
        )

    def test_an_unknown_operation_is_refused_not_defaulted(self) -> None:
        with pytest.raises(ValueError):
            plan("delete_everything")

    def test_the_batch_ceiling_is_spotify_s_documented_one(self) -> None:
        assert wb_ops.TRACK_BATCH == 100

    def test_delete_says_what_spotify_s_api_actually_does(self) -> None:
        """The roadmap says *delete*; the Web API only unfollows, and we say so."""
        assert "followers" in wb_ops.DELETE_MEANS
        assert "no hard delete" in wb_ops.DELETE_MEANS
        assert any(
            "followers" in statement for statement in plan("delete_playlist").statements
        )


# ---------------------------------------------------------------------------
# The plans — pure, counted, and never a write
# ---------------------------------------------------------------------------


class TestThePlans:
    def test_a_plan_writes_nothing(self) -> None:
        for planned in plans():
            assert planned.writes is False

    def test_the_count_is_the_rows_that_can_take_part(self) -> None:
        assert plan("create_playlist").count == 3
        assert plan("add_tracks").count == 3

    def test_a_row_without_a_uri_is_counted_out_and_the_exclusion_is_stated(
        self,
    ) -> None:
        planned = wb_ops.plan(
            "add_tracks",
            ROWS_WITH_A_GAP,
            playlist_id=7,
            playlist_name="Scratch",
            spotify_id="sp-7",
            report=GRANTED,
        )
        assert planned.count == 3
        assert any("carry no Spotify track uri" in note for note in planned.notes)

    def test_a_granted_plan_with_a_spotify_id_is_offered(self) -> None:
        for planned in plans():
            if planned.op == "rename_playlist":
                continue  # a rename needs a name the caller supplies
            assert planned.executable is True, planned.op
            assert planned.hidden_reason == ""

    def test_a_measured_refusal_hides_every_operation_with_the_reason(self) -> None:
        for planned in plans(report=REFUSED):
            assert planned.executable is False
            assert planned.capability_state == "hidden"
            assert "playlist-modify-public / playlist-modify-private" in (
                planned.hidden_reason
            )
            assert "hidden" in planned.hidden_reason

    def test_an_unmeasured_token_is_hidden_and_is_not_called_a_refusal(self) -> None:
        for planned in plans(report=None):
            assert planned.executable is False
            assert planned.capability_state == "not_measured"
            assert "never measured" in planned.hidden_reason
            # A-11's distinction: absence of a measurement is not "the token
            # lacks the scope", so the reason must not claim it does.
            assert "does not carry" not in planned.hidden_reason

    def test_a_playlist_with_no_spotify_id_blocks_every_op_that_needs_one(self) -> None:
        for planned in plans(spotify_id=None):
            if planned.op == "create_playlist":
                assert planned.executable is True
            else:
                assert planned.executable is False
                assert any("no Spotify id" in blocker for blocker in planned.blockers)

    def test_a_rename_needs_a_new_name_and_says_so(self) -> None:
        blocked = plan("rename_playlist")
        assert blocked.executable is False
        assert any("needs a new name" in blocker for blocker in blocked.blockers)

        named = plan("rename_playlist", new_name="  Renamed  ")
        assert named.executable is True
        assert named.new_name == "Renamed"
        assert "“Renamed”" in named.statements[0]

    def test_nothing_to_do_is_stated_rather_than_offered(self) -> None:
        blockers = " ".join(
            plan("remove_tracks", rows=ROWS[:1], report=GRANTED).blockers
        )
        assert "Nothing to do: this operation would send no request at all." in blockers

    def test_a_truncated_read_makes_every_count_a_floor(self) -> None:
        for planned in plans(truncated=True):
            assert planned.exact is False
            assert planned.executable is False
            assert any("floor" in blocker for blocker in planned.blockers)

    def test_plan_all_is_all_six_in_the_vocabulary_s_order(self) -> None:
        assert tuple(p.op for p in plans()) == wb_ops.WRITEBACK_OPS

    def test_the_create_defaults_to_private_and_names_the_batches(self) -> None:
        planned = plan("create_playlist")
        assert planned.public is False
        assert planned.batches == 1
        assert "private" in planned.statements[1]

        big = plan(
            "create_playlist",
            rows=tuple(
                row(i, f"spotify:track:{i}", f"T{i}", "A") for i in range(1, 251)
            ),
        )
        assert big.batches == 3

    def test_the_remove_rule_is_dedupe_and_never_drops_the_first_occurrence(
        self,
    ) -> None:
        planned = plan("remove_tracks")
        assert planned.positions == (3,)
        assert planned.uris == ("spotify:track:a",)
        assert planned.count == 1
        assert planned.order[0].uri == "spotify:track:a"

    def test_an_explicit_removal_list_is_honoured(self) -> None:
        planned = plan("remove_tracks", remove_positions=(2, 3))
        assert planned.positions == (2, 3)
        assert planned.uris == ("spotify:track:b", "spotify:track:a")

    def test_an_explicit_add_list_is_honoured(self) -> None:
        planned = plan(
            "add_tracks", add_uris=["spotify:track:z", "  ", "spotify:track:y"]
        )
        assert planned.uris == ("spotify:track:z", "spotify:track:y")
        assert planned.count == 2

    @pytest.mark.parametrize(
        ("from_position", "to_position", "destination", "range_start", "insert_before"),
        [
            (1, 3, 2, 0, 3),  # move the first row to the last index
            (3, 1, 0, 2, 0),  # and the last row to the first
            (2, 2, 1, 1, 1),  # a no-op move stays where it is
        ],
    )
    def test_a_reorder_states_the_destination_and_spotify_s_own_indices(
        self,
        from_position: int,
        to_position: int,
        destination: int,
        range_start: int,
        insert_before: int,
    ) -> None:
        planned = plan(
            "reorder_playlist", from_position=from_position, to_position=to_position
        )
        assert planned.moved_index == destination
        assert planned.range_start == range_start
        assert planned.insert_before == insert_before
        assert planned.moved_uri == planned.order[destination].uri
        assert f"row {destination + 1}" in planned.statements[0]

    def test_a_reorder_keeps_every_row(self) -> None:
        planned = plan("reorder_playlist", from_position=1, to_position=3)
        assert planned.order_total == len(ROWS)
        assert sorted(r.uri for r in planned.order) == sorted(
            r.uri for r in wb_ops.plan_rows(ROWS)
        )

    def test_a_plan_names_only_the_sample_it_renders(self) -> None:
        many = tuple(row(i, f"spotify:track:{i}", f"T{i}", "A") for i in range(1, 80))
        planned = plan("create_playlist", rows=many)
        assert planned.count == 79
        assert len(planned.order) == wb_ops.ORDER_SAMPLE_LIMIT
        assert planned.sample_truncated is True


# ---------------------------------------------------------------------------
# The read-back — the item's last clause
# ---------------------------------------------------------------------------


def view(**kwargs: Any) -> wb_verify.ReadBackView:
    kwargs.setdefault("playlist_id", "sp-7")
    return wb_verify.ReadBackView(**kwargs)


class TestTheReadBack:
    def test_a_create_is_confirmed_by_the_re_read_not_the_response(self) -> None:
        planned = plan("create_playlist", new_name="Made")

        # The re-read holds the planned name but only two of the three rows.
        short = wb_verify.verify(
            planned,
            view(name="Made", uris=("spotify:track:a", "spotify:track:b"), total=2),
        )
        assert short.ok is False
        assert "holds 2 track(s)" in short.detail

        # The right length, but one of the rows the plan sent is not there.
        wrong_row = wb_verify.verify(
            planned,
            view(
                name="Made",
                uris=("spotify:track:a", "spotify:track:z", "spotify:track:a"),
                total=3,
            ),
        )
        assert wrong_row.ok is False
        assert "missing" in wrong_row.detail

        good = wb_verify.verify(
            planned,
            view(
                name="Made",
                uris=("spotify:track:a", "spotify:track:b", "spotify:track:a"),
                total=3,
            ),
        )
        assert good.ok is True
        assert "re-read playlist" in good.detail

    def test_a_create_that_re_reads_a_different_name_is_not_confirmed(self) -> None:
        verdict = wb_verify.verify(
            plan("create_playlist", new_name="Made"), view(name="Something Else")
        )
        assert verdict.ok is False
        assert "Something Else" in verdict.detail

    def test_a_create_that_cannot_be_re_read_is_not_confirmed(self) -> None:
        verdict = wb_verify.verify(
            plan("create_playlist", new_name="Made"), view(present=False)
        )
        assert verdict.ok is False
        assert "unconfirmed" in verdict.detail

    def test_a_truncated_re_read_confirms_nothing_about_a_create(self) -> None:
        verdict = wb_verify.verify(
            plan("create_playlist", new_name="Made"),
            view(name="Made", uris=("spotify:track:a",), truncated=True),
        )
        assert verdict.ok is False
        assert "truncated" in verdict.detail

    def test_a_rename_is_confirmed_by_the_name_the_re_read_reports(self) -> None:
        planned = plan("rename_playlist", new_name="Renamed")
        assert wb_verify.verify(planned, view(name="Renamed")).ok is True
        stale = wb_verify.verify(planned, view(name="Scratch"))
        assert stale.ok is False
        assert "Scratch" in stale.detail

    def test_a_reorder_is_confirmed_by_the_row_landing_where_the_plan_said(
        self,
    ) -> None:
        planned = plan("reorder_playlist", from_position=1, to_position=3)
        landed = list(r.uri for r in planned.order)
        assert wb_verify.verify(planned, view(uris=tuple(landed))).ok is True

        wrong = ("spotify:track:a", "spotify:track:a", "spotify:track:b")
        unmoved = wb_verify.verify(planned, view(uris=wrong))
        assert unmoved.ok is False
        assert "re-read as" in unmoved.detail

    def test_an_add_is_confirmed_only_when_every_uri_is_there(self) -> None:
        planned = plan("add_tracks", add_uris=["spotify:track:z"])
        assert wb_verify.verify(planned, view(uris=("spotify:track:z",))).ok is True
        missing = wb_verify.verify(planned, view(uris=("spotify:track:b",)))
        assert missing.ok is False
        assert "not in the playlist re-read" in missing.detail

    def test_a_truncated_re_read_cannot_confirm_an_add(self) -> None:
        planned = plan("add_tracks", add_uris=["spotify:track:z"])
        verdict = wb_verify.verify(
            planned, view(uris=("spotify:track:b",), truncated=True)
        )
        assert verdict.ok is False
        assert "truncated" in verdict.detail

    def test_a_removal_is_confirmed_by_the_row_no_longer_being_in_place(self) -> None:
        planned = plan("remove_tracks")
        still_there = wb_verify.verify(
            planned,
            view(uris=("spotify:track:a", "spotify:track:b", "spotify:track:a")),
        )
        assert still_there.ok is False
        assert "still hold" in still_there.detail

        gone = wb_verify.verify(
            planned, view(uris=("spotify:track:a", "spotify:track:b"))
        )
        assert gone.ok is True

    def test_a_delete_is_confirmed_only_by_the_playlist_being_gone(self) -> None:
        planned = plan("delete_playlist")
        assert wb_verify.verify(planned, view(present=False)).ok is True
        alive = wb_verify.verify(planned, view(present=True, name="Scratch"))
        assert alive.ok is False
        assert "still reachable" in alive.detail

    def test_an_operation_with_no_verifier_is_never_confirmed(self) -> None:
        from dataclasses import replace

        verdict = wb_verify.verify(
            replace(plan("delete_playlist"), op="who_knows"), view()
        )
        assert verdict.ok is False
        assert "no read-back check" in verdict.detail


# ---------------------------------------------------------------------------
# The engine
# ---------------------------------------------------------------------------


class RecordingClient:
    """A client that records every call and answers the read-back from a view."""

    def __init__(self, back: Any = None, error: Exception | None = None) -> None:
        self.calls: list[tuple[str, Any]] = []
        self._back = back
        self._error = error

    def _note(self, name: str, payload: Any = None) -> None:
        self.calls.append((name, payload))
        if self._error is not None:
            raise self._error

    async def create_playlist(self, *, name: str, public: bool) -> str:
        self._note("create_playlist", (name, public))
        return "sp-new"

    async def rename_playlist(self, playlist_id: str, name: str) -> None:
        self._note("rename_playlist", (playlist_id, name))

    async def reorder_playlist(
        self,
        playlist_id: str,
        *,
        range_start: int,
        insert_before: int,
        range_length: int = 1,
    ) -> None:
        self._note(
            "reorder_playlist", (playlist_id, range_start, insert_before, range_length)
        )

    async def add_tracks(self, playlist_id: str, uris: list[str]) -> None:
        self._note("add_tracks", (playlist_id, tuple(uris)))

    async def remove_tracks(
        self, playlist_id: str, rows: list[tuple[str, tuple[int, ...]]]
    ) -> None:
        self._note("remove_tracks", (playlist_id, tuple(rows)))

    async def delete_playlist(self, playlist_id: str) -> None:
        self._note("delete_playlist", playlist_id)

    async def read_back(self, playlist_id: str) -> Any:
        self.calls.append(("read_back", playlist_id))
        if self._back is not None:
            return self._back
        return wb_verify.ReadBackView(
            playlist_id=playlist_id,
            name="Renamed",
            uris=tuple(r.uri for r in wb_ops.plan_rows(ROWS)),
            total=len(ROWS),
        )


class Exploding:
    """A client whose every method is a failure — used to prove nothing is sent."""

    def __getattr__(self, name: str) -> Any:
        async def boom(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError(f"the {name} call must not have been made")

        return boom


def run(plan_: Any, client: Any, *, dry_run: bool = True) -> Any:
    return asyncio.run(wb_engine.execute(plan_, client, dry_run=dry_run))


class TestTheCalls:
    def test_a_create_names_the_owner_path_and_the_created_id(self) -> None:
        calls = wb_engine.calls_for(plan("create_playlist", new_name="Made"))
        assert calls[0].method == "POST"
        assert calls[0].path == "/users/{owner}/playlists"
        assert calls[0].body == {"name": "Made", "public": False}
        assert calls[1].path == "/playlists/{created}/tracks"
        assert calls[1].body == {
            "uris": ["spotify:track:a", "spotify:track:b", "spotify:track:a"]
        }

    def test_an_add_is_chunked_at_the_ceiling(self) -> None:
        many = tuple(row(i, f"spotify:track:{i}", f"T{i}", "A") for i in range(1, 251))
        calls = wb_engine.calls_for(plan("add_tracks", rows=many))
        assert [len(call.body["uris"]) for call in calls] == [100, 100, 50]

    def test_a_removal_groups_each_uri_with_its_own_positions(self) -> None:
        planned = plan("remove_tracks", remove_positions=(1, 3))
        calls = wb_engine.calls_for(planned)
        assert calls[0].method == "DELETE"
        assert calls[0].body == {
            "tracks": [{"uri": "spotify:track:a", "positions": [1, 3]}]
        }

    def test_a_delete_is_the_followers_endpoint(self) -> None:
        calls = wb_engine.calls_for(plan("delete_playlist"))
        assert calls == (wb_engine.WriteCall("DELETE", "/playlists/sp-7/followers"),)

    def test_a_call_renders_as_one_line(self) -> None:
        rendered = wb_engine.calls_for(
            plan("reorder_playlist", from_position=1, to_position=3)
        )[0]
        assert rendered.describe().startswith("PUT /playlists/sp-7/tracks ")


class TestTheExecution:
    def test_a_dry_run_is_the_default_and_sends_nothing(self) -> None:
        run_ = asyncio.run(wb_engine.execute(plan("delete_playlist"), Exploding()))
        assert run_.dry_run is True
        assert run_.status == wb_engine.STATUS_DRY_RUN
        assert run_.applied == 0
        assert run_.calls == ("DELETE /playlists/sp-7/followers",)

    def test_a_hidden_plan_is_refused_before_a_client_is_touched(self) -> None:
        run_ = run(plan("delete_playlist", report=REFUSED), Exploding(), dry_run=False)
        assert run_.status == wb_engine.STATUS_REFUSED
        assert run_.applied == 0
        assert "playlist-modify-public" in run_.reason

    def test_an_unmeasured_plan_is_refused_as_well(self) -> None:
        run_ = run(plan("delete_playlist", report=None), Exploding(), dry_run=False)
        assert run_.status == wb_engine.STATUS_REFUSED
        assert "never measured" in run_.reason

    def test_a_real_run_with_no_client_sends_nothing_and_says_so(self) -> None:
        run_ = run(plan("delete_playlist"), None, dry_run=False)
        assert run_.status == wb_engine.STATUS_NO_CLIENT
        assert run_.applied == 0
        assert "No Spotify token" in run_.reason

    def test_a_confirmed_run_reports_ok_and_the_count(self) -> None:
        client = RecordingClient(
            back=wb_verify.ReadBackView(
                playlist_id="sp-7", name="Renamed", uris=("spotify:track:a",), total=1
            )
        )
        run_ = run(plan("rename_playlist", new_name="Renamed"), client, dry_run=False)
        assert run_.status == wb_engine.STATUS_OK
        assert run_.ok is True
        assert run_.applied == 1
        assert [name for name, _ in client.calls] == ["rename_playlist", "read_back"]
        assert run_.read_back is not None and run_.read_back.ok is True

    def test_the_read_back_looks_at_the_playlist_the_create_made(self) -> None:
        client = RecordingClient(
            back=wb_verify.ReadBackView(
                playlist_id="sp-new",
                name="Made",
                uris=tuple(r.uri for r in wb_ops.plan_rows(ROWS)),
                total=len(ROWS),
            )
        )
        run_ = run(plan("create_playlist", new_name="Made"), client, dry_run=False)
        assert client.calls[0][0] == "create_playlist"
        assert client.calls[1][0] == "add_tracks"
        assert client.calls[-1] == ("read_back", "sp-new")
        assert run_.status == wb_engine.STATUS_OK
        assert run_.applied == 3

    def test_a_run_the_re_read_does_not_confirm_is_never_ok(self) -> None:
        client = RecordingClient(
            back=wb_verify.ReadBackView(
                playlist_id="sp-7", name="Something Else", uris=(), total=0
            )
        )
        run_ = run(plan("rename_playlist", new_name="Renamed"), client, dry_run=False)
        assert run_.status == wb_engine.STATUS_UNCONFIRMED
        assert run_.ok is False
        assert run_.applied == 0
        assert run_.confirmed is False

    def test_a_read_back_that_fails_leaves_the_run_unconfirmed(self) -> None:
        class NoReadBack(RecordingClient):
            async def read_back(self, playlist_id: str) -> Any:
                self.calls.append(("read_back", playlist_id))
                raise wb_engine.WriteBackError("GET /playlists/sp-7 -> 502")

        client = NoReadBack()
        run_ = run(plan("rename_playlist", new_name="Renamed"), client, dry_run=False)
        assert run_.status == wb_engine.STATUS_UNCONFIRMED
        assert run_.applied == 0
        assert "could not be re-read" in run_.reason
        assert "502" in run_.error

    def test_a_spotify_refusal_becomes_an_error_with_its_own_message(self) -> None:
        client = RecordingClient(
            error=wb_engine.WriteBackError("PUT /playlists/sp-7 -> 403: no")
        )
        run_ = run(plan("rename_playlist", new_name="Renamed"), client, dry_run=False)
        assert run_.status == wb_engine.STATUS_ERROR
        assert run_.applied == 0
        assert "403" in run_.error

    def test_a_delete_is_confirmed_by_the_re_read_finding_nothing(self) -> None:
        client = RecordingClient(
            back=wb_verify.ReadBackView(playlist_id="sp-7", present=False)
        )
        run_ = run(plan("delete_playlist"), client, dry_run=False)
        assert run_.status == wb_engine.STATUS_OK
        assert run_.applied == 1


# ---------------------------------------------------------------------------
# The real client, against httpx.MockTransport
# ---------------------------------------------------------------------------


def transport(handler: Any) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


class TestTheRealClient:
    def test_a_create_reads_me_first_and_returns_the_new_id(self) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            if request.url.path == "/v1/me":
                return httpx.Response(200, json={"id": "owner-1"})
            return httpx.Response(201, json={"id": "sp-9", "name": "Made"})

        client = wb_client.SpotifyWriteBackClient(
            "tok", base_url="https://api.test/v1", transport=transport(handler)
        )
        created = asyncio.run(client.create_playlist(name="Made", public=False))
        assert created == "sp-9"
        assert [r.url.path for r in seen] == ["/v1/me", "/v1/users/owner-1/playlists"]
        body = seen[1].read().decode()
        assert '"name": "Made"' in body or '"name":"Made"' in body
        assert '"public": false' in body or '"public":false' in body
        assert seen[1].headers["authorization"] == "Bearer tok"

    def test_the_user_id_is_read_once(self) -> None:
        hits: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            hits.append(request.url.path)
            if request.url.path == "/v1/me":
                return httpx.Response(200, json={"id": "owner-1"})
            return httpx.Response(201, json={"id": "sp-1"})

        client = wb_client.SpotifyWriteBackClient(
            "tok", base_url="https://api.test/v1", transport=transport(handler)
        )
        asyncio.run(client.create_playlist(name="A", public=True))
        asyncio.run(client.create_playlist(name="B", public=True))
        assert hits.count("/v1/me") == 1

    def test_a_rename_puts_the_name_on_the_playlist(self) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, json={})

        client = wb_client.SpotifyWriteBackClient(
            "tok", base_url="https://api.test/v1", transport=transport(handler)
        )
        asyncio.run(client.rename_playlist("sp-1", "New"))
        assert seen[0].method == "PUT"
        assert seen[0].url.path == "/v1/playlists/sp-1"
        assert "New" in seen[0].read().decode()

    def test_a_reorder_puts_spotify_s_own_indices(self) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, json={"snapshot_id": "s"})

        client = wb_client.SpotifyWriteBackClient(
            "tok", base_url="https://api.test/v1", transport=transport(handler)
        )
        asyncio.run(
            client.reorder_playlist(
                "sp-1", range_start=2, insert_before=0, range_length=1
            )
        )
        assert seen[0].method == "PUT"
        assert seen[0].url.path == "/v1/playlists/sp-1/tracks"
        body = seen[0].read().decode().replace(" ", "")
        assert '"range_start":2' in body
        assert '"insert_before":0' in body
        assert '"range_length":1' in body

    def test_an_add_posts_the_uris(self) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(201, json={"snapshot_id": "s"})

        client = wb_client.SpotifyWriteBackClient(
            "tok", base_url="https://api.test/v1", transport=transport(handler)
        )
        asyncio.run(client.add_tracks("sp-1", ["spotify:track:a"]))
        assert seen[0].method == "POST"
        assert seen[0].url.path == "/v1/playlists/sp-1/tracks"
        assert "spotify:track:a" in seen[0].read().decode()

    def test_a_removal_posts_uri_and_positions(self) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, json={"snapshot_id": "s"})

        client = wb_client.SpotifyWriteBackClient(
            "tok", base_url="https://api.test/v1", transport=transport(handler)
        )
        asyncio.run(client.remove_tracks("sp-1", [("spotify:track:a", (1, 3))]))
        body = seen[0].read().decode().replace(" ", "")
        assert seen[0].method == "DELETE"
        assert '"positions":[1,3]' in body
        assert '"uri":"spotify:track:a"' in body

    def test_a_delete_is_the_followers_endpoint(self) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200)

        client = wb_client.SpotifyWriteBackClient(
            "tok", base_url="https://api.test/v1", transport=transport(handler)
        )
        asyncio.run(client.delete_playlist("sp-1"))
        assert seen[0].method == "DELETE"
        assert seen[0].url.path == "/v1/playlists/sp-1/followers"

    def test_a_spotify_error_carries_spotify_s_own_message(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                403, json={"error": {"status": 403, "message": "Insufficient scope"}}
            )

        client = wb_client.SpotifyWriteBackClient(
            "tok", base_url="https://api.test/v1", transport=transport(handler)
        )
        with pytest.raises(wb_engine.WriteBackError) as caught:
            asyncio.run(client.add_tracks("sp-1", ["spotify:track:a"]))
        assert "403" in str(caught.value)
        assert "Insufficient scope" in str(caught.value)

    def test_a_transport_failure_is_an_error_not_a_silence(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("no route")

        client = wb_client.SpotifyWriteBackClient(
            "tok", base_url="https://api.test/v1", transport=transport(handler)
        )
        with pytest.raises(wb_engine.WriteBackError):
            asyncio.run(client.add_tracks("sp-1", ["spotify:track:a"]))

    def test_a_read_back_of_a_missing_playlist_is_not_an_error(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(404, json={"error": {"status": 404, "message": "no"}})

        client = wb_client.SpotifyWriteBackClient(
            "tok", base_url="https://api.test/v1", transport=transport(handler)
        )
        view_ = asyncio.run(client.read_back("sp-1"))
        assert view_.present is False
        assert view_.playlist_id == "sp-1"

    def test_a_read_back_pages_and_reports_what_it_could_not_read(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/playlists/sp-1":
                return httpx.Response(200, json={"name": "Scratch"})
            return httpx.Response(
                200,
                json={
                    "items": [{"track": {"uri": "spotify:track:x"}}],
                    "total": 5000,
                    "next": "https://api.test/v1/next",
                },
            )

        client = wb_client.SpotifyWriteBackClient(
            "tok", base_url="https://api.test/v1", transport=transport(handler)
        )
        view_ = asyncio.run(client.read_back("sp-1"))
        assert view_.name == "Scratch"
        assert view_.total == 5000
        assert view_.truncated is True
        assert view_.uris == ("spotify:track:x",) * wb_client.READ_BACK_PAGES

    def test_a_read_back_that_finishes_is_not_truncated(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/playlists/sp-1":
                return httpx.Response(200, json={"name": "Scratch"})
            return httpx.Response(
                200,
                json={
                    "items": [{"track": {"uri": "spotify:track:x"}}],
                    "total": 1,
                    "next": None,
                },
            )

        client = wb_client.SpotifyWriteBackClient(
            "tok", base_url="https://api.test/v1", transport=transport(handler)
        )
        view_ = asyncio.run(client.read_back("sp-1"))
        assert view_.truncated is False
        assert view_.uris == ("spotify:track:x",)

    def test_without_a_token_there_is_no_client(self) -> None:
        assert wb_client.build_client(None) is None
        assert wb_client.build_client("   ") is None
        assert wb_client.build_client("tok") is not None


# ---------------------------------------------------------------------------
# The page and its routes
# ---------------------------------------------------------------------------


class _Session:
    async def commit(self) -> None:
        return None

    async def rollback(self) -> None:
        return None


def _app(*, db_available: bool = True, report: Any = GRANTED) -> FastAPI:
    app = FastAPI()
    app.state.db_available = db_available
    app.state.spotify_scope_report = report
    app.include_router(pages.router)
    app.dependency_overrides[get_db] = lambda: _Session()
    return app


def client(*, db_available: bool = True, report: Any = GRANTED) -> TestClient:
    return TestClient(
        _app(db_available=db_available, report=report),
        raise_server_exceptions=False,
        follow_redirects=False,
    )


def stub_read(
    monkeypatch: pytest.MonkeyPatch,
    *,
    rows: tuple[bulk_ops.SyncRow, ...] = ROWS,
    spotify_id: str | None = "sp-7",
    name: str = "Scratch",
    missing: bool = False,
    truncated: bool = False,
    calls: list[str] | None = None,
) -> None:
    """Stand in for the playlist read, recording that the route asked for it."""

    async def read_playlist(db: Any, playlist_id: int, **kwargs: Any) -> Any:
        if calls is not None:
            calls.append("read_playlist")
        if missing:
            return None
        return PlaylistSyncRead(
            playlist_id=playlist_id,
            name=name,
            spotify_id=spotify_id,
            rows=rows,
            rows_total=len(rows),
            truncated=truncated,
        )

    monkeypatch.setattr(pages.bulk_preview, "read_playlist", read_playlist)


class TestTheRoutes:
    @pytest.mark.parametrize(
        ("path", "method"),
        [
            ("/playlist/{playlist_id}/writeback", "GET"),
            ("/playlist/{playlist_id}/writeback/run", "POST"),
        ],
    )
    def test_the_d9_routes_are_pages_not_api_endpoints(
        self, path: str, method: str
    ) -> None:
        route = next(
            route
            for route in pages.router.routes
            if getattr(route, "path", None) == path and method in route.methods
        )
        assert route.include_in_schema is False

    def test_the_preview_shows_six_operations_and_writes_nothing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[str] = []
        stub_read(monkeypatch, calls=calls)

        async def never(request: Any) -> Any:
            raise AssertionError("the preview must not build a client")

        monkeypatch.setattr(pages, "_writeback_client", never)
        response = client().get("/playlist/7/writeback")
        assert response.status_code == 200
        for op in wb_ops.WRITEBACK_OPS:
            assert f'data-testid="writeback-op-{op}"' in response.text
        assert 'data-testid="writeback-count-create_playlist">3<' in response.text
        assert "Nothing is created until this preview is confirmed." in response.text
        assert calls == ["read_playlist"]

    def test_with_the_scope_absent_the_controls_are_hidden_and_the_exports_offered(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        stub_read(monkeypatch)
        response = client(report=REFUSED).get("/playlist/7/writeback")
        assert response.status_code == 200
        body = response.text
        assert 'data-testid="writeback-hidden"' in body
        assert "playlist-modify-public / playlist-modify-private" in body
        # Every apply control is gone, and the export path is offered instead.
        assert 'data-testid="writeback-run-' not in body
        assert 'data-testid="writeback-export-csv"' in body
        assert 'data-testid="writeback-export-links"' in body
        assert 'data-testid="writeback-offered-count">0 of 6 offered<' in body

    def test_with_the_scope_unmeasured_the_controls_are_hidden_too(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        stub_read(monkeypatch)
        response = client(report=None).get("/playlist/7/writeback")
        assert 'data-testid="writeback-hidden"' in response.text
        assert 'data-testid="writeback-run-' not in response.text

    def test_with_the_scope_granted_the_apply_control_is_present(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        stub_read(monkeypatch)
        body = client(report=GRANTED).get("/playlist/7/writeback").text
        assert 'data-testid="writeback-run-create_playlist"' in body
        assert 'data-testid="writeback-run-delete_playlist"' in body
        assert 'data-testid="writeback-run-remove_tracks"' in body
        assert 'data-testid="writeback-hidden"' not in body

    def test_a_playlist_the_library_does_not_hold_is_a_404(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        stub_read(monkeypatch, missing=True)
        response = client().get("/playlist/7/writeback")
        assert response.status_code == 404
        assert "No such playlist" in response.text

    def test_a_failed_read_renders_the_banner_and_no_numbers(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        response = client(db_available=False).get("/playlist/7/writeback")
        assert response.status_code == 200
        assert "Database unavailable" in response.text
        assert 'data-testid="writeback-op-create_playlist"' not in response.text

    def test_a_dry_run_sends_nothing_and_renders_the_calls(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        stub_read(monkeypatch)

        async def never(request: Any) -> Any:
            raise AssertionError("a dry run must not build a client")

        monkeypatch.setattr(pages, "_writeback_client", never)
        response = client().post(
            "/playlist/7/writeback/run", data={"op": "delete_playlist"}
        )
        assert response.status_code == 200
        assert 'data-testid="writeback-run-status">dry_run<' in response.text
        assert "DELETE /playlists/sp-7/followers" in response.text
        assert "not sent" in response.text

    def test_an_unknown_operation_is_refused(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        stub_read(monkeypatch)
        response = client().post(
            "/playlist/7/writeback/run", data={"op": "delete_everything"}
        )
        assert response.status_code == 303
        assert "result=unknown-operation" in response.headers["location"]

    def test_a_write_with_a_stale_count_is_refused_before_any_token_read(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        stub_read(monkeypatch)

        async def never(request: Any) -> Any:
            raise AssertionError("a refused write must not read a token")

        monkeypatch.setattr(pages, "_writeback_client", never)
        response = client().post(
            "/playlist/7/writeback/run",
            data={"op": "delete_playlist", "dry_run": "0", "confirm": "99"},
        )
        assert response.status_code == 303
        assert "result=count-mismatch" in response.headers["location"]

    def test_a_write_with_the_scope_absent_is_refused_before_any_token_read(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        stub_read(monkeypatch)

        async def never(request: Any) -> Any:
            raise AssertionError("a refused write must not read a token")

        monkeypatch.setattr(pages, "_writeback_client", never)
        response = client(report=REFUSED).post(
            "/playlist/7/writeback/run",
            data={"op": "delete_playlist", "dry_run": "0", "confirm": "1"},
        )
        assert response.status_code == 303
        assert "result=refused" in response.headers["location"]

    def test_a_real_run_redirects_with_the_read_back_verdict(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        stub_read(monkeypatch)
        client_ = RecordingClient(
            back=wb_verify.ReadBackView(playlist_id="sp-7", present=False)
        )

        async def fake_client(request: Any) -> Any:
            return client_

        monkeypatch.setattr(pages, "_writeback_client", fake_client)
        response = client().post(
            "/playlist/7/writeback/run",
            data={"op": "delete_playlist", "dry_run": "0", "confirm": "1"},
        )
        assert response.status_code == 303
        assert "result=ok" in response.headers["location"]
        assert "applied=1" in response.headers["location"]
        assert client_.calls[-1] == ("read_back", "sp-7")

    def test_a_real_run_the_re_read_does_not_confirm_says_unconfirmed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        stub_read(monkeypatch)
        client_ = RecordingClient(
            back=wb_verify.ReadBackView(
                playlist_id="sp-7", present=True, name="Scratch"
            )
        )

        async def fake_client(request: Any) -> Any:
            return client_

        monkeypatch.setattr(pages, "_writeback_client", fake_client)
        response = client().post(
            "/playlist/7/writeback/run",
            data={"op": "delete_playlist", "dry_run": "0", "confirm": "1"},
        )
        assert "result=unconfirmed" in response.headers["location"]
        # Nothing was applied, and the redirect says so rather than omitting it.
        assert "applied=0" in response.headers["location"]

    def test_the_result_note_is_a_code_of_this_module_s_own(self) -> None:
        """Nothing user-supplied can reach the redirect's Location header."""
        assert set(pages._WRITEBACK_RESULTS) >= {
            "dry_run",
            "ok",
            "unconfirmed",
            "refused",
            "no-client",
            "error",
            "count-mismatch",
        }
        for code in pages._WRITEBACK_RESULTS:
            assert code.islower()

    def test_the_page_makes_no_api_surface_and_therefore_no_client_drift(self) -> None:
        from spotify_ai.api.main import create_app

        document = create_app().openapi()
        assert not [path for path in document["paths"] if "writeback" in path], (
            "the write-back is a page surface; it must not enter the OpenAPI document"
        )

    def test_the_template_never_calls_spotify_and_has_no_data_surface(self) -> None:
        """The page is a form-and-link surface: no fetch, no registered surface."""
        from pathlib import Path

        source = (
            Path(pages.__file__).parent / "templates" / "writeback.html"
        ).read_text()
        assert "api.spotify.com" not in source
        assert "fetch(" not in source
        assert "hx-" not in source
        assert "data-surface" not in source


# ---------------------------------------------------------------------------
# The cut, and what must never be read from it
# ---------------------------------------------------------------------------


class TestARemovalBiggerThanTheScreenSample:
    """``order`` is the page's sample; the *plan* is what gets sent and confirmed.

    GitLab Duo found both halves reading the cut in wave 23's review: a removal of
    more than :data:`wb_ops.ORDER_SAMPLE_LIMIT` positions sent only that cut and
    then reported success against the same cut, which is the opposite of the
    item's own clause that a read-back cannot confirm a write that did not happen.
    Both halves are pinned here, and both failed before the fix.
    """

    @staticmethod
    def _rows() -> tuple[Any, ...]:
        """120 rows whose uris pair up, so the dedupe rule removes 60 positions."""
        return tuple(
            row(i, f"spotify:track:{(i + 1) // 2}", f"T{i}", "A") for i in range(1, 121)
        )

    def _planned(self) -> Any:
        planned = plan(wb_ops.OP_REMOVE, rows=self._rows())
        assert planned.count == 60
        assert planned.count > wb_ops.ORDER_SAMPLE_LIMIT
        assert planned.sample_truncated is True
        assert len(planned.removal_rows) == planned.count
        return planned

    def test_the_batch_sends_every_position_not_the_first_cut(self) -> None:
        planned = self._planned()
        sent = [
            position
            for batch in wb_engine.remove_batches(planned)
            for _, positions in batch
            for position in positions
        ]
        assert sorted(sent) == sorted(planned.positions)
        assert max(sent) > wb_ops.ORDER_SAMPLE_LIMIT

    def test_a_position_past_the_cut_still_in_place_is_not_a_confirmation(self) -> None:
        planned = self._planned()
        # The cut was removed and the re-read shows it gone — but the last position
        # was never sent, so its row is still there.
        uris = [f"spotify:track:{(i + 1) // 2}" for i in range(1, 121)]
        for removed in planned.order:
            uris[removed.position - 1] = "spotify:track:gone"
        last = planned.removal_rows[-1]
        uris[last.position - 1] = last.uri
        back = wb_verify.verify_remove(planned, view(uris=tuple(uris)))
        assert back.ok is False
        assert "still hold" in back.detail

    def test_a_sample_without_the_plan_cannot_confirm_anything(self) -> None:
        from dataclasses import replace

        planned = self._planned()
        sample_only = replace(planned, removal_rows=())
        clean = tuple("spotify:track:gone" for _ in range(120))
        back = wb_verify.verify_remove(sample_only, view(uris=clean))
        assert back.ok is False
        assert "cannot" in back.detail
