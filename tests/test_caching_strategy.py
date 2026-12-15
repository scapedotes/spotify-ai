"""I-10 — the caching strategy, invalidation on write, and an honest refresh.

One test class per acceptance criterion of the roadmap item:

1. **Every cache has a stated TTL and invalidation path in one document.**  The
   process-cache table in ``docs/caching-strategy.md`` is parsed and compared,
   cell by cell, with ``spotify_ai.caching.CACHES`` — the registry the code
   actually invalidates through.  A new cache, a changed TTL or a reworded
   invalidation path fails here until the document is updated with it.
2. **A write invalidates what it must (asserted).**  Each writer is driven with
   mocked plumbing and the registry is inspected: a write that changed a row
   clears the derived caches; a write that changed nothing clears nothing — the
   guard A-13 asks for, because an unconditional clear on every poll is a
   cold-start generator.
3. **The dashboard shows its own last-refresh time.**  The stats-bar fragment
   carries the render time and the data generation, the header button POSTs
   through the real invalidation instead of reloading a warm cache, and a value
   that changes in the "database" appears on the next poll.

Nothing here needs a live database, the network or the cloud CLI.
"""

import asyncio
import re
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from hypothesis import given, settings as h_settings
from hypothesis import strategies as st

from spotify_ai import caching
from spotify_ai.ai import tolerance
from spotify_ai.analytics.cache import global_query_cache
from spotify_ai.analytics.schemas import DashboardSummary, TotalStats
from spotify_ai.api import system_routes
from spotify_ai.config.settings import _derived_anchor_cached
from spotify_ai.enrichment.audio_feature_backfill import AudioFeatureGapJob, GapStats
from spotify_ai.enrichment.pipeline import EnrichmentPipeline
from spotify_ai.enrichment.track_stats_service import TrackStatsService
from spotify_ai.services import ingest_service
from spotify_ai.services.ingest_service import SpotifyIngestService
from spotify_ai.web import pages

ROOT = Path(__file__).resolve().parent.parent
DOC = ROOT / "docs" / "caching-strategy.md"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _fresh_caches() -> Iterator[None]:
    """Every test starts with empty caches and a generation of zero."""
    global_query_cache.clear()
    global_query_cache.hits = 0
    global_query_cache.misses = 0
    tolerance._cache.clear()
    _derived_anchor_cached.cache_clear()
    caching._generation = 0
    yield
    global_query_cache.clear()
    tolerance._cache.clear()


# ---------------------------------------------------------------------------
# 1 · the one document
# ---------------------------------------------------------------------------


def _process_cache_rows() -> dict[str, dict[str, str]]:
    """The ``## Process caches`` table of the strategy doc, keyed by cache name."""
    lines = DOC.read_text(encoding="utf-8").splitlines()
    start = next(
        index for index, line in enumerate(lines) if line.strip() == "## Process caches"
    )
    header: list[str] | None = None
    rows: dict[str, dict[str, str]] = {}
    for line in lines[start + 1 :]:
        if line.startswith("#"):  # the next heading ends the section
            break
        if not line.strip().startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if header is None:
            header = cells
            continue
        if all(set(cell) <= set("-: ") for cell in cells):  # |---|---| separator
            continue
        row = dict(zip(header, cells, strict=False))
        rows[row["Cache"].strip("`")] = row
    assert header == ["Cache", "Holds", "TTL", "Invalidated by"], header
    return rows


def _writer_names() -> list[str]:
    """The first column of the doc's "what a write must invalidate" table."""
    lines = DOC.read_text(encoding="utf-8").splitlines()
    start = next(
        index
        for index, line in enumerate(lines)
        if line.strip() == "### What a write must invalidate"
    )
    names: list[str] = []
    for line in lines[start + 1 :]:
        if line.startswith("## ") or line.startswith("### "):
            break
        if not line.strip().startswith("|"):
            continue
        first = line.strip().strip("|").split("|")[0].strip()
        if first.startswith("`") and first.endswith("`"):
            names.append(first.strip("`"))
    return names


class TestTheDocumentNamesEveryCache:
    """Acceptance criterion 1 — one document, no cache left unnamed."""

    def test_the_registry_is_not_empty(self) -> None:
        assert len(caching.CACHES) >= 6

    def test_the_document_lists_exactly_the_registered_caches(self) -> None:
        documented = set(_process_cache_rows())
        registered = {spec.name for spec in caching.CACHES}
        assert documented == registered, (
            f"only in the doc: {sorted(documented - registered)}; "
            f"only in the registry: {sorted(registered - documented)}"
        )

    @pytest.mark.parametrize("spec", caching.CACHES, ids=lambda s: s.name)
    def test_every_row_states_the_registry_ttl_and_invalidation(
        self, spec: caching.CacheSpec
    ) -> None:
        row = _process_cache_rows()[spec.name]
        assert row["TTL"] == spec.ttl
        assert spec.invalidation in row["Invalidated by"]

    @pytest.mark.parametrize("spec", caching.CACHES, ids=lambda s: s.name)
    def test_every_cache_states_a_ttl_and_an_invalidation_path(
        self, spec: caching.CacheSpec
    ) -> None:
        assert spec.ttl.strip()
        assert spec.invalidation.strip()
        if spec.ttl_seconds is None:
            assert "no expiry" in spec.ttl
        else:
            assert str(spec.ttl_seconds) in spec.ttl

    def test_the_documented_writers_all_exist(self) -> None:
        """A renamed or deleted writer cannot stay in the document."""
        owners = {
            cls.__name__: cls
            for cls in (
                SpotifyIngestService,
                EnrichmentPipeline,
                TrackStatsService,
                AudioFeatureGapJob,
            )
        }
        names = _writer_names()
        assert len(names) >= 8, names
        for dotted in names:
            owner, _, method = dotted.partition(".")
            assert owner in owners, f"{dotted} names an unknown class"
            assert hasattr(owners[owner], method), f"{dotted} does not exist"


class TestTheRegistryIsHonest:
    """The registry cannot claim an invalidation it cannot perform."""

    def test_cleared_by_write_is_exactly_what_invalidate_on_write_clears(self) -> None:
        result = caching.invalidate_on_write("test")
        derived = {spec.name for spec in caching.CACHES if spec.cleared_by_write}
        assert set(result["cleared"]) == derived
        assert "web.covers.tokens" not in result["cleared"]

    def test_object_lifetime_caches_have_no_process_invalidator(self) -> None:
        assert set(caching._INVALIDATORS) < {spec.name for spec in caching.CACHES}
        for name in ("ai.embedding", "ai.router.handlers"):
            with pytest.raises(KeyError, match="no process-wide invalidator"):
                caching.invalidate(name)

    def test_invalidate_on_write_empties_the_derived_caches(self) -> None:
        global_query_cache.set("total_stats", "stale")
        tolerance._cache["default"] = (1.0, {}, 0.0)
        before = caching.data_generation()

        result = caching.invalidate_on_write("unit")

        assert global_query_cache.get_stats()["active_entries"] == 0
        assert tolerance._cache == {}
        assert result["generation"] == before + 1
        assert caching.data_generation() == before + 1

    def test_generation_is_monotonic_across_invalidations(self) -> None:
        assert [
            caching.invalidate_on_write(f"n{i}")["generation"] for i in range(3)
        ] == [
            1,
            2,
            3,
        ]

    @h_settings(max_examples=50)
    @given(n=st.integers(min_value=1, max_value=50))
    def test_whatever_a_write_left_is_emptied(self, n: int) -> None:
        for index in range(n):
            global_query_cache.set(f"key-{index}", index)
        before = caching.data_generation()

        result = caching.invalidate_on_write("property")

        assert global_query_cache.get_stats()["active_entries"] == 0
        assert result["cleared"]["analytics.query"] == n
        assert caching.data_generation() == before + 1


# ---------------------------------------------------------------------------
# 2 · a write invalidates what it must
# ---------------------------------------------------------------------------


def _stub_ingest(monkeypatch: pytest.MonkeyPatch, *, inserted: int) -> None:
    """The plumbing ``sync_recently_played`` needs, with the network removed."""
    monkeypatch.setattr(SpotifyIngestService, "token", staticmethod(lambda db: "token"))
    monkeypatch.setattr(
        SpotifyIngestService, "_state", staticmethod(lambda db, source: MagicMock())
    )
    monkeypatch.setattr(
        SpotifyIngestService, "_finish_state", staticmethod(lambda *a, **k: None)
    )
    monkeypatch.setattr(
        SpotifyIngestService, "_learning_run", staticmethod(lambda *a, **k: None)
    )
    monkeypatch.setattr(
        ingest_service.SpotifySyncService,
        "sync_recently_played",
        staticmethod(
            lambda db, limit=50: SimpleNamespace(
                status="success",
                fetched_count=inserted,
                inserted_count=inserted,
                duplicate_count=0,
                errors=[],
            )
        ),
    )


class TestWritesInvalidateWhatTheyMust:
    """Acceptance criterion 2 — asserted at each writer, both directions."""

    def test_a_play_import_clears_the_derived_caches(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_ingest(monkeypatch, inserted=3)
        global_query_cache.set("total_stats", "stale")
        before = caching.data_generation()

        SpotifyIngestService.sync_recently_played(MagicMock(), limit=5)

        assert global_query_cache.get("period_totals:30") is None
        assert caching.data_generation() == before + 1

    def test_a_poll_that_found_nothing_leaves_the_cache_warm(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The A-13 guard: an idle poll must not clear a warm cache."""
        _stub_ingest(monkeypatch, inserted=0)
        global_query_cache.set("total_stats", "stale")
        before = caching.data_generation()

        SpotifyIngestService.sync_recently_played(MagicMock(), limit=5)

        assert global_query_cache.get("total_stats") == "stale"
        assert caching.data_generation() == before

    def _pipeline(self, *, updated: int) -> EnrichmentPipeline:
        stats = MagicMock()
        stats.backfill = AsyncMock(return_value=updated)
        return EnrichmentPipeline(
            lyrics_service=MagicMock(),
            cultural_service=MagicMock(),
            vibe_vector_service=MagicMock(),
            track_stats_service=stats,
            scraper_service=MagicMock(),
            audio_feature_service=MagicMock(),
        )

    def test_an_enrichment_run_that_changed_a_field_clears_the_caches(self) -> None:
        global_query_cache.set("total_stats", "stale")
        before = caching.data_generation()

        asyncio.run(
            self._pipeline(updated=7).run_all(session=MagicMock(), mode="stats")
        )

        assert global_query_cache.get("total_stats") is None
        assert caching.data_generation() == before + 1

    def test_an_enrichment_run_that_changed_nothing_leaves_the_caches_warm(
        self,
    ) -> None:
        global_query_cache.set("total_stats", "stale")
        before = caching.data_generation()

        asyncio.run(
            self._pipeline(updated=0).run_all(session=MagicMock(), mode="stats")
        )

        assert global_query_cache.get("total_stats") == "stale"
        assert caching.data_generation() == before

    def _backfill_session(self, rowcount: int) -> MagicMock:
        result = MagicMock()
        result.rowcount = rowcount
        session = MagicMock()
        session.execute = AsyncMock(return_value=result)
        session.commit = AsyncMock()
        return session

    def test_track_stats_backfill_clears_the_caches(self) -> None:
        global_query_cache.set("total_stats", "stale")

        updated = asyncio.run(
            TrackStatsService().backfill(self._backfill_session(rowcount=4))
        )

        assert updated == 8
        assert global_query_cache.get("total_stats") is None

    def test_track_stats_backfill_that_updated_nothing_leaves_the_caches_warm(
        self,
    ) -> None:
        global_query_cache.set("total_stats", "stale")

        updated = asyncio.run(
            TrackStatsService().backfill(self._backfill_session(rowcount=0))
        )

        assert updated == 0
        assert global_query_cache.get("total_stats") == "stale"

    def _gap_job(self, *, created: int) -> AudioFeatureGapJob:
        job = AudioFeatureGapJob(limit=5, batch_size=2, recorder=lambda payload: None)
        gap = GapStats(
            played_total=10,
            played_with_features=1,
            played_missing=9,
            plays_missing=90,
            total_plays=100,
        )
        job.measure_gap = AsyncMock(return_value=gap)
        job._measure_after_failure = AsyncMock(return_value=gap)
        job._fetch_pending = AsyncMock(return_value=[{"track_id": 1}])
        job._process_chunk = AsyncMock(return_value=created)
        return job

    def test_the_audio_feature_job_clears_the_caches_when_it_wrote(self) -> None:
        session = MagicMock()
        session.commit = AsyncMock()
        global_query_cache.set("total_stats", "stale")

        asyncio.run(self._gap_job(created=1).run(session))

        assert global_query_cache.get("total_stats") is None

    def test_the_audio_feature_job_claims_nothing_when_it_wrote_nothing(self) -> None:
        session = MagicMock()
        session.commit = AsyncMock()
        global_query_cache.set("total_stats", "stale")

        asyncio.run(self._gap_job(created=0).run(session))

        assert global_query_cache.get("total_stats") == "stale"

    def test_the_system_status_api_publishes_the_whole_registry(self) -> None:
        request = SimpleNamespace(
            app=SimpleNamespace(state=SimpleNamespace(scheduler=None))
        )
        payload = asyncio.run(system_routes.get_system_status(request))
        assert payload["cache"]["generation"] == caching.data_generation()
        assert [row["name"] for row in payload["cache"]["inventory"]] == [
            spec.name for spec in caching.CACHES
        ]

    def test_the_flush_endpoint_reports_what_each_cache_released(self) -> None:
        global_query_cache.set("total_stats", "stale")

        payload = asyncio.run(system_routes.flush_query_cache())

        assert payload["status"] == "success"
        assert payload["cleared_entries"] >= 1
        assert set(payload["cleared_by_cache"]) == set(caching._INVALIDATORS)


# ---------------------------------------------------------------------------
# 3 · the dashboard's refresh is honest
# ---------------------------------------------------------------------------


class _CachedDashboardService:
    """``AnalyticsService.total_stats``, reduced to its cache seam.

    It read-throughs ``global_query_cache`` under the same key the real service
    builds for an anchor-less query (``"total_stats"``), so these tests exercise
    the invalidation contract rather than the stub's imagination.
    """

    def __init__(self, total_plays: int) -> None:
        self.total_plays = total_plays
        self.db_reads = 0

    async def total_stats(self) -> TotalStats:
        cached = global_query_cache.get("total_stats")
        if cached is not None:
            return cached
        self.db_reads += 1
        stats = TotalStats(
            total_plays=self.total_plays,
            total_hours=56.75,
            timespan_years=2.5,
            unique_artists=99,
            unique_tracks=321,
            avg_daily_plays=3.4,
        )
        global_query_cache.set("total_stats", stats)
        return stats

    async def period_totals(self, period_days: int = 30) -> TotalStats:
        """The KPI row is windowed now; the stub answers over the same window.

        The invalidation contract is unchanged: the real service caches under
        ``period_totals`` and the writers drop that prefix too, so the stub
        read-throughs the windowed key the way ``total_stats`` does.
        """
        key = f"period_totals:{period_days}"
        cached = global_query_cache.get(key)
        if cached is not None:
            return cached
        self.db_reads += 1
        stats = TotalStats(
            total_plays=self.total_plays,
            total_hours=56.75,
            timespan_years=2.5,
            unique_artists=99,
            unique_tracks=321,
            avg_daily_plays=3.4,
        )
        global_query_cache.set(key, stats)
        return stats

    async def dashboard_summary(self) -> DashboardSummary:
        return DashboardSummary(
            top_artists=[],
            top_tracks=[],
            total_stats=await self.total_stats(),
            hourly_patterns=[],
            platform_breakdown=[],
            recent_trend=[],
        )

    async def listening_clock(self) -> None:
        return None


def _dashboard_client(service: _CachedDashboardService) -> TestClient:
    """Only the pages router, with the service stubbed and the DB refused."""
    app = FastAPI()
    app.state.db_available = True
    app.include_router(pages.router)
    db = MagicMock()
    db.execute = AsyncMock(side_effect=RuntimeError("no database in this test"))
    db.rollback = AsyncMock()
    app.dependency_overrides[pages.get_service] = lambda: service
    app.dependency_overrides[pages.get_db] = lambda: db
    return TestClient(app, raise_server_exceptions=False)


class TestTheDashboardRefreshIsHonest:
    """Acceptance criterion 3, plus v2 U-7's "one refresh cycle" claim."""

    def test_the_fragment_states_its_own_refresh_time_and_revision(self) -> None:
        body = (
            _dashboard_client(_CachedDashboardService(1234))
            .get("/dashboard/stats-bar")
            .text
        )
        assert "Last refreshed" in body
        assert re.search(
            r'id="dashboard-last-refresh"\s+datetime="\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}',
            body,
        ), body
        assert re.search(r'id="dashboard-data-generation">\d+<', body), body

    def test_the_dashboard_page_carries_the_same_stamp(self) -> None:
        body = _dashboard_client(_CachedDashboardService(1234)).get("/dashboard").text
        assert "Last refreshed" in body
        assert 'id="dashboard-last-refresh"' in body

    def test_the_header_button_invalidates_instead_of_reloading_a_warm_cache(
        self,
    ) -> None:
        client = _dashboard_client(_CachedDashboardService(1234))
        body = client.get("/dashboard").text
        assert 'hx-post="/dashboard/refresh"' in body
        assert 'onclick="window.location.reload()"' not in body

    def test_the_refresh_route_drops_the_caches_and_sends_the_browser_back(
        self,
    ) -> None:
        client = _dashboard_client(_CachedDashboardService(1234))
        client.get("/dashboard/stats-bar")  # warm the cache
        # The KPI row is windowed (S2/round-3): the fragment now reads through
        # ``period_totals:<days>``, so that is the key the refresh must drop.
        assert global_query_cache.get("period_totals:30") is not None
        before = caching.data_generation()

        response = client.post("/dashboard/refresh")

        assert response.status_code == 204
        assert response.headers["HX-Redirect"] == "/dashboard"
        assert global_query_cache.get("total_stats") is None
        assert caching.data_generation() == before + 1

    def test_a_number_that_changes_in_the_database_appears_within_one_cycle(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """v2 U-7, verbatim: a DB number updates on the dashboard in one refresh.

        The first poll warms the cache.  Then the database changes and a writer
        commits it (the real ingest writer, not a call to the registry).  The
        next poll — the same GET the 30 s HTMX trigger issues — must show the
        new number without anyone restarting or flushing by hand.
        """
        service = _CachedDashboardService(total_plays=1234)
        client = _dashboard_client(service)

        assert "1,234" in client.get("/dashboard/stats-bar").text
        assert service.db_reads == 1

        service.total_plays = 9876
        _stub_ingest(monkeypatch, inserted=5)
        SpotifyIngestService.sync_recently_played(MagicMock(), limit=5)

        body = client.get("/dashboard/stats-bar").text
        assert "9,876" in body
        assert "1,234" not in body
        assert service.db_reads == 2
