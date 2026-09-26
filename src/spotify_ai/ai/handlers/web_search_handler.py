"""Handler for web search / knowledge requests.

Uses the LLM's training data to answer knowledge questions where
no real web search tool is connected yet.
"""

from typing import Any

from spotify_ai.ai.client import LLMClient
from spotify_ai.ai.handlers import HandlerBase, HandlerResult, Intent


class WebSearchHandler(HandlerBase):
    """Handle web search and knowledge queries.

    Currently uses the LLM's training data to answer knowledge questions,
    noted as a simulated web search until a dedicated web tool is connected.
    """

    def __init__(self, llm: LLMClient) -> None:
        super().__init__(llm)

    async def execute(self, params: dict[str, Any]) -> HandlerResult:
        """Answer a knowledge question using the LLM.

        Args:
            params: Must include ``query`` (str).

        Returns:
            A HandlerResult with the LLM's knowledge response.
        """
        query = params.get("query", "")

        search_prompt = (
            f"The user wants to search the web for: {query}\n"
            f"Provide a helpful response based on your training data, "
            f"noting this is an approximate answer since live web "
            f"search is not yet connected."
        )

        try:
            answer = await self.llm.invoke(
                "You are a helpful web search assistant.",
                [{"role": "user", "content": search_prompt}],
                max_tokens=1024,
            )
        except Exception as exc:
            answer = f"Web search unavailable: {exc}"

        return HandlerResult(
            intent=Intent.SEARCH_WEB,
            context={
                "query": query,
                "result": answer,
            },
            tool_calls=[{"tool": "web_search", "query": query}],
        )
