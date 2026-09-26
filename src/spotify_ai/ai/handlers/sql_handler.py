"""Handler for natural-language-to-SQL queries about listening history."""

from typing import Any

from spotify_ai.ai.client import LLMClient
from spotify_ai.ai.handlers import HandlerBase, HandlerResult, Intent
from spotify_ai.ai.sql_engine import NaturalLanguageQueryEngine


class SQLQueryHandler(HandlerBase):
    """Handle NL-to-SQL queries by adapting the existing NaturalLanguageQueryEngine.

    Wraps the existing engine's ``ask()`` method and extracts SQL + answer
    into a ``HandlerResult``.
    """

    def __init__(self, llm: LLMClient) -> None:
        super().__init__(llm)
        self._engine = NaturalLanguageQueryEngine(llm=llm)

    async def execute(self, params: dict[str, Any]) -> HandlerResult:
        """Execute a natural language SQL query.

        Args:
            params: Must include ``question`` (str). May include
                ``context`` (list of prior message dicts).

        Returns:
            A HandlerResult with the SQL query and answer text.
        """
        question = params.get("question", "")
        context: list[dict[str, Any]] | None = params.get("context")

        result = await self._engine.ask(question, context=context, show_sql=True)

        if isinstance(result, dict):
            answer = result.get("answer", "")
            sql = result.get("sql", "")
        else:
            answer = str(result)
            sql = ""

        return HandlerResult(
            intent=Intent.QUERY_DB,
            context={"question": question, "answer": answer},
            sql=sql or None,
            answer=answer,
        )
