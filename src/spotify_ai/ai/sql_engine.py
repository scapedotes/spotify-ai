"""Natural Language to SQL query engine for Spotify listening analytics.

Pipeline:
  1. Generate SQL from a natural language question via LLM.
  2. Validate the SQL for safety (read-only, no destructive commands).
  3. Execute against PostgreSQL via SQLAlchemy async session.
  4. Pass results to the LLM for interpretation.
  5. Return a natural-language answer.

Usage::

    engine = NaturalLanguageQueryEngine()
    answer = await engine.ask("What are my top 10 artists of 2025?")
    print(answer)
"""

import json
import logging
import re
from typing import Any

import anyio
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, DataError, OperationalError, ProgrammingError

from spotify_ai.ai.client import LLMClient
from spotify_ai.db.schema_context import get_schema_context
from spotify_ai.db.session import async_session_factory

logger = logging.getLogger(__name__)


class DatabaseTimeoutError(RuntimeError):
    """Raised when a database query exceeds the stall timeout (15s)."""


class DatabaseUnavailableError(RuntimeError):
    """Raised when the database is offline or unreachable."""


# ---------------------------------------------------------------------------
# SQL generation prompt template
# ---------------------------------------------------------------------------

_SYSTEM_PROMPT_TPL = """You are a PostgreSQL query generator. Given a natural language question about Spotify listening history, generate a PostgreSQL query that answers it.

{schema}

RULES:
1. Return ONLY the raw SQL query — no markdown fences, no backticks, no explanations
2. Use table aliases for readability (lh, t, a, al, tf)
3. Use DATE(ts) for date-based filtering and grouping
4. Use ms_played / 3600000.0 to convert milliseconds to hours
5. Prefer materialized views (daily_listing, artist_affinity, hourly_patterns, platform_usage) for aggregate queries
6. Use ILIKE for case-insensitive text matching
7. Always use LIMIT 20 unless the user explicitly asks for more results
8. Use NOW() and INTERVAL for relative time queries like "last 7 days"
9. Never use DROP, DELETE, TRUNCATE, ALTER, CREATE, INSERT, UPDATE, MERGE, EXECUTE, or CALL
10. Assume the pgvector extension is loaded and available for use
"""

_INTERPRET_PROMPT_TPL = """The user asked: "{question}"

The SQL query executed was:
{sql}

The query returned these results:
{results}

Summarise the answer in a clear, natural way.  Include specific numbers and insights.  If there are many results, mention the top few.  Be concise but informative — the user is a Spotify listener who wants to understand their listening habits."""


# ---------------------------------------------------------------------------
# SQL validation
# ---------------------------------------------------------------------------

# Commands that are never allowed
_FORBIDDEN_KEYWORDS = re.compile(
    r"\b(DROP|DELETE|TRUNCATE|ALTER|CREATE|INSERT|UPDATE|MERGE|EXECUTE|CALL)\b",
    re.IGNORECASE,
)

# Only SELECT and WITH queries are allowed
_ALLOWED_START = re.compile(r"^\s*(SELECT|WITH)\s", re.IGNORECASE)


def _validate_sql(sql: str) -> bool:
    """Check that *sql* is a read-only query safe for execution.

    Returns ``True`` when the query starts with ``SELECT`` or ``WITH`` and
    contains no forbidden keywords.
    """
    stripped = sql.strip()
    if not stripped:
        return False
    if not _ALLOWED_START.match(stripped):
        return False
    return not _FORBIDDEN_KEYWORDS.search(stripped)


def _strip_fences(raw: str) -> str:
    """Remove markdown code fences (`` ```sql `` / `` ``` ``) from *raw*."""
    if "```" in raw:
        match = re.search(r"```(?:sql)?\s*\n?(.*?)```", raw, re.DOTALL)
        if match:
            return match.group(1).strip()
    return raw.strip()


def _result_to_text(rows: list[dict[str, Any]]) -> str:
    """Format query results as a compact JSON string for LLM consumption."""
    return json.dumps(rows[:30], default=str, indent=2)


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------


class NaturalLanguageQueryEngine:
    """Natural Language to SQL query engine.

    Wraps a two-step LLM pipeline: SQL generation followed by result
    interpretation.  SQL is validated for safety and executed against the
    configured PostgreSQL database via SQLAlchemy async sessions.

    Args:
        llm: An :class:`LLMClient` instance.  A default one is created when
            ``None``.
    """

    def __init__(self, llm: LLMClient | None = None) -> None:
        self.llm = llm or LLMClient()

    async def ask(
        self,
        question: str,
        context: list[dict[str, Any]] | None = None,
        show_sql: bool = False,
    ) -> str | dict[str, Any]:
        """Answer a natural language question about listening history.

        The returned value depends on *show_sql*:

        - When ``show_sql=False`` (default): returns the natural language
          answer string.
        - When ``show_sql=True``: returns a dict with ``answer`` and ``sql``
          keys.

        Args:
            question: The user's natural language question.
            context: Optional prior conversation turns to include for
                follow-up questions.
            show_sql: When ``True``, include the generated SQL in the return.

        Returns:
            A natural language string, or a dict with ``{"answer": …,
            "sql": …}`` when *show_sql* is ``True``.
        """
        try:
            sql = await self._generate_sql(question, context)
        except Exception as exc:
            logger.exception("SQL generation failed")
            msg = f"Failed to generate a SQL query: {exc}"
            return {"answer": msg, "sql": ""} if show_sql else msg

        if not sql or not _validate_sql(sql):
            msg = "Could not generate a valid SQL query for that question."
            return {"answer": msg, "sql": sql or ""} if show_sql else msg

        logger.info("Generated SQL: %s", sql[:300])

        try:
            rows = await self._execute_sql(sql)
        except DatabaseTimeoutError, DatabaseUnavailableError:
            raise
        except Exception as exc:
            logger.warning("SQL execution failed (attempt 1): %s", exc)
            # Retry once with the error fed back to the LLM
            sql = await self._retry_sql(question, sql, str(exc))
            if not sql or not _validate_sql(sql):
                msg = f"Query execution failed: {exc}"
                return {"answer": msg, "sql": sql or ""} if show_sql else msg
            try:
                rows = await self._execute_sql(sql)
            except DatabaseTimeoutError, DatabaseUnavailableError:
                raise
            except Exception as exc2:
                msg = f"Query execution failed: {exc2}"
                return {"answer": msg, "sql": sql} if show_sql else msg

        if not rows:
            msg = "No results found."
            return {"answer": msg, "sql": sql} if show_sql else msg

        try:
            answer = await self._interpret_results(question, sql, rows)
        except Exception as exc:
            logger.exception("Result interpretation failed")
            msg = f"Results retrieved but interpretation failed: {exc}"
            return {"answer": msg, "sql": sql} if show_sql else msg

        logger.info("Answer length: %d chars", len(answer))
        if show_sql:
            return {"answer": answer, "sql": sql}
        return answer

    # ── Pipeline steps ────────────────────────────────────────────────────

    async def _generate_sql(
        self,
        question: str,
        context: list[dict[str, Any]] | None,
    ) -> str:
        """Step 1: Ask the LLM to produce a SQL query."""
        schema = get_schema_context()
        system = _SYSTEM_PROMPT_TPL.format(schema=schema)

        messages: list[dict[str, Any]] = list(context) if context else []
        messages.append(
            {
                "role": "user",
                "content": f"Question: {question}\n\n"
                f"Generate a PostgreSQL query to answer this question.",
            }
        )

        raw = await self.llm.invoke(system, messages, max_tokens=4096)
        return _strip_fences(raw)

    async def _retry_sql(
        self,
        question: str,
        previous_sql: str,
        error: str,
    ) -> str:
        """Re-prompt the LLM to fix a broken SQL query."""
        schema = get_schema_context()
        system = _SYSTEM_PROMPT_TPL.format(schema=schema)

        messages = [
            {
                "role": "user",
                "content": (
                    f"Question: {question}\n\n"
                    f"The previous query failed:\n```sql\n{previous_sql}\n```\n\n"
                    f"Error: {error}\n\n"
                    f"Fix the query and return only the corrected SQL."
                ),
            },
        ]
        raw = await self.llm.invoke(system, messages, max_tokens=4096)
        return _strip_fences(raw)

    async def _execute_sql(self, sql: str) -> list[dict[str, Any]]:
        """Step 2: Execute the generated SQL against PostgreSQL.

        Returns a list of dicts (column name -> value) for each result row.
        Raises on execution failure.
        """
        try:
            with anyio.fail_after(15.0):
                async with async_session_factory() as session:
                    result = await session.execute(text(sql))
                    rows = result.fetchall()
                    if not rows:
                        return []
                    columns = list(result.keys())
                    return [dict(zip(columns, row, strict=False)) for row in rows]
        except TimeoutError as exc:
            logger.error("SQL query execution exceeded 15.0s timeout: %s", sql[:100])
            raise DatabaseTimeoutError("Database timeout / service degraded") from exc
        except ProgrammingError, DataError:
            raise
        except (OperationalError, DBAPIError) as exc:
            logger.error("Database unavailable during SQL execution: %s", exc)
            raise DatabaseUnavailableError(
                "Database timeout / service degraded"
            ) from exc

    async def _interpret_results(
        self,
        question: str,
        sql: str,
        rows: list[dict[str, Any]],
    ) -> str:
        """Step 3: Ask the LLM to explain the query results in natural language."""
        prompt = _INTERPRET_PROMPT_TPL.format(
            question=question,
            sql=sql,
            results=_result_to_text(rows),
        )

        return await self.llm.invoke(
            "You are a data analyst explaining query results to a Spotify user. "
            "Be concise, informative, and friendly.",
            [{"role": "user", "content": prompt}],
            max_tokens=2048,
        )
