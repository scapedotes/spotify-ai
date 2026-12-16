"""v0.2 enterprise overhaul — shared date window, platform families, chat telemetry."""

import asyncio
import json
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.analytics.date_windows import (
    normalize_window_days,
    trailing_window_bounds,
)
from spotify_ai.analytics.platforms import (
    PLATFORM_FAMILIES,
    classify_platform,
    clean_platform_name,
    normalize_platform_rows,
)
from spotify_ai.analytics.schemas import PlatformFamilyItem, PlatformUsageItem
from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.analytics.telemetry import SystemTelemetryTracker
from spotify_ai.db import queries
from spotify_ai.web import pages
from spotify_ai.web.build_info import build_info


class TestSharedDateWindow:
    def test_exact_n_calendar_days_inclusive(self) -> None:
        start, end = trailing_window_bounds(date(2026, 3, 31), 30)
        assert end == date(2026, 3, 31)
        assert (end - start).days == 29
        assert normalize_window_days(0) == 1
        assert trailing_window_bounds(date(2026, 3, 31), 1) == (
            date(2026, 3, 31),
            date(2026, 3, 31),
        )

    def test_daily_trend_and_skip_rate_use_exact_window(self) -> None:
        trend_sql = str(queries.get_daily_trend(days=30))
        assert "(:days - 1)" in trend_sql
        assert "INTERVAL '1' DAY * :days" not in trend_sql
        skip_sql = str(queries.get_daily_skip_rate(days=30))
        assert "(:days - 1)" in skip_sql

    def test_trailing_leaderboard_window_is_calendar_bounded(self) -> None:
        stmt = queries.get_top_artists(period_days=30, limit=5)
        sql = str(stmt)
        assert "INTERVAL '1' DAY * :period_days + INTERVAL '1' DAY" in sql
        assert "CAST(:data_anchor AS DATE)" in sql
        assert stmt.compile().params["data_anchor"] is None


class TestPlatformNormalization:
    def test_clean_unclosed_parenthesis_and_triple(self) -> None:
        assert clean_platform_name("Windows 10 (10.0.18362") == "Windows 10"
        assert (
            clean_platform_name("Partner Spotify Web Player;;1.0.0")
            == "Partner Spotify Web Player"
        )
        assert clean_platform_name("iOS 17.4 (iPhone15,2)") == "iOS 17.4"
        assert clean_platform_name("") == ""

    def test_families(self) -> None:
        assert classify_platform("ios") == "iOS"
        assert classify_platform("Android OS") == "Android"
        assert classify_platform("Windows 10 (10.0.18362; x64)") == "Windows"
        assert classify_platform("macOS 14.4") == "macOS"
        assert classify_platform("Linux") == "Linux"
        assert classify_platform("Google Cast (Chromecast)") == "Google Cast / TV"
        assert classify_platform("Partner Spotify Web Player;;1.0.0") == "Web Player"
        assert classify_platform("Sonos") == "Sonos / Smart Speakers"
        assert classify_platform("Unknown Device") == "Other"
        assert set(PLATFORM_FAMILIES) >= {
            "iOS",
            "Android",
            "Windows",
            "macOS",
            "Linux",
            "Google Cast / TV",
            "Web Player",
            "Sonos / Smart Speakers",
            "Other",
        }

    def test_rows_group_and_merge_devices(self) -> None:
        families, devices = normalize_platform_rows(
            [
                ("Windows 10 (10.0.18362; x64)", 50, 2.0),
                ("Windows 10 (10.0.18362; x64)", 25, 1.0),
                ("windows 11", 25, 1.0),
                ("iPhone", 60, 3.0),
            ]
        )
        assert [f.family for f in families] == ["Windows", "iOS"]
        assert families[0].plays == 100
        assert families[0].hours == 4.0
        assert len(families[0].devices) == 2
        assert devices[0].label == "Windows 10"

    def test_service_platform_families(self) -> None:
        session = MagicMock(spec=AsyncSession)
        svc = AnalyticsService(session)
        svc.platform_breakdown = AsyncMock(
            return_value=[
                PlatformUsageItem(
                    platform="Windows 10 (10.0.18362", plays=75, hours=2.0
                ),
                PlatformUsageItem(platform="iOS", plays=25, hours=1.0),
            ]
        )
        families = asyncio.run(svc.platform_families())
        assert isinstance(families[0], PlatformFamilyItem)
        assert families[0].family == "Windows"
        assert families[0].share == 75.0
        assert families[0].devices[0].label == "Windows 10"


class TestBuildInfo:
    def test_progress_ledger_is_reported(self) -> None:
        raw = json.loads(
            (Path(__file__).resolve().parents[1] / "PROGRESS.json").read_text(
                encoding="utf-8"
            )
        )
        info = build_info()
        assert info["version"] == "0.2.0"
        # The live audit ledger (not the dated 20/20/100% campaign record) is
        # what the shell reports.
        assert 0 <= info["percent"] <= 100
        assert info["percent"] == raw["percent_complete"]
        assert info["percent"] == round(
            raw["completed_tasks"] / raw["total_tasks"] * 100
        )
        assert info["completed_tasks"] == raw["completed_tasks"]
        assert info["total_tasks"] == raw["total_tasks"]
        assert info["remaining_tasks"] == raw["remaining_tasks"]
        assert info["completed_tasks"] + info["remaining_tasks"] == info["total_tasks"]
        assert info["roadmap_finished"] is (raw["percent_complete"] >= 100)
        assert info["updated_label"]

    def test_template_renders_the_updated_pill(self) -> None:
        template = pages.templates.get_template("base.html")
        html = template.render(
            request=type(
                "R",
                (),
                {
                    "url": type("U", (), {"path": "/"})(),
                    "cookies": {},
                    "query_params": {},
                },
            )(),
            current=type("C", (), {"id": "home", "label": "Home"})(),
            build_info=pages.build_info,
        )
        assert 'data-testid="build-info"' in html
        assert f"{pages.build_info()['percent']}%" in html


class TestHermesAndLiteLLMModels:
    def test_hermes_models_are_in_the_opencode_catalog(self) -> None:
        from spotify_ai.api.llm_routes import MODEL_CATALOG

        ocg = set(MODEL_CATALOG["opencode_go"])
        assert {"deepseek-v4.1-flash", "glm-5.3-flash", "glm-5.3"} <= ocg
        assert "mimo-v2.6-flash" in ocg

    def test_opencode_go_sends_its_session_header(self) -> None:
        from spotify_ai.ai.runtime_llm import PROVIDERS

        headers = PROVIDERS["opencode_go"].get("default_headers") or {}
        assert headers.get("x-opencode-session")

    def test_litellm_catalog_lists_live_gateway_models(self) -> None:
        from spotify_ai.api.llm_routes import MODEL_CATALOG

        litellm = set(MODEL_CATALOG["litellm"])
        assert {
            "gemini-4-hydrogen",
            "gemini-3.8-flash",
            "gemini-3.6-strict",
            "gemini-cascade",
            "ocg-deepseek-v4.1-flash",
        } <= litellm


class TestDeepUsageTelemetry:
    def test_percentiles_and_model_distribution(self) -> None:
        tracker = SystemTelemetryTracker()
        for ms, model in [(100, "a"), (200, "a"), (300, "b"), (400, "b")]:
            tracker.record_llm_call(10, 20, ms, model=model)
        tracker.record_llm_fallback("b")
        tracker.record_chat_turn(memories=2)
        summary = tracker.get_summary()["llm"]
        assert summary["total_calls"] == 4
        assert summary["model_distribution"] == {"a": 2, "b": 2}
        assert summary["p50_latency_ms"] in (200.0, 300.0)
        assert summary["p95_latency_ms"] == 400.0
        assert summary["fallback_calls"] == 1
        assert summary["chat_turns"] == 1
        assert summary["memories_saved"] == 2
