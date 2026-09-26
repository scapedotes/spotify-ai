"""Fallback handler for unknown/general-chat intents.

The intent classifier is deliberately strict, so real data questions can land
here when the phrasing is unusual.  Rather than answering those from the model's
imagination, this handler first tries the natural-language SQL engine and only
falls back to a conversational reply when the question is not a data question or
the query returned nothing usable.
"""

from typing import Any

from spotify_ai.ai.client import LLMClient
from spotify_ai.ai.handlers import HandlerBase, HandlerResult, Intent
from spotify_ai.ai.sql_engine import NaturalLanguageQueryEngine

# Words that make a question a data question even when the classifier is unsure.
_DATA_MARKERS: tuple[str, ...] = (
    "how many",
    "how much",
    "how long",
    "how often",
    "most",
    "least",
    "top ",
    "count",
    "total",
    "average",
    "plays",
    "played",
    "listened",
    "listening",
    "hours",
    "minutes",
    "streak",
    "when did",
    "which year",
    "which artist",
    "which track",
    "which song",
    "which album",
    "which genre",
    "my top",
    "my most",
    "my history",
    "by year",
    "last year",
    "this year",
)

_UNHELPFUL_ANSWERS: tuple[str, ...] = (
    "could not generate a valid sql",
    "no results found",
    "query execution failed",
    "failed to generate a sql",
)


class FallbackHandler(HandlerBase):
    """Handle unknown intents — data question first, general chat second."""

    def __init__(self, llm: LLMClient) -> None:
        """Initialise the handler with a lazily built SQL engine."""
        super().__init__(llm)
        self._engine: NaturalLanguageQueryEngine | None = None

    @property
    def engine(self) -> NaturalLanguageQueryEngine:
        """Return the shared natural-language query engine."""
        if self._engine is None:
            self._engine = NaturalLanguageQueryEngine(llm=self.llm)
        return self._engine

    @staticmethod
    def looks_like_data_question(question: str) -> bool:
        """Return True when the text reads like a question about listening data."""
        lowered = question.lower()
        if any(marker in lowered for marker in _DATA_MARKERS):
            return True
        starters = (
            "how ",
            "what ",
            "which ",
            "who ",
            "when ",
            "where ",
            "did i ",
            "have i ",
        )
        return lowered.startswith(starters) and " my " in f" {lowered} "

    async def execute(self, params: dict[str, Any]) -> HandlerResult:
        """Answer from the database when possible, conversationally otherwise.

        Args:
            params: Must include ``question`` (str); ``context`` (list) is used
                for follow-up questions.

        Returns:
            A HandlerResult with the answer text.
        """
        question = params.get("question", "")
        context = params.get("context") or []

        if self.looks_like_data_question(question):
            try:
                answer = await self.engine.ask(question, context=context)
            except Exception:  # noqa: BLE001 — fall through to conversational
                answer = ""
            if isinstance(answer, str) and answer.strip():
                lowered = answer.lower()
                if not any(bad in lowered for bad in _UNHELPFUL_ANSWERS):
                    return HandlerResult(
                        intent=Intent.UNKNOWN,
                        context={"question": question, "route": "nl_sql"},
                        answer=answer,
                        sql=None,
                    )

        response = await self.llm.invoke(
            "You are a helpful Spotify analytics assistant embedded in the user's "
            "personal listening-history app. Answer conversationally and briefly. "
            "You do have access to their listening data through specialised "
            "questions, so never claim you cannot see their history — instead "
            "answer, or ask for the specific metric you need.",
            [{"role": "user", "content": question}],
            max_tokens=1024,
        )

        return HandlerResult(
            intent=Intent.UNKNOWN,
            context={"question": question, "response": response, "route": "chat"},
            answer=response,
        )
