"""Scheduled batch jobs that run headless (Cloud Run Jobs).

The first member is the vibe-vector backfill (roadmap **B-10**), which unblocks
the playlist studio (``D-3``) and the discovery engine (``E-2``): both read
``semantic_vibe_vectors``, which today covers a small fraction of the played
catalogue (KI-009).

Modules here own their own cost accounting and never build a real embedder or a
database connection at import time, so the whole package is importable — and
the jobs are testable — on a machine with neither the ONNX weights nor a live
Postgres.
"""

from spotify_ai.jobs.discover_daily import (
    DISCOVER_KIND,
    DiscoverDailyJob,
    DailyList,
    DailyPick,
    latest_list,
    today_list,
)
from spotify_ai.jobs.weekly_digest import (
    DIGEST_KIND,
    DIGEST_SUBJECT,
    WeeklyDigest,
    WeeklyDigestJob,
    render_text,
)
from spotify_ai.jobs.vibe_backfill import (
    FIXTURE_VIBE_QUERIES,
    BackfillResult,
    BatchEmbedder,
    BatchEmbedding,
    CoverageStats,
    LlmVibeBatchEmbedder,
    VibeBackfillJob,
    vibe_search,
)

__all__ = [
    "DIGEST_KIND",
    "DIGEST_SUBJECT",
    "DISCOVER_KIND",
    "FIXTURE_VIBE_QUERIES",
    "BackfillResult",
    "BatchEmbedder",
    "BatchEmbedding",
    "CoverageStats",
    "DailyList",
    "DailyPick",
    "DiscoverDailyJob",
    "LlmVibeBatchEmbedder",
    "VibeBackfillJob",
    "WeeklyDigest",
    "WeeklyDigestJob",
    "latest_list",
    "render_text",
    "today_list",
    "vibe_search",
]
