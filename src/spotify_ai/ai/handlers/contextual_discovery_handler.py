"""Handler for external cultural discovery — what's new and trending.

Calls the ScraperService orchestrator to run all configured external
scrapers (Pitchfork, Podcast RSS, Trap radio) and returns aggregated
cultural references.
"""

import logging
from typing import Any

from spotify_ai.ai.client import LLMClient
from spotify_ai.ai.handlers import HandlerBase, HandlerResult, Intent
from spotify_ai.db.session import async_session_factory
from spotify_ai.enrichment.scrapers import ScraperService

logger = logging.getLogger(__name__)


class ContextualDiscoveryHandler(HandlerBase):
    """Handle cultural discovery queries by running external scrapers.

    Triggers on intents like "what's new", "discover", "trending", "explore".
    Runs all configured scrapers (Pitchfork, Podcast RSS, Trap radio) and
    aggregates their findings into a discovery report.
    """

    def __init__(self, llm: LLMClient) -> None:
        super().__init__(llm)

    async def execute(self, params: dict[str, Any]) -> HandlerResult:
        """Run external scrapers and return cultural discovery results.

        Args:
            params: Must include ``question`` (str).

        Returns:
            A HandlerResult with aggregated scraper results and a
            summary of what was found.
        """
        question = params.get("question", "")
        limit = int(params.get("limit", 50))

        service = ScraperService()
        async with async_session_factory() as session:
            result = await service.run_all(session=session, limit=limit)

        return HandlerResult(
            intent=Intent.DISCOVER,
            context={
                "question": question,
                "artists_checked": result.artists_checked,
                "references_found": result.references_found,
                "references_stored": result.references_stored,
                "errors": result.errors,
                "details": result.details,
            },
        )
