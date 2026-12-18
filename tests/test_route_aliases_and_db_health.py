"""Tests for Track C: route aliases, HTMX defer, /explore platform normalization, and DB health CLI."""

import ast
import asyncio
from datetime import UTC, datetime
import importlib.util
import json
from pathlib import Path
import re
import sys
from types import ModuleType
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from spotify_ai.analytics.schemas import PlatformUsageItem
from spotify_ai.web import pages

REPO_ROOT = Path(__file__).resolve().parents[1]
BASE_TEMPLATE = REPO_ROOT / "src" / "spotify_ai" / "web" / "templates" / "base.html"
PAGES_MODULE_PATH = REPO_ROOT / "src" / "spotify_ai" / "web" / "pages.py"
DB_HEALTH_SCRIPT = REPO_ROOT / "scripts" / "db_health_and_analyze.py"


def _load_script_module(name: str, path: Path) -> ModuleType:
    """Import a standalone script from ``scripts/`` for unit testing."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


db_health = _load_script_module("db_health_and_analyze", DB_HEALTH_SCRIPT)


class _ExplorePlatformStubService:
    """Minimal AnalyticsService stub returning raw unnormalized platform strings."""

    def __init__(self, raw_platforms: list[PlatformUsageItem]) -> None:
        self._raw_platforms = raw_platforms

    async def top_tracks(self, *, period_days: int = 30, limit: int = 20) -> list[Any]:
        return []

    async def top_artists(self, *, period_days: int = 30, limit: int = 50) -> list[Any]:
        return []

    async def genre_distribution(self, *, period_days: int = 30) -> list[Any]:
        return []

    async def platform_breakdown(self) -> list[PlatformUsageItem]:
        return list(self._raw_platforms)


def _build_pages_client(service: Any | None = None) -> TestClient:
    """Build a minimal FastAPI TestClient mounting ``pages.router``."""
    app = FastAPI()
    app.state.db_available = True
    app.include_router(pages.router)
    if service is not None:
        app.dependency_overrides[pages.get_service] = lambda: service
    return TestClient(app, raise_server_exceptions=False)


class _FakeResult:
    """Minimal SQLAlchemy result double supporting ``.mappings().all()`` and ``.first()``."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def mappings(self) -> _FakeResult:
        return self

    def all(self) -> list[dict[str, Any]]:
        return list(self._rows)

    def first(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None


class _FakeSessionContext:
    """Async context manager yielding a mocked AsyncSession."""

    def __init__(self, session: AsyncMock) -> None:
        self._session = session

    async def __aenter__(self) -> AsyncMock:
        return self._session

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None


class TestRouteAliases:
    """Verify 307 route aliases redirect cleanly and preserve query parameters."""

    @pytest.mark.parametrize(
        ("alias_path", "expected_target"),
        [
            ("/playlists", "/library"),
            ("/year-review", "/year-in-review"),
            ("/blend", "/compatibility"),
        ],
    )
    def test_alias_returns_307_to_canonical_route(
        self, alias_path: str, expected_target: str
    ) -> None:
        client = _build_pages_client()
        response = client.get(alias_path, follow_redirects=False)
        assert response.status_code == 307
        assert response.headers["location"] == expected_target

    @pytest.mark.parametrize(
        ("alias_with_query", "expected_location"),
        [
            ("/playlists?sort=tracks&q=rock", "/library?sort=tracks&q=rock"),
            ("/year-review?year=2025", "/year-in-review?year=2025"),
            ("/blend?partner=alex", "/compatibility?partner=alex"),
        ],
    )
    def test_alias_preserves_query_string(
        self, alias_with_query: str, expected_location: str
    ) -> None:
        client = _build_pages_client()
        response = client.get(alias_with_query, follow_redirects=False)
        assert response.status_code == 307
        assert response.headers["location"] == expected_location

    def test_alias_routes_are_excluded_from_openapi_schema(self) -> None:
        alias_paths = {"/playlists", "/year-review", "/blend"}
        matched = {
            getattr(route, "path", ""): route
            for route in pages.router.routes
            if getattr(route, "path", "") in alias_paths
        }
        assert set(matched) == alias_paths
        for path, route in matched.items():
            assert getattr(route, "include_in_schema", True) is False, path


class TestBaseTemplateHtmxDefer:
    """Verify HTMX is deferred in ``base.html`` without breaking script order or B-1."""

    def test_htmx_script_has_defer_attribute(self) -> None:
        html = BASE_TEMPLATE.read_text(encoding="utf-8")
        match = re.search(
            r'<script\s+[^>]*src="https://unpkg\.com/htmx\.org@2\.0\.4"[^>]*></script>',
            html,
        )
        assert match is not None, "HTMX script tag not found in base.html"
        assert "defer" in match.group(0)

    def test_htmx_precedes_surface_state_in_deferred_order(self) -> None:
        html = BASE_TEMPLATE.read_text(encoding="utf-8")
        idx_htmx = html.find('src="https://unpkg.com/htmx.org@2.0.4"')
        idx_surface = html.find('src="/static/js/surface-state.js"')
        assert 0 < idx_htmx < idx_surface

    def test_base_template_respects_hex_literal_ratchet(self) -> None:
        html = BASE_TEMPLATE.read_text(encoding="utf-8")
        hex_literals = re.findall(
            r"(?<!&)#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})\b", html
        )
        assert len(hex_literals) <= 3, hex_literals


class TestPagesImportAndExplorePlatformNormalization:
    """Verify PRISM top-level import compliance and /explore platform normalization."""

    def test_async_session_factory_is_top_level_import_only(self) -> None:
        source = PAGES_MODULE_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source)
        top_level_found = False
        nested_imports: list[int] = []
        for node in tree.body:
            if (
                isinstance(node, ast.ImportFrom)
                and node.module == "spotify_ai.db.session"
            ):
                if any(alias.name == "async_session_factory" for alias in node.names):
                    top_level_found = True

        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for child in ast.walk(node):
                    if (
                        isinstance(child, ast.ImportFrom)
                        and child.module == "spotify_ai.db.session"
                        and any(
                            alias.name == "async_session_factory"
                            for alias in child.names
                        )
                    ):
                        nested_imports.append(child.lineno)

        assert top_level_found, (
            "async_session_factory must be imported at top level in pages.py"
        )
        assert not nested_imports, (
            f"local async_session_factory imports remain at lines {nested_imports}"
        )

    def test_normalize_explore_platforms_groups_raw_strings(self) -> None:
        raw = [
            PlatformUsageItem(
                platform="Windows 10 (10.0.17134; x64)", plays=16489, hours=800.0
            ),
            PlatformUsageItem(platform="windows", plays=7978, hours=400.0),
            PlatformUsageItem(
                platform="Android OS 6.0.1 API 23 (samsung, SM-G930F)",
                plays=7905,
                hours=350.0,
            ),
            PlatformUsageItem(
                platform="iOS 17.4 (iPhone15,2)", plays=5000, hours=210.5
            ),
        ]
        normalized = pages._normalize_explore_platforms(raw)
        assert [(item.platform, item.plays, item.hours) for item in normalized] == [
            ("Windows", 24467, 1200.0),
            ("Android", 7905, 350.0),
            ("iOS", 5000, 210.5),
        ]

    def test_explore_page_renders_normalized_platform_families(self) -> None:
        stub = _ExplorePlatformStubService(
            [
                PlatformUsageItem(
                    platform="Windows 10 (10.0.17134; x64)", plays=100, hours=5.0
                ),
                PlatformUsageItem(
                    platform="Android OS 6.0.1 API 23 (samsung, SM-G930F)",
                    plays=250,
                    hours=12.5,
                ),
            ]
        )
        client = _build_pages_client(stub)
        response = client.get("/explore")
        assert response.status_code == 200
        assert '<option value="Android">Android</option>' in response.text
        assert '<option value="Windows">Windows</option>' in response.text
        assert "10.0.17134" not in response.text
        assert "SM-G930F" not in response.text


class TestDbHealthAndAnalyzeHelpers:
    """Unit tests for ``scripts/db_health_and_analyze.py`` with mocked async DB."""

    def test_is_table_stale_rules(self) -> None:
        now = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
        assert db_health.is_table_stale(272681, 0, None, None) is True
        assert db_health.is_table_stale(272681, 50, now, None) is False
        assert db_health.is_table_stale(272681, 1500, now, None) is True
        assert db_health.is_table_stale(500, 60, None, now) is True
        assert db_health.is_table_stale(500, 10, None, now) is False

    def test_compute_coverage_metric(self) -> None:
        metric = db_health.compute_coverage_metric("tracks.image_url", 1000, 750)
        assert metric.present == 250
        assert metric.missing == 750
        assert metric.missing_pct == 75.0
        assert metric.coverage_pct == 25.0
        assert metric.error is None

        empty = db_health.compute_coverage_metric("tracks.image_url", 0, 0)
        assert empty.coverage_pct == 100.0
        assert empty.missing_pct == 0.0

        errored = db_health.compute_coverage_metric(
            "tracks.image_url", 0, 0, error="column missing"
        )
        assert errored.coverage_pct == 0.0
        assert errored.error == "column missing"

    def test_validate_tables_rejects_unknown_identifiers(self) -> None:
        assert db_health.validate_tables(["tracks", "tracks", "artists"]) == [
            "tracks",
            "artists",
        ]
        with pytest.raises(ValueError, match="Unsupported table"):
            db_health.validate_tables(["tracks; DROP TABLE tracks;"])

    def test_collect_health_report_read_only_default(self) -> None:
        executed_sql: list[str] = []

        async def _fake_execute(stmt: Any, params: Any = None) -> _FakeResult:
            sql_str = str(stmt)
            executed_sql.append(sql_str)
            if "pg_stat_user_tables" in sql_str:
                return _FakeResult(
                    [
                        {
                            "table_name": "listening_history",
                            "n_live_tup": 134,
                            "n_dead_tup": 0,
                            "n_mod_since_analyze": 272547,
                            "last_analyze": None,
                            "last_autoanalyze": None,
                        },
                        {
                            "table_name": "tracks",
                            "n_live_tup": 80737,
                            "n_dead_tup": 12,
                            "n_mod_since_analyze": 5,
                            "last_analyze": datetime(2026, 12, 18, 12, 0, tzinfo=UTC),
                            "last_autoanalyze": None,
                        },
                    ]
                )
            return _FakeResult([{"total": 100, "missing": 25}])

        session = AsyncMock()
        session.execute = AsyncMock(side_effect=_fake_execute)
        session.commit = AsyncMock()
        session.rollback = AsyncMock()

        report = asyncio.run(
            db_health.collect_health_report(
                session,
                run_analyze=False,
                dry_run=False,
                tables=("listening_history", "tracks"),
            )
        )

        assert report.mode == "read-only"
        assert report.stale_table_count == 1
        assert report.analyzed_tables == []
        assert report.planned_analyze_tables == []
        assert len(report.coverage) == len(db_health.COVERAGE_SPECS)
        assert {item.metric for item in report.coverage} == {
            "tracks.image_url",
            "track_features",
            "semantic_vibe_vectors",
            "artists.genres",
            "user_playlists.total_duration_ms",
            "conversation_memory.memory_vector",
        }
        assert not any(sql.startswith("ANALYZE ") for sql in executed_sql)
        session.commit.assert_not_awaited()

    def test_collect_health_report_analyze_dry_run_skips_writes(self) -> None:
        executed_sql: list[str] = []

        async def _fake_execute(stmt: Any, params: Any = None) -> _FakeResult:
            executed_sql.append(str(stmt))
            if "pg_stat_user_tables" in str(stmt):
                return _FakeResult([])
            return _FakeResult([{"total": 10, "missing": 0}])

        session = AsyncMock()
        session.execute = AsyncMock(side_effect=_fake_execute)
        session.commit = AsyncMock()

        report = asyncio.run(
            db_health.collect_health_report(
                session,
                run_analyze=True,
                dry_run=True,
                tables=("tracks", "artists"),
            )
        )

        assert report.mode == "dry-run"
        assert report.analyzed_tables == []
        assert report.planned_analyze_tables == ["tracks", "artists"]
        assert not any(sql.startswith("ANALYZE ") for sql in executed_sql)
        session.commit.assert_not_awaited()
        rendered = db_health.format_text_report(report)
        assert "DRY-RUN — would execute ANALYZE on: tracks, artists" in rendered

    def test_collect_health_report_analyze_executes_and_commits(self) -> None:
        executed_sql: list[str] = []

        async def _fake_execute(stmt: Any, params: Any = None) -> _FakeResult:
            executed_sql.append(str(stmt))
            if "pg_stat_user_tables" in str(stmt):
                return _FakeResult([])
            return _FakeResult([{"total": 50, "missing": 10}])

        session = AsyncMock()
        session.execute = AsyncMock(side_effect=_fake_execute)
        session.commit = AsyncMock()

        report = asyncio.run(
            db_health.collect_health_report(
                session,
                run_analyze=True,
                dry_run=False,
                tables=("tracks", "artists"),
            )
        )

        assert report.mode == "analyze"
        assert report.analyzed_tables == ["tracks", "artists"]
        assert report.planned_analyze_tables == []
        assert "ANALYZE tracks" in executed_sql
        assert "ANALYZE artists" in executed_sql
        session.commit.assert_awaited_once()

    def test_fetch_coverage_metrics_rolls_back_on_missing_column(self) -> None:
        async def _fake_execute(stmt: Any, params: Any = None) -> _FakeResult:
            if "image_url" in str(stmt):
                raise RuntimeError('column "image_url" does not exist')
            return _FakeResult([{"total": 20, "missing": 5}])

        session = AsyncMock()
        session.execute = AsyncMock(side_effect=_fake_execute)
        session.rollback = AsyncMock()

        metrics = asyncio.run(db_health.fetch_coverage_metrics(session))
        by_name = {item.metric: item for item in metrics}
        assert by_name["tracks.image_url"].error is not None
        assert "image_url" in by_name["tracks.image_url"].error
        assert by_name["track_features"].missing == 5
        assert by_name["track_features"].missing_pct == 25.0
        session.rollback.assert_awaited_once()

    def test_run_cli_json_output(self, capsys: pytest.CaptureFixture[str]) -> None:
        session = AsyncMock()
        session.execute = AsyncMock(
            side_effect=lambda stmt, params=None: (
                _FakeResult([])
                if "pg_stat_user_tables" in str(stmt)
                else _FakeResult([{"total": 40, "missing": 4}])
            )
        )
        session.commit = AsyncMock()
        factory = MagicMock(return_value=_FakeSessionContext(session))

        with patch.object(db_health, "async_session_factory", factory):
            rc = db_health.run_cli(["--dry-run", "--analyze", "--json"])

        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["mode"] == "dry-run"
        assert payload["analyzed_tables"] == []
        assert payload["planned_analyze_tables"] == list(db_health.CORE_TABLES)
        assert len(payload["coverage"]) == 6
