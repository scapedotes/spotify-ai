"""Tests for the audio-feature gap filler (roadmap C-15 / KI-018).

These pin the properties C-15 is accepted on, without a database and without the
Spotify API (and therefore without loading any ONNX weights on import):

* the gap query counts the played catalogue and its gap from the database;
* the work list is scoped to played tracks missing features and excludes the
  already-enriched ones;
* idempotence — a second run requests nothing and writes nothing for tracks that
  already have features;
* a failing fetch is *skipped and reported*, never fatal and never replaced with
  fabricated values: an endpoint-wide refusal (403), a transport error, a track
  the API reports as unavailable, and a malformed URI are each accounted for.
"""

import asyncio
import json

import pytest

from spotify_ai.enrichment.audio_feature_backfill import (
    REASON_ENDPOINT_RESTRICTED,
    REASON_FETCH_ERROR,
    REASON_NO_SPOTIFY_URI,
    REASON_UNAVAILABLE,
    AudioFeatureEndpointRestricted,
    AudioFeatureGapJob,
    _clean_track_id,
    _chunks,
    _vector_literal,
)

# ---------------------------------------------------------------------------
# Deterministic fakes
# ---------------------------------------------------------------------------


def _features(seed: int) -> dict:
    """A deterministic feature dict with all 12 keys the table needs."""
    return {
        "danceability": (seed % 10) / 10.0,
        "energy": (seed % 7) / 7.0,
        "loudness": -5.0 - seed,
        "speechiness": 0.03,
        "acousticness": 0.2,
        "instrumentalness": 0.0,
        "liveness": 0.1,
        "valence": 0.6,
        "tempo": 100.0 + seed,
        "key": seed % 12,
        "mode": seed % 2,
        "time_signature": 4,
    }


class FakeFetcher:
    """A fetcher that never touches the network."""

    def __init__(
        self,
        *,
        none_for: tuple[str, ...] = (),
        restrict_on_call: int | None = None,
        fail_on_call: int | None = None,
    ) -> None:
        self.none_for = none_for
        self.restrict_on_call = restrict_on_call
        self.fail_on_call = fail_on_call
        self.calls = 0
        self.requested: list[str] = []

    async def fetch(self, track_ids: list[str]) -> dict:
        self.calls += 1
        self.requested.extend(track_ids)
        if self.restrict_on_call is not None and self.calls == self.restrict_on_call:
            raise AudioFeatureEndpointRestricted("simulated 403")
        if self.fail_on_call is not None and self.calls == self.fail_on_call:
            raise RuntimeError("simulated transport error")
        return {
            tid: None if tid in self.none_for else _features(len(tid))
            for tid in track_ids
        }


class _Row:
    def __init__(self, data: dict) -> None:
        self._data = dict(data)

    def _asdict(self) -> dict:
        return dict(self._data)

    @property
    def _mapping(self) -> dict:
        return dict(self._data)


class _Result:
    def __init__(self, rows=None, mapping_row=None, rowcount: int = 0) -> None:
        self._rows = list(rows or [])
        self._mapping_row = mapping_row
        self.rowcount = rowcount

    def fetchall(self) -> list:
        return list(self._rows)

    def mappings(self) -> "_Result":
        return self

    def one(self) -> dict:
        assert self._mapping_row is not None, "no mapping row staged"
        return dict(self._mapping_row)


class FakeStore:
    """An in-memory ``listening_history`` + ``tracks`` + ``track_features`` trio.

    Writes are staged and only become visible on ``commit``, so a simulated
    crash rolls the in-flight batch back exactly as Postgres would.
    """

    def __init__(self, tracks: list[dict] | None = None) -> None:
        self.tracks: dict[int, dict] = {}
        for track in tracks or []:
            self.tracks[int(track["id"])] = {
                "id": int(track["id"]),
                "track_name": track.get("track_name", f"Track {track['id']}"),
                "artist_name": track.get("artist_name", "Artist"),
                "spotify_uri": track.get(
                    "spotify_uri", f"spotify:track:{track['id']:022d}"
                ),
                "play_count": int(track.get("play_count", 1)),
            }
        self.features: set[int] = set()
        self.staged: set[int] = set()
        self.commits = 0

    def gap(self) -> dict:
        played = {tid for tid, t in self.tracks.items() if t["play_count"] >= 1}
        covered = played & self.features
        plays_missing = sum(
            t["play_count"] for tid, t in self.tracks.items() if tid in played - covered
        )
        total_plays = sum(t["play_count"] for t in self.tracks.values())
        return {
            "played_total": len(played),
            "played_with_features": len(covered),
            "played_missing": len(played - covered),
            "plays_missing": plays_missing,
            "total_plays": total_plays,
        }

    def pending(self, limit: int, min_plays: int) -> list[dict]:
        rows = [
            t
            for t in self.tracks.values()
            if t["play_count"] >= min_plays and t["id"] not in self.features
        ]
        rows.sort(key=lambda t: (-t["play_count"], t["id"]))
        return [dict(t) for t in rows[:limit]]

    def stage(self, track_id: int) -> int:
        if track_id in self.features or track_id in self.staged:
            return 0
        self.staged.add(track_id)
        return 1

    def commit(self) -> None:
        self.commits += 1
        self.features.update(self.staged)
        self.staged.clear()


class FakeSession:
    """Dispatches the three statements the job issues onto a :class:`FakeStore`."""

    def __init__(self, store: FakeStore) -> None:
        self.store = store
        self.commits = 0

    async def execute(self, stmt, params=None) -> _Result:
        sql = str(stmt)
        bound: dict = {}
        try:
            bound.update(dict(stmt.compile().params))
        except Exception:  # noqa: BLE001 — a fake only needs best-effort binds
            bound = {}
        bound.update(params or {})
        if "played_with_features" in sql:
            return _Result(mapping_row=self.store.gap())
        if "INSERT INTO track_features" in sql:
            return _Result(rowcount=self.store.stage(int(bound["track_id"])))
        if "ORDER BY p.play_count DESC" in sql:
            return _Result(
                rows=[
                    _Row(row)
                    for row in self.store.pending(
                        int(bound["limit"]), int(bound["min_plays"])
                    )
                ]
            )
        raise AssertionError(f"unexpected statement: {sql[:120]}")

    async def commit(self) -> None:
        self.commits += 1
        self.store.commit()


def _tracks(count: int, *, start: int = 1) -> list[dict]:
    return [
        {
            "id": start + i,
            "track_name": f"Track {start + i}",
            "artist_name": "Artist",
            "spotify_uri": f"spotify:track:{start + i:022d}",
            "play_count": count - i,
        }
        for i in range(count)
    ]


def _job(store: FakeStore, fetcher=None, **kwargs) -> AudioFeatureGapJob:
    kwargs.setdefault("batch_size", 2)
    kwargs.setdefault("limit", 100)
    kwargs.setdefault("min_plays", 1)
    kwargs.setdefault("recorder", lambda _result: None)
    return AudioFeatureGapJob(fetcher=fetcher, **kwargs)


# ---------------------------------------------------------------------------
# The gap is measured, not assumed
# ---------------------------------------------------------------------------


class TestGapIsMeasured:
    def test_the_counted_numbers_are_reported_without_assumption(self) -> None:
        store = FakeStore(_tracks(5))
        store.features = {1, 2}
        stats = asyncio.run(AudioFeatureGapJob().measure_gap(FakeSession(store)))

        assert stats.played_total == 5
        assert stats.played_with_features == 2
        assert stats.played_missing == 3
        assert stats.missing_pct_of_tracks == pytest.approx(60.0)
        assert stats.as_dict()["played_with_features"] == 2

    def test_an_empty_history_is_zero_not_a_division_error(self) -> None:
        stats = asyncio.run(
            AudioFeatureGapJob().measure_gap(FakeSession(FakeStore([])))
        )
        assert stats.played_total == 0
        assert stats.missing_pct_of_tracks == 0.0
        assert stats.missing_pct_of_plays == 0.0


# ---------------------------------------------------------------------------
# The work list
# ---------------------------------------------------------------------------


class TestWorkList:
    def test_the_work_list_is_scoped_to_played_tracks_missing_features(self) -> None:
        store = FakeStore(_tracks(5))
        store.features = {2}
        session = FakeSession(store)
        job = _job(store)

        pending = asyncio.run(job._fetch_pending(session, limit=100))

        assert {row["id"] for row in pending} == {1, 3, 4, 5}
        assert pending[0]["id"] == 1  # most-played first

    def test_the_work_list_respects_min_plays(self) -> None:
        store = FakeStore(_tracks(5))  # play counts 5,4,3,2,1
        session = FakeSession(store)
        job = _job(store, min_plays=3)

        pending = asyncio.run(job._fetch_pending(session, limit=100))

        assert {row["id"] for row in pending} == {1, 2, 3}


# ---------------------------------------------------------------------------
# Idempotence
# ---------------------------------------------------------------------------


class TestIdempotence:
    def test_a_rerun_requests_and_writes_nothing_for_enriched_tracks(self) -> None:
        store = FakeStore(_tracks(5))
        session = FakeSession(store)
        fetcher = FakeFetcher()
        job = _job(store, fetcher)

        first = asyncio.run(job.run(session))
        requested_after_first = list(fetcher.requested)
        second = asyncio.run(job.run(session))

        assert first["items_created"] == 5
        assert first["candidates"] == 5
        # Second run: nothing to do, nothing requested, nothing written.
        assert second["candidates"] == 0
        assert second["items_created"] == 0
        assert second["batches"] == 0
        assert fetcher.requested == requested_after_first
        assert second["gap_before"] == second["gap_after"]
        assert len(store.features) == 5

    def test_the_work_list_excludes_tracks_that_already_have_features(self) -> None:
        store = FakeStore(_tracks(5))
        store.features = {3}
        session = FakeSession(store)
        job = _job(store, FakeFetcher())

        result = asyncio.run(job.run(session))

        assert result["candidates"] == 4
        assert result["items_created"] == 4
        assert 3 in store.features


# ---------------------------------------------------------------------------
# A failing fetch is skipped and reported, never fatal
# ---------------------------------------------------------------------------


class TestFailingFetchIsSkippedAndReported:
    def test_an_endpoint_wide_refusal_skips_the_batch_and_is_reported(self) -> None:
        store = FakeStore(_tracks(4))
        session = FakeSession(store)
        job = _job(store, FakeFetcher(restrict_on_call=1))

        result = asyncio.run(job.run(session))

        assert result["status"] == "partial"
        assert result["items_created"] == 2  # batch 2 landed
        assert result["by_reason"][REASON_ENDPOINT_RESTRICTED] == 2
        assert len(store.features) == 2

    def test_a_transport_error_skips_the_batch_and_is_reported(self) -> None:
        store = FakeStore(_tracks(4))
        session = FakeSession(store)
        job = _job(store, FakeFetcher(fail_on_call=1))

        result = asyncio.run(job.run(session))

        assert result["status"] == "partial"
        assert result["by_reason"][REASON_FETCH_ERROR] == 2
        assert len(store.features) == 2

    def test_an_unavailable_track_is_skipped_rather_than_written(self) -> None:
        store = FakeStore(_tracks(2))
        session = FakeSession(store)
        missing_uri = store.tracks[1]["spotify_uri"]
        fetcher = FakeFetcher(none_for=(_clean_track_id(missing_uri),))
        job = _job(store, fetcher)

        result = asyncio.run(job.run(session))

        assert result["status"] == "partial"
        assert result["by_reason"][REASON_UNAVAILABLE] == 1
        assert len(store.features) == 1

    def test_a_malformed_uri_is_never_fetched_and_is_reported(self) -> None:
        tracks = _tracks(2)
        tracks[0]["spotify_uri"] = "spotify:local:Artist:Album:Track:180"
        store = FakeStore(tracks)
        session = FakeSession(store)
        fetcher = FakeFetcher()
        job = _job(store, fetcher)

        result = asyncio.run(job.run(session))

        assert result["by_reason"][REASON_NO_SPOTIFY_URI] == 1
        assert result["items_created"] == 1
        assert len(fetcher.requested) == 1

    def test_a_failing_fetch_never_raises_out_of_run(self) -> None:
        store = FakeStore(_tracks(6))
        session = FakeSession(store)
        job = _job(store, FakeFetcher(restrict_on_call=1))

        # Would raise if the refusal were fatal.
        result = asyncio.run(job.run(session))
        assert result["errors"] >= 1


# ---------------------------------------------------------------------------
# Accounting
# ---------------------------------------------------------------------------


class TestAccounting:
    def test_the_run_result_is_recorded_with_the_reason_breakdown(self) -> None:
        recorded: list[dict] = []
        store = FakeStore(_tracks(3))
        session = FakeSession(store)
        job = _job(store, FakeFetcher(), recorder=recorded.append)

        asyncio.run(job.run(session))

        assert len(recorded) == 1
        assert recorded[0]["items_processed"] == 3
        assert recorded[0]["items_created"] == 3
        assert recorded[0]["gap_before"]["played_missing"] == 3
        assert recorded[0]["gap_after"]["played_missing"] == 0

    def test_track_features_are_committed_once_per_batch(self) -> None:
        store = FakeStore(_tracks(5))
        session = FakeSession(store)
        job = _job(store, FakeFetcher(), batch_size=2)

        asyncio.run(job.run(session))

        assert session.commits == 3  # batches of 2, 2, 1


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


class TestHelpers:
    def test_clean_track_id_accepts_only_canonical_track_uris(self) -> None:
        assert _clean_track_id("spotify:track:4uLU6hMCjMI75M1A2tKUQC") == (
            "4uLU6hMCjMI75M1A2tKUQC"
        )
        assert _clean_track_id("spotify:local:A:B:C:180") is None
        assert _clean_track_id("spotify:episode:abc") is None
        assert _clean_track_id(None) is None

    def test_chunks_are_bounded_and_cover_every_item(self) -> None:
        items = [{"id": i} for i in range(5)]
        chunks = list(_chunks(items, 2))
        assert [len(c) for c in chunks] == [2, 2, 1]
        assert [item["id"] for c in chunks for item in c] == [0, 1, 2, 3, 4]

    def test_the_vector_literal_is_a_pgvector_text_literal(self) -> None:
        literal = _vector_literal([0.0, 0.5, 1.0])
        assert literal.startswith("[") and literal.endswith("]")
        assert json.loads(literal) == [0.0, 0.5, 1.0]
