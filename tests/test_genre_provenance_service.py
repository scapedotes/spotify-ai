"""The second genre source's cache, its provenance rows and the KI-011 queue (F-13).

These tests run against the live database (the suite has no transactional
fixture), so every one of them works on its own synthetic cohort of artists —
created with a unique marker and deleted again in teardown, including the cache
rows the service writes.  No real artist is touched and the network is never
called: the source is a stub that answers from a dict.
"""

import itertools
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import insert, select, text, update
from sqlalchemy.orm import Session

from spotify_ai.config.settings import Settings
from spotify_ai.db.models import (
    Artist,
    ArtistGenreSource,
    ListeningHistory,
    SyncState,
    Track,
)
from spotify_ai.db.session import sync_engine
from spotify_ai.enrichment.genre_sources import BaseGenreSource, GenreSourceError
from spotify_ai.services.genre_provenance_service import (
    SECONDARY_SOURCE_KEY,
    SPOTIFY_SOURCE,
    GenreProvenanceService,
)
from spotify_ai.services.ingest_service import SpotifyIngestService

MARKER = "f13-probe"
STUB = "stubgenre"
PLAYS = 6


class StubSource(BaseGenreSource):
    """A second source that answers from a dict — offline and deterministic."""

    name = STUB
    min_interval_seconds = 1.0
    requires_key = False
    terms = "test double"

    def __init__(
        self,
        answers: dict[str, tuple[str, ...]] | None = None,
        sleeper: Any = None,
        fail_for: set[str] | None = None,
    ) -> None:
        super().__init__(settings=Settings(), sleeper=sleeper)
        self.answers = answers or {}
        self.calls: list[str] = []
        self.at: list[float] = []
        self.fail_for = fail_for or set()

    def _fetch(self, artist_name: str) -> tuple[tuple[str, ...], dict[str, Any]]:
        self.calls.append(artist_name)
        self.at.append(time.monotonic())
        if artist_name in self.fail_for:
            raise GenreSourceError("stub failure")
        return tuple(self.answers.get(artist_name, ())), {}


class HandClock:
    """A monotonic clock the test drives by hand."""

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def cohort() -> Any:
    """Four synthetic played artists: three genreless, one Spotify answered.

    ``cohort["make_artist"]`` adds another one mid-test (used to model the
    duplicate artist rows the imports create); everything carrying the marker is
    removed in teardown.
    """
    tag = uuid.uuid4().hex[:8]
    names = [f"{MARKER} {tag} one", f"{MARKER} {tag} two", f"{MARKER} {tag} three"]
    answered = f"{MARKER} {tag} answered"
    data_source = f"{MARKER}-{tag}"
    ids: list[int] = []
    answered_id = 0
    counter = itertools.count()

    def _add(db: Session, name: str, plays: int, genres: list[str], synced: Any) -> int:
        index = next(counter)
        artist = Artist(
            spotify_uri=f"local:artist:{MARKER}-{tag}-{index}",
            name=name,
            genres=list(genres),
            genre_synced_at=synced,
        )
        db.add(artist)
        db.flush()
        track = Track(
            spotify_uri=f"local:track:{MARKER}-{tag}-{index}",
            name=f"{name} track",
            artist_id=artist.id,
        )
        db.add(track)
        db.flush()
        rows = [
            {
                "ts": datetime(2026, 3, 1, 12, 0, tzinfo=UTC) + timedelta(minutes=play),
                "platform": "spotify",
                "ms_played": 180000,
                "track_id": track.id,
                "data_source": data_source,
            }
            for play in range(plays)
        ]
        if rows:
            db.execute(insert(ListeningHistory).values(rows))
        return artist.id

    def make_artist(
        name: str, plays: int = PLAYS, genres: list[str] | None = None
    ) -> int:
        """Create one more synthetic artist (same marker, cleaned up with the rest)."""
        with Session(sync_engine) as db:
            artist_id = _add(db, name, plays, genres or [], None)
            db.commit()
            return artist_id

    with Session(sync_engine) as db:
        for name in names:
            ids.append(_add(db, name, PLAYS, [], None))
        answered_id = _add(
            db, answered, PLAYS, ["art pop"], datetime(2026, 3, 1, tzinfo=UTC)
        )
        db.commit()

    yield {
        "tag": tag,
        "names": names,
        "ids": ids,
        "answered": answered,
        "answered_id": answered_id,
        "data_source": data_source,
        "make_artist": make_artist,
    }

    with Session(sync_engine) as db:
        db.execute(
            text(
                "DELETE FROM genre.artist_genre_source g USING artists a "
                "WHERE g.artist_id = a.id AND a.spotify_uri LIKE :pattern"
            ),
            {"pattern": f"local:artist:{MARKER}-{tag}%"},
        )
        db.execute(
            text("DELETE FROM genre.genre_source_cache WHERE artist_key LIKE :pattern"),
            {"pattern": f"%{tag}%"},
        )
        db.execute(
            text("DELETE FROM listening_history WHERE data_source = :data_source"),
            {"data_source": data_source},
        )
        db.execute(
            text("DELETE FROM tracks WHERE spotify_uri LIKE :pattern"),
            {"pattern": f"local:track:{MARKER}-{tag}%"},
        )
        db.execute(
            text("DELETE FROM artists WHERE spotify_uri LIKE :pattern"),
            {"pattern": f"local:artist:{MARKER}-{tag}%"},
        )
        db.commit()


def _service(
    db: Session,
    source: BaseGenreSource,
    sleeper: Any = None,
    **settings: Any,
) -> GenreProvenanceService:
    return GenreProvenanceService(
        db,
        source,
        settings=Settings(**settings) if settings else Settings(),
        sleeper=sleeper or (lambda seconds: None),
    )


def _cohort_queue(service: GenreProvenanceService, ids: list[int]) -> Any:
    """The pending queue, restricted to this test's synthetic artists."""
    return service.pending_statement(min_plays=5).where(Artist.id.in_(ids))


def _genres(db: Session, artist_id: int) -> list[str]:
    return list(db.get(Artist, artist_id).genres)


def _provenance(db: Session, artist_id: int) -> list[ArtistGenreSource]:
    return list(
        db.execute(
            select(ArtistGenreSource).where(ArtistGenreSource.artist_id == artist_id)
        )
        .scalars()
        .all()
    )


class TestSecondSourceRun:
    """The drain: fill the genreless, record provenance, never invent a genre."""

    def test_fills_played_genreless_artists_and_labels_every_genre(
        self, cohort: dict[str, Any]
    ) -> None:
        names = cohort["names"]
        answers = {
            names[0]: ("shoegaze", "dream pop"),
            names[1]: ("techno",),
            names[2]: (),
        }
        source = StubSource(answers)
        with Session(sync_engine) as db:
            service = _service(db, source)
            before = service.genreless_played_count(5)
            result = service.run(queue=_cohort_queue(service, cohort["ids"]))
            after = service.genreless_played_count(5)

            assert result.artists_checked == 3
            assert result.artists_filled == 2
            assert result.empties == 1
            assert result.genres_recorded == 3
            assert result.lookups == 3
            assert result.errors == 0
            assert source.calls == names, "one lookup per artist, most-played first"

            # the acceptance metric moves: two played-but-genreless artists drop out
            assert after == before - 2
            assert _genres(db, cohort["ids"][0]) == ["shoegaze", "dream pop"]
            assert _genres(db, cohort["ids"][1]) == ["techno"]
            assert _genres(db, cohort["ids"][2]) == [], (
                "an empty answer invents nothing"
            )

            labels = {
                row.genre: row.source for row in _provenance(db, cohort["ids"][0])
            }
            assert labels == {"shoegaze": STUB, "dream pop": STUB}
            assert len(_provenance(db, cohort["ids"][1])) == 1

    def test_an_empty_answer_is_cached_not_an_error(
        self, cohort: dict[str, Any]
    ) -> None:
        source = StubSource({})
        with Session(sync_engine) as db:
            service = _service(db, source)
            result = service.run(queue=_cohort_queue(service, cohort["ids"]))
            assert result.empties == 3
            assert result.errors == 0
            row = service.cache_row(cohort["names"][0].casefold())
            assert row is not None
            assert row.status == "empty"
            assert row.genres == []
            assert row.expires_at is not None

    def test_an_error_is_recorded_and_does_not_stop_the_drain(
        self, cohort: dict[str, Any]
    ) -> None:
        names = cohort["names"]
        source = StubSource(
            {names[0]: ("techno",), names[2]: ("house",)}, fail_for={names[1]}
        )
        with Session(sync_engine) as db:
            service = _service(db, source)
            result = service.run(queue=_cohort_queue(service, cohort["ids"]))
            assert result.errors == 1
            assert result.artists_filled == 2
            assert source.calls == names, (
                "the failure did not abort the rest of the queue"
            )
            assert _genres(db, cohort["ids"][1]) == [], (
                "no genre is invented for a failure"
            )

            row = service.cache_row(names[1].casefold())
            assert row is not None and row.status == "error"
            assert row.attempts == 1
            assert "stub failure" in (row.last_error or "")

            # the error row holds the artist back for the backoff window only
            again = service.run(queue=_cohort_queue(service, cohort["ids"]))
            assert again.lookups == 0
            assert source.calls == names


class TestCacheAndResumability:
    """The cache row is the cursor: an interrupted run continues, never restarts."""

    def test_a_second_run_spends_no_request(self, cohort: dict[str, Any]) -> None:
        source = StubSource({cohort["names"][0]: ("techno",)})
        with Session(sync_engine) as db:
            service = _service(db, source)
            first = service.run(queue=_cohort_queue(service, cohort["ids"]))
            assert first.lookups == 3
            second = service.run(queue=_cohort_queue(service, cohort["ids"]))
            assert second.artists_checked == 0
            assert second.lookups == 0
            assert len(source.calls) == 3

    def test_an_interrupted_run_continues_without_redoing_work(
        self, cohort: dict[str, Any]
    ) -> None:
        names = cohort["names"]
        source = StubSource({names[0]: ("techno",), names[1]: ("house",)})
        with Session(sync_engine) as db:
            service = _service(db, source)
            # a bounded pass stops after the first artist — an interruption
            bounded = service.pending_statement(min_plays=5).where(
                Artist.id == cohort["ids"][0]
            )
            assert service.run(queue=bounded).artists_filled == 1

            resumed = service.run(queue=_cohort_queue(service, cohort["ids"]))
            assert resumed.artists_checked == 2, "the finished artist is not re-queued"
            assert source.calls == names, "each artist was asked exactly once"

    def test_a_fresh_cached_answer_is_reapplied_without_a_request(
        self, cohort: dict[str, Any]
    ) -> None:
        artist_id = cohort["ids"][0]
        source = StubSource({cohort["names"][0]: ("shoegaze", "dream pop")})
        with Session(sync_engine) as db:
            service = _service(db, source)
            service.run(queue=_cohort_queue(service, [artist_id]))
            calls_after_first = len(source.calls)

            # the genre row is lost (a partial write) while the cache still holds it
            db.execute(update(Artist).where(Artist.id == artist_id).values(genres=[]))
            db.commit()

            recovered = service.run(queue=select(Artist).where(Artist.id == artist_id))
            assert recovered.cache_hits == 1
            assert recovered.lookups == 0, "the cache answered without the network"
            assert recovered.artists_filled == 1
            assert len(source.calls) == calls_after_first
            assert _genres(db, artist_id) == ["shoegaze", "dream pop"]

    def test_an_expired_answer_is_asked_again(self, cohort: dict[str, Any]) -> None:
        """The TTL, not the run, decides when a cached answer stops counting."""
        names = cohort["names"]
        source = StubSource({})  # everyone empty, so everyone stays genreless
        with Session(sync_engine) as db:
            service = _service(db, source, second_genre_cache_ttl_days=30)
            service.run(queue=_cohort_queue(service, cohort["ids"]))
            assert source.calls == names

            row = service.cache_row(names[0].casefold())
            row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
            db.commit()

            again = service.run(queue=_cohort_queue(service, cohort["ids"]))
            assert again.lookups == 1, "an expired answer is re-asked"
            assert source.calls == names + [names[0]]


class TestRateLimit:
    """Spacing is the source's ceiling, and the run reports what it waited."""

    def test_calls_are_spaced_by_the_sources_ceiling(
        self, cohort: dict[str, Any]
    ) -> None:
        """A hand-driven clock: the arithmetic, exactly, with no wall clock."""
        slept: list[float] = []
        clock = HandClock()

        def sleeper(seconds: float) -> None:
            slept.append(seconds)
            clock.now += seconds

        source = StubSource({cohort["names"][0]: ("techno",)})
        with Session(sync_engine) as db:
            # the setting asks for *less* than MusicBrainz's one-second ceiling
            service = GenreProvenanceService(
                db,
                source,
                settings=Settings(second_genre_min_interval_seconds=0.25),
                sleeper=sleeper,
                clock=clock,
            )
            result = service.run(queue=_cohort_queue(service, cohort["ids"]))

        assert result.lookups == 3
        assert slept == [1.0, 1.0], "the source's ceiling wins over the setting"
        assert result.waited_seconds == pytest.approx(2.0)

    def test_the_setting_can_widen_the_spacing(self, cohort: dict[str, Any]) -> None:
        slept: list[float] = []
        clock = HandClock()

        def sleeper(seconds: float) -> None:
            slept.append(seconds)
            clock.now += seconds

        source = StubSource({cohort["names"][0]: ("techno",)})
        with Session(sync_engine) as db:
            service = GenreProvenanceService(
                db,
                source,
                settings=Settings(second_genre_min_interval_seconds=3.0),
                sleeper=sleeper,
                clock=clock,
            )
            service.run(queue=_cohort_queue(service, cohort["ids"]))

        assert slept == [3.0, 3.0]

    def test_no_wait_is_spent_when_the_clock_already_covered_the_gap(
        self, cohort: dict[str, Any]
    ) -> None:
        """The sleep is the *remainder*: a slow lookup counts towards the gap."""
        slept: list[float] = []
        clock = HandClock()

        def sleeper(seconds: float) -> None:
            slept.append(seconds)
            clock.now += seconds

        source = StubSource({cohort["names"][0]: ("techno",)})
        with Session(sync_engine) as db:
            service = GenreProvenanceService(
                db,
                source,
                settings=Settings(second_genre_min_interval_seconds=1.0),
                sleeper=sleeper,
                clock=clock,
            )
            original_fetch = source._fetch

            def slow_fetch(artist_name: str) -> Any:
                clock.now += 2.5  # the lookup itself took longer than the ceiling
                return original_fetch(artist_name)

            source._fetch = slow_fetch
            service.run(queue=_cohort_queue(service, cohort["ids"]))

        assert slept == [], "an already-slow lookup needs no extra wait"

    def test_a_real_run_never_calls_faster_than_the_ceiling(
        self, cohort: dict[str, Any]
    ) -> None:
        """The invariant on the real clock, with the real sleeper."""
        source = StubSource({})
        with Session(sync_engine) as db:
            service = GenreProvenanceService(
                db,
                source,
                settings=Settings(),
                sleeper=lambda seconds: time.sleep(seconds),
            )
            service.run(queue=_cohort_queue(service, cohort["ids"]))

        gaps = [b - a for a, b in zip(source.at, source.at[1:], strict=False)]
        assert gaps, "the run made more than one call"
        assert all(gap >= 1.0 - 0.05 for gap in gaps), gaps


class TestProvenance:
    """Every genre row says where it came from."""

    def test_every_genre_string_has_a_provenance_row(
        self, cohort: dict[str, Any]
    ) -> None:
        names = cohort["names"]
        source = StubSource({names[0]: ("shoegaze",), names[1]: ("techno", "house")})
        with Session(sync_engine) as db:
            service = _service(db, source)
            service.run(queue=_cohort_queue(service, cohort["ids"]))
            service.backfill_spotify_provenance()
            summary = service.provenance_summary()

            assert summary["genre_rows"] > 7000, (
                "the live genres are covered, not just mine"
            )
            assert summary["missing"] == 0
            assert summary["with_provenance"] == summary["genre_rows"]
            assert summary["by_source"][SPOTIFY_SOURCE] > 0
            assert summary["by_source"][STUB] == 3

    def test_existing_genres_are_labelled_spotify(self, cohort: dict[str, Any]) -> None:
        with Session(sync_engine) as db:
            service = _service(db, StubSource())
            service.backfill_spotify_provenance()
            rows = _provenance(db, cohort["answered_id"])
            assert [(row.genre, row.source) for row in rows] == [
                ("art pop", SPOTIFY_SOURCE)
            ]

            inserted_again = service.backfill_spotify_provenance()
            assert inserted_again == 0, "the backfill is idempotent"

    def test_the_backfill_labels_a_genre_without_overwriting_its_source(
        self, cohort: dict[str, Any]
    ) -> None:
        names = cohort["names"]
        with Session(sync_engine) as db:
            service = _service(db, StubSource({names[0]: ("art pop",)}))
            service.run(queue=_cohort_queue(service, [cohort["ids"][0]]))
            service.backfill_spotify_provenance()
            labels = {
                row.genre: row.source for row in _provenance(db, cohort["ids"][0])
            }
            assert labels == {"art pop": STUB}, "a second source's label survives"


class TestQueue:
    """What is pending, and what Spotify must not re-ask."""

    def test_the_queue_is_played_artists_with_no_genres(
        self, cohort: dict[str, Any]
    ) -> None:
        with Session(sync_engine) as db:
            service = _service(db, StubSource())
            pending = [
                artist.id
                for artist in db.execute(
                    _cohort_queue(service, cohort["ids"] + [cohort["answered_id"]])
                )
                .scalars()
                .all()
            ]
            assert sorted(pending) == sorted(cohort["ids"])
            assert cohort["answered_id"] not in pending

    def test_a_single_play_is_not_enough(self, cohort: dict[str, Any]) -> None:
        with Session(sync_engine) as db:
            service = _service(db, StubSource())
            queue = service.pending_statement(min_plays=500).where(
                Artist.id.in_(cohort["ids"])
            )
            assert db.execute(queue).scalars().all() == []

    def test_spotify_does_not_reask_an_artist_the_second_source_answered(
        self, cohort: dict[str, Any]
    ) -> None:
        names = cohort["names"]
        with Session(sync_engine) as db:
            service = _service(db, StubSource({names[0]: ("techno",)}))
            service.run(queue=_cohort_queue(service, cohort["ids"]))

            stmt = SpotifyIngestService._genre_pending_statement(5).where(
                Artist.id.in_(cohort["ids"])
            )
            still_spotify = [artist.name for artist in db.execute(stmt).scalars().all()]
            assert names[0] not in still_spotify, "its genres came from elsewhere"
            assert names[1] in still_spotify, (
                "an empty answer is still Spotify's to try"
            )
            assert names[2] in still_spotify

    def test_a_cached_answer_fills_the_other_rows_with_the_same_name(
        self, cohort: dict[str, Any]
    ) -> None:
        """One artist name can be several rows: one lookup answers all of them."""
        names = cohort["names"]
        source = StubSource({names[0]: ("techno", "house")})
        with Session(sync_engine) as db:
            service = _service(db, source)
            first = service.run(queue=_cohort_queue(service, [cohort["ids"][0]]))
            assert first.lookups == 1

            # the import-shaped duplicate: a second row with the same name
            twin_id = cohort["make_artist"](names[0])
            second = service.run(queue=_cohort_queue(service, [twin_id]))

            assert second.lookups == 0, "the cache answered; no request was spent"
            assert second.cache_hits == 1
            assert _genres(db, twin_id) == ["techno", "house"]
            assert source.calls == [names[0]]

    def test_provenance_cascades_when_an_artist_goes_away(
        self, cohort: dict[str, Any]
    ) -> None:
        """The FK is ON DELETE CASCADE: provenance cannot outlive its artist."""
        names = cohort["names"]
        with Session(sync_engine) as db:
            service = _service(db, StubSource({names[0]: ("techno",)}))
            service.run(queue=_cohort_queue(service, [cohort["ids"][0]]))
            assert _provenance(db, cohort["ids"][0])
            db.execute(
                text("DELETE FROM artists WHERE id = :id"), {"id": cohort["ids"][0]}
            )
            db.commit()
            assert _provenance(db, cohort["ids"][0]) == []


class TestSecondGenresCli:
    """The owner's entry point: the flags parse, and ``off`` is not an error."""

    def test_the_parser_accepts_the_flags(self) -> None:
        from spotify_ai.cli.main import build_parser

        args = build_parser().parse_args(
            [
                "second-genres",
                "--source",
                "musicbrainz",
                "--limit",
                "5",
                "--min-plays",
                "10",
                "--json",
            ]
        )
        assert args.command == "second-genres"
        assert args.source == "musicbrainz"
        assert args.limit == 5
        assert args.min_plays == 10

    def test_backfill_and_status_work_with_no_source_configured(
        self, monkeypatch: Any, capsys: Any
    ) -> None:
        """Labelling the genres already stored must not need a source."""
        from spotify_ai.cli.main import _handle_second_genres, build_parser

        monkeypatch.setenv("SECOND_GENRE_SOURCE", "off")
        backfill = build_parser().parse_args(["second-genres", "--backfill-provenance"])
        assert _handle_second_genres(backfill) == 0
        assert "missing" in capsys.readouterr().out

        status = build_parser().parse_args(["second-genres", "--status"])
        assert _handle_second_genres(status) == 0
        printed = capsys.readouterr().out
        assert "second source:     off" in printed
        assert "n/a (no source configured)" in printed

    def test_a_drain_without_a_source_says_so(
        self, monkeypatch: Any, capsys: Any
    ) -> None:
        from spotify_ai.cli.main import _handle_second_genres, build_parser

        monkeypatch.setenv("SECOND_GENRE_SOURCE", "off")
        drain = build_parser().parse_args(["second-genres"])
        assert _handle_second_genres(drain) == 2
        assert "SECOND_GENRE_SOURCE" in capsys.readouterr().err


class TestWiring:
    """The documented default, the source the setting names, and its bookkeeping."""

    def test_off_by_default(self) -> None:
        with Session(sync_engine) as db:
            assert GenreProvenanceService.configured(db, settings=Settings()) is None

    def test_the_setting_names_the_source(self) -> None:
        with Session(sync_engine) as db:
            service = GenreProvenanceService.configured(
                db, settings=Settings(second_genre_source="musicbrainz")
            )
            assert service is not None
            assert service.source.name == "musicbrainz"
            assert service.source.requires_key is False
            assert service.source.min_interval_seconds == 1.0

    def test_a_run_records_its_outcome_where_the_next_run_reads_it(
        self, cohort: dict[str, Any]
    ) -> None:
        with Session(sync_engine) as db:
            service = _service(db, StubSource({}))
            service.run(queue=_cohort_queue(service, cohort["ids"]))

            state = db.get(SyncState, SECONDARY_SOURCE_KEY)
            assert state is not None
            assert state.last_status == "success"
            assert state.details["artists_checked"] == 3
            assert state.details["empties"] == 3
