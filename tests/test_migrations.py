"""Tests for the ordered migration runner and the schema-drift guard (roadmap I-11).

Isolation — no real data is ever written:

* **Ordering** is asserted from the files on disk alone (no database).
* **Runner mechanics** (fresh / already-applied / interrupted) run against a
  **scratch schema** created inside a **rolled-back transaction** on the live
  Cloud SQL database, using synthetic migration files in ``tmp_path``.  The
  outer transaction is always rolled back, so nothing the tests create — the
  scratch schema, the ledger, the probe tables — persists.
* **Drift** is asserted **read-only** against the golden files, and the drifted
  case adds a probe table inside a rolled-back transaction.

Which isolation was used, per the I-11 brief: a **rolled-back transaction** (with
a scratch schema for the "fresh database" case).  No temporary database and no
destructive statement touches live data.
"""

import importlib.util
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text

ROOT = Path(__file__).resolve().parent.parent


def _load(module_name: str, relative: str) -> Any:
    spec = importlib.util.spec_from_file_location(module_name, ROOT / relative)
    assert spec is not None and spec.loader is not None, f"cannot load {relative}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


apply_migrations = _load("apply_migrations", "scripts/apply_migrations.py")
env_check = _load("env_check", "scripts/env_check.py")

LEDGER = apply_migrations.LEDGER_TABLE
ROLLBACK_NAMES = {"001_rollback.sql", "008_rollback.sql", "010_rollback.sql"}


# ── fixtures ────────────────────────────────────────────────────────────────


@pytest.fixture
def live_engine() -> Any:
    """The live sync engine, skipping the test if the proxy/database is down."""
    from spotify_ai.db.session import sync_engine

    try:
        with sync_engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 — any failure means "unreachable"
        pytest.skip(f"live database unreachable: {exc}")
    return sync_engine


@pytest.fixture
def scratch(live_engine: Any) -> Any:
    """A fresh, empty schema inside a rolled-back transaction.

    The "fresh database" of the I-11 brief: nothing exists in the schema until a
    migration creates it, and the whole thing is discarded at teardown.
    """
    conn = live_engine.connect()
    transaction = conn.begin()
    schema = f"migtest_{uuid.uuid4().hex[:8]}"
    conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
    try:
        yield conn, schema
    finally:
        transaction.rollback()
        conn.close()


@pytest.fixture
def synthetic(tmp_path: Path) -> Path:
    """A tiny migration set that exercises the ordering rule (including 001b)."""
    directory = tmp_path / "migrations"
    directory.mkdir()
    (directory / "001_alpha.sql").write_text(
        "CREATE TABLE alpha_t (id integer);\nCREATE TABLE alpha_u (id integer);\n"
    )
    (directory / "001b_beta.sql").write_text("CREATE TABLE beta_t (id integer);\n")
    (directory / "002_gamma.sql").write_text("CREATE TABLE gamma_t (id integer);\n")
    # A rollback must be ignored by the plan even though it sorts next to 001.
    (directory / "001_rollback.sql").write_text("DROP TABLE IF EXISTS alpha_t;\n")
    return directory


def _apply_plan(conn: Any, directory: Path) -> list[str]:
    """Apply every pending file in plan order; return the applied filenames."""
    apply_migrations.ensure_ledger(conn)
    applied = apply_migrations.read_applied(conn)
    pending = [
        p for p in apply_migrations.migration_plan(directory) if p.name not in applied
    ]
    for path in pending:
        apply_migrations.apply_migration(conn, path)
    return [path.name for path in pending]


def _ledger_names(conn: Any) -> list[str]:
    rows = conn.execute(text(f"SELECT filename FROM {LEDGER} ORDER BY filename")).all()
    return [row[0] for row in rows]


# ── the ordering rule, asserted (no database) ───────────────────────────────


class TestOrderingRule:
    def test_plan_is_exactly_the_thirteen_forward_migrations(self) -> None:
        names = [path.name for path in apply_migrations.migration_plan()]
        assert names == [
            "001_schema_expansion.sql",
            "001b_backfill_feature_vector.sql",
            "002_memory_freshness_index.sql",
            "003_enrichment_ensure_columns.sql",
            "004_materialized_views.sql",
            "005_enrichment_jobs.sql",
            "006_memory_sentiment.sql",
            "007_pkce_states.sql",
            "008_memory_vector_768.sql",
            "009_widen_platform.sql",
            "010_personalization.sql",
            "011_feature_vector_norm.sql",
            "012_artist_spotify_id.sql",
        ]

    def test_001b_sorts_between_001_and_002(self) -> None:
        names = [path.name for path in apply_migrations.migration_plan()]
        assert (
            names.index("001_schema_expansion.sql")
            < names.index("001b_backfill_feature_vector.sql")
            < names.index("002_memory_freshness_index.sql")
        )

    def test_rollbacks_are_on_disk_but_never_in_the_plan(self) -> None:
        on_disk = {
            path.name
            for path in apply_migrations.MIGRATIONS_DIR.glob("*.sql")
            if path.name.endswith("_rollback.sql")
        }
        assert on_disk == ROLLBACK_NAMES
        assert set(apply_migrations.rollback_files()) == ROLLBACK_NAMES
        assert not any(
            name.endswith("_rollback.sql")
            for name in (p.name for p in apply_migrations.migration_plan())
        )

    def test_unrecognised_filename_is_a_hard_error(self, tmp_path: Path) -> None:
        directory = tmp_path / "migrations"
        directory.mkdir()
        (directory / "bogus.sql").write_text("SELECT 1;\n")
        with pytest.raises(ValueError, match="unrecognised migration filename"):
            apply_migrations.migration_plan(directory)

    def test_rollback_suffix_wins_over_the_forward_pattern(
        self, tmp_path: Path
    ) -> None:
        """``001_rollback.sql`` would parse as a forward file; it must not."""
        directory = tmp_path / "migrations"
        directory.mkdir()
        (directory / "001_rollback.sql").write_text("DROP TABLE IF EXISTS alpha_t;\n")
        assert apply_migrations.migration_plan(directory) == []


# ── runner mechanics on a scratch schema, inside a rolled-back transaction ──


@pytest.mark.live
class TestRunnerLedger:
    def test_fresh_schema_applies_every_file_and_records_them(
        self, scratch: Any, synthetic: Path
    ) -> None:
        conn, _schema = scratch
        applied = _apply_plan(conn, synthetic)

        assert applied == ["001_alpha.sql", "001b_beta.sql", "002_gamma.sql"]
        assert _ledger_names(conn) == [
            "001_alpha.sql",
            "001b_beta.sql",
            "002_gamma.sql",
        ]
        # The DDL really ran: the tables exist in the scratch schema.
        for table in ("alpha_t", "alpha_u", "beta_t", "gamma_t"):
            present = conn.execute(
                text(f"SELECT to_regclass('{table}') IS NOT NULL")
            ).scalar()
            assert present, f"{table} was not created"

    def test_second_run_is_a_no_op(self, scratch: Any, synthetic: Path) -> None:
        conn, _schema = scratch
        _apply_plan(conn, synthetic)
        before = _ledger_names(conn)

        again = _apply_plan(conn, synthetic)
        assert again == []  # nothing pending
        assert _ledger_names(conn) == before  # ledger unchanged

    def test_interrupted_migration_leaves_neither_ddl_nor_ledger_row(
        self, scratch: Any, synthetic: Path
    ) -> None:
        conn, _schema = scratch
        _apply_plan(conn, synthetic)

        broken = synthetic / "003_delta.sql"
        broken.write_text(
            "CREATE TABLE delta_t (id integer);\nTHIS IS NOT VALID SQL;\n"
        )

        with pytest.raises(Exception):  # noqa: B017 — any driver error proves the point
            apply_migrations.apply_migration(conn, broken)

        # The first statement's table was rolled back with the transaction …
        assert conn.execute(text("SELECT to_regclass('delta_t')")).scalar() is None
        # … and the ledger does not claim the file was applied.
        assert "003_delta.sql" not in _ledger_names(conn)

        # A rerun with the file repaired applies it cleanly.
        broken.write_text("CREATE TABLE delta_t (id integer);\n")
        apply_migrations.apply_migration(conn, broken)
        assert (
            conn.execute(text("SELECT to_regclass('delta_t') IS NOT NULL")).scalar()
            is True
        )
        assert "003_delta.sql" in _ledger_names(conn)

    def test_checksum_guard_flags_an_edited_file(self, synthetic: Path) -> None:
        path = synthetic / "001_alpha.sql"
        good = {path.name: apply_migrations.checksum(path)}
        assert apply_migrations.checksum_mismatches([path], good) == []
        stale = {path.name: "0" * 64}
        assert apply_migrations.checksum_mismatches([path], stale) == [path.name]

    def test_ledger_schema_is_outside_the_drift_hash(self, live_engine: Any) -> None:
        """Creating the ledger must not, by itself, look like schema drift."""
        conn = live_engine.connect()
        transaction = conn.begin()
        try:
            before = apply_migrations.schema_hash(conn)
            apply_migrations.ensure_ledger(conn)
            after = apply_migrations.schema_hash(conn)
        finally:
            transaction.rollback()
            conn.close()
        assert before == after == apply_migrations.expected_hash()
        assert apply_migrations.LEDGER_SCHEMA != "public"


# ── the drift guard, against the golden files ───────────────────────────────


class TestGoldenFiles:
    def test_hash_file_is_a_sha256_hex_digest(self) -> None:
        digest = apply_migrations.expected_hash()
        assert len(digest) == 64
        assert all(character in "0123456789abcdef" for character in digest)

    def test_golden_portrait_hashes_to_the_golden_hash(self) -> None:
        portrait = apply_migrations.load_expected_portrait()
        assert (
            apply_migrations.portrait_hash(portrait) == apply_migrations.expected_hash()
        )

    def test_missing_hash_file_is_an_error_not_a_pass(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError):
            apply_migrations.expected_hash(tmp_path / "absent.txt")


@pytest.mark.live
class TestDriftGuard:
    def test_live_schema_matches_the_recorded_hash(self, live_engine: Any) -> None:
        with live_engine.connect() as conn:
            with conn.begin():
                portrait = apply_migrations.schema_portrait(conn)
                live_hash = apply_migrations.schema_hash(conn)
                env_hash = env_check._schema_hash(conn)
                golden_hash = apply_migrations.expected_hash()
                golden_portrait = apply_migrations.load_expected_portrait()

        # Our portrait replica must agree with env_check's authoritative hash,
        # otherwise drift_lines would describe a schema that is not the hashed one.
        assert apply_migrations.portrait_hash(portrait) == live_hash == env_hash
        assert live_hash == golden_hash, "schema drift:\n" + "\n".join(
            apply_migrations.drift_lines(portrait, golden_portrait)
        )

    def test_drift_guard_names_a_new_relation_and_its_columns(
        self, live_engine: Any
    ) -> None:
        """The "drifted database" of the I-11 brief, in a rolled-back transaction."""
        golden_hash = apply_migrations.expected_hash()
        golden_portrait = apply_migrations.load_expected_portrait()
        conn = live_engine.connect()
        transaction = conn.begin()
        probe = f"drift_probe_{uuid.uuid4().hex[:8]}"
        try:
            conn.execute(text(f'CREATE TABLE "{probe}" (id integer, note text)'))
            drifted_hash = apply_migrations.schema_hash(conn)
            lines = apply_migrations.drift_lines(
                apply_migrations.schema_portrait(conn), golden_portrait
            )
        finally:
            transaction.rollback()
            conn.close()

        joined = "\n".join(lines)
        assert drifted_hash != golden_hash
        assert f"relation unexpected in live: {probe}" in joined
        assert f"column unexpected in live: {probe}.id" in joined
        assert f"column unexpected in live: {probe}.note" in joined

    def test_drift_probe_does_not_persist(self, live_engine: Any) -> None:
        probe = f"drift_probe_{uuid.uuid4().hex[:8]}"
        conn = live_engine.connect()
        transaction = conn.begin()
        conn.execute(text(f'CREATE TABLE "{probe}" (id integer)'))
        transaction.rollback()
        conn.close()

        with live_engine.connect() as conn:
            assert (
                conn.execute(
                    text("SELECT to_regclass(:name)"), {"name": probe}
                ).scalar()
                is None
            )


class TestAdoptionGuard:
    """A populated database with no ledger is adopted, never re-migrated.

    Adopting the ordered runner on a deployment that predates it must not re-run
    thirteen migration files against live tables - the accident the ordering work
    exists to prevent - so a populated schema plus an empty ledger is refused
    with the one command that fixes it.
    """

    def test_empty_schema_is_not_refused(self, scratch: Any) -> None:
        conn, _schema = scratch
        assert not apply_migrations.schema_is_populated(conn)
        assert apply_migrations.adoption_refusal(conn, {}) is None

    def test_populated_schema_without_a_ledger_is_refused(self, scratch: Any) -> None:
        conn, _schema = scratch
        conn.execute(text("CREATE TABLE preexisting (id integer)"))
        assert apply_migrations.schema_is_populated(conn)
        message = apply_migrations.adoption_refusal(conn, {})
        assert message is not None, "a populated, unledgered schema was not refused"
        assert "--baseline" in message, message

    def test_a_written_ledger_lifts_the_refusal(self, scratch: Any) -> None:
        conn, _schema = scratch
        conn.execute(text("CREATE TABLE preexisting (id integer)"))
        assert (
            apply_migrations.adoption_refusal(conn, {"001_alpha.sql": "checksum"})
            is None
        )
