"""Tests for handler base protocol, types, and result dataclasses."""

from dataclasses import fields

from spotify_ai.ai.handlers import HandlerBase, HandlerResult, Intent, IntentResult


class TestIntent:
    """Verify the Intent enum has all required values."""

    def test_all_intents_present(self):
        values = {e.value for e in Intent}
        expected = {
            "query_db",
            "recommend",
            "search_artist",
            "search_web",
            "search_lyrics",
            "nostalgia",
            "gap_analysis",
            "store_memory",
            "recall_memory",
            "agentic_recommend",
            "create_playlist",
            "discover",
            "playback_control",
            "queue_curate",
            "taste",
            "unknown",
        }
        assert values == expected

    def test_is_str_enum(self):
        assert issubclass(Intent, str)


class TestIntentResult:
    """Verify IntentResult dataclass."""

    def test_fields(self):
        names = {f.name for f in fields(IntentResult)}
        assert names == {"intent", "confidence", "params"}

    def test_default_values(self):
        result = IntentResult(intent=Intent.UNKNOWN, confidence=0.0, params={})
        assert result.intent == Intent.UNKNOWN


class TestHandlerResult:
    """Verify HandlerResult dataclass."""

    def test_required_fields(self):
        names = {f.name for f in fields(HandlerResult)}
        assert "intent" in names
        assert "context" in names

    def test_optional_fields_default_none(self):
        result = HandlerResult(intent=Intent.UNKNOWN, context={})
        assert result.sql is None
        assert result.tool_calls is None
        assert result.memory_entries is None

    def test_can_set_optional_fields(self):
        result = HandlerResult(
            intent=Intent.QUERY_DB,
            context={"rows": []},
            sql="SELECT 1",
            tool_calls=[{"tool": "search"}],
            memory_entries=[{"text": "test"}],
        )
        assert result.sql == "SELECT 1"
        assert result.tool_calls == [{"tool": "search"}]
        assert result.memory_entries == [{"text": "test"}]


class TestHandlerBase:
    """Verify HandlerBase abstract interface."""

    def test_is_abstract(self):
        assert HandlerBase.__abstractmethods__ is not None
        assert "execute" in HandlerBase.__abstractmethods__
