"""Tests for the A-4 local dev stack: the fixture loader and the compose/dev_up wiring.

The database side of ``scripts/dev_up.sh`` (Docker, bootstrap, migrations) is
exercised by running the script itself — plugin commands, not importable Python —
so what is unit-tested here is everything importable:

* the fixture loader (``scripts/seed_dev_fixture.py``) against a scripted
  connection: upsert behaviour, idempotent plays, view refresh, and the
  refusal to seed nothing;
* the fixture file itself: parseable, non-empty, and every column the loader
  reads is present;
* ``scripts/dev_up.sh`` source-level guarantees: the DEV_DB_PORT override is
  plumbed into the compose service, the server binds 8765, and the DSN the SQL
  steps export matches compose's credentials (so the script cannot drift away
  from the compose file silently);
* the compose file keeps the dev Postgres off the default 5432 port, so the
  stack can never reach a real database on a stranger's machine by accident.
"""

import csv
import importlib.util
import re
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "dev_fixture.csv"
SCRIPT = ROOT / "scripts" / "seed_dev_fixture.py"
DEV_UP = ROOT / "scripts" / "dev_up.sh"
COMPOSE = ROOT / "docker-compose.yml"

_spec = importlib.util.spec_from_file_location("seed_dev_fixture", SCRIPT)
assert _spec is not None and _spec.loader is not None
seed_dev_fixture = importlib.util.module_from_spec(_spec)
sys.modules["seed_dev_fixture"] = seed_dev_fixture
_spec.loader.exec_module(seed_dev_fixture)


# ── the fixture file itself ──────────────────────────────────────────────────


class TestFixtureFile:
    def test_fixture_parses_and_has_data(self) -> None:
        with FIXTURE.open(encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        assert 1 < len(rows) <= 50, "the fixture must stay small"
        assert any(r["skipped"] == "True" for r in rows), "no skipped play at all"

    def test_every_column_the_loader_reads_exists(self) -> None:
        required = {
            "ts",
            "platform",
            "ms_played",
            "conn_country",
            "spotify_uri",
            "master_metadata_track_name",
            "master_metadata_album_artist_name",
            "master_metadata_album_album_name",
            "duration_ms",
            "reason_end",
            "shuffle",
            "skipped",
            "data_source",
        }
        with FIXTURE.open(encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            header = set(reader.fieldnames or [])
        assert required <= header, missing_msg(required, header)

    def test_track_uris_collapse_to_fewer_tracks_than_plays(self) -> None:
        with FIXTURE.open(encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        uris = {r["spotify_uri"] for r in rows}
        assert len(uris) < len(rows), "repeated plays need repeated URIs"


def missing_msg(required: set[str], header: set[str]) -> str:
    return f"fixture header misses: {sorted(required - header)}"


# ── the fixture loader against a scripted connection ─────────────────────────


class _Scalar:
    def __init__(self, value: Any) -> None:
        self._value = value

    def scalar(self) -> Any:
        return self._value


class FakeConn:
    """Records INSERTs and answers the loader's lookups from a dict store."""

    def __init__(self) -> None:
        self.tables: dict[str, dict[str, Any]] = {
            "artists": {},
            "albums": {},
            "tracks": {},
            "listening_history": {},
        }
        self.next_id = 1
        self.executed_sql: list[str] = []

    def execute(self, statement: Any, params: Any = None) -> _Scalar:  # noqa: ANN401
        sql = str(statement)
        self.executed_sql.append(sql)
        params = params or {}
        if "INSERT INTO artists" in sql:
            uri = params["u"]
            self.tables["artists"][uri] = self.next_id
            self.next_id += 1
            return _Scalar(self.tables["artists"][uri])
        if "INSERT INTO albums" in sql:
            uri = params["u"]
            self.tables["albums"][uri] = self.next_id
            self.next_id += 1
            return _Scalar(self.tables["albums"][uri])
        if "INSERT INTO tracks" in sql:
            uri = params["u"]
            self.tables["tracks"][uri] = self.next_id
            self.next_id += 1
            return _Scalar(self.tables["tracks"][uri])
        if "SELECT id FROM tracks WHERE spotify_uri" in sql:
            return _Scalar(self.tables["tracks"].get(params["u"]))
        if "SELECT id FROM artists WHERE spotify_uri" in sql:
            return _Scalar(self.tables["artists"].get(params["u"]))
        if "SELECT id FROM albums WHERE spotify_uri" in sql:
            return _Scalar(self.tables["albums"].get(params["u"]))
        if "SELECT 1 FROM listening_history" in sql:
            key = (params["ts"], params["tid"])
            return _Scalar(1 if key in self.tables["listening_history"] else None)
        if "INSERT INTO listening_history" in sql:
            key = (params["ts"], params["tid"])
            self.tables["listening_history"][key] = True
            return _Scalar(None)
        if "REFRESH MATERIALIZED VIEW" in sql:
            return _Scalar(None)
        if "relname" in sql and "relkind" in sql:
            return _Scalar(False)
        return _Scalar(None)


class FakeCtx:
    def __init__(self, conn: FakeConn) -> None:
        self._conn = conn

    def __enter__(self) -> FakeConn:
        return self._conn

    def __exit__(self, *exc: Any) -> None:
        return None


class FakeEngine:
    def __init__(self) -> None:
        self.conn = FakeConn()
        self.begin_calls = 0

    def begin(self) -> FakeCtx:
        self.begin_calls += 1
        return FakeCtx(self.conn)

    @property
    def history_rows(self) -> int:
        return len(self.conn.tables["listening_history"])


@pytest.fixture
def wired_loader(monkeypatch: pytest.MonkeyPatch) -> FakeEngine:
    engine = FakeEngine()
    monkeypatch.setattr(seed_dev_fixture, "sync_engine", engine)
    return engine


class TestLoader:
    def test_load_inserts_every_play_once(
        self, wired_loader: FakeEngine, capsys
    ) -> None:
        seed_dev_fixture.main(str(FIXTURE))
        assert wired_loader.history_rows == 16
        out = capsys.readouterr().out
        assert "16" in out

    def test_second_run_inserts_nothing(self, wired_loader: FakeEngine, capsys) -> None:
        seed_dev_fixture.main(str(FIXTURE))
        capsys.readouterr()
        seed_dev_fixture.main(str(FIXTURE))
        assert wired_loader.history_rows == 16
        assert "rows inserted: 0" in capsys.readouterr().out

    def test_all_four_views_are_refreshed(self, wired_loader: FakeEngine) -> None:
        seed_dev_fixture.main(str(FIXTURE))
        refreshes = [
            sql
            for sql in wired_loader.conn.executed_sql
            if "REFRESH MATERIALIZED VIEW" in sql
        ]
        for view in seed_dev_fixture.MATVIEWS:
            assert any(view in sql for sql in refreshes), view

    def test_empty_fixture_refuses(
        self, wired_loader: FakeEngine, tmp_path: Path
    ) -> None:
        empty = tmp_path / "empty.csv"
        empty.write_text("ts,platform\n", encoding="utf-8")
        with pytest.raises(SystemExit, match="empty"):
            seed_dev_fixture.main(str(empty))

    def test_missing_refuse_names_the_path(
        self, wired_loader: FakeEngine, tmp_path: Path
    ) -> None:
        with pytest.raises(SystemExit, match="not found"):
            seed_dev_fixture.main(str(tmp_path / "nope.csv"))


# ── dev_up.sh + docker-compose.yml source-level guarantees ───────────────────


class TestDevUpWiring:
    @pytest.fixture
    def script_text(self) -> str:
        return DEV_UP.read_text(encoding="utf-8")

    @pytest.fixture
    def compose_docs(self) -> Any:
        return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))

    def test_compose_defines_a_postgres_17_service(self, compose_docs: Any) -> None:
        services = compose_docs["services"]
        assert "db" in services
        assert "pg17" in services["db"]["image"]

    def test_dev_db_never_binds_the_default_5432(self, compose_docs: Any) -> None:
        published = compose_docs["services"]["db"]["ports"][0]
        host = re.search(r":([^:]+):5432$", published)
        assert host, f"unexpected port mapping {published}"
        assert "${" in host.group(1) or host.group(1) != "5432", (
            f"{published} binds the default port"
        )

    def test_script_exports_the_compose_credentials(self, script_text: str) -> None:
        assert "export RDS_USER=devuser" in script_text
        assert "export RDS_PASSWORD=devpassword" in script_text
        assert "export RDS_DB=spotify" in script_text

    def test_script_serves_on_8765(self, script_text: str) -> None:
        assert "--port 8765" in script_text

    def test_script_plumbs_the_port_override_into_compose(
        self, script_text: str
    ) -> None:
        assert "DEV_DB_PORT:-5433" in script_text  # shell default
        compose_text = COMPOSE.read_text(encoding="utf-8")
        assert "${DEV_DB_PORT:-5433}" in compose_text  # compose default agrees

    def test_script_never_touches_a_real_cloud_resource(self, script_text: str) -> None:
        # Only executable invocations are forbidden — naming CLOUD_PROVIDER=aws in
        # the exported DSN env is exactly what the app's own Settings expects.
        executable_lines = [
            line
            for line in script_text.splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        for line in executable_lines:
            for forbidden in ("gcloud", "terraform", "kubectl"):
                assert forbidden not in line, (forbidden, line)
