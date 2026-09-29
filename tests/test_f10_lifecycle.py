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
a clock), and both the write path and the store's two halves are driven with
**fakes**, so a merge is proven without a database, a vector or a network call.
The store half is asserted against recorded statements because the ledger it
writes to (``lifecycle.memory_entry``, migration 022) does not exist on the live
database until the migration is applied — the migration's own DDL *was* executed
against the live schema inside a rolled-back transaction and its constraints and
indexes checked, but "the duplicate really merged in the database" is a claim this
file cannot make yet, and does not.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from spotify_ai.ai.memory.lifecycle import (
    DECAY_HALF_LIFE_DAYS,
    DEFAULT_IMPORTANCE,
    MERGE_IMPORTANCE_BUMP,
    PROTECT_IMPORTANCE,
    RETIRE_BELOW,
    decayed_importance,
    dedupe_key,
    decay_targets,
    merge_target,
    sweep,
)
from spotify_ai.ai.memory.store import MemoryStore, _is_missing_ledger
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


# ---------------------------------------------------------------------------
# The store's half — the SQL that turns "the same fact" into one row
# ---------------------------------------------------------------------------


class _FakeSession:
    """A session that records what it was asked to run."""

    #: What ``scalar_one()`` answers — the id a real INSERT ... RETURNING gives.
    INSERTED_ID = 77

    def __init__(self) -> None:
        self.statements: list[tuple[str, dict[str, Any]]] = []
        self.committed = False

    async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> Any:
        self.statements.append((str(stmt), params or {}))
        result = MagicMock()
        result.mappings.return_value.all.return_value = []
        result.scalar_one.return_value = self.INSERTED_ID
        result.scalar_one_or_none.return_value = None
        return result

    async def commit(self) -> None:
        self.committed = True

    async def __aenter__(self) -> "_FakeSession":
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        return False


class TestWhatCountsAsAMissingLedger:
    """GitLab Duo's F-10 finding, pinned: "absent" must mean absent.

    A check-constraint or foreign-key violation names ``memory_entry`` too.  Reading
    one as "migration 022 not applied" latches ``_merge_ledger_missing`` on and stops
    merging for the life of the process — so a real, bounded failure would silently
    become a permanent one.  Both directions are asserted, because a predicate like
    this fails by being too narrow as easily as by being too broad.
    """

    @pytest.mark.parametrize(
        "message",
        [
            'relation "lifecycle.memory_entry" does not exist',
            'schema "lifecycle" does not exist',
            'asyncpg.exceptions.UndefinedTableError: relation '
            '"lifecycle.memory_entry" does not exist',
            "undefinedtable: lifecycle",
            "undefined_object: lifecycle.memory_entry",
        ],
    )
    def test_a_missing_table_or_schema_reads_as_missing(self, message: str) -> None:
        assert _is_missing_ledger(RuntimeError(message)) is True

    @pytest.mark.parametrize(
        "message",
        [
            'new row for relation "memory_entry" violates check constraint '
            '"ck_memory_entry_importance"',
            'insert or update on table "memory_entry" violates foreign key '
            'constraint "memory_entry_superseded_by_fkey"',
            'duplicate key value violates unique constraint "memory_entry_pkey"',
            "value too long for type character varying(128)",
            "connection refused",
            "current transaction is aborted, commands ignored until end of "
            "transaction block",
        ],
    )
    def test_any_other_failure_is_not_a_missing_ledger(self, message: str) -> None:
        assert _is_missing_ledger(RuntimeError(message)) is False

    def test_only_the_missing_case_latches_merging_off(self) -> None:
        """The consequence, not just the predicate: a constraint violation must not
        disable merging and must not write a duplicate silently."""

        class _Violation(_FakeSession):
            async def execute(
                self, stmt: Any, params: dict[str, Any] | None = None
            ) -> Any:
                self.statements.append((str(stmt), params or {}))
                raise RuntimeError(
                    'new row for relation "memory_entry" violates check constraint '
                    '"ck_memory_entry_importance"'
                )

        session = _Violation()
        store = MemoryStore(
            embed_service=MagicMock(), session_factory=lambda: session
        )
        assert asyncio.run(store.find_by_key("preference:x")) == []
        assert store._merge_ledger_missing is False, (
            "a constraint violation latched merging off for the whole process"
        )


class TestTheStoreMerge:
    """``MemoryStore.merge_memory`` stamps the ledger; ``find_by_key`` guards.

    The statements are asserted rather than executed because the ledger they touch
    does not exist on the live database until migration 022 is applied.
    """

    @staticmethod
    def _store(session: _FakeSession) -> Any:
        embed = MagicMock()
        embed.embed_text = AsyncMock(return_value=[0.0] * 768)
        return MemoryStore(embed_service=embed, session_factory=lambda: session)

    def test_an_empty_key_never_reads_the_database(self) -> None:
        session = _FakeSession()
        assert asyncio.run(self._store(session).find_by_key("")) == []
        assert session.statements == []

    def test_the_merge_stamps_the_ledger_and_counts_the_restatement(self) -> None:
        session = _FakeSession()
        returned = asyncio.run(
            self._store(session).merge_memory(
                7,
                key="preference:user loves jazz",
                memory_text="User loves jazz",
                at=NOW,
            )
        )

        assert returned == 7
        assert session.committed is True
        assert "UPDATE conversation_memory" in session.statements[0][0]
        ledger_sql, params = session.statements[-1]
        assert "lifecycle.memory_entry" in ledger_sql
        assert "ON CONFLICT (memory_id) DO UPDATE" in ledger_sql
        assert params["id"] == 7
        assert params["key"] == "preference:user loves jazz"
        assert params["bump"] == MERGE_IMPORTANCE_BUMP
        assert params["now"] == NOW

    def test_the_first_restatement_of_an_unledgered_memory_starts_above_default(
        self,
    ) -> None:
        # The row exists (written before F-10) but has no ledger entry: the insert
        # half of the upsert must not lose the restatement that created it.
        session = _FakeSession()
        asyncio.run(self._store(session).merge_memory(7, key="preference:x", at=NOW))
        _, params = session.statements[-1]
        assert params["start"] == DEFAULT_IMPORTANCE + MERGE_IMPORTANCE_BUMP

    def test_the_lookup_reads_retirement_from_the_f11_seam_not_the_ledger(self) -> None:
        # Retirement is F-11's flag in sync_state; the lookup must not invent a
        # second source for it.  (Asserted by the query shapes, since executing them
        # needs the ledger.)
        session = _FakeSession()
        asyncio.run(self._store(session).find_by_key("preference:user loves jazz"))
        lookup_sql, params = session.statements[0]
        assert "LEFT JOIN lifecycle.memory_entry" in lookup_sql
        assert params["mtype"] == "preference"
        # ...and the flag is read through the same module that owns it, in the same
        # session, rather than joined into the lookup.
        assert len(session.statements) == 2
        assert "sync_state" in session.statements[1][0]

    def test_a_database_without_the_ledger_writes_a_new_row_instead(self) -> None:
        # This is the live database's state while 022 is unapplied, and it was a
        # real failure before it was a test: the lookup raised, and because it
        # shares a connection with the write it was optimising, the *write* then
        # failed with an aborted transaction.  Three things must hold.
        class _NoLedger(_FakeSession):
            def __init__(self) -> None:
                super().__init__()
                self.rolled_back = False

            async def execute(
                self, stmt: Any, params: dict[str, Any] | None = None
            ) -> Any:
                self.statements.append((str(stmt), params or {}))
                raise RuntimeError('relation "lifecycle.memory_entry" does not exist')

            async def rollback(self) -> None:
                self.rolled_back = True

        raising, normal = _NoLedger(), _FakeSession()
        sessions = iter([raising, normal])
        embed = MagicMock()
        embed.embed_text = AsyncMock(return_value=[0.0] * 768)
        store = MemoryStore(
            embed_service=embed, session_factory=lambda: next(sessions, normal)
        )

        assert asyncio.run(store.find_by_key("preference:user loves jazz")) == []
        assert raising.rolled_back is True, "the failed lookup poisoned the write"
        assert store._merge_ledger_missing is True

        # And it stops asking: a schema fact is not retried on every write.
        before = len(raising.statements)
        assert asyncio.run(store.find_by_key("preference:user loves jazz")) == []
        assert len(raising.statements) == before

        # The write itself is unaffected: the real write path, on the real store,
        # writes a new row — which is the pre-F-10 behaviour exactly.
        written = asyncio.run(
            MemoryWriteBack(store).from_chat_turn("s1", "preference", "User loves jazz")
        )
        assert written == _FakeSession.INSERTED_ID
        assert normal.committed is True


# ---------------------------------------------------------------------------
# The sweep — the join between the rule and F-11's flag
# ---------------------------------------------------------------------------


class _SweepSession(_FakeSession):
    """A session whose reads answer with the candidates a sweep is given."""

    def __init__(
        self,
        *,
        rows: list[dict[str, Any]] | None = None,
        retired_details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__()
        self.rows = rows or []
        self.retired_details = retired_details

    async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> Any:
        text_ = str(stmt)
        self.statements.append((text_, params or {}))
        result = MagicMock()
        if "FROM conversation_memory" in text_:
            result.mappings.return_value.all.return_value = self.rows
        else:
            result.mappings.return_value.all.return_value = []
        result.scalar_one.return_value = self.INSERTED_ID
        # read_retired is the only scalar_one_or_none in this path.
        result.scalar_one_or_none.return_value = self.retired_details
        return result


class TestTheDecaySweep:
    """The sweep is a *join*, and a join is where a rule stops running unnoticed.

    The rule (:func:`decay_targets`) and the write (:func:`set_many_retired`) are
    each tested alone; these assert the thing neither of them can: that a stale
    low-value memory actually ends up retired, and that nothing else does.
    """

    ROWS = [
        {
            "id": 1,
            "created_at": NOW - timedelta(days=400),
            "importance": 0.1,
            "last_evidence_at": None,
        },
        {
            "id": 2,
            "created_at": NOW - timedelta(days=400),
            "importance": 0.1,
            "last_evidence_at": NOW - timedelta(days=1),
        },
        {
            "id": 3,
            "created_at": NOW - timedelta(days=400),
            "importance": 0.95,
            "last_evidence_at": None,
        },
    ]

    def test_only_the_stale_low_value_rows_are_retired(self) -> None:
        session = _SweepSession(rows=self.ROWS)
        assert asyncio.run(sweep(session, now=NOW)) == [1]
        # Reading the flag is not writing it: the write is the upsert, and it must
        # happen once for the whole sweep rather than once per id.
        flag_writes = [s for s, _ in session.statements if "ON CONFLICT" in s]
        assert len(flag_writes) == 1
        assert "sync_state" in flag_writes[0]

    def test_a_store_with_nothing_stale_writes_nothing(self) -> None:
        fresh = [
            {
                "id": 4,
                "created_at": NOW - timedelta(days=1),
                "importance": 0.5,
                "last_evidence_at": None,
            }
        ]
        session = _SweepSession(rows=fresh)
        assert asyncio.run(sweep(session, now=NOW)) == []
        # The flag is read (the sweep needs it to build its candidates) but never
        # written: no stale rows means no retirement to record.
        assert not any("ON CONFLICT" in s for s, _ in session.statements)
        assert any("SELECT sync_state.details" in s for s, _ in session.statements)

    def test_an_empty_store_sweeps_nothing(self) -> None:
        session = _SweepSession(rows=[])
        assert asyncio.run(sweep(session, now=NOW)) == []
        assert len(session.statements) == 1  # the read, and no write

    def test_a_row_the_owner_already_retired_is_left_alone(self) -> None:
        # Its stale-ness is irrelevant: the owner decided first, and the sweep must
        # not re-stamp the moment they decided.
        session = _SweepSession(
            rows=self.ROWS[:1],
            retired_details={"retired_at": {"1": "2026-01-01T00:00:00+00:00"}},
        )
        assert asyncio.run(sweep(session, now=NOW)) == []
        assert not any(
            "sync_state" in s and "ON CONFLICT" in s for s, _ in session.statements
        )

    def test_the_read_is_bounded_and_oldest_evidence_first(self) -> None:
        session = _SweepSession(rows=[])
        asyncio.run(sweep(session, now=NOW, limit=25))
        read_sql, params = session.statements[0]
        assert "LIMIT :limit" in read_sql
        assert params["limit"] == 25
        assert "ORDER BY COALESCE(e.last_evidence_at, m.created_at) ASC" in read_sql
        assert "e.superseded_by IS NULL" in read_sql

    def test_a_dry_run_names_what_it_would_retire_and_writes_nothing(self) -> None:
        session = _SweepSession(rows=self.ROWS)
        assert asyncio.run(sweep(session, now=NOW, dry_run=True)) == [1]
        assert not any("ON CONFLICT" in s for s, _ in session.statements)
