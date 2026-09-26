"""Fallback handler for unknown/general-chat intents."""

from typing import Any

from spotify_ai.ai.client import LLMClient
from spotify_ai.ai.handlers import HandlerBase, HandlerResult, Intent


class FallbackHandler(HandlerBase):
    """Handle unknown intents — general chat fallback.

    Uses the LLM to respond conversationally. When the user asks about
    listening data, the system prompt directs them to ask a specific
    data question.
    """

    def __init__(self, llm: LLMClient) -> None:
        super().__init__(llm)

    async def execute(self, params: dict[str, Any]) -> HandlerResult:
        """Generate a conversational response.

        Args:
            params: Must include ``question`` (str).

        Returns:
            A HandlerResult with the LLM response text.
        """
        question = params.get("question", "")

        response = await self.llm.invoke(
            "You are a helpful Spotify analytics assistant. "
            "Answer the user's question conversationally. If they ask about "
            "their listening data, direct them to ask a specific question.",
            [{"role": "user", "content": question}],
            max_tokens=1024,
        )

        return HandlerResult(
            intent=Intent.UNKNOWN,
            context={"question": question, "response": response},
            answer=response,
        )
