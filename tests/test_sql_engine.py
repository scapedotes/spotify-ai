"""Tests for NaturalLanguageQueryEngine — NL-to-SQL pipeline."""

from unittest.mock import AsyncMock, MagicMock, patch


from spotify_ai.ai.sql_engine import (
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


# Need json for the truncation test
import json  # noqa: E402
