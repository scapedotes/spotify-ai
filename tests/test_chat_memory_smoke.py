"""TASK-010 · real chat/memory smoke harness assertions (no browser needed)."""

import json

from scripts.chat_memory_smoke import (
    evaluate_layout,
    extract_memory_provenance,
    history_contains_turn,
    parse_sse_events,
)


class TestSseParsing:
    def test_parses_data_events_and_ignores_comments(self) -> None:
        body = (
            ": meta {}\n\n"
            'data: {"type": "intent", "content": "query_db"}\n\n'
            'data: {"type": "text", "content": "Hello"}\n\n'
            'data: {"type": "done"}\n\n'
        )
        events = parse_sse_events(body)
        assert [event["type"] for event in events] == ["intent", "text", "done"]

    def test_unparseable_payload_is_marked(self) -> None:
        events = parse_sse_events("data: not-json\n\n")
        assert events == [{"type": "unparseable", "content": "not-json"}]


class TestMemoryProvenance:
    def test_extracts_source_fallback_and_memory_used(self) -> None:
        events = [
            {
                "type": "memory_used",
                "content": json.dumps({"count": 2, "memories": []}),
            },
            {
                "type": "memory_status",
                "content": json.dumps(
                    {
                        "source": "hindsight",
                        "fallback_reason": None,
                        "bank": "spotify-ai",
                    }
                ),
            },
        ]
        result = extract_memory_provenance(events)
        assert result["source"] == "hindsight"
        assert result["fallback_reason"] is None
        assert result["memory_used_count"] == 2
        assert result["provenance_ok"] is True

    def test_unknown_or_missing_source_is_not_provenance(self) -> None:
        assert extract_memory_provenance([])["provenance_ok"] is False
        bad = extract_memory_provenance(
            [{"type": "memory_status", "content": '{"source": "mystery"}'}]
        )
        assert bad["provenance_ok"] is False


class TestHistoryCheck:
    def test_finds_question_and_answer_in_history(self) -> None:
        history = [
            {"question": "What are my top tracks?", "answer": "Here are your tracks."}
        ]
        assert history_contains_turn(
            history,
            question="What are my top tracks?",
            answer_snippet="Here are your tracks.",
        )
        assert not history_contains_turn(
            history,
            question="A different question",
            answer_snippet="Here are your tracks.",
        )
        assert not history_contains_turn(
            [],
            question="What are my top tracks?",
            answer_snippet="Here",
        )


class TestLayoutChecks:
    def test_no_overflow_and_visible_composer_passes(self) -> None:
        result = evaluate_layout(
            {
                "inner_width": 390,
                "scroll_width": 390,
                "input_visible": True,
                "send_visible": True,
            }
        )
        assert result["ok"] is True

    def test_horizontal_overflow_or_missing_composer_fails(self) -> None:
        overflow = evaluate_layout(
            {
                "inner_width": 390,
                "scroll_width": 430,
                "input_visible": True,
                "send_visible": True,
            }
        )
        assert overflow["no_horizontal_overflow"] is False
        assert overflow["ok"] is False
        hidden = evaluate_layout(
            {
                "inner_width": 390,
                "scroll_width": 390,
                "input_visible": False,
                "send_visible": False,
            }
        )
        assert hidden["composer_usable"] is False
        assert hidden["ok"] is False
