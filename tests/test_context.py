"""Tests for ConversationManager — in-memory conversation history."""

from spotify_ai.ai.context import ConversationManager


class TestConversationManager:
    """Verify ConversationManager session history management."""

    def test_add_turn_appends_user_and_assistant(self) -> None:
        manager = ConversationManager()
        manager.add_turn("session-1", "Hello", "Hi there!")
        history = manager._sessions["session-1"]
        assert len(history) == 2
        assert history[0] == {"role": "user", "content": "Hello"}
        assert history[1] == {"role": "assistant", "content": "Hi there!"}

    def test_add_turn_multiple_turns(self) -> None:
        manager = ConversationManager()
        manager.add_turn("s1", "Q1", "A1")
        manager.add_turn("s1", "Q2", "A2")
        manager.add_turn("s1", "Q3", "A3")
        assert len(manager._sessions["s1"]) == 6

    def test_get_context_returns_last_n_turns(self) -> None:
        manager = ConversationManager()
        for i in range(5):
            manager.add_turn("s1", f"Q{i}", f"A{i}")
        ctx = manager.get_context("s1", n_last=2)
        # 2 turns = 4 messages
        assert len(ctx) == 4
        assert ctx[0] == {"role": "user", "content": "Q3"}
        assert ctx[-1] == {"role": "assistant", "content": "A4"}

    def test_get_context_n_last_zero_returns_full_history(self) -> None:
        manager = ConversationManager()
        for i in range(3):
            manager.add_turn("s1", f"Q{i}", f"A{i}")
        ctx = manager.get_context("s1", n_last=0)
        assert len(ctx) == 6

    def test_get_context_n_last_negative_returns_full_history(self) -> None:
        manager = ConversationManager()
        manager.add_turn("s1", "Q", "A")
        ctx = manager.get_context("s1", n_last=-1)
        assert len(ctx) == 2

    def test_get_context_unknown_session_returns_empty_list(self) -> None:
        manager = ConversationManager()
        ctx = manager.get_context("nonexistent")
        assert ctx == []

    def test_get_context_empty_session_returns_empty_list(self) -> None:
        manager = ConversationManager()
        ctx = manager.get_context("empty-session")
        assert ctx == []

    def test_get_history_returns_turn_summaries(self) -> None:
        manager = ConversationManager()
        manager.add_turn("s1", "Question 1", "Answer 1")
        manager.add_turn("s1", "Question 2", "Answer 2")
        history = manager.get_history("s1")
        assert len(history) == 2
        assert history[0] == {"question": "Question 1", "answer": "Answer 1", "turn": 1}
        assert history[1] == {"question": "Question 2", "answer": "Answer 2", "turn": 2}

    def test_get_history_respects_limit(self) -> None:
        manager = ConversationManager()
        for i in range(10):
            manager.add_turn("s1", f"Q{i}", f"A{i}")
        history = manager.get_history("s1", limit=3)
        assert len(history) == 3

    def test_get_history_unknown_session_returns_empty_list(self) -> None:
        manager = ConversationManager()
        assert manager.get_history("nonexistent") == []

    def test_clear_removes_session_data(self) -> None:
        manager = ConversationManager()
        manager.add_turn("s1", "Q", "A")
        assert "s1" in manager._sessions
        manager.clear("s1")
        assert "s1" not in manager._sessions

    def test_clear_nonexistent_session_does_not_raise(self) -> None:
        manager = ConversationManager()
        manager.clear("nonexistent")  # should not raise

    def test_active_sessions(self) -> None:
        manager = ConversationManager()
        assert manager.active_sessions == []
        manager.add_turn("s1", "Q", "A")
        manager.add_turn("s2", "Q", "A")
        assert sorted(manager.active_sessions) == ["s1", "s2"]

    def test_get_context_returns_correct_turns_after_multiple_adds(self) -> None:
        manager = ConversationManager()
        manager.add_turn("s1", "Q1", "A1")
        ctx = manager.get_context("s1", n_last=1)
        assert len(ctx) == 2
        assert ctx[0]["content"] == "Q1"
        assert ctx[1]["content"] == "A1"

    def test_sessions_are_isolated(self) -> None:
        manager = ConversationManager()
        manager.add_turn("s1", "Q1", "A1")
        manager.add_turn("s2", "Q2", "A2")
        ctx1 = manager.get_context("s1")
        ctx2 = manager.get_context("s2")
        assert len(ctx1) == 2
        assert len(ctx2) == 2
        assert ctx1[0]["content"] == "Q1"
        assert ctx2[0]["content"] == "Q2"
