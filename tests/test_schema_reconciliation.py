"""KI-023: the first live run refuses, and live vs a from-scratch rebuild is guarded.

Two claims, both proved against the live database (a from-scratch rebuild is
built in a **throw-away database** on the same server and dropped in teardown, so
live data is never touched):

* a first live run is **refused**, naming ``--baseline`` and the populated column
  it would destroy (``conversation_memory.memory_vector`` via ``008``);
* the reconciliation migration (``013``) makes a rebuild converge to live on every
  column type and every uniqueness guarantee, leaving exactly the one recorded,
  irreducible historical difference in ``known_schema_differences.json``.

The pure (no-database) tests in :class:`TestRecordedDivergence` pin the links
between the recorded difference, the reconciliation migration and the tolerance
the drift guard applies.
"""

import importlib.util
import json
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parent.parent


def _load(module_name: str, relative: str) -> Any:
    spec = importlib.util.spec_from_file_location(module_name, ROOT / relative)
    assert spec is not None and spec.loader is not None, f"cannot load {relative}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


apply_migrations = _load("apply_migrations", "scripts/apply_migrations.py")

#: The eight columns that were ``real`` on live and ``double precision`` in a
#: rebuild before the reconciliation migration (KI-023).  ``memory_vector`` is the
#: ninth divergence but a *position*, not a type, so it is handled separately.
REAL_COLUMNS = [
    ("app_feedback", "weight"),
    ("taste_profiles", "confidence"),
    ("taste_profiles", "diversity_score"),
    ("taste_profiles", "energy_preference"),
    ("taste_profiles", "novelty_preference"),
    ("taste_profiles", "valence_preference"),
    ("taste_snapshots", "drift_score"),
    ("taste_snapshots", "hours"),
]

UNIQUENESS_GUARANTEES = [
    "taste_snapshots_user_id_period_start_period_end_key",
    "uq_listening_history_play",
    "uq_playlist_tracks_position",
]


@pytest.fixture(scope="module")
def live_engine() -> Any:
    from spotify_ai.db.session import sync_engine

    try:
        with sync_engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 — any failure means "unreachable"
        pytest.skip(f"live database unreachable: {exc}")
    return sync_engine


@pytest.fixture(scope="module")
def rebuild(live_engine: Any) -> tuple[dict[str, Any], str]:
    """A from-scratch rebuild, built once for the module (a throw-away database)."""
    return apply_migrations.build_rebuild_portrait(live_engine)


pytestmark = pytest.mark.live


@pytest.fixture
def temp_database(live_engine: Any) -> Any:
    """A throw-away database on the same server, dropped in teardown."""
    url = live_engine.url
    name = f"kidrun_{uuid.uuid4().hex[:10]}"
    with live_engine.execution_options(isolation_level="AUTOCOMMIT").connect() as admin:
        admin.exec_driver_sql(f'CREATE DATABASE "{name}"')
    engine = create_engine(url.set(database=name))
    try:
        yield engine
    finally:
        engine.dispose()
        with live_engine.execution_options(
            isolation_level="AUTOCOMMIT"
        ).connect() as admin:
            admin.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture
def destructive_plan(tmp_path: Path) -> Path:
    """A two-file plan whose second file drops a column from the first's table."""
    directory = tmp_path / "migrations"
    directory.mkdir()
    (directory / "001_setup.sql").write_text(
        "CREATE TABLE IF NOT EXISTS t (id integer, c text);\n"
    )
    (directory / "002_drop.sql").write_text("ALTER TABLE t DROP COLUMN c;\n")
    return directory


class TestFirstLiveRunIsRefused:
    def test_the_real_plan_is_refused_and_names_baseline_and_the_column(
        self, live_engine: Any
    ) -> None:
        """Read-only: the guard must reach the live 008 drop without running it."""
        with live_engine.connect() as conn:
            message = apply_migrations.adoption_refusal(
                conn, {}, apply_migrations.migration_plan()
            )

        assert message is not None, "a first live run was not refused"
        assert "008_memory_vector_768.sql" in message
        assert "conversation_memory.memory_vector" in message
        assert "--baseline" in message


class TestRebuildParity:
    def test_rebuild_hash_matches_the_recorded_rebuild_golden(
        self, rebuild: tuple[dict[str, Any], str]
    ) -> None:
        _portrait, digest = rebuild
        assert digest == apply_migrations.expected_rebuild_hash()

    def test_rebuild_matches_live_within_the_recorded_differences(
        self, live_engine: Any, rebuild: tuple[dict[str, Any], str]
    ) -> None:
        portrait, _digest = rebuild
        with live_engine.connect() as conn:
            live = apply_migrations.schema_portrait(conn)
        unexpected = apply_migrations.tolerated_drift(
            live, portrait, apply_migrations.load_accepted_differences()
        )
        assert unexpected == [], "live and a rebuild still diverge:\n" + "\n".join(
            unexpected
        )

    def test_the_only_remaining_difference_is_the_recorded_one(
        self, live_engine: Any, rebuild: tuple[dict[str, Any], str]
    ) -> None:
        """Exactly one raw difference: the accepted ordinal position of memory_vector."""
        portrait, _digest = rebuild
        with live_engine.connect() as conn:
            live = apply_migrations.schema_portrait(conn)
        raw = apply_migrations.drift_lines(live, portrait)
        assert raw == [
            "column differs: conversation_memory.memory_vector "
            "live=['USER-DEFINED', 'YES', 11] "
            "expected=['USER-DEFINED', 'YES', 10]"
        ], raw

    def test_the_eight_real_columns_are_real_in_the_rebuild(
        self, rebuild: tuple[dict[str, Any], str]
    ) -> None:
        portrait, _digest = rebuild
        types = {(row[0], row[1]): row[2] for row in portrait["columns"]}
        for key in REAL_COLUMNS:
            assert types.get(key) == "real", f"{key[0]}.{key[1]} is {types.get(key)}"

    def test_the_three_uniqueness_guarantees_exist_in_the_rebuild(
        self, rebuild: tuple[dict[str, Any], str]
    ) -> None:
        portrait, _digest = rebuild
        names = {row[1] for row in portrait["indexes"]} | {
            row[0] for row in portrait["constraints"]
        }
        for name in UNIQUENESS_GUARANTEES:
            assert name in names, f"{name} is missing from a rebuild"


class TestRecordedDivergence:
    """Pure checks tying the record to the migration and the guard's tolerance."""

    def test_the_recorded_difference_is_the_memory_vector_position(self) -> None:
        accepted = apply_migrations.load_accepted_differences()
        assert len(accepted) == 1
        entry = accepted[0]
        assert (entry["table"], entry["column"]) == (
            "conversation_memory",
            "memory_vector",
        )
        assert entry["fields"] == ["ordinal_position"]

    def test_the_reconciliation_migration_targets_every_difference(self) -> None:
        sql = (ROOT / "migrations" / "013_reconcile_schema_divergence.sql").read_text()
        for table, column in REAL_COLUMNS:
            assert table in sql and column in sql, f"{table}.{column} not reconciled"
        for name in UNIQUENESS_GUARANTEES:
            assert name in sql, f"{name} not reconciled"

    def test_the_record_is_valid_json_with_a_reason(self) -> None:
        payload = json.loads(
            (ROOT / "migrations" / "known_schema_differences.json").read_text()
        )
        assert payload["accepted"], "no accepted differences recorded"
        for entry in payload["accepted"]:
            assert entry.get("reason"), entry


class TestRunGateEndToEnd:
    """``run()`` itself: the precise refusal, and the deliberate override.

    Uses throw-away databases so a genuinely destructive run can be exercised
    without ever touching live.
    """

    def test_a_populated_drop_is_refused_and_allow_destructive_lifts_it(
        self, temp_database: Any, destructive_plan: Path
    ) -> None:
        engine = temp_database
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE t (id integer, c text)"))
            conn.execute(text("INSERT INTO t (id, c) VALUES (1, 'x')"))
            apply_migrations.ensure_ledger(conn)
            # 001 already ran historically; only the destructive 002 is pending.
            conn.execute(
                text(
                    f"INSERT INTO {apply_migrations.LEDGER_TABLE} "
                    "(filename, checksum, statements) VALUES (:f, :c, 1)"
                ),
                {
                    "f": "001_setup.sql",
                    "c": apply_migrations.checksum(destructive_plan / "001_setup.sql"),
                },
            )

        with pytest.raises(RuntimeError) as refused:
            apply_migrations.run(engine, migrations_dir=destructive_plan)
        assert "--baseline" in str(refused.value)
        assert "t.c" in str(refused.value)
        # Refused: the column is still there.
        with engine.connect() as conn:
            assert (
                conn.execute(
                    text(
                        "SELECT count(*) FROM information_schema.columns "
                        "WHERE table_name = 't' AND column_name = 'c'"
                    )
                ).scalar()
                == 1
            )

        summary = apply_migrations.run(
            engine, migrations_dir=destructive_plan, allow_destructive=True
        )
        assert summary["applied"] == ["002_drop.sql"]
        with engine.connect() as conn:
            assert (
                conn.execute(
                    text(
                        "SELECT count(*) FROM information_schema.columns "
                        "WHERE table_name = 't' AND column_name = 'c'"
                    )
                ).scalar()
                == 0
            )

    def test_an_empty_database_runs_the_same_destructive_file(
        self, temp_database: Any, destructive_plan: Path
    ) -> None:
        """Precision: the identical plan is allowed when the tables are empty.

        This is the `bootstrap_schema.py` + first-run path — refuse the whole
        populated class instead and no rebuild is possible.
        """
        summary = apply_migrations.run(temp_database, migrations_dir=destructive_plan)
        assert summary["applied"] == ["001_setup.sql", "002_drop.sql"]
