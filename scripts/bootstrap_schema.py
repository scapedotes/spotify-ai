"""Create the base schema on a fresh database, before the SQL migrations.

The ORM models own the base tables; ``migrations/001..008`` only ALTER them,
add indexes and materialized views.  A brand-new database therefore needs this
step first, plus the pgvector extension that the vector columns require.

Order of operations for a new environment:

    uv run python scripts/bootstrap_schema.py   # extension + 22 base tables
    uv run python scripts/apply_migrations.py   # 001 → 008

Usage::

    uv run python scripts/bootstrap_schema.py
"""

import sys
from pathlib import Path

from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from spotify_ai.config.settings import Settings
from spotify_ai.db.models import Base
from spotify_ai.db.session import sync_engine


def _scalar(conn, statement: str) -> object:
    """Execute a single-value query and return the first column."""
    return conn.execute(text(statement)).scalar()


def main() -> None:
    """Create the vector extension and every ORM table, then report the result."""
    settings = Settings()
    config = settings.get_db_config()
    print(
        f"target: provider={settings.cloud_provider} "
        f"host={config['host']} port={config['port']} database={config['database']} "
        f"user={config['username']}"
    )

    with sync_engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))

    Base.metadata.create_all(sync_engine)

    with sync_engine.begin() as conn:
        vector_version = _scalar(
            conn, "SELECT extversion FROM pg_extension WHERE extname = 'vector'"
        )
        server_version = _scalar(conn, "SHOW server_version")
        tables = _scalar(
            conn,
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'",
        )
        vector_columns = _scalar(
            conn,
            "SELECT count(*) FROM information_schema.columns "
            "WHERE table_schema = 'public' AND udt_name = 'vector'",
        )

    print(f"server={server_version} pgvector={vector_version}")
    print(f"base tables={tables} vector columns={vector_columns}")
    if not vector_version:
        raise SystemExit("pgvector extension is missing — vector columns will not work")
    if not isinstance(tables, int) or tables < 20:
        raise SystemExit(f"expected the full base schema, found {tables} tables")


if __name__ == "__main__":
    main()
