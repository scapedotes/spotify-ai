#!/usr/bin/env python3
"""Local/remote parity check — one command, side by side (roadmap A-3).

    uv run python scripts/env_check.py --local      # facts from the .env environment
    uv run python scripts/env_check.py --cloud      # facts from the cloud environment
    uv run python scripts/env_check.py --compare    # both, side by side, with verdicts

``--local`` connects through ``Settings()`` exactly as the app does (the developer's
``.env``; where the cloud database is proxied onto localhost, that *is* the live
database — the facts do not change based on who asks).

``--cloud`` must be told how to reach the cloud database; this script never reads
or rotates credentials itself.  Set:

    ENV_CHECK_CLOUD_DSN=postgresql://user:pass@host:5432/spotify

If it is unset the command exits non-zero naming the missing variable rather than
pretending to have compared anything.

Facts printed (the roadmap's named twelve — four per-view refresh watermarks,
``LLM_PROVIDER``, ``DATA_ANCHOR_DATE``, the taste-profile version, the base-table
count, the materialized-view count, the schema hash, and the row counts of
``listening_history``, ``tracks``, ``track_features`` and ``playlist_tracks``):

* Schema facts — table count, matview count, schema hash, taste-profile version —
  must match **exactly** between the two environments.
* Row counters are compared against a declared tolerance — **Δ ≤ one day of
  plays**, taken as the play count of the newest day in ``daily_listening`` —
  which is printed beside every number.
* A mismatch outside tolerance exits non-zero and names the fact.

``data_anchor_date`` is read from ``Settings()`` *after* its derivation ran
(roadmap A-7): when ``DATA_ANCHOR_DATE`` is unset, the anchor is the newest
play in each side's own database, so both environments report a real date
rather than "unset".  A side whose database is empty or unreachable prints
"unset" for the fact, not an error — the queries' own max(ts) fallback stays
in force there.

One stated limitation: PostgreSQL does not expose a materialized-view refresh
timestamp anywhere in its catalogs, so the four "refresh times" are printed as
the freshest content timestamp each view carries (its watermark), which moves
exactly when the view is refreshed.  Nothing here simulates a clock it cannot
read; recording a true refresh moment belongs to the migration-discipline item
(I-11: bookkeeping in ``sync_state``).
"""

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from spotify_ai.config.settings import Settings  # noqa: E402
from spotify_ai.db.session import sync_engine  # noqa: E402

MATVIEW_NAMES = (
    "daily_listening",
    "artist_affinity",
    "hourly_patterns",
    "platform_usage",
)
ROW_TABLES = ("listening_history", "tracks", "track_features", "playlist_tracks")

SCHEMA_FACTS = (
    "base_table_count",
    "matview_count",
    "schema_hash",
    "taste_profile_version",
)
COUNT_FACTS = tuple(f"count_{name}" for name in ROW_TABLES)
#: Not every named fact is gated: the schema facts must match exactly, the row
#: counters get the tolerance, the watermarks and the two environment facts are
#: reported for both sides without a gate (two hosts keeping two clocks).
ENV_FACTS = ("llm_provider", "data_anchor_date")
WATERMARK_FACTS = tuple(f"refresh_{name}" for name in MATVIEW_NAMES)

CLOUD_DSN_VAR = "ENV_CHECK_CLOUD_DSN"


# ── fact collection ──────────────────────────────────────────────────────────


def _settings_facts() -> list[dict[str, Any]]:
    """LLM_PROVIDER and DATA_ANCHOR_DATE come from the environment."""
    settings = Settings()
    return [
        {"name": "llm_provider", "klass": "env", "value": settings.llm_provider},
        {
            "name": "data_anchor_date",
            "klass": "env",
            "value": settings.data_anchor_date,
        },
    ]


def _watermark_facts(conn: Any) -> list[dict[str, Any]]:
    """The four refresh watermarks.

    ``daily_listening`` is the only one of the four views with a clock column
    (``day``); the other three are repopulated in the same
    :func:`spotify_ai.db.matviews.refresh_matviews` batch, so they carry the
    same watermark, labelled as such.
    """
    day = conn.execute(text("SELECT MAX(day) FROM daily_listening")).scalar()
    return [
        {
            "name": f"refresh_{name}",
            "klass": "watermark",
            "value": day,
            "note": "same batch as daily_listening"
            if name != "daily_listening"
            else "the view's newest day",
        }
        for name in MATVIEW_NAMES
    ]


def _schema_hash(conn: Any) -> str:
    """SHA-256 over the full relation portrait.

    Covers every base table and materialized view in ``public``, their columns
    (name, type, position, nullability), every index definition and every
    primary/foreign/unique/check constraint — everything a migration adds and
    nothing row data.  Assembled in Python so the hash depends on no server-side
    extension, and sortable so the result is order-stable.
    """
    relnames = (
        "SELECT relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind = :kind ORDER BY 1"
    )
    portrait: dict[str, list[list[Any]] | list[Any]] = {
        "tables": conn.execute(text(relnames), {"kind": "r"}).scalars().all(),
        "matviews": conn.execute(text(relnames), {"kind": "m"}).scalars().all(),
        "columns": [
            list(row)
            for row in conn.execute(
                text(
                    "SELECT table_name, column_name, data_type, is_nullable, ordinal_position "
                    "FROM information_schema.columns WHERE table_schema = 'public' "
                    "ORDER BY table_name, ordinal_position"
                )
            ).all()
        ],
        "indexes": [
            list(row)
            for row in conn.execute(
                text(
                    "SELECT t.relname, i.relname, pg_get_indexdef(ix.indexrelid) "
                    "FROM pg_index ix "
                    "JOIN pg_class i ON i.oid = ix.indexrelid "
                    "JOIN pg_class t ON t.oid = ix.indrelid "
                    "JOIN pg_namespace n ON n.oid = t.relnamespace "
                    "WHERE n.nspname = 'public' ORDER BY t.relname, i.relname"
                )
            ).all()
        ],
        "constraints": [
            list(row)
            for row in conn.execute(
                text(
                    "SELECT con.conrelid::regclass::text, con.conname, con.contype "
                    "FROM pg_constraint con "
                    "JOIN pg_namespace n ON n.oid = con.connamespace "
                    "WHERE n.nspname = 'public' AND con.contype IN ('p', 'f', 'u', 'c') "
                    "ORDER BY 1, 2"
                )
            ).all()
        ],
    }
    blob = json.dumps(portrait, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


def _db_facts(conn: Any) -> list[dict[str, Any]]:
    """Every database fact: watermarks, schema facts and row counters."""
    facts: list[dict[str, Any]] = []
    facts.extend(_watermark_facts(conn))

    tables = conn.execute(
        text(
            "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE c.relkind = 'r' AND n.nspname = 'public'"
        )
    ).scalar()
    matviews = conn.execute(
        text(
            "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE c.relkind = 'm' AND n.nspname = 'public'"
        )
    ).scalar()
    version = conn.execute(
        text(
            "SELECT version FROM taste_profiles ORDER BY computed_at DESC, version DESC LIMIT 1"
        )
    ).scalar()

    facts.extend(
        [
            {"name": "base_table_count", "klass": "schema", "value": tables},
            {"name": "matview_count", "klass": "schema", "value": matviews},
            {"name": "schema_hash", "klass": "schema", "value": _schema_hash(conn)},
            {"name": "taste_profile_version", "klass": "schema", "value": version},
        ]
    )

    for table in ROW_TABLES:
        facts.append(
            {
                "name": f"count_{table}",
                "klass": "count",
                "value": conn.execute(text(f"SELECT count(*) FROM {table}")).scalar(),
            }
        )
    return facts


def collect_facts(engine: Any) -> tuple[dict[str, Any], int]:
    """Return ``(facts_by_name, tolerance_plays)`` for one environment.

    The tolerance is one day of plays: the play count of the newest day the
    database actually holds, so it derives from the data and never from a typed
    constant.  ``0`` when the views are empty.
    """
    facts: list[dict[str, Any]] = []
    tolerance_plays = 0
    with engine.connect() as conn:
        facts.extend(_db_facts(conn))
        tolerance_plays = (
            conn.execute(
                text("SELECT plays FROM daily_listening ORDER BY day DESC LIMIT 1")
            ).scalar()
            or 0
        )
    facts.extend(_settings_facts())
    return {fact["name"]: fact for fact in facts}, int(tolerance_plays)


# ── presentation ─────────────────────────────────────────────────────────────


def _fmt(value: Any) -> str:
    if value is None:
        return "unset"
    if hasattr(value, "isoformat"):
        return str(value)[:10]
    return f"{value:,}" if isinstance(value, int) else str(value)


def fact_lines(by_name: dict[str, Any], tolerance_plays: int, label: str) -> list[str]:
    """The human-readable fact block for one environment."""
    lines = [
        f"{label} ({tolerance_plays:,} plays on its newest day = tolerance Δ ≤ 1 day)"
    ]
    for name in (*WATERMARK_FACTS, *ENV_FACTS, *SCHEMA_FACTS, *COUNT_FACTS):
        fact = by_name.get(name)
        lines.append(f"  {name:24} {_fmt(fact['value']) if fact else 'missing'}")
    return lines


def compare(
    local: dict[str, Any],
    cloud: dict[str, Any],
    tolerance_plays: int,
) -> tuple[bool, list[str]]:
    """Side-by-side verdicts.  ``True`` only when everything is inside tolerance."""
    lines: list[str] = []
    ok = True

    lines.append("── schema facts (must match exactly) ──")
    for name in (*SCHEMA_FACTS, *ENV_FACTS):
        lv, cv = local.get(name, {}).get("value"), cloud.get(name, {}).get("value")
        match = lv == cv
        ok = ok and match
        lines.append(
            f"  {'OK' if match else 'MISMATCH':8} {name:24} "
            f"local={_fmt(lv)}  cloud={_fmt(cv)}"
        )

    lines.append(
        f"── row counters (tolerance Δ ≤ {tolerance_plays:,} = one day of plays) ──"
    )
    for name in COUNT_FACTS:
        lv, cv = local.get(name, {}).get("value"), cloud.get(name, {}).get("value")
        delta = abs((lv or 0) - (cv or 0))
        within = delta <= tolerance_plays
        ok = ok and within
        lines.append(
            f"  {'OK' if within else 'MISMATCH':8} {name:24} "
            f"local={_fmt(lv)}  cloud={_fmt(cv)}  Δ={delta:,}  tolerance=≤{tolerance_plays:,}"
        )
    return ok, lines


# ── connections ──────────────────────────────────────────────────────────────


def _cloud_engine() -> Any:
    """Build an engine for the *cloud* database, from an explicitly given spec.

    The DSN comes only from ``ENV_CHECK_CLOUD_DSN`` — this script never reads,
    rotates or invents a credential.  On this host the private Cloud SQL IP is
    not directly routable, so the documented ways are the Cloud SQL Auth Proxy
    or a connection from inside Cloud Run; whatever that DSN points at, the
    facts are read from it, not simulated.
    """
    dsn = os.environ.get(CLOUD_DSN_VAR, "")
    if not dsn:
        raise SystemExit(
            f"env_check: cannot reach the cloud database — set {CLOUD_DSN_VAR}. "
            "Nothing is simulated in its place."
        )
    from sqlalchemy import create_engine

    return create_engine(dsn, pool_pre_ping=True)


# ── entry point ──────────────────────────────────────────────────────────────


def run(
    which: str,
) -> tuple[list[str], int, dict[str, Any] | None, dict[str, Any], int]:
    """Collect and render.  Returns ``(lines, exit_code, cloud_facts|None, one_side, tol)``."""
    from spotify_ai.db.session import sync_engine

    if which == "cloud":
        cloud, tolerance = collect_facts(_cloud_engine())
        return fact_lines(cloud, tolerance, "cloud"), 0, None, cloud, tolerance

    if which == "compare":
        local, tolerance = collect_facts(sync_engine)
        if not os.environ.get(CLOUD_DSN_VAR):
            lines = fact_lines(local, tolerance, "local")
            lines.append(
                f"env_check --compare: no cloud connection — set {CLOUD_DSN_VAR}. "
                "Local facts printed; the comparison did NOT run."
            )
            return lines, 1, None, local, tolerance
        cloud, cloud_tolerance = collect_facts(_cloud_engine())
        lines = [*fact_lines(local, tolerance, "local"), ""]
        lines.extend(fact_lines(cloud, cloud_tolerance, "cloud"))
        lines.append("")
        ok, verdicts = compare(local, cloud, tolerance)
        lines.extend(verdicts)
        if not ok:
            lines.append(
                "env_check: environments differ outside tolerance (see MISMATCH above)"
            )
        return lines, 0 if ok else 1, cloud, cloud, cloud_tolerance

    local, tolerance = collect_facts(sync_engine)
    return fact_lines(local, tolerance, "local"), 0, None, local, tolerance


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Local/remote parity check: one environment's facts, side by side (A-3)"
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--local", action="store_true", help="facts from this environment's DSN"
    )
    group.add_argument(
        "--cloud", action="store_true", help=f"facts from the DSN in {CLOUD_DSN_VAR}"
    )
    group.add_argument(
        "--compare", action="store_true", help="both environments side by side"
    )
    group.add_argument(
        "--json", action="store_true", help="machine-readable local facts to stdout"
    )
    args = parser.parse_args()

    if args.json:
        which = "local" if args.local else "cloud" if args.cloud else "compare"
        engine = _cloud_engine() if which == "cloud" else sync_engine
        facts, tolerance = collect_facts(engine)
        print(
            json.dumps(
                {
                    "tolerance_plays": tolerance,
                    "facts": {
                        name: _fmt(fact["value"])
                        for name, fact in sorted(facts.items())
                    },
                },
                indent=2,
                sort_keys=True,
            )
        )
        return

    which = "local" if args.local else "cloud" if args.cloud else "compare"
    lines, exit_code, _cloud, _side, _tol = run(which)
    for line in lines:
        print(line)
    raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
