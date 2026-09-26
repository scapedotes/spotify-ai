"""Apply all pending SQL migration files to the RDS database.

Runs each SQL statement individually since asyncpg doesn't support
multi-statement execution. Strips BEGIN/COMMIT since SQLAlchemy manages
transactions.

Usage: uv run python scripts/apply_migrations.py
"""

import re
import sys
from pathlib import Path

from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from spotify_ai.db.session import async_session_factory

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"

MIGRATION_ORDER = [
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


def split_sql(text_: str) -> list[str]:
    """Split SQL into individual statements.

    Respects single-quoted strings (with '' escaping), dollar-quoting,
    and block/line comments so semicolons inside literals are not split on.
    Strips BEGIN/COMMIT since SQLAlchemy manages transactions.
    """
    # Remove block comments
    no_blocks = re.sub(r"/\*.*?\*/", "", text_, flags=re.DOTALL)

    # Tokenize: we walk through character by character tracking context
    statements = []
    current = []
    i = 0
    n = len(no_blocks)

    while i < n:
        ch = no_blocks[i]

        # -- line comment: skip to newline
        if ch == "-" and i + 1 < n and no_blocks[i + 1] == "-":
            while i < n and no_blocks[i] != "\n":
                i += 1
            continue

        # Single-quoted string: track '' escapes
        if ch == "'":
            current.append(ch)
            i += 1
            while i < n:
                current.append(no_blocks[i])
                if no_blocks[i] == "'":
                    # Check for '' (escaped quote)
                    if i + 1 < n and no_blocks[i + 1] == "'":
                        i += 1
                        current.append(no_blocks[i])
                    else:
                        break  # End of string
                i += 1

        # Dollar-quoted string: $$...$$
        elif ch == "$":
            # Find the tag (e.g., $func$)
            tag_start = i
            i += 1
            while i < n and no_blocks[i] != "$":
                i += 1
            if i < n:
                tag_end = i  # points to closing $
                tag = no_blocks[tag_start : tag_end + 1]
                current.append(tag)
                i += 1
                # Find matching closing tag. Leave i on the tag's last char so
                # the outer loop's i += 1 advances just past it — otherwise the
                # statement-terminating ';' right after the tag gets skipped and
                # the following statement merges into this one.
                while i < n:
                    if no_blocks[i] == "$" and no_blocks[i : i + len(tag)] == tag:
                        current.append(tag)
                        i += len(tag) - 1
                        break
                    current.append(no_blocks[i])
                    i += 1

        elif ch == ";":
            stmt = "".join(current).strip()
            # Skip transaction control keywords
            if stmt and stmt.upper() not in ("BEGIN", "COMMIT", "ROLLBACK", ""):
                statements.append(stmt)
            current = []

        else:
            current.append(ch)

        i += 1

    # Trailing statement without semicolon
    if current:
        stmt = "".join(current).strip()
        if stmt and stmt.upper() not in ("BEGIN", "COMMIT", "ROLLBACK", ""):
            statements.append(stmt)

    # Filter out empty/comment-only leftovers
    result = []
    for stmt in statements:
        clean = re.sub(r"--[^\n]*", "", stmt).strip()
        if clean and clean != ";":
            result.append(stmt)
    return result


async def apply_sql_file(path: Path) -> int:
    """Execute each statement in a SQL file individually."""
    sql = path.read_text().strip()
    if not sql:
        print("  [SKIP] empty file")
        return 0

    statements = split_sql(sql)
    print(f"  {len(statements)} statements to execute")

    executed = 0
    for i, stmt in enumerate(statements, 1):
        display = stmt.strip()[:80].replace("\n", " ")
        async with async_session_factory() as session:
            try:
                await session.execute(text(stmt))
                await session.commit()
                executed += 1
            except Exception as e:
                await session.rollback()
                print(f"  ✗ [{i}] {display}…")
                print(f"      {e}")
                return executed
    return executed


async def main():
    print("Applying migrations to RDS…\n")

    for name in MIGRATION_ORDER:
        path = MIGRATIONS_DIR / name
        if not path.exists():
            print(f"  [SKIP] {name} — not found")
            continue
        print(f"── {name} ──")
        n = await apply_sql_file(path)
        print(f"  → {n} statements executed\n")

    print("── Verification ──")
    async with async_session_factory() as session:
        tables = await session.execute(
            text(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'public' AND table_type = 'BASE TABLE' "
                "ORDER BY table_name"
            )
        )
        rows = tables.all()
        print(f"  Tables ({len(rows)}): {', '.join(r[0] for r in rows)}")

        mvs = await session.execute(
            text(
                "SELECT relname FROM pg_class "
                "WHERE relkind = 'm' AND relnamespace = 'public'::regnamespace "
                "ORDER BY relname"
            )
        )
        mv_rows = mvs.all()
        if mv_rows:
            print(f"  Materialized views: {', '.join(r[0] for r in mv_rows)}")

        track_cols = await session.execute(
            text(
                "SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_name = 'tracks' ORDER BY ordinal_position"
            )
        )
        cols = track_cols.all()
        print(f"\n  tracks columns ({len(cols)}):")
        for c in cols:
            print(f"    {c[0]:30s} {c[1]}")

        feat_cols = await session.execute(
            text(
                "SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_name = 'track_features' ORDER BY ordinal_position"
            )
        )
        fcols = feat_cols.all()
        print(f"\n  track_features columns ({len(fcols)}):")
        for c in fcols:
            print(f"    {c[0]:30s} {c[1]}")

    print("\nDone.")


if __name__ == "__main__":
    import asyncio

    asyncio.run(main())
