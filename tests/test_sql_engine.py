"""Tests for NaturalLanguageQueryEngine — NL-to-SQL pipeline."""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import anyio
import pytest
from sqlalchemy.exc import DBAPIError, DataError, OperationalError, ProgrammingError

from spotify_ai.ai.sql_engine import (
    DatabaseTimeoutError,
    DatabaseUnavailableError,
    NaturalLanguageQueryEngine,
    _result_to_text,
    _strip_fences,
    _validate_sql,
)


class TestSQLValidation:
    """Verify _validate_sql rejects dangerous queries."""

    def test_valid_select(self) -> None:
        assert _validate_sql("SELECT * FROM tracks LIMIT 10") is True

    def test_valid_with(self) -> None:
        assert (
            _validate_sql("WITH top AS (SELECT * FROM tracks) SELECT * FROM top")
            is True
        )

    def test_empty_string(self) -> None:
        assert _validate_sql("") is False

    def test_whitespace_only(self) -> None:
        assert _validate_sql("   ") is False

    def test_forbidden_drop(self) -> None:
        assert _validate_sql("DROP TABLE tracks") is False

    def test_forbidden_delete(self) -> None:
        assert _validate_sql("DELETE FROM tracks WHERE id = 1") is False

    def test_forbidden_insert(self) -> None:
        assert _validate_sql("INSERT INTO tracks VALUES (1)") is False

    def test_forbidden_update(self) -> None:
        assert _validate_sql("UPDATE tracks SET name = 'x'") is False

    def test_forbidden_alter(self) -> None:
        assert _validate_sql("ALTER TABLE tracks ADD COLUMN x INT") is False

    def test_forbidden_truncate(self) -> None:
        assert _validate_sql("TRUNCATE TABLE tracks") is False

    def test_forbidden_create(self) -> None:
        assert _validate_sql("CREATE TABLE x (id INT)") is False

    def test_forbidden_merge(self) -> None:
        assert _validate_sql("MERGE INTO tracks USING ...") is False

    def test_forbidden_execute(self) -> None:
        assert _validate_sql("EXECUTE some_proc") is False

    def test_forbidden_call(self) -> None:
        assert _validate_sql("CALL some_proc()") is False

    def test_select_with_forbidden_keyword(self) -> None:
        """A SELECT that contains a forbidden keyword should be rejected."""
        assert _validate_sql("SELECT * FROM tracks; DROP TABLE users") is False

    def test_select_with_comment_containing_forbidden(self) -> None:
        """Comments with forbidden keywords should still be rejected."""
        assert _validate_sql("SELECT * FROM tracks -- DROP TABLE") is False


class TestStripFences:
    """Verify _strip_fences removes markdown code fences."""

    def test_no_fences(self) -> None:
        assert _strip_fences("SELECT 1") == "SELECT 1"

    def test_sql_fences(self) -> None:
        raw = "```sql\nSELECT * FROM tracks\n```"
        assert _strip_fences(raw) == "SELECT * FROM tracks"

    def test_plain_fences(self) -> None:
        raw = "```\nSELECT 1\n```"
        assert _strip_fences(raw) == "SELECT 1"

    def test_fences_with_extra_text(self) -> None:
        raw = "Here is your query:\n```sql\nSELECT 1\n```\nLet me know if..."
        assert _strip_fences(raw) == "SELECT 1"

    def test_fences_with_newlines(self) -> None:
        raw = "```\n\nSELECT *\nFROM tracks\n\n```"
        assert _strip_fences(raw) == "SELECT *\nFROM tracks"


class TestResultToText:
    """Verify _result_to_text formats results as JSON."""

    def test_empty_list(self) -> None:
        assert _result_to_text([]) == "[]"

    def test_simple_rows(self) -> None:
        rows = [{"artist": "The Weeknd", "plays": 42}]
        text = _result_to_text(rows)
        assert '"The Weeknd"' in text
        assert "42" in text

    def test_truncates_at_30_rows(self) -> None:
        rows = [{"i": i} for i in range(50)]
        text = _result_to_text(rows)
        assert len(json.loads(text)) == 30


class TestNaturalLanguageQueryEngine:
    """Verify NaturalLanguageQueryEngine initialization and ask pipeline."""

    def test_init_creates_default_llm(self) -> None:
        engine = NaturalLanguageQueryEngine(llm=None)
        assert engine.llm is not None

    def test_init_accepts_custom_llm(self) -> None:
        mock_llm = MagicMock()
        engine = NaturalLanguageQueryEngine(llm=mock_llm)
        assert engine.llm is mock_llm

    def test_ask_returns_error_message_on_sql_generation_failure(self) -> None:
        mock_llm = MagicMock()
        mock_llm.invoke = AsyncMock(side_effect=Exception("LLM error"))
        engine = NaturalLanguageQueryEngine(llm=mock_llm)

        async def run():
            result = await engine.ask("top artists")
            assert "Failed to generate" in result
            assert "LLM error" in result

        import asyncio

        asyncio.run(run())

    def test_ask_show_sql_returns_dict_on_sql_generation_failure(self) -> None:
        mock_llm = MagicMock()
        mock_llm.invoke = AsyncMock(side_effect=Exception("LLM error"))
        engine = NaturalLanguageQueryEngine(llm=mock_llm)

        async def run():
            result = await engine.ask("top artists", show_sql=True)
            assert isinstance(result, dict)
            assert "answer" in result
            assert "sql" in result
            assert "Failed to generate" in result["answer"]

        import asyncio

        asyncio.run(run())

    def test_ask_returns_no_results_message_when_rows_empty(self) -> None:
        mock_llm = MagicMock()
        # First invoke for SQL generation
        mock_llm.invoke = AsyncMock(return_value="SELECT * FROM tracks WHERE 1=0")
        engine = NaturalLanguageQueryEngine(llm=mock_llm)

        async def run():
            with patch.object(engine, "_execute_sql", return_value=[]):
                result = await engine.ask("nonexistent data")
                assert result == "No results found."

        import asyncio

        asyncio.run(run())

    def test_ask_returns_no_results_with_show_sql(self) -> None:
        mock_llm = MagicMock()
        mock_llm.invoke = AsyncMock(return_value="SELECT * FROM tracks WHERE 1=0")
        engine = NaturalLanguageQueryEngine(llm=mock_llm)

        async def run():
            with patch.object(engine, "_execute_sql", return_value=[]):
                result = await engine.ask("nonexistent data", show_sql=True)
                assert isinstance(result, dict)
                assert result["answer"] == "No results found."
                assert "SELECT" in result["sql"]

        import asyncio

        asyncio.run(run())

    def test_ask_passes_context_to_llm(self) -> None:
        mock_llm = MagicMock()
        mock_llm.invoke = AsyncMock(return_value="SELECT 1")
        engine = NaturalLanguageQueryEngine(llm=mock_llm)

        context = [
            {"role": "user", "content": "previous question"},
            {"role": "assistant", "content": "previous answer"},
        ]

        async def run():
            with patch.object(engine, "_execute_sql", return_value=[{"col": "val"}]):
                with patch.object(
                    engine, "_interpret_results", return_value="interpreted"
                ):
                    result = await engine.ask("follow-up", context=context)
                    assert result == "interpreted"
                    # Verify context was passed to LLM
                    call_args = mock_llm.invoke.call_args_list[0]
                    messages = call_args[0][1]
                    assert len(messages) == 2 + 1  # context (2) + new question

        import asyncio

        asyncio.run(run())


class TestExecuteSQL:
    """Directly exercise _execute_sql without mocking the method or bypassing anyio.fail_after."""

    @pytest.mark.asyncio
    async def test_execute_sql_success_with_rows(self) -> None:
        """Verify _execute_sql successfully executes query and maps row columns to dict."""
        engine = NaturalLanguageQueryEngine(llm=MagicMock())
        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.fetchall.return_value = [
            ("Bohemian Rhapsody", 150),
            ("Yesterday", 85),
        ]
        mock_result.keys.return_value = ["track_name", "play_count"]
        mock_session.execute = AsyncMock(return_value=mock_result)

        mock_factory = MagicMock()
        mock_factory.return_value.__aenter__.return_value = mock_session

        with patch("spotify_ai.ai.sql_engine.async_session_factory", mock_factory):
            rows = await engine._execute_sql(
                "SELECT track_name, play_count FROM tracks LIMIT 2"
            )

        assert rows == [
            {"track_name": "Bohemian Rhapsody", "play_count": 150},
            {"track_name": "Yesterday", "play_count": 85},
        ]
        mock_session.execute.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_execute_sql_empty_results(self) -> None:
        """Verify _execute_sql returns empty list when query yields no rows."""
        engine = NaturalLanguageQueryEngine(llm=MagicMock())
        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.fetchall.return_value = []
        mock_session.execute = AsyncMock(return_value=mock_result)

        mock_factory = MagicMock()
        mock_factory.return_value.__aenter__.return_value = mock_session

        with patch("spotify_ai.ai.sql_engine.async_session_factory", mock_factory):
            rows = await engine._execute_sql("SELECT * FROM tracks WHERE 1=0")

        assert rows == []
        mock_session.execute.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_execute_sql_timeout_error_raises_database_timeout_error(
        self,
    ) -> None:
        """Verify TimeoutError during execution raises DatabaseTimeoutError."""
        engine = NaturalLanguageQueryEngine(llm=MagicMock())
        mock_session = AsyncMock()
        mock_session.execute.side_effect = TimeoutError(
            "Simulated timeout during query execution"
        )

        mock_factory = MagicMock()
        mock_factory.return_value.__aenter__.return_value = mock_session

        with patch("spotify_ai.ai.sql_engine.async_session_factory", mock_factory):
            with pytest.raises(
                DatabaseTimeoutError, match="Database timeout / service degraded"
            ):
                await engine._execute_sql("SELECT pg_sleep(30)")

    @pytest.mark.asyncio
    async def test_execute_sql_anyio_cancel_scope_timeout(self) -> None:
        """Verify real anyio.fail_after cancel scope expires on slow queries and triggers DatabaseTimeoutError."""
        real_fail_after = anyio.fail_after

        engine = NaturalLanguageQueryEngine(llm=MagicMock())
        mock_session = AsyncMock()

        async def slow_execute(*args, **kwargs):
            await anyio.sleep(0.05)

        mock_session.execute = slow_execute

        mock_factory = MagicMock()
        mock_factory.return_value.__aenter__.return_value = mock_session

        with (
            patch("spotify_ai.ai.sql_engine.async_session_factory", mock_factory),
            patch(
                "spotify_ai.ai.sql_engine.anyio.fail_after",
                side_effect=lambda _: real_fail_after(0.01),
            ),
            pytest.raises(
                DatabaseTimeoutError, match="Database timeout / service degraded"
            ),
        ):
            await engine._execute_sql("SELECT pg_sleep(30)")

    @pytest.mark.asyncio
    async def test_execute_sql_operational_error_raises_database_unavailable_error(
        self,
    ) -> None:
        """Verify OperationalError (e.g. connection refused) raises DatabaseUnavailableError."""
        engine = NaturalLanguageQueryEngine(llm=MagicMock())
        mock_session = AsyncMock()
        mock_session.execute.side_effect = OperationalError(
            "could not connect to server", params=None, orig=Exception()
        )

        mock_factory = MagicMock()
        mock_factory.return_value.__aenter__.return_value = mock_session

        with patch("spotify_ai.ai.sql_engine.async_session_factory", mock_factory):
            with pytest.raises(
                DatabaseUnavailableError, match="Database timeout / service degraded"
            ):
                await engine._execute_sql("SELECT 1")

    @pytest.mark.asyncio
    async def test_execute_sql_dbapi_error_raises_database_unavailable_error(
        self,
    ) -> None:
        """Verify DBAPIError raises DatabaseUnavailableError."""
        engine = NaturalLanguageQueryEngine(llm=MagicMock())
        mock_session = AsyncMock()
        mock_session.execute.side_effect = DBAPIError(
            "database interface error", params=None, orig=Exception()
        )

        mock_factory = MagicMock()
        mock_factory.return_value.__aenter__.return_value = mock_session

        with patch("spotify_ai.ai.sql_engine.async_session_factory", mock_factory):
            with pytest.raises(
                DatabaseUnavailableError, match="Database timeout / service degraded"
            ):
                await engine._execute_sql("SELECT 1")

    @pytest.mark.asyncio
    async def test_execute_sql_programming_error_bubbles_without_mapping_to_unavailable(
        self,
    ) -> None:
        """Verify ProgrammingError (SQL syntax/schema error) bubbles up directly to allow retry."""
        engine = NaturalLanguageQueryEngine(llm=MagicMock())
        mock_session = AsyncMock()
        mock_session.execute.side_effect = ProgrammingError(
            "SELECT bad_column FROM tracks",
            params=None,
            orig=Exception('column "bad_column" does not exist'),
        )

        mock_factory = MagicMock()
        mock_factory.return_value.__aenter__.return_value = mock_session

        with patch("spotify_ai.ai.sql_engine.async_session_factory", mock_factory):
            with pytest.raises(
                ProgrammingError, match='column "bad_column" does not exist'
            ):
                await engine._execute_sql("SELECT bad_column FROM tracks")

    @pytest.mark.asyncio
    async def test_execute_sql_data_error_bubbles_without_mapping_to_unavailable(
        self,
    ) -> None:
        """Verify DataError (e.g. division by zero) bubbles up directly to allow retry."""
        engine = NaturalLanguageQueryEngine(llm=MagicMock())
        mock_session = AsyncMock()
        mock_session.execute.side_effect = DataError(
            "SELECT 1/0",
            params=None,
            orig=Exception("division by zero"),
        )

        mock_factory = MagicMock()
        mock_factory.return_value.__aenter__.return_value = mock_session

        with patch("spotify_ai.ai.sql_engine.async_session_factory", mock_factory):
            with pytest.raises(DataError, match="division by zero"):
                await engine._execute_sql("SELECT 1/0")

    @pytest.mark.asyncio
    async def test_ask_retries_sql_on_programming_error_and_succeeds(self) -> None:
        """Verify that when the initial query fails with ProgrammingError, ask() invokes _retry_sql and succeeds."""
        mock_llm = MagicMock()
        mock_llm.invoke = AsyncMock(
            side_effect=[
                "SELECT bad_col FROM tracks",  # Step 1: Initial query (fails)
                "SELECT good_col FROM tracks",  # Step 2: _retry_sql corrected query (succeeds)
                "Here are your tracks!",  # Step 3: _interpret_results
            ]
        )
        engine = NaturalLanguageQueryEngine(llm=mock_llm)

        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.fetchall.return_value = [("Bohemian Rhapsody",)]
        mock_result.keys.return_value = ["good_col"]

        mock_session.execute = AsyncMock(
            side_effect=[
                ProgrammingError(
                    "SELECT bad_col FROM tracks",
                    params=None,
                    orig=Exception('column "bad_col" does not exist'),
                ),
                mock_result,
            ]
        )
        mock_factory = MagicMock()
        mock_factory.return_value.__aenter__.return_value = mock_session

        with patch("spotify_ai.ai.sql_engine.async_session_factory", mock_factory):
            result = await engine.ask("Show my tracks")

        assert result == "Here are your tracks!"
        assert mock_llm.invoke.await_count == 3
        # Verify retry prompt contains the previous query and error message
        retry_call_args = mock_llm.invoke.await_args_list[1]
        retry_prompt = retry_call_args[0][1][0]["content"]
        assert 'column "bad_col" does not exist' in retry_prompt
        assert "SELECT bad_col FROM tracks" in retry_prompt

    @pytest.mark.asyncio
    async def test_ask_returns_error_message_when_retry_also_fails(self) -> None:
        """Verify ask() returns a graceful error message when both initial query and retry fail."""
        mock_llm = MagicMock()
        mock_llm.invoke = AsyncMock(
            side_effect=[
                "SELECT bad_col_1 FROM tracks",
                "SELECT bad_col_2 FROM tracks",
            ]
        )
        engine = NaturalLanguageQueryEngine(llm=mock_llm)

        mock_session = AsyncMock()
        mock_session.execute = AsyncMock(
            side_effect=[
                ProgrammingError(
                    "SELECT bad_col_1 FROM tracks",
                    params=None,
                    orig=Exception('column "bad_col_1" does not exist'),
                ),
                ProgrammingError(
                    "SELECT bad_col_2 FROM tracks",
                    params=None,
                    orig=Exception('column "bad_col_2" does not exist'),
                ),
            ]
        )
        mock_factory = MagicMock()
        mock_factory.return_value.__aenter__.return_value = mock_session

        with patch("spotify_ai.ai.sql_engine.async_session_factory", mock_factory):
            result = await engine.ask("Show my tracks")

        assert "Query execution failed:" in result
        assert "bad_col_2" in result

    @pytest.mark.asyncio
    async def test_ask_reraises_database_unavailable_during_retry(self) -> None:
        """Verify DatabaseUnavailableError is re-raised if connection drops during retry."""
        mock_llm = MagicMock()
        mock_llm.invoke = AsyncMock(
            side_effect=[
                "SELECT bad_col_1 FROM tracks",
                "SELECT good_col FROM tracks",
            ]
        )
        engine = NaturalLanguageQueryEngine(llm=mock_llm)

        mock_session = AsyncMock()
        mock_session.execute = AsyncMock(
            side_effect=[
                ProgrammingError(
                    "SELECT bad_col_1 FROM tracks",
                    params=None,
                    orig=Exception('column "bad_col_1" does not exist'),
                ),
                OperationalError(
                    "could not connect to server",
                    params=None,
                    orig=Exception("connection refused"),
                ),
            ]
        )
        mock_factory = MagicMock()
        mock_factory.return_value.__aenter__.return_value = mock_session

        with patch("spotify_ai.ai.sql_engine.async_session_factory", mock_factory):
            with pytest.raises(DatabaseUnavailableError):
                await engine.ask("Show my tracks")
