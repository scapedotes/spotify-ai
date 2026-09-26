"""Background API enrichment pipeline."""

from spotify_ai.enrichment.pipeline import EnrichmentPipeline, EnrichmentResult

# Re-export scraper types for convenient access.
from spotify_ai.enrichment.scrapers import (
    BaseScraper,
    PitchforkScraper,
    PodcastRssScraper,
    ScraperResult,
    ScraperService,
    TrapRadioScraper,
)
from spotify_ai.enrichment.track_stats_service import TrackStatsService
from spotify_ai.enrichment.vibe_vector_service import VibeVectorService

__all__ = [
    "BaseScraper",
    "EnrichmentPipeline",
    "EnrichmentResult",
    "PitchforkScraper",
    "PodcastRssScraper",
    "ScraperResult",
    "ScraperService",
    "TrackStatsService",
    "TrapRadioScraper",
    "VibeVectorService",
]
