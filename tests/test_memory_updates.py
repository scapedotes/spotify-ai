"""The memory row's display shape, which both memory surfaces now share.

S4 added ``text``/``category``/``confidence`` to retrieval rows and taught the
injector to publish ``{id, text, category, confidence}``.  That is an additive
change — the store's own keys stay, because ``MemoryStore``, the rebuild rail
and the journal all read ``memory_text``/``memory_type`` — and this file is the
guard that it stays additive and stays consistent between the two.
"""

from datetime import UTC, datetime

from spotify_ai.ai.memory.injector import _payload
from spotify_ai.ai.memory.retrieval import _base_row

_ROW = {
    "id": 42,
    "memory_type": "preference",
    "memory_text": "User loves late-night ambient",
    "created_at": datetime(2026, 11, 1, 22, 30, tzinfo=UTC),
    "last_recalled_at": None,
    "sentiment_score": 0.4,
    "mood_tag": "calm",
}


def test_a_retrieval_row_keeps_the_stores_keys() -> None:
    row = _base_row(_ROW)
    assert row["id"] == 42
    assert row["memory_type"] == "preference"
    assert row["memory_text"] == "User loves late-night ambient"
    assert row["sentiment_score"] == 0.4
    assert row["mood_tag"] == "calm"
    assert row["lanes"] == []


def test_a_retrieval_row_adds_the_display_keys() -> None:
    row = _base_row(_ROW)
    assert row["text"] == "User loves late-night ambient"
    assert row["category"] == "preference"
    # Retrieval knows relevance, not the write-back's trust: unknown, not 0.0.
    assert row["confidence"] is None


def test_the_two_shapes_describe_the_same_memory() -> None:
    row = _base_row(_ROW)
    payload = _payload(row)
    assert set(payload) == {"id", "text", "category", "confidence"}
    assert payload["id"] == row["id"]
    assert payload["text"] == row["memory_text"]
    assert payload["category"] == row["memory_type"]


def test_a_store_row_without_the_display_keys_still_projects() -> None:
    payload = _payload(_ROW)
    assert payload["text"] == "User loves late-night ambient"
    assert payload["category"] == "preference"
    assert payload["confidence"] is None


def test_a_real_confidence_is_rounded_not_invented() -> None:
    payload = _payload({**_ROW, "confidence": 0.87654})
    assert payload["confidence"] == 0.8765
