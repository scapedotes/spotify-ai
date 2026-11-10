"""G-2's acceptance, clause by clause (roadmap **G-2**).

Roadmap row G-2: *"A weekly job detects a new rotation, appends the new items to the
archive playlist, and is idempotent (re-running adds nothing); the archive reports
how many rotations it has captured."*

* **detects a new rotation** — :class:`TestTheRotationFingerprint` and
  :class:`TestThePlan`: the fingerprint is the ordered contents, and a rotation is a
  fingerprint that moved, not a week that passed;
* **appends the new items** — :class:`TestTheJob`: exactly the items the archive
  does not already hold, in source order, through the write-back;
* **idempotent** — :class:`TestTheJob.test_a_second_run_appends_nothing_and_sends_nothing`
  and :meth:`TestNewItems.test_a_track_that_rotates_back_is_not_archived_twice`, the
  two independent reasons it holds;
* **reports how many rotations it has captured** —
  :class:`TestTheRotationCount`: a counter of *distinct* contents, not of runs.

Everything here is offline: the job talks to an :class:`ArchivePort`, so the fake
below is the whole outside world.  The live port (real Spotify, real write-back) is
exercised by the CLI against the owner's account, and nothing in this file claims
otherwise.
"""

import asyncio
from typing import Any


from spotify_ai.jobs.archive_automations import (
    FAILURE_MARKER,
    FINGERPRINT_MEMORY,
    STATUS_ERROR,
    STATUS_SUCCESS,
    ArchiveAutomationJob,
    ArchiveRef,
    AppendResult,
    Capture,
    SourceRead,
    fingerprint,
    new_uris,
    plan_captures,
    rotations_captured,
)

DW = SourceRead(
    key="discover-weekly",
    label="Discover Weekly",
    spotify_id="sp-dw",
    uris=("spotify:track:a", "spotify:track:b", "spotify:track:c"),
)
RR = SourceRead(
    key="release-radar",
    label="Release Radar",
    spotify_id="sp-rr",
    uris=("spotify:track:x", "spotify:track:y"),
)


def archive(**kwargs: Any) -> ArchiveRef:
    """An archive that exists, with the defaults a test usually wants."""
    base: dict[str, Any] = {
        "name": "Discover Weekly Archive",
        "spotify_id": "sp-dw-archive",
        "local_id": 41,
        "uris": (),
    }
    base.update(kwargs)
    return ArchiveRef(**base)


# ---------------------------------------------------------------------------
# What a rotation is
# ---------------------------------------------------------------------------


class TestTheRotationFingerprint:
    """The fingerprint is the ordered contents — that is what Spotify rotates."""

    def test_the_same_contents_read_the_same(self) -> None:
        assert fingerprint(DW.uris) == fingerprint(DW.uris)

    def test_a_reorder_is_a_rotation(self) -> None:
        # Spotify did change the playlist; a set-only fingerprint would call this
        # unchanged and the run would archive nothing.
        assert fingerprint(("a", "b")) != fingerprint(("b", "a"))

    def test_a_new_track_changes_it(self) -> None:
        assert fingerprint(DW.uris) != fingerprint((*DW.uris, "spotify:track:d"))

    def test_an_empty_source_has_its_own_fingerprint(self) -> None:
        # Daylist between states, or a source Spotify has emptied: a real state with
        # a real identity, not "no fingerprint".
        assert fingerprint(()) == fingerprint(())
        assert fingerprint(()) != fingerprint(DW.uris)


class TestNewItems:
    """What "the new items" means, including the rotation-back case."""

    def test_only_what_the_archive_does_not_hold(self) -> None:
        assert new_uris(("a", "b", "c"), ("b",)) == ("a", "c")

    def test_source_order_is_kept(self) -> None:
        assert new_uris(("c", "a", "b"), ()) == ("c", "a", "b")

    def test_a_track_that_rotates_back_is_not_archived_twice(self) -> None:
        # The fingerprint moved (so it *is* a rotation) but the items are old news:
        # this is the half of idempotency that a fingerprint cannot provide.
        rotated = ("b", "c", "a")
        archived = ("a", "b", "c")
        assert fingerprint(rotated) != fingerprint(archived)
        assert new_uris(rotated, archived) == ()

    def test_a_duplicated_source_entry_contributes_once(self) -> None:
        assert new_uris(("a", "a", "b"), ()) == ("a", "b")

    def test_an_empty_source_has_nothing_new(self) -> None:
        assert new_uris((), ("a",)) == ()


# ---------------------------------------------------------------------------
# What one run plans
# ---------------------------------------------------------------------------


class TestThePlan:
    """Planning decides what is *work* and what is a no-op, separately from rotation."""

    def test_a_source_whose_items_are_all_archived_is_no_work(self) -> None:
        planned = plan_captures(
            [DW],
            {"discover-weekly": archive(uris=DW.uris)},
            {"sources": {"discover-weekly": {"fingerprint": fingerprint(DW.uris)}}},
        )
        assert planned == []

    def test_a_rotated_source_with_new_items_is_planned(self) -> None:
        planned = plan_captures(
            [DW],
            {"discover-weekly": archive(uris=("spotify:track:a",))},
            {"sources": {"discover-weekly": {"fingerprint": "old"}}},
        )
        assert len(planned) == 1
        assert planned[0].rotation is True
        assert planned[0].new_uris == ("spotify:track:b", "spotify:track:c")

    def test_new_items_without_a_rotation_are_still_planned(self) -> None:
        # The archive was emptied (or the app is catching up): there is work to do,
        # and calling it a rotation would inflate the count the roadmap asks for.
        planned = plan_captures(
            [DW],
            {"discover-weekly": archive(uris=("spotify:track:a",))},
            {"sources": {"discover-weekly": {"fingerprint": fingerprint(DW.uris)}}},
        )
        assert len(planned) == 1
        assert planned[0].rotation is False

    def test_a_source_seen_for_the_first_time_is_a_rotation(self) -> None:
        planned = plan_captures([DW], {}, {})
        assert len(planned) == 1
        assert planned[0].rotation is True
        assert planned[0].archive_name == "Discover Weekly Archive"

    def test_an_existing_archive_is_planned_against_rather_than_replaced(self) -> None:
        planned = plan_captures(
            [DW], {"discover-weekly": archive(uris=())}, {"sources": {}}
        )
        assert planned[0].archive_name == "Discover Weekly Archive"
        assert planned[0].new_uris == DW.uris

    def test_a_source_spotify_has_emptied_plans_no_write(self) -> None:
        empty = SourceRead(key="daylist", label="Daylist", spotify_id="sp-dl", uris=())
        planned = plan_captures(
            [empty], {"daylist": archive(name="Daylist Archive", uris=("a",))}, {}
        )
        assert planned == []


# ---------------------------------------------------------------------------
# The job
# ---------------------------------------------------------------------------


class _FakePort:
    """The whole outside world: sources, archives, appends and the run ledger."""

    def __init__(
        self,
        *,
        sources: list[SourceRead] | None = None,
        archives: dict[str, ArchiveRef] | None = None,
        previous: dict[str, Any] | None = None,
        append_result: AppendResult | None = None,
        fail_append_for: str | None = None,
        fail_reads: bool = False,
    ) -> None:
        self._sources = sources if sources is not None else [DW, RR]
        self._archives = archives or {}
        self._previous = previous or {}
        self._append_result = append_result or AppendResult(
            applied=1, status=STATUS_SUCCESS
        )
        self._fail_append_for = fail_append_for
        self._fail_reads = fail_reads
        self.appends: list[tuple[str, tuple[str, ...]]] = []
        self.created: list[str] = []
        self.recorded: list[dict[str, Any]] = []

    async def sources(self) -> list[SourceRead]:
        if self._fail_reads:
            raise RuntimeError("spotify said 503")
        return self._sources

    async def archives(self) -> dict[str, ArchiveRef]:
        return self._archives

    async def ensure_archive(self, capture: Capture) -> ArchiveRef:
        existing = self._archives.get(capture.key)
        if existing is not None:
            return existing
        made = ArchiveRef(
            name=capture.archive_name,
            spotify_id=f"sp-{capture.key}-archive",
            local_id=100,
            created=True,
        )
        self.created.append(capture.key)
        self._archives[capture.key] = made
        return made

    async def append(self, archive: ArchiveRef, uris: Any) -> AppendResult:
        if self._fail_append_for and archive.name.startswith(self._fail_append_for):
            raise RuntimeError("the write-back refused: scope not granted")
        self.appends.append((archive.name, tuple(uris)))
        applied = len(uris)
        return AppendResult(applied=applied, status=self._append_result.status)

    async def previous(self) -> dict[str, Any]:
        return dict(self._previous)

    async def record(
        self, *, status: Any, captures: Any, details: Any, error: Any = None
    ) -> None:
        self.recorded.append(
            {
                "status": status,
                "captures": [c.key for c in captures],
                "details": details,
                "error": error,
            }
        )

    def now(self) -> str:
        return "2026-09-30T05:00:00+00:00"


class TestTheJob:
    """The acceptance's three clauses, end to end against the fake world."""

    def test_a_rotation_appends_exactly_the_new_items(self) -> None:
        port = _FakePort(
            sources=[DW],
            archives={"discover-weekly": archive(uris=("spotify:track:a",))},
        )
        report = asyncio.run(ArchiveAutomationJob(port).run())

        assert report.ok
        assert [call[0] for call in port.appends] == ["Discover Weekly Archive"]
        assert port.appends[0][1] == ("spotify:track:b", "spotify:track:c")
        assert report.archive_items == 2

    def test_a_second_run_appends_nothing_and_sends_nothing(self) -> None:
        """The idempotency clause, from the outside: the second run is silent."""
        port = _FakePort(
            sources=[DW],
            archives={"discover-weekly": archive(uris=("spotify:track:a",))},
        )
        first = asyncio.run(ArchiveAutomationJob(port).run())
        assert first.archive_items == 2

        # The archive now holds what the first run appended, as the real one would.
        port._archives["discover-weekly"] = archive(uris=DW.uris)
        port._previous = port.recorded[-1]["details"]
        port.appends.clear()

        second = asyncio.run(ArchiveAutomationJob(port).run())
        assert second.archive_items == 0
        assert port.appends == [], "a re-run sent a write it had nothing to send"
        assert second.captured == []

    def test_the_missing_archive_is_created_once_and_reported(self) -> None:
        port = _FakePort(archives={})
        report = asyncio.run(ArchiveAutomationJob(port).run())

        assert port.created == ["discover-weekly", "release-radar"]
        assert all(entry["created"] for entry in report.captured)
        assert report.archive_items == len(DW.uris) + len(RR.uris)

    def test_one_source_failing_does_not_stop_the_others(self) -> None:
        port = _FakePort(
            archives={"discover-weekly": archive(uris=())},
            fail_append_for="Discover Weekly",
        )
        report = asyncio.run(ArchiveAutomationJob(port).run())

        assert report.status == STATUS_ERROR
        assert any(entry["status"] == STATUS_ERROR for entry in report.captured)
        # Release Radar still landed.
        assert any(name == "Release Radar Archive" for name, _ in port.appends)
        assert report.archive_items == len(RR.uris)

    def test_a_read_failure_is_recorded_and_reported(self) -> None:
        port = _FakePort(fail_reads=True)
        report = asyncio.run(ArchiveAutomationJob(port).run())

        assert report.status == STATUS_ERROR
        assert "503" in (report.error or "")
        assert FAILURE_MARKER in "\n".join(report.lines())
        assert port.recorded and port.recorded[-1]["status"] == STATUS_ERROR

    def test_a_dry_run_reads_and_plans_but_writes_nothing(self) -> None:
        port = _FakePort(
            archives={"discover-weekly": archive(uris=("spotify:track:a",))}
        )
        report = asyncio.run(ArchiveAutomationJob(port, dry_run=True).run())

        assert report.archive_items == 0
        assert port.appends == []
        assert port.created == []
        assert port.recorded == [], "a dry run must not write to the run ledger"
        # ...and it still says what a real run would do.
        assert [entry["applied"] for entry in report.captured] == [0, 0]
        assert len(report.captured) == 2

    def test_a_successful_run_is_recorded_with_its_details(self) -> None:
        port = _FakePort(archives={"discover-weekly": archive(uris=())})
        asyncio.run(ArchiveAutomationJob(port).run())

        assert len(port.recorded) == 1
        assert port.recorded[0]["status"] == STATUS_SUCCESS
        assert port.recorded[0]["details"]["sources"], "no fingerprints were remembered"
        assert port.recorded[0]["error"] is None

    def test_the_report_says_which_sources_rotated(self) -> None:
        port = _FakePort(
            archives={
                "discover-weekly": archive(uris=("spotify:track:a",)),
                "release-radar": archive(
                    name="Release Radar Archive", spotify_id="sp-rr-archive"
                ),
            },
            previous={
                "sources": {
                    # Discover Weekly moved; Release Radar did not.
                    "discover-weekly": {"fingerprint": "before"},
                    "release-radar": {"fingerprint": fingerprint(RR.uris)},
                }
            },
        )
        report = asyncio.run(ArchiveAutomationJob(port).run())
        by_key = {entry["key"]: entry for entry in report.captured}
        assert by_key["discover-weekly"]["rotation"] is True
        assert by_key["release-radar"]["rotation"] is False
        text = "\n".join(report.lines())
        assert "Discover Weekly: rotated" in text
        assert "Release Radar: unchanged" in text


# ---------------------------------------------------------------------------
# The number the roadmap asks for
# ---------------------------------------------------------------------------


class TestTheRotationCount:
    """``rotations_captured`` counts distinct contents, not runs."""

    def test_it_reads_the_count_out_of_the_run_details(self) -> None:
        details = {"sources": {"discover-weekly": {"captured": 3}}}
        assert rotations_captured(details) == {"discover-weekly": 3}

    def test_an_empty_ledger_counts_nothing(self) -> None:
        assert rotations_captured({}) == {}

    def test_it_survives_a_malformed_entry(self) -> None:
        assert rotations_captured({"sources": {"x": "not a dict"}}) == {}

    def test_two_runs_of_the_same_rotation_count_once(self) -> None:
        """The point of the counter: a same-content re-run is not a second rotation."""
        port = _FakePort(
            archives={"discover-weekly": archive(uris=("spotify:track:a",))}
        )
        asyncio.run(ArchiveAutomationJob(port).run())
        details = port.recorded[-1]["details"]
        assert rotations_captured(details)["discover-weekly"] == 1

        # The archive now holds everything, so a second run plans nothing at all...
        port._archives["discover-weekly"] = archive(uris=DW.uris)
        port._previous = details
        asyncio.run(ArchiveAutomationJob(port).run())
        # ...and the counter it reported is unchanged: same contents, same rotation.
        assert rotations_captured(port.recorded[-1]["details"])["discover-weekly"] == 1

    def test_a_new_rotation_counts_again(self) -> None:
        port = _FakePort(
            archives={"discover-weekly": archive(uris=("spotify:track:a",))}
        )
        asyncio.run(ArchiveAutomationJob(port).run())
        port._previous = port.recorded[-1]["details"]
        port._archives["discover-weekly"] = archive(uris=DW.uris)
        port._sources = [
            SourceRead(
                key="discover-weekly",
                label="Discover Weekly",
                spotify_id="sp-dw",
                uris=("spotify:track:z",),
            )
        ]
        asyncio.run(ArchiveAutomationJob(port).run())
        assert rotations_captured(port.recorded[-1]["details"])["discover-weekly"] == 2

    def test_the_fingerprint_memory_is_bounded(self) -> None:
        port = _FakePort(archives={})
        for index in range(FINGERPRINT_MEMORY + 3):
            port._archives["discover-weekly"] = archive(uris=())
            port._sources = [
                SourceRead(
                    key="discover-weekly",
                    label="Discover Weekly",
                    spotify_id="sp-dw",
                    uris=(f"spotify:track:{index}",),
                )
            ]
            port._previous = port.recorded[-1]["details"] if port.recorded else {}
            asyncio.run(ArchiveAutomationJob(port).run())
        remembered = port.recorded[-1]["details"]["sources"]["discover-weekly"]
        assert len(remembered["fingerprints"]) == FINGERPRINT_MEMORY
        assert remembered["captured"] == FINGERPRINT_MEMORY + 3


# ---------------------------------------------------------------------------
# The sources themselves
# ---------------------------------------------------------------------------


class TestTheSourceSpecs:
    """Recognising the three automations by name, including the rolling one."""

    def test_the_exact_names_match(self) -> None:
        from spotify_ai.jobs.archive_automations import SOURCE_SPECS

        discover = next(s for s in SOURCE_SPECS if s.key == "discover-weekly")
        assert discover.matches("Discover Weekly")
        assert discover.matches("discover weekly")
        assert not discover.matches("Discover Weekly 2026")

    def test_daylist_matches_its_rolling_name(self) -> None:
        from spotify_ai.jobs.archive_automations import SOURCE_SPECS

        daylist = next(s for s in SOURCE_SPECS if s.key == "daylist")
        assert daylist.matches("Daylist · late night indie Thursday morning")
        assert daylist.matches("Daylist")
        assert not daylist.matches("Daily Mix 1")

    def test_every_source_has_its_own_archive_name(self) -> None:
        from spotify_ai.jobs.archive_automations import SOURCE_SPECS

        names = [spec.archive_name for spec in SOURCE_SPECS]
        assert len(set(names)) == len(names)
        assert "Discover Weekly Archive" in names

    def test_a_missing_candidate_never_matches(self) -> None:
        from spotify_ai.jobs.archive_automations import SOURCE_SPECS

        assert not any(spec.matches("") for spec in SOURCE_SPECS)
