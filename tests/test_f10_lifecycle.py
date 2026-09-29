"""Memory lifecycle — consolidation, decay and supersede (roadmap **F-10**).

F-10's acceptance, in four clauses, and where each is asserted here:

* *"a duplicate-injection test merges instead of duplicating"* — the key rule and
  the write-path wiring (:class:`TestTheDedupeKey`, :class:`TestTheMergeDecision`,
  :class:`TestTheWritePathMerges`);
* *"a decay test retires stale low-value rows"* — the decay arithmetic and the
  retirement it implies (:class:`TestDecay`);
* *"the browser lets the owner filter by type/date/confidence, edit and retire"* —
  the page's own filter tests (``tests/test_memory_page.py``, extended by F-10);
* *"a retired memory stops being recalled (asserted via the F-5 fixture)"* — F-11's
  ``filter_unretired`` tests plus the F-5 fixture's live lanes, unchanged.

The rules live in ``spotify_ai/ai/memory/lifecycle.py``, the module F-11 named as
the single seam between the two items, so the browser, the API and the recall path
all follow one implementation.

Everything in this file is offline: the rules are pure functions of (a memory row,
a clock), and the write-path half drives a **fake store**, so a merge is proven
without a database, a vector or a network call.  The live half — the two columns
the migration adds and the store's merge against them — is asserted in
``tests/test_memory_store.py`` where the store's own live round trips already live.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

from spotify_ai.ai.memory.lifecycle import (
    DECAY_HALF_LIFE_DAYS,
    PROTECT_IMPORTANCE,
    RETIRE_BELOW,
    decayed_importance,
    dedupe_key,
    decay_targets,
    merge_target,
)
from spotify_ai.ai.memory.write_back import MemoryWriteBack

NOW = datetime(2026, 9, 29, 12, 0, tzinfo=UTC)


def row(
    *,
    memory_id: int = 1,
    memory_type: str = "preference",
    memory_text: str = "User loves jazz",
    importance: float = 0.5,
    created_at: datetime | None = None,
    last_recalled_at: datetime | None = None,
    retired_at: datetime | None = None,
    superseded_by: int | None = None,
) -> dict[str, Any]:
    """One ``conversation_memory`` row as the lifecycle rules read it."""
    return {
        "id": memory_id,
        "memory_type": memory_type,
        "memory_text": memory_text,
        "importance": importance,
        "created_at": created_at or NOW,
        "last_recalled_at": last_recalled_at,
        "retired_at": retired_at,
        "superseded_by": superseded_by,
    }


# ---------------------------------------------------------------------------
# The dedupe key — what "the same fact" means
# ---------------------------------------------------------------------------


class TestTheDedupeKey:
    """One fact written twice must read as one key, and never across types."""

    def test_case_spacing_and_trailing_punctuation_do_not_make_a_new_fact(self) -> None:
        assert dedupe_key("preference", "User loves jazz") == dedupe_key(
            "preference", "  user  LOVES   jazz. "
        )

    def test_the_type_is_part_of_the_key(self) -> None:
        assert dedupe_key("preference", "jazz") != dedupe_key("observation", "jazz")

    def test_a_different_fact_is_a_different_key(self) -> None:
        assert dedupe_key("preference", "User loves jazz") != dedupe_key(
            "preference", "User loves metal"
        )

    def test_the_key_is_usably_short_and_stable(self) -> None:
        key = dedupe_key("preference", "User loves jazz")
        assert isinstance(key, str)
        assert len(key) <= 128
        assert key == dedupe_key("preference", "User loves jazz")

    def test_an_empty_text_is_not_a_fact(self) -> None:
        # An empty statement cannot be merged into anything: it would collide with
        # every other empty one.
        assert dedupe_key("preference", "   ") == ""


# ---------------------------------------------------------------------------
# The merge decision
# ---------------------------------------------------------------------------


class TestTheMergeDecision:
    """Which existing row, if any, a new statement merges into."""

    def test_a_matching_live_row_is_the_merge_target(self) -> None:
        existing = [row(memory_id=7, memory_text="User loves jazz")]
        key = dedupe_key("preference", "user loves jazz")
        assert merge_target(key, existing) == 7

    def test_a_retired_row_is_not_a_merge_target(self) -> None:
        # The owner retired that statement; re-stating it must not resurrect it by
        # writing *into* it.
        existing = [row(memory_id=7, retired_at=NOW - timedelta(days=1))]
        key = dedupe_key("preference", "User loves jazz")
        assert merge_target(key, existing) is None

    def test_a_superseded_row_is_not_a_merge_target(self) -> None:
        existing = [row(memory_id=7, superseded_by=9)]
        key = dedupe_key("preference", "User loves jazz")
        assert merge_target(key, existing) is None

    def test_a_different_type_does_not_merge(self) -> None:
        existing = [row(memory_id=7, memory_type="observation")]
        key = dedupe_key("preference", "User loves jazz")
        assert merge_target(key, existing) is None

    def test_the_first_live_match_wins(self) -> None:
        existing = [
            row(memory_id=7, retired_at=NOW),
            row(memory_id=8),
            row(memory_id=9),
        ]
        key = dedupe_key("preference", "User loves jazz")
        assert merge_target(key, existing) == 8

    def test_nothing_to_merge_into_reads_as_no_target(self) -> None:
        assert merge_target(dedupe_key("preference", "jazz"), []) is None

    def test_an_empty_key_never_merges(self) -> None:
        # Otherwise every malformed statement would collapse into one row.
        assert merge_target("", [row(memory_id=7)]) is None


# ---------------------------------------------------------------------------
# Decay — what stops being worth recalling
# ---------------------------------------------------------------------------


class TestDecay:
    """Decay is arithmetic on (importance, evidence age); retirement follows it."""

    def test_a_fresh_row_keeps_its_importance(self) -> None:
        assert decayed_importance(0.8, created_at=NOW, now=NOW) == 0.8

    def test_half_the_importance_is_left_after_one_half_life(self) -> None:
        created = NOW - timedelta(days=DECAY_HALF_LIFE_DAYS)
        assert decayed_importance(0.8, created_at=created, now=NOW) == 0.4

    def test_a_recall_resets_the_clock(self) -> None:
        # Written long ago but recalled today: the evidence is today's.
        old = NOW - timedelta(days=DECAY_HALF_LIFE_DAYS * 4)
        assert (
            decayed_importance(0.8, created_at=old, last_recalled_at=NOW, now=NOW)
            == 0.8
        )

    def test_a_stale_low_value_row_is_retired(self) -> None:
        stale = NOW - timedelta(days=400)
        targets = decay_targets(
            [row(memory_id=3, importance=0.2, created_at=stale)], now=NOW
        )
        assert targets == [3]

    def test_a_stale_but_recently_recalled_row_is_kept(self) -> None:
        stale = NOW - timedelta(days=400)
        kept = decay_targets(
            [
                row(
                    memory_id=4,
                    importance=0.2,
                    created_at=stale,
                    last_recalled_at=NOW - timedelta(days=1),
                )
            ],
            now=NOW,
        )
        assert kept == []

    def test_a_high_value_row_survives_the_same_age(self) -> None:
        stale = NOW - timedelta(days=400)
        kept = decay_targets(
            [row(memory_id=5, importance=1.0, created_at=stale)], now=NOW
        )
        assert kept == []

    def test_the_owner_s_valuable_memory_is_never_swept(self) -> None:
        # The dial is pinned from both sides: at the threshold it is protected
        # however old the row, a hair under it the arithmetic decides.
        ancient = NOW - timedelta(days=3650)
        assert (
            decay_targets(
                [row(memory_id=11, importance=PROTECT_IMPORTANCE, created_at=ancient)],
                now=NOW,
            )
            == []
        )
        assert decay_targets(
            [
                row(
                    memory_id=12,
                    importance=PROTECT_IMPORTANCE - 0.01,
                    created_at=ancient,
                )
            ],
            now=NOW,
        ) == [12]

    def test_the_floor_is_the_boundary_not_an_estimate(self) -> None:
        # One half-life halves a row's importance, so 2 × the floor lands exactly
        # *on* the boundary (kept: retirement is strictly below) and a hair under
        # it is retired.  The arithmetic is asserted, not a tolerance.
        created = NOW - timedelta(days=DECAY_HALF_LIFE_DAYS)
        just_above = row(memory_id=6, importance=RETIRE_BELOW * 2, created_at=created)
        just_below = row(
            memory_id=7, importance=RETIRE_BELOW * 2 - 1e-9, created_at=created
        )
        assert (
            decayed_importance(RETIRE_BELOW * 2, created_at=created, now=NOW)
            == RETIRE_BELOW
        )
        assert decay_targets([just_above, just_below], now=NOW) == [7]

    def test_an_already_retired_row_is_not_a_target_again(self) -> None:
        stale = NOW - timedelta(days=400)
        assert (
            decay_targets(
                [row(memory_id=8, importance=0.1, created_at=stale, retired_at=stale)],
                now=NOW,
            )
            == []
        )

    def test_a_superseded_row_is_not_swept_twice(self) -> None:
        stale = NOW - timedelta(days=400)
        assert (
            decay_targets(
                [row(memory_id=9, importance=0.1, created_at=stale, superseded_by=10)],
                now=NOW,
            )
            == []
        )

    def test_an_empty_store_sweeps_nothing(self) -> None:
        assert decay_targets([], now=NOW) == []


# ---------------------------------------------------------------------------
# The write path — a duplicate merges instead of duplicating
# ---------------------------------------------------------------------------


class _FakeStore:
    """The store's two halves of the merge, recorded rather than executed."""

    def __init__(self, existing: list[dict[str, Any]] | None = None) -> None:
        self.existing = existing or []
        self.inserted: list[str] = []
        self.merged: list[tuple[int, str]] = []

    async def find_by_key(self, key: str) -> list[dict[str, Any]]:
        matches = [
            r
            for r in self.existing
            if dedupe_key(r["memory_type"], r["memory_text"]) == key
        ]
        return matches

    async def store_memory(self, **kwargs: Any) -> int:
        self.inserted.append(kwargs["memory_text"])
        return 100 + len(self.inserted)

    async def merge_memory(self, memory_id: int, **kwargs: Any) -> int:
        self.merged.append((memory_id, kwargs["memory_text"]))
        return memory_id


class TestTheWritePathMerges:
    """``MemoryWriteBack`` merges through the store; it never writes a twin."""

    def test_restating_a_known_fact_merges_and_writes_no_new_row(self) -> None:
        store = _FakeStore(existing=[row(memory_id=7, memory_text="User loves jazz")])
        back = MemoryWriteBack(store)

        memory_id = asyncio.run(
            back.from_chat_turn("s1", "preference", "User loves jazz")
        )

        assert memory_id == 7
        assert store.merged == [(7, "User loves jazz")]
        assert store.inserted == []

    def test_a_new_fact_is_still_inserted(self) -> None:
        store = _FakeStore(existing=[row(memory_id=7, memory_text="User loves jazz")])
        back = MemoryWriteBack(store)

        memory_id = asyncio.run(
            back.from_chat_turn("s1", "preference", "User loves metal")
        )

        assert memory_id == 101
        assert store.merged == []
        assert store.inserted == ["User loves metal"]

    def test_a_retired_twin_does_not_absorb_the_new_statement(self) -> None:
        store = _FakeStore(
            existing=[row(memory_id=7, memory_text="User loves jazz", retired_at=NOW)]
        )
        back = MemoryWriteBack(store)

        memory_id = asyncio.run(
            back.from_chat_turn("s1", "preference", "User loves jazz")
        )

        assert memory_id == 101
        assert store.merged == []

    def test_a_store_without_the_lookup_still_writes(self) -> None:
        # The merge is an optimisation of storage, not a precondition for it: a
        # store from before F-10 (or a double in another test) must keep working.
        class _Legacy:
            async def store_memory(self, **kwargs: Any) -> int:
                return 55

        back = MemoryWriteBack(_Legacy())
        assert (
            asyncio.run(back.from_chat_turn("s1", "preference", "jazz is great")) == 55
        )

    def test_a_merge_failure_falls_back_to_inserting(self) -> None:
        store = _FakeStore(existing=[row(memory_id=7)])
        store.merge_memory = _boom  # type: ignore[method-assign]
        back = MemoryWriteBack(store)

        memory_id = asyncio.run(
            back.from_chat_turn("s1", "preference", "User loves jazz")
        )

        assert memory_id == 101
        assert store.inserted == ["User loves jazz"]

    def test_a_refused_statement_never_reaches_the_store(self) -> None:
        # F-9's rule has the first word: a statement it refuses is not merged into
        # a matching row either, so a refused turn leaves the store untouched.
        store = _FakeStore(existing=[row(memory_id=7, memory_text="User loves jazz")])
        back = MemoryWriteBack(store)
        assert asyncio.run(back.from_chat_turn("s1", "preference", "ok")) is None
        assert store.inserted == []
        assert store.merged == []


async def _boom(*args: Any, **kwargs: Any) -> int:
    """A merge that fails the way a database does."""
    raise RuntimeError("merge failed")
