"""H-9 · the data lifecycle: one place for the retention windows, and an erasure that proves itself.

Two halves, and a different kind of test holds each one still.

**The windows live in one place.**  A static scan of the whole source tree fails
the build when any module outside ``spotify_ai.services.data_lifecycle`` assigns
a retention window from a literal, and a second kind of test *moves* the constant
and asserts each sweep's cutoff moves with it — because a window nothing reads
would pass the first test and fail the second.

**An erasure removes the data and the audit row proves it.**  The live tests run
against a **throw-away database** created for the test and dropped in teardown:
real commits (the erasure's three transactions are genuinely independent) and not
one of the owner's rows in reach.  A fake-session test pins the ordering — the
audit ``INSERT`` is the first write, before any ``DELETE`` — and a live test
forces the deletion to fail to show the audit row standing on its own.  The
sweeps are exercised on fixture rows too, never on the real store.
"""

import ast
import dataclasses
import re
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from spotify_ai.config.settings import Settings, dsn_for
from spotify_ai.db.models import LIFECYCLE_SCHEMA, DataErasureLog
from spotify_ai.db.session import sync_engine
from spotify_ai.services import data_lifecycle, playlist_export
from tests.conftest import run_live

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "spotify_ai"

#: A constant whose name reads as a *retention window*: RETENTION / EXPIRY /
#: LIFECYCLE followed by DAYS.  Deliberately not every ``*_DAYS`` name, and not
#: ``*_ttl_days``: a cache-freshness or session-cookie lifetime is a lifetime
#: owned by ``config/settings.py`` (env-overridable), not the data-retention
#: policy this item is about.
WINDOW_NAME = re.compile(r"(retention|expiry|expire|lifecycle).*days", re.I)

RETENTION_MODULE = "services/data_lifecycle.py"


def _hardcoded_windows() -> dict[str, set[str]]:
    """``{module: {constant names}}`` for every window assigned a literal.

    The guard reads the AST, not the text, so an alias
    (``EXPORTS_LIFECYCLE_DAYS = EXPORT_RETENTION_DAYS``) is not a second window
    and a real one (``LOG_RETENTION_DAYS = 90``) is.  ``None`` counts too:
    ``AUDIT_RETENTION_DAYS = None`` is a policy decision (keep forever) and it
    belongs in the same one place as the rest.
    """
    found: dict[str, set[str]] = {}
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.AnnAssign):
                targets, value = [node.target], node.value
            elif isinstance(node, ast.Assign):
                targets, value = node.targets, node.value
            else:
                continue
            if not isinstance(value, ast.Constant):
                continue
            if not (isinstance(value.value, int) or value.value is None):
                continue
            for target in targets:
                if isinstance(target, ast.Name) and WINDOW_NAME.search(target.id):
                    rel = path.relative_to(SRC).as_posix()
                    found.setdefault(rel, set()).add(target.id)
    return found


class TestTheWindowsLiveInOnePlace:
    def test_only_the_lifecycle_module_hard_codes_a_window(self) -> None:
        found = _hardcoded_windows()
        elsewhere = {k: sorted(v) for k, v in found.items() if k != RETENTION_MODULE}
        assert not elsewhere, (
            f"retention window hard-coded outside the one place: {elsewhere}"
        )
        assert found[RETENTION_MODULE] == {
            "MEMORY_RETENTION_DAYS",
            "LOG_RETENTION_DAYS",
            "EXPORT_RETENTION_DAYS",
            "AUDIT_RETENTION_DAYS",
        }

    def test_the_policy_reads_the_constants(self) -> None:
        assert (
            data_lifecycle.RETENTION.memory_days == data_lifecycle.MEMORY_RETENTION_DAYS
        )
        assert data_lifecycle.RETENTION.logs_days == data_lifecycle.LOG_RETENTION_DAYS
        assert (
            data_lifecycle.RETENTION.exports_days
            == data_lifecycle.EXPORT_RETENTION_DAYS
        )
        assert data_lifecycle.RETENTION.audit_days is None
        assert (
            data_lifecycle.RETENTION.window_days("logs")
            == data_lifecycle.LOG_RETENTION_DAYS
        )
        assert data_lifecycle.RETENTION_WINDOWS["memory"] == (
            data_lifecycle.MEMORY_RETENTION_DAYS
        )
        with pytest.raises(KeyError):
            data_lifecycle.RETENTION.window_days("nope")

    def test_the_export_path_reads_the_one_module(self) -> None:
        assert (
            playlist_export.EXPORTS_LIFECYCLE_DAYS
            == data_lifecycle.RETENTION.exports_days
        )
        # the prefix the bucket rule is on is still the export's own fact
        assert playlist_export.EXPORTS_LIFECYCLE_PREFIX == "exports/"


class TestTheAuditRowIsWrittenBeforeTheDeletion:
    def test_the_audit_insert_is_the_first_write_of_the_erasure(self) -> None:
        factory = _RecordingFactory()
        report = run_live(data_lifecycle.request_erasure(session_factory=factory))
        assert report.audit_id == 1
        sqls = [sql for sql, _params in factory.log]
        inserts = [i for i, s in enumerate(sqls) if "INSERT INTO" in s.upper()]
        deletes = [
            i for i, s in enumerate(sqls) if s.upper().lstrip().startswith("DELETE")
        ]
        assert inserts and deletes, factory.log
        assert min(inserts) < min(deletes)
        assert report.tables_cleared == len(data_lifecycle.DATA_TABLES)

    def test_the_audit_relation_is_never_erased(self) -> None:
        assert not any("data_erasure_log" in t for t in data_lifecycle.DATA_TABLES)
        assert data_lifecycle.audit_relation() == "lifecycle.data_erasure_log"
        assert DataErasureLog.__tablename__ == "data_erasure_log"
        assert LIFECYCLE_SCHEMA == "lifecycle"

    def test_the_service_and_the_model_share_one_status_vocabulary(self) -> None:
        from spotify_ai.db.models import (
            ERASURE_AUDIT_STATUSES,
            ERASURE_COMPLETED,
            ERASURE_FAILED,
            ERASURE_STARTED,
        )

        assert (ERASURE_STARTED, ERASURE_COMPLETED, ERASURE_FAILED) == (
            ERASURE_AUDIT_STATUSES
        )
        assert data_lifecycle.ERASURE_COMPLETED == ERASURE_COMPLETED
        assert data_lifecycle.ERASURE_STARTED == ERASURE_STARTED


class TestTheSweepsReadTheOneWindow:
    def test_the_logs_sweep_cutoff_follows_the_constant(self, monkeypatch) -> None:
        at = datetime(2026, 9, 29, 12, 0, tzinfo=UTC)
        factory = _RecordingFactory()
        run_live(data_lifecycle.sweep_logs(factory(), now=at))
        sql, params = factory.log[-1]
        assert "DELETE FROM learning_runs" in sql
        assert params["cutoff"] == at - timedelta(
            days=data_lifecycle.RETENTION.logs_days
        )

        monkeypatch.setattr(
            data_lifecycle,
            "RETENTION",
            dataclasses.replace(data_lifecycle.RETENTION, logs_days=7),
        )
        moved = _RecordingFactory()
        run_live(data_lifecycle.sweep_logs(moved(), now=at))
        assert moved.log[-1][1]["cutoff"] == at - timedelta(days=7)

    def test_the_memory_sweep_cutoff_follows_the_constant(self, monkeypatch) -> None:
        at = datetime(2026, 9, 29, 12, 0, tzinfo=UTC)
        factory = _RecordingFactory()
        run_live(data_lifecycle.sweep_memory(factory(), now=at))
        sql, params = factory.log[-1]
        assert "DELETE FROM conversation_memory" in sql
        assert params["cutoff"] == at - timedelta(
            days=data_lifecycle.RETENTION.memory_days
        )

        monkeypatch.setattr(
            data_lifecycle,
            "RETENTION",
            dataclasses.replace(data_lifecycle.RETENTION, memory_days=30),
        )
        moved = _RecordingFactory()
        run_live(data_lifecycle.sweep_memory(moved(), now=at))
        assert moved.log[-1][1]["cutoff"] == at - timedelta(days=30)

    def test_the_sweep_reports_the_windows_it_read(self) -> None:
        at = datetime(2026, 9, 29, tzinfo=UTC)
        report = run_live(data_lifecycle.sweep(_RecordingFactory()(), now=at))
        assert report.memory_deleted == 0
        assert report.logs_deleted == 0
        assert report.exports_days == data_lifecycle.RETENTION.exports_days
        assert report.audit_days is None


# ---------------------------------------------------------------------------
# A throw-away database: real commits, none of the owner's rows
# ---------------------------------------------------------------------------

#: Minimal tables with the names and timestamp columns the lifecycle code reads.
#: Built by hand rather than ``Base.metadata.create_all``: a throw-away database
#: should not have to carry the whole catalogue to prove one erasure.
FIXTURE_DDL: tuple[str, ...] = (
    """
    CREATE TABLE conversation_memory (
        id BIGSERIAL PRIMARY KEY,
        session_id VARCHAR(128) NOT NULL DEFAULT 'fixture',
        memory_type VARCHAR(32) NOT NULL DEFAULT 'observation',
        memory_text TEXT NOT NULL DEFAULT '',
        created_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE listening_history (
        id BIGSERIAL PRIMARY KEY,
        track_id BIGINT,
        played_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE saved_tracks (
        id BIGSERIAL PRIMARY KEY,
        track_id BIGINT,
        added_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE enrichment_jobs (
        id BIGSERIAL PRIMARY KEY,
        status VARCHAR(24) NOT NULL DEFAULT 'queued',
        created_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE learning_runs (
        id BIGSERIAL PRIMARY KEY,
        kind VARCHAR(48) NOT NULL DEFAULT 'fixture',
        status VARCHAR(24) NOT NULL DEFAULT 'done',
        started_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
)

#: The fixture tables that are in the erasure list.  ``learning_runs`` is the
#: *log* table — swept by retention, deliberately not part of the GDPR delete —
#: so it is seeded but never asserted gone here.
ERASURE_FIXTURE_TABLES = (
    "conversation_memory",
    "listening_history",
    "enrichment_jobs",
    "saved_tracks",
)


@pytest.fixture
def lifecycle_db(live_engine: Any) -> Any:
    """A throw-away database on the same server, dropped in teardown.

    The erasure commits three transactions; on a schema inside a rolled-back
    transaction those commits would be savepoints, so this uses a real database
    of its own.  It contains only what the test inserts — the owner's 271,711
    plays are in a different database and are never touched.
    """
    url = make_url(dsn_for(Settings(), async_driver=True))
    name = f"hlc_h9_{uuid.uuid4().hex[:8]}"
    with sync_engine.execution_options(isolation_level="AUTOCOMMIT").connect() as admin:
        admin.exec_driver_sql(f'CREATE DATABASE "{name}"')
    engine = create_async_engine(url.set(database=name))

    async def _build() -> None:
        async with engine.begin() as conn:
            for statement in FIXTURE_DDL:
                await conn.execute(text(statement))
            await conn.run_sync(
                lambda connection: DataErasureLog.__table__.metadata.create_all(
                    connection, tables=[DataErasureLog.__table__]
                )
            )

    try:
        run_live(_build())
        factory = async_sessionmaker(
            engine, class_=AsyncSession, expire_on_commit=False
        )

        async def _row_counts() -> dict[str, int]:
            counts: dict[str, int] = {}
            async with engine.connect() as conn:
                for table in (*ERASURE_FIXTURE_TABLES, "learning_runs"):
                    value = await conn.execute(text(f"SELECT count(*) FROM {table}"))
                    counts[table] = int(value.scalar() or 0)
            return counts

        async def _column(table: str, column: str) -> list[Any]:
            async with engine.connect() as conn:
                result = await conn.execute(
                    text(f"SELECT {column} FROM {table} ORDER BY id")
                )
                return [row[0] for row in result.fetchall()]

        async def _audit_rows() -> list[dict[str, Any]]:
            async with engine.connect() as conn:
                result = await conn.execute(
                    text(
                        "SELECT id, scope, status, tables_cleared, rows_deleted, "
                        f"error FROM {LIFECYCLE_SCHEMA}.data_erasure_log ORDER BY id"
                    )
                )
                return [dict(row._mapping) for row in result.fetchall()]

        yield SimpleNamespace(
            engine=engine,
            factory=factory,
            row_counts=_row_counts,
            column=_column,
            audit_rows=_audit_rows,
        )
    finally:
        run_live(engine.dispose())
        with sync_engine.execution_options(
            isolation_level="AUTOCOMMIT"
        ).connect() as admin:
            admin.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


async def _seed_erasure_rows(db: Any) -> None:
    async with db.factory() as session:
        async with session.begin():
            await session.execute(
                text(
                    "INSERT INTO conversation_memory (memory_text) "
                    "VALUES ('a memory the owner asked to forget')"
                )
            )
            await session.execute(
                text("INSERT INTO listening_history (track_id) VALUES (1), (2)")
            )
            await session.execute(
                text("INSERT INTO enrichment_jobs (status) VALUES ('queued')")
            )
            await session.execute(
                text("INSERT INTO saved_tracks (track_id) VALUES (9)")
            )


class TestErasureRemovesTheDataAndTheAuditRowProvesIt:
    def test_both_halves_hold(self, lifecycle_db: Any) -> None:
        at = datetime(2026, 9, 29, 12, 0, tzinfo=UTC)
        run_live(_seed_erasure_rows(lifecycle_db))

        report = run_live(
            data_lifecycle.request_erasure(session_factory=lifecycle_db.factory, now=at)
        )

        # half one: the data is gone
        counts = run_live(lifecycle_db.row_counts())
        for table in ERASURE_FIXTURE_TABLES:
            assert counts[table] == 0, table

        # half two: the audit row says exactly what went, and survives the rows
        rows = run_live(lifecycle_db.audit_rows())
        assert len(rows) == 1
        audit = rows[0]
        assert audit["id"] == report.audit_id
        assert audit["status"] == "completed"
        assert audit["scope"] == "all"
        assert audit["tables_cleared"] == len(ERASURE_FIXTURE_TABLES)
        assert audit["rows_deleted"] == 5
        assert report.rows_deleted == {
            "conversation_memory": 1,
            "listening_history": 2,
            "enrichment_jobs": 1,
            "saved_tracks": 1,
        }
        assert report.requested_at <= report.finished_at

    def test_the_audit_row_survives_a_deletion_that_fails(
        self, lifecycle_db: Any, monkeypatch: Any
    ) -> None:
        run_live(_seed_erasure_rows(lifecycle_db))

        async def boom(session: Any, **kwargs: Any) -> dict[str, int]:
            raise RuntimeError("the disk went away mid-erase")

        monkeypatch.setattr(data_lifecycle, "erase_data", boom)

        with pytest.raises(RuntimeError, match="disk went away"):
            run_live(
                data_lifecycle.request_erasure(session_factory=lifecycle_db.factory)
            )

        rows = run_live(lifecycle_db.audit_rows())
        assert len(rows) == 1
        assert rows[0]["status"] == "failed"
        assert "disk went away" in (rows[0]["error"] or "")
        # the audit row stands on its own: the data was not deleted
        counts = run_live(lifecycle_db.row_counts())
        assert counts["conversation_memory"] == 1

    def test_a_missing_audit_table_stops_the_erasure(self, lifecycle_db: Any) -> None:
        async def drop_audit() -> None:
            async with lifecycle_db.engine.begin() as conn:
                await conn.execute(
                    text(f"DROP TABLE {LIFECYCLE_SCHEMA}.data_erasure_log")
                )

        run_live(drop_audit())
        run_live(_seed_erasure_rows(lifecycle_db))

        with pytest.raises(data_lifecycle.ErasureAuditUnavailable):
            run_live(
                data_lifecycle.request_erasure(session_factory=lifecycle_db.factory)
            )

        # nothing was erased: no proof, no deletion
        counts = run_live(lifecycle_db.row_counts())
        assert counts["conversation_memory"] == 1
        assert counts["listening_history"] == 2


class TestRetentionSweepsRunAgainstFixtureRows:
    def test_only_rows_past_the_window_are_removed(self, lifecycle_db: Any) -> None:
        at = datetime(2026, 9, 29, 12, 0, tzinfo=UTC)
        stale_memory = at - timedelta(days=data_lifecycle.RETENTION.memory_days + 10)
        stale_log = at - timedelta(days=data_lifecycle.RETENTION.logs_days + 5)
        fresh = at - timedelta(days=1)

        async def seed() -> None:
            async with lifecycle_db.factory() as session:
                async with session.begin():
                    await session.execute(
                        text(
                            "INSERT INTO conversation_memory (memory_text, created_at) "
                            "VALUES ('stale', :t), ('fresh', :f)"
                        ),
                        {"t": stale_memory, "f": fresh},
                    )
                    await session.execute(
                        text(
                            "INSERT INTO learning_runs (kind, started_at) "
                            "VALUES ('stale', :t), ('fresh', :f)"
                        ),
                        {"t": stale_log, "f": fresh},
                    )

        run_live(seed())

        async def do_sweep() -> data_lifecycle.SweepReport:
            async with lifecycle_db.factory() as session:
                async with session.begin():
                    return await data_lifecycle.sweep(session, now=at)

        report = run_live(do_sweep())
        assert report.memory_deleted == 1
        assert report.logs_deleted == 1

        assert run_live(lifecycle_db.column("conversation_memory", "memory_text")) == [
            "fresh"
        ]
        assert run_live(lifecycle_db.column("learning_runs", "kind")) == ["fresh"]


# ---------------------------------------------------------------------------
# Offline stand-ins: a session that records, a factory that hands them out
# ---------------------------------------------------------------------------


class _FakeResult:
    def __init__(self, *, rowcount: int = 0, exists: bool = True, one: int = 1) -> None:
        self.rowcount = rowcount
        self._exists = exists
        self._one = one

    def scalar(self) -> Any:
        return self._exists

    def scalar_one(self) -> int:
        return self._one


class _Begin:
    async def __aenter__(self) -> "_Begin":
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        return False


class _RecordingSession:
    """An ``AsyncSession`` stand-in: records ``(sql, params)``, changes nothing."""

    def __init__(self, log: list[tuple[str, dict[str, Any]]]) -> None:
        self.log = log

    async def __aenter__(self) -> "_RecordingSession":
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        return False

    def begin(self) -> _Begin:
        return _Begin()

    async def execute(self, statement: Any, params: Any = None) -> _FakeResult:
        self.log.append((str(statement), dict(params or {})))
        return _FakeResult()


class _RecordingFactory:
    """The ``session_factory`` seam, pointed at recording sessions."""

    def __init__(self) -> None:
        self.log: list[tuple[str, dict[str, Any]]] = []

    def __call__(self) -> _RecordingSession:
        return _RecordingSession(self.log)
