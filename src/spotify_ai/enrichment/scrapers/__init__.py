"""External cultural reference scrapers.

Scrapers fetch cultural context about artists from external sources
(Pitchfork album reviews, podcast RSS feeds, trap radio playlists)
and store references in the ``cultural_references`` table.
"""

from spotify_ai.enrichment.scrapers.base import BaseScraper, ScraperResult
from spotify_ai.enrichment.scrapers.billboard import BillboardScraper
from spotify_ai.enrichment.scrapers.pitchfork import PitchforkScraper
from spotify_ai.enrichment.scrapers.pitchfork_bnm import PitchforkBNMScraper
from spotify_ai.enrichment.scrapers.podcast_rss import PodcastRssScraper
from spotify_ai.enrichment.scrapers.scraper_service import ScraperService
from spotify_ai.enrichment.scrapers.spotify_listeners import SpotifyListenersScraper
from spotify_ai.enrichment.scrapers.spotify_viral import SpotifyViralScraper
from spotify_ai.enrichment.scrapers.trap_radio import TrapRadioScraper

__all__ = [
    "BaseScraper",
    "BillboardScraper",
    "PitchforkScraper",
    "PitchforkBNMScraper",
    "PodcastRssScraper",
    "ScraperResult",
    "ScraperService",
    "SpotifyListenersScraper",
    "SpotifyViralScraper",
    "TrapRadioScraper",
]
