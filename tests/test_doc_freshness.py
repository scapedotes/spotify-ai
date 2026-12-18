"""Doc freshness — every count the documents state, checked against the database.

Roadmap item **I-4**.  Two halves:

1. ``scripts/check_doc_refs.py`` is the repository artefact.  This module runs it
   against the real tree (it must report ``RESULT: PASS``) and against throwaway
   fixture trees to prove it actually *fails* on each defect class the item names:
   a dangling item reference, a known-issue id no roadmap item cites, and a
   brief-coverage row that does not parse into cells.
2. :data:`CLAIMS` is the registry of every count the living documents state about
   the database.  Each claim names the document, a regex that finds the number in
   it, and the live fact it must agree with.  Row counters are compared with
   ``scripts/env_check.py``'s tolerance rule — **one day of plays**, the play count
   of the newest day in ``daily_listening``, taken from ``env_check.collect_facts``
   rather than re-derived here.  Schema-shaped facts (the taste-profile version and
   the table / matview / index counts) gate exactly, as they do in ``env_check``.
   Percentages are compared in percentage points, with the same one-day-of-plays
   tolerance expressed against their own denominator.  The dataset end date is a
   fact, not a counter, and is compared exactly — a one-day-stale end date is
   precisely the defect KI-019 records.

A failing claim names the document, the line and both numbers.

**Scope, and what is deliberately not scanned.**  The archived roadmap
(``docs/roadmap-history.md``) and the dated session log (``docs/PROGRESS.md``)
are excluded: their numbers are statements about a moment, not live claims, and
rewriting a log would falsify it.  The same reason excludes the dated plans and
records under ``docs/`` (``data-import-status.md``, ``gcp-deployment-plan.md``,
``plan-2026-09-26-personalization.md``, ``personalization-learning-loop.md``).
``ARCHITECTURE.md`` and ``docs/database-architecture.md`` are architecture
references owned by roadmap **I-7**; their non-database claims (test counts, file
counts) are not database counts and are out of this registry.

**One exclusion inside the scanned documents.** Counters that the document itself
declares to be moving readings rather than claims — ``conversation_memory``,
``chat_sessions``, ``chat_messages`` and ``learning_runs``, which ``README.md``
marks with a ``~`` and an explicit "read at <time>" stamp because they move within
the hour — are not gated: a reading cannot be stale, and gating one would fail on
another writer's traffic rather than on a documentation defect. The documents keep
their as-of stamp for those four; every other count is gated.

When the database cannot be reached the count checks **skip with the reason**,
printing the connection error, instead of failing on the environment: a
freshness check that cannot read the source has nothing to say about staleness.
"""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
CHECK_DOC_REFS = ROOT / "scripts" / "check_doc_refs.py"


# ── env_check, for its tolerance rule (reused, never invented twice) ──────────


def _load_env_check() -> Any:
    spec = importlib.util.spec_from_file_location(
        "env_check", ROOT / "scripts" / "env_check.py"
    )
    assert spec is not None and spec.loader is not None, "cannot load env_check.py"
    module = importlib.util.module_from_spec(spec)
    sys.modules["env_check"] = module
    spec.loader.exec_module(module)
    return module


env_check = _load_env_check()


# ── the live facts ───────────────────────────────────────────────────────────

COUNT_SQL: dict[str, str] = {
    "plays": "SELECT count(*) FROM listening_history",
    "played_tracks": (
        "SELECT count(DISTINCT track_id) FROM listening_history WHERE track_id IS NOT NULL"
    ),
    "tracks": "SELECT count(*) FROM tracks",
    "track_features": "SELECT count(*) FROM track_features",
    "featureless_played": (
        "SELECT count(*) FROM ("
        "  SELECT DISTINCT track_id FROM listening_history WHERE track_id IS NOT NULL"
        ") p WHERE NOT EXISTS ("
        "  SELECT 1 FROM track_features f WHERE f.track_id = p.track_id)"
    ),
    "vibe_vectors": "SELECT count(*) FROM semantic_vibe_vectors",
    "memory_rows": "SELECT count(*) FROM conversation_memory",
    "artists": "SELECT count(*) FROM artists",
    "artists_with_genres": (
        "SELECT count(*) FROM artists "
        "WHERE genres IS NOT NULL AND jsonb_array_length(COALESCE(genres,'[]'::jsonb)) > 0"
    ),
    "albums": "SELECT count(*) FROM albums",
    "user_playlists": "SELECT count(*) FROM user_playlists",
    "playlist_tracks": "SELECT count(*) FROM playlist_tracks",
    "saved_tracks": "SELECT count(*) FROM saved_tracks",
    "saved_albums": "SELECT count(*) FROM saved_albums",
    "followed_artists": "SELECT count(*) FROM followed_artists",
    "followed_users": "SELECT count(*) FROM followed_users",
    "cultural_references": "SELECT count(*) FROM cultural_references",
    "taste_profiles": "SELECT count(*) FROM taste_profiles",
    "taste_snapshots": "SELECT count(*) FROM taste_snapshots",
    "learning_runs": "SELECT count(*) FROM learning_runs",
    "learning_run_errors": "SELECT count(*) FROM learning_runs WHERE status = 'error'",
    "chat_sessions": "SELECT count(*) FROM chat_sessions",
    "chat_messages": "SELECT count(*) FROM chat_messages",
    "app_feedback": "SELECT count(*) FROM app_feedback",
    "plays_with_features": (
        "SELECT count(*) FROM listening_history lh WHERE EXISTS ("
        "  SELECT 1 FROM track_features f WHERE f.track_id = lh.track_id)"
    ),
    "db_size_mb": "SELECT (pg_database_size(current_database()) / 1048576)::int",
}

EXACT_SQL: dict[str, str] = {
    "taste_version": "SELECT max(version) FROM taste_profiles",
    "tables": (
        "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE c.relkind = 'r' AND n.nspname = 'public'"
    ),
    "matviews": (
        "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE c.relkind = 'm' AND n.nspname = 'public'"
    ),
    "indexes": "SELECT count(*) FROM pg_indexes WHERE schemaname = 'public'",
    "dataset_end": "SELECT max(ts)::date::text FROM listening_history",
}

#: percentage fact -> (numerator fact, denominator fact)
PERCENT: dict[str, tuple[str, str]] = {
    "feature_coverage": ("track_features", "tracks"),
    "vibe_coverage": ("vibe_vectors", "tracks"),
    "plays_coverage": ("plays_with_features", "plays"),
}

#: Counters the *running application* increments: a scheduler tick, a chat turn, a backfill batch
#: or a taste rebuild adds rows with no import and no document edit. A document states these as of
#: a date, so they are gated monotonically - the database may not go backwards - rather than by
#: equality. Equality here fails whenever the app happens to be busy between two runs, which is
#: exactly KI-029: a gate that tests whether the machine is idle.
GROWS: frozenset[str] = frozenset(
    {
        "vibe_vectors",
        "memory_rows",
        "learning_runs",
        "learning_run_errors",
        "chat_sessions",
        "chat_messages",
        "app_feedback",
        "cultural_references",
        "taste_profiles",
        "taste_snapshots",
        "taste_version",
    }
)

KIND: dict[str, str] = {
    **{name: "count" for name in COUNT_SQL},
    **{name: "exact" for name in EXACT_SQL},
    **{name: "percent" for name in PERCENT},
    # the dataset end is a date, not a counter: a one-day-stale end date is the
    # defect KI-019 records, so it is compared exactly.
    "dataset_end": "date",
}
KIND.update({name: "at_least" for name in GROWS})
assert GROWS <= set(KIND), sorted(
    GROWS - set(KIND)
)  # a typo here must not pass silently


def _live_facts() -> tuple[dict[str, Any], int]:
    """``(facts, tolerance_plays)`` from the live database.

    ``env_check.collect_facts`` supplies the tolerance — the play count of the
    newest day in ``daily_listening`` — so the rule has exactly one definition.
    """
    from sqlalchemy import text

    from spotify_ai.db.session import sync_engine

    _env_facts, tolerance = env_check.collect_facts(sync_engine)
    facts: dict[str, Any] = {}
    with sync_engine.connect() as conn:
        for name, sql in {**COUNT_SQL, **EXACT_SQL}.items():
            facts[name] = conn.execute(text(sql)).scalar()
    for name, (numerator, denominator) in PERCENT.items():
        facts[name] = round(100.0 * facts[numerator] / facts[denominator], 2)
    return facts, int(tolerance)


@pytest.fixture(scope="module")
def live() -> tuple[dict[str, Any], int]:
    """Live facts, or a skip that says why the source could not be read."""
    try:
        return _live_facts()
    except Exception as exc:  # OperationalError, OSError, pool timeout, …
        pytest.skip(
            "database unreachable — documented counts cannot be checked against it "
            f"({type(exc).__name__}: {str(exc).splitlines()[0][:150]}); start the "
            "Cloud SQL proxy on 127.0.0.1:5432 and re-run"
        )


# ── the registry of documented counts ────────────────────────────────────────


@dataclass(frozen=True)
class Claim:
    """One documented count: where it is written, and which fact it must match.

    ``pattern`` may capture groups that are not in ``facts`` (a confidence, a
    sample size); only the mapped groups are gated.
    """

    doc: str
    pattern: str
    facts: dict[str, str] = field(default_factory=dict)
    note: str = ""


CLAIMS: tuple[Claim, ...] = (
    # ── README.md — the documented-counts table ──────────────────────────────
    Claim(
        "docs/dataset-and-operations.md",
        r"taste model v(?P<ver>\d+), confidence (?P<conf>[\d.]+) over (?P<sample>[\d,]+) plays",
        {"ver": "taste_version"},
    ),
    Claim(
        "docs/dataset-and-operations.md",
        r"deployed URL \((?P<plays>[\d,]+) plays verified\)",
        {"plays": "plays"},
    ),
    Claim(
        "docs/dataset-and-operations.md",
        r"vibe vectors cover (?P<vibe>[\d,]+) of (?P<tracks>[\d,]+) tracks",
        {"vibe": "vibe_vectors", "tracks": "tracks"},
    ),
    Claim(
        "docs/dataset-and-operations.md",
        r"\|\s*`listening_history`\s*\|\s*(?P<plays>[\d,]+)\s*\|\s*2009-02-17 → (?P<end>[\d-]+)",
        {"plays": "plays", "end": "dataset_end"},
    ),
    Claim(
        "docs/dataset-and-operations.md",
        r"\|\s*`tracks`\s*\|\s*(?P<tracks>[\d,]+)\s*\|\s*(?P<played>[\d,]+) of them played",
        {"tracks": "tracks", "played": "played_tracks"},
    ),
    Claim(
        "docs/dataset-and-operations.md",
        r"\|\s*`artists`\s*\|\s*(?P<artists>[\d,]+)\s*\|\s*(?P<genres>[\d,]+) with genres",
        {"artists": "artists", "genres": "artists_with_genres"},
    ),
    Claim(
        "docs/dataset-and-operations.md",
        r"\|\s*`albums`\s*\|\s*(?P<v>[\d,]+)\s*\|",
        {"v": "albums"},
    ),
    Claim(
        "docs/dataset-and-operations.md",
        r"\|\s*`track_features`\s*\|\s*(?P<feat>[\d,]+)\s*\|\s*(?P<pct>[\d.]+) % of the "
        r"catalog; (?P<gap>[\d,]+) \*played\* tracks",
        {
            "feat": "track_features",
            "pct": "feature_coverage",
            "gap": "featureless_played",
        },
    ),
    Claim(
        "docs/dataset-and-operations.md",
        r"\|\s*`user_playlists`\s*\|\s*(?P<v>[\d,]+)\s*\|",
        {"v": "user_playlists"},
    ),
    Claim(
        "docs/dataset-and-operations.md",
        r"\|\s*`playlist_tracks`\s*\|\s*(?P<v>[\d,]+)\s*\|",
        {"v": "playlist_tracks"},
    ),
    Claim(
        "docs/dataset-and-operations.md",
        r"\|\s*`saved_tracks`\s*\|\s*(?P<v>[\d,]+)\s*\|",
        {"v": "saved_tracks"},
    ),
    Claim(
        "docs/dataset-and-operations.md",
        r"\|\s*`saved_albums`\s*\|\s*(?P<v>[\d,]+)\s*\|",
        {"v": "saved_albums"},
    ),
    Claim(
        "docs/dataset-and-operations.md",
        r"\|\s*`followed_artists`\s*/\s*`followed_users`\s*\|\s*(?P<fa>[\d,]+)\s*/\s*"
        r"(?P<fu>[\d,]+)\s*\|",
        {"fa": "followed_artists", "fu": "followed_users"},
    ),
    Claim(
        "docs/dataset-and-operations.md",
        r"\|\s*`semantic_vibe_vectors`\s*\|\s*(?P<vibe>[\d,]+)\s*\|\s*per-track vibe "
        r"embeddings — (?P<pct>[\d.]+) %",
        {"vibe": "vibe_vectors", "pct": "vibe_coverage"},
    ),
    Claim(
        "docs/dataset-and-operations.md",
        r"\|\s*`conversation_memory`\s*\|\s*\*\*~(?P<mem>[\d,]+)\*\*\s*\|",
        {"mem": "memory_rows"},
    ),
    Claim(
        "docs/dataset-and-operations.md",
        r"\|\s*`cultural_references`\s*\|\s*(?P<v>[\d,]+)\s*\|",
        {"v": "cultural_references"},
    ),
    Claim(
        "docs/dataset-and-operations.md",
        r"\|\s*`taste_profiles`\s*/\s*`taste_snapshots`\s*\|\s*(?P<tp>[\d,]+)\s*/\s*"
        r"(?P<ts>[\d,]+)\s*\|\s*newest profile: v(?P<ver>\d+)",
        {"tp": "taste_profiles", "ts": "taste_snapshots", "ver": "taste_version"},
    ),
    Claim(
        "docs/dataset-and-operations.md",
        r"\*\*The last (?P<gap>[\d,]+) played tracks\*\* have no features",
        {"gap": "featureless_played"},
    ),
    Claim(
        "docs/dataset-and-operations.md",
        r"\|\s*`app_feedback`\s*\|\s*(?P<v>[\d,]+)\s*\|",
        {"v": "app_feedback"},
    ),
    Claim(
        "docs/dataset-and-operations.md",
        r"Database totals: \*\*(?P<tables>[\d,]+) tables, (?P<idx>[\d,]+) indexes, "
        r"(?P<mv>[\d,]+) materialised views",
        {"tables": "tables", "idx": "indexes", "mv": "matviews"},
    ),
    Claim(
        "docs/dataset-and-operations.md",
        r"`vector`, (?P<mb>[\d,]+) MB\.\*\*",
        {"mb": "db_size_mb"},
    ),
    Claim(
        "docs/dataset-and-operations.md",
        r"the buckets sum to the (?P<plays>[\d,]+) in the table above",
        {"plays": "plays"},
    ),
    # ── ROADMAP.md — the baseline table and the item rows that quote it ──────
    Claim(
        "ROADMAP.md",
        r"\|\s*Data\s*\|\s*(?P<plays>[\d,]+) plays, 2009-02-17 → (?P<end>[\d-]+), "
        r"(?P<played>[\d,]+) distinct tracks, (?P<tracks>[\d,]+) tracks, (?P<artists>[\d,]+) "
        r"artists, (?P<feat>[\d,]+) `track_features`, (?P<pl>[\d,]+) playlists / "
        r"(?P<pt>[\d,]+) `playlist_tracks`, (?P<mb>[\d,]+) MB",
        {
            "plays": "plays",
            "end": "dataset_end",
            "played": "played_tracks",
            "tracks": "tracks",
            "artists": "artists",
            "feat": "track_features",
            "pl": "user_playlists",
            "pt": "playlist_tracks",
            "mb": "db_size_mb",
        },
    ),
    Claim(
        "ROADMAP.md",
        r"\|\s*Memory\s*\|\s*~(?P<mem>\d+) memory rows; (?P<vibe>[\d,]+)/(?P<tracks>[\d,]+) "
        r"vibe vectors; (?P<cult>\d+) cultural references?; taste model v(?P<ver>\d+)",
        {
            "mem": "memory_rows",
            "vibe": "vibe_vectors",
            "tracks": "tracks",
            "cult": "cultural_references",
            "ver": "taste_version",
        },
    ),
    Claim(
        "ROADMAP.md",
        r"(?P<plays>[\d,]+) plays since 2009",
        {"plays": "plays"},
    ),
    Claim(
        "ROADMAP.md",
        r"\((?P<played>[\d,]+) distinct played tracks\)",
        {"played": "played_tracks"},
    ),
    Claim(
        "ROADMAP.md",
        r"coverage is \*\*(?P<vibe>[\d,]+) of (?P<tracks>[\d,]+) \((?P<pct>[\d.]+) %\)\*\*",
        {"vibe": "vibe_vectors", "tracks": "tracks", "pct": "vibe_coverage"},
    ),
    Claim(
        "ROADMAP.md",
        r"Turns (?P<feat>[\d,]+) feature rows into one glance",
        {"feat": "track_features"},
    ),
    Claim(
        "ROADMAP.md",
        r"feature-less count \(currently (?P<gap>[\d,]+)",
        {"gap": "featureless_played"},
    ),
    Claim(
        "ROADMAP.md",
        r"e\.g\. \*\"(?P<pct>[\d.]+) % of plays have features\"\*",
        {"pct": "plays_coverage"},
    ),
    Claim(
        "ROADMAP.md",
        r"(?P<pl>[\d,]+) playlists and (?P<pt>[\d,]+) `playlist_tracks` rows",
        {"pl": "user_playlists", "pt": "playlist_tracks"},
    ),
    Claim(
        "ROADMAP.md",
        r"catalogue completeness \((?P<tracks>[\d,]+) tracks\)",
        {"tracks": "tracks"},
    ),
    Claim(
        "ROADMAP.md",
        r"matviews are sufficient at (?P<mb>[\d,]+) MB",
        {"mb": "db_size_mb"},
    ),
    Claim(
        "ROADMAP.md",
        r"KI-009 · vibe vectors cover (?P<pct>[\d.]+) %",
        {"pct": "vibe_coverage"},
    ),
    Claim(
        "ROADMAP.md",
        r"KI-016 · product memory is nearly empty \((?P<mem>\d+) rows\)",
        {"mem": "memory_rows"},
    ),
    Claim(
        "ROADMAP.md",
        r"KI-018 · (?P<gap>[\d,]+) played tracks have no audio features",
        {"gap": "featureless_played"},
    ),
    # ── docs/known-issues.md — the register's own evidence ───────────────────
    Claim(
        "docs/known-issues.md",
        r"real numbers \((?P<plays>[\d,]+) plays\)",
        {},  # a historical record: checked for presence, not compared to a counter it need not keep up with
    ),
    Claim(
        "docs/known-issues.md",
        r"wrote a (?P<plays>[\d,]+)-row,",  # historical record: presence-checked
    ),
    Claim(
        "docs/known-issues.md",
        r"Semantic vibe vectors cover (?P<pct>[\d.]+) %",
        {"pct": "vibe_coverage"},
    ),
    Claim(
        "docs/known-issues.md",
        r"→ \*\*(?P<v1>[\d,]+) / (?P<v2>[\d,]+)\*\*\s+rows for \*\*(?P<tracks>[\d,]+)\*\* "
        r"tracks in `tracks`",
        {"v1": "vibe_vectors", "v2": "vibe_vectors", "tracks": "tracks"},
    ),
    Claim(
        "docs/known-issues.md",
        r"computed over\s+(?P<vibe>\d+) tracks",
        {"vibe": "vibe_vectors"},
    ),
    Claim(
        "docs/known-issues.md",
        r"played catalog \((?P<played>[\d,]+) distinct played tracks\)",
        {"played": "played_tracks"},
    ),
    Claim(
        "docs/known-issues.md",
        r"`artists`: (?P<artists>[\d,]+) total, (?P<sync>[\d,]+) attempted",
        {"artists": "artists"},
    ),
    Claim(
        "docs/known-issues.md",
        r"\*\*(?P<genres>[\d,]+) with genres\*\*",
        {"genres": "artists_with_genres"},
    ),
    Claim(
        "docs/known-issues.md",
        r"Measured\s+(?:today|\d{4}-\d{2}-\d{2}): \*\*(?P<plays>[\d,]+) / (?P<artists>[\d,]+) / "
        r"(?P<mem>\d+) / (?P<vibe>\d+)\*\*",
        {
            "plays": "plays",
            "artists": "artists",
            "mem": "memory_rows",
            "vibe": "vibe_vectors",
        },
    ),
    Claim(
        "docs/known-issues.md",
        r"`conversation_memory`: \*\*(?P<mem>\d+) rows\*\*",
        {"mem": "memory_rows"},
    ),
    Claim(
        "docs/known-issues.md",
        r"`taste_profiles` v(?P<ver>\d+) \(confidence (?P<conf>[\d.]+), (?P<sample>[\d,]+) "
        r"sample\s+plays\)",
        {"ver": "taste_version"},
    ),
    Claim(
        "docs/known-issues.md",
        r"`semantic_vibe_vectors` (?P<vibe>\d+) \(see KI-009\)",
        {"vibe": "vibe_vectors"},
    ),
    Claim(
        "docs/known-issues.md",
        r"### KI-018 · (?P<gap>[\d,]+) played tracks have no audio features",
        {"gap": "featureless_played"},
    ),
    Claim(
        "docs/known-issues.md",
        r"`track_features` covers (?P<feat>[\d,]+) of (?P<tracks>[\d,]+) tracks "
        r"\((?P<pct>[\d.]+) %\)",
        {"feat": "track_features", "tracks": "tracks", "pct": "feature_coverage"},
    ),
    Claim(
        "docs/known-issues.md",
        r"the database ends\s+\*\*(?P<end>[\d-]+)\*\*",
        {"end": "dataset_end"},
    ),
    Claim(
        "docs/known-issues.md",
        r"extensions `plpgsql`\+`vector`, (?P<mb>[\d,]+) MB",
        {"mb": "db_size_mb"},
    ),
    # ── docs/deployment-status.md ────────────────────────────────────────────
    Claim(
        "docs/deployment-status.md",
        r"\(`(?P<plays>[\d,]+)` total plays",
        {},  # a historical record: checked for presence, not compared to a counter it need not keep up with
    ),
    Claim(
        "docs/deployment-status.md",
        r"\*\*(?P<plays>[\d,]+) plays\*\*",
        {},  # a historical record: checked for presence, not compared to a counter it need not keep up with
    ),
    # ── docs/image-inspiration-inventory.md ──────────────────────────────────
    Claim(
        "docs/image-inspiration-inventory.md",
        r"\((?P<feat>[\d,]+) rows: energy",
        {"feat": "track_features"},
    ),
    Claim(
        "docs/image-inspiration-inventory.md",
        r"`listening_history` \((?P<plays>[\d,]+) plays\)",
        {},  # a historical record: checked for presence, not compared to a counter it need not keep up with
    ),
    Claim(
        "docs/image-inspiration-inventory.md",
        r"(?P<pl>[\d,]+) playlists and\s+(?P<pt>[\d,]+) `playlist_tracks` rows",
        {"pl": "user_playlists", "pt": "playlist_tracks"},
    ),
    # ── docs/memory-strategy.md ──────────────────────────────────────────────
    Claim(
        "docs/memory-strategy.md",
        r"\|\s*`conversation_memory`\s*\|\s*\*\*(?P<mem>\d+)\*\*",
        {"mem": "memory_rows"},
    ),
    Claim(
        "docs/memory-strategy.md",
        r"\|\s*`taste_profiles`\s*\|\s*\*\*(?P<tp>\d+)\*\* versions, v(?P<ver>\d+)",
        {"tp": "taste_profiles", "ver": "taste_version"},
    ),
    Claim(
        "docs/memory-strategy.md",
        r"\|\s*`semantic_vibe_vectors`\s*\|\s*\*\*(?P<vibe>\d+)\*\*",
        {"vibe": "vibe_vectors"},
    ),
    Claim(
        "docs/memory-strategy.md",
        r"\|\s*`cultural_references`\s*\|\s*\*\*(?P<v>\d+)\*\*",
        {"v": "cultural_references"},
    ),
    Claim(
        "docs/memory-strategy.md",
        r"\|\s*`track_features`\s*\|\s*(?P<feat>[\d,]+) / (?P<tracks>[\d,]+) tracks",
        {"feat": "track_features", "tracks": "tracks"},
    ),
)

#: The counts roadmap I-4 names must all be in the registry.
NAMED_COUNTS = frozenset(
    {
        "plays",
        "played_tracks",
        "tracks",
        "track_features",
        "feature_coverage",
        "vibe_vectors",
        "vibe_coverage",
        "taste_version",
        "playlist_tracks",
        "artists",
        "albums",
        "memory_rows",
    }
)


def _matches(claim: Claim) -> list[re.Match[str]]:
    text = (ROOT / claim.doc).read_text()
    return list(re.finditer(claim.pattern, text))


def _line_of(claim: Claim, match: re.Match[str]) -> int:
    text = (ROOT / claim.doc).read_text()
    return text.count("\n", 0, match.start()) + 1


def _number(raw: str) -> float:
    return float(raw.replace(",", ""))


def _verdict(
    kind: str,
    documented: str,
    actual: Any,
    tolerance: int,
    denominator: int | None,
) -> tuple[bool, str]:
    """``(ok, detail)`` for one documented value against the live fact."""
    if kind == "date":
        ok = str(documented) == str(actual)
        return ok, f"documented {documented}, database {actual}"
    if kind == "at_least":
        # Only a *backwards* move is a defect: a document claiming rows the database no longer has.
        # Growing forward is the application working, not a stale document.
        delta = _number(str(actual)) - _number(documented)
        return delta >= 0, (
            f"documented {documented}, database {actual} "
            f"(Δ={delta:+g}; a live counter may only grow)"
        )
    if kind == "exact":
        allowed = 0.0
    elif kind == "percent":
        # A percentage is not monotonic: the denominator moves on its own while the import is still
        # adding tracks, and one extra track lowers it without any document being wrong. Half a
        # point is the floor, and it still catches a claim that is genuinely wrong (94 as 99).
        allowed = max(100.0 * tolerance / max(denominator or 1, 1), 0.5)
    else:
        allowed = float(tolerance)
    delta = abs(_number(documented) - _number(str(actual)))
    return delta <= allowed, (
        f"documented {documented}, database {actual} (Δ={delta:g}, allowed {allowed:g})"
    )


# ── 1. the artefact, run and proved to bite ──────────────────────────────────

_REQUIRED = (
    "README.md",
    "ROADMAP.md",
    "docs/known-issues.md",
    "docs/deployment-status.md",
    "docs/memory-strategy.md",
    "docs/PROGRESS.md",
    "docs/roadmap-history.md",
    "docs/image-inspiration-inventory.md",
)

_CLEAN_ROADMAP = """\
# A roadmap

| # | Item | Why |
|---|---|---|
| **A-1** | the only item | first |

## Does this roadmap cover the brief?

| Brief | Item | Note |
|---|---|---|
| alpha | **A-1** | covered |
| beta | **A-1** | also covered |

## Anti-scope

nothing
"""

_CLEAN_KI = """\
# Known issues

### KI-001 · the only defect
- **Fix.** Roadmap **A-1**.
"""

#: A roadmap that cites KI-017, which the disposition fixtures below need: check 4
#: requires every register entry to be owned by an item.
_KI017_ROADMAP = _CLEAN_ROADMAP.replace(
    "| **A-1** | the only item | first |",
    "| **A-1** | the only item | first; owns KI-001 and KI-017 |",
)

#: The E-11 fixtures.  A register block with the disposition table, the machine
#: record beside it, and the document a *documented admin API* verdict points at —
#: small enough to reason about, shaped exactly like the real ones.
_KI017_TITLE = "### KI-017 · key-only endpoint paths (E-11)"


def _api_doc_fixture(paths: list[str]) -> str:
    return "# The API\n\n" + "\n".join(f"- `{p}`" for p in paths) + "\n"


def _verdict_record(
    paths: list[str],
    *,
    verdict: str = "documented-admin-api",
    claimed: int | None = None,
) -> str:
    """The machine record, with the sweep header a caller can deliberately skew."""
    return json.dumps(
        {
            "issue": "KI-017",
            "item": "E-11",
            "sweep": {
                "recorded": "2026-09-26",
                "decided": "2026-09-26",
                "paths": claimed if claimed is not None else len(paths),
                "method_paths": claimed if claimed is not None else len(paths),
                "evidence": "docs/known-issues.md#ki-017",
            },
            "verdicts": [
                {
                    "path": path,
                    "methods": ["GET"],
                    "verdict": verdict,
                    "document": "docs/api.md",
                    "evidence": "the fixture's reason",
                }
                for path in paths
            ],
            "key_protected_out_of_sweep": [],
        },
        indent=2,
    )


def _disposition_block(
    paths: list[str],
    *,
    verdict: str = "documented admin API",
    title: str = _KI017_TITLE,
) -> str:
    rows = "\n".join(
        f"  | `{path}` | `GET` | {verdict} | the fixture's reason |" for path in paths
    )
    return (
        f"{title}\n"
        "- **Evidence.** a fixture.\n"
        "- **Disposition (E-11), decided 2026-09-26.** a fixture table.\n\n"
        "  | path | method-paths | verdict | evidence |\n"
        "  |---|---|---|---|\n"
        f"{rows}\n"
    )


def _write_fixture_tree(
    root: Path,
    *,
    roadmap: str = _CLEAN_ROADMAP,
    ki: str = _CLEAN_KI,
    verdicts: str | None = None,
    api_doc: str | None = None,
) -> None:
    (root / "docs").mkdir(parents=True, exist_ok=True)
    (root / "ROADMAP.md").write_text(roadmap)
    (root / "docs" / "known-issues.md").write_text(ki)
    for rel in _REQUIRED:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_text(f"# {rel}\n")
    if verdicts is not None:
        (root / "scripts").mkdir(parents=True, exist_ok=True)
        (root / "scripts" / "endpoint_verdicts.json").write_text(verdicts)
    if api_doc is not None:
        (root / "docs" / "api.md").write_text(api_doc)


def _run_doc_refs(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CHECK_DOC_REFS), "--root", str(root)],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        check=False,
    )


class TestCheckDocRefsArtifact:
    def test_it_reports_pass_from_this_checkout(self) -> None:
        done = _run_doc_refs(ROOT)
        assert done.returncode == 0, done.stdout + done.stderr
        assert "RESULT: PASS" in done.stdout

    def test_it_fails_on_a_dangling_item_reference(self, tmp_path: Path) -> None:
        _write_fixture_tree(
            tmp_path,
            roadmap=_CLEAN_ROADMAP.replace(
                "| **A-1** | the only item | first |",
                "| **A-1** | the only item | see **A-42** |",
            ),
        )
        done = _run_doc_refs(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "RESULT: FAIL" in done.stdout
        assert "unresolved item references" in done.stdout
        assert "A-42" in done.stdout

    def test_it_fails_on_a_known_issue_no_item_cites(self, tmp_path: Path) -> None:
        _write_fixture_tree(
            tmp_path,
            ki=_CLEAN_KI
            + "\n### KI-002 · nobody owns this\n- **Fix.** Roadmap **A-1**.\n",
        )
        done = _run_doc_refs(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "RESULT: FAIL" in done.stdout
        assert "no roadmap item" in done.stdout
        assert "KI-002" in done.stdout

    def test_it_fails_on_a_brief_row_that_does_not_parse_into_cells(
        self, tmp_path: Path
    ) -> None:
        _write_fixture_tree(
            tmp_path,
            roadmap=_CLEAN_ROADMAP.replace(
                "| beta | **A-1** | also covered |",
                "| beta-is-one-lonely-cell |",
            ),
        )
        done = _run_doc_refs(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "RESULT: FAIL" in done.stdout
        assert "malformed brief-table rows" in done.stdout
        assert "beta-is-one-lonely-cell" in done.stdout

    def test_the_archive_is_excluded_with_a_stated_reason(self) -> None:
        source = CHECK_DOC_REFS.read_text()
        assert "roadmap-history.md" in source
        assert "ARCHIVE" in source
        assert "deliberately not live references" in source

    # ── check 7: the E-11 dispositions by KI-017 ─────────────────────────────

    def test_it_passes_on_a_consistent_disposition_record(self, tmp_path: Path) -> None:
        """The positive control: check 7 accepts a record that agrees with itself."""
        paths = ["/api/genres", "/api/search"]
        _write_fixture_tree(
            tmp_path,
            roadmap=_KI017_ROADMAP,
            ki=_CLEAN_KI + _disposition_block(paths),
            verdicts=_verdict_record(paths),
            api_doc=_api_doc_fixture(paths),
        )
        done = _run_doc_refs(tmp_path)
        assert done.returncode == 0, done.stdout + done.stderr
        assert "KI-017 dispositions: 2 paths / 2 method-paths" in done.stdout

    def test_it_fails_when_a_decided_path_is_missing_from_the_table(
        self, tmp_path: Path
    ) -> None:
        """A path in the record but not next to KI-017 is an undecided endpoint."""
        _write_fixture_tree(
            tmp_path,
            roadmap=_KI017_ROADMAP,
            ki=_CLEAN_KI + _disposition_block(["/api/genres"]),
            verdicts=_verdict_record(["/api/genres", "/api/search"]),
            api_doc=_api_doc_fixture(["/api/genres", "/api/search"]),
        )
        done = _run_doc_refs(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "the KI-017 table and the E-11 record disagree" in done.stdout
        assert "/api/search" in done.stdout

    def test_it_fails_on_a_verdict_outside_the_closed_set(self, tmp_path: Path) -> None:
        """Four verdicts are not three: E-11 allows exactly admin / wired / deleted."""
        _write_fixture_tree(
            tmp_path,
            roadmap=_KI017_ROADMAP,
            ki=_CLEAN_KI + _disposition_block(["/api/genres"], verdict="kept anyway"),
            verdicts=_verdict_record(["/api/genres"], verdict="kept anyway"),
            api_doc=_api_doc_fixture(["/api/genres"]),
        )
        done = _run_doc_refs(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "unknown verdict" in done.stdout

    def test_it_fails_when_a_documented_path_is_not_in_its_document(
        self, tmp_path: Path
    ) -> None:
        """*Documented admin API* has to mean documented, not asserted."""
        _write_fixture_tree(
            tmp_path,
            roadmap=_KI017_ROADMAP,
            ki=_CLEAN_KI + _disposition_block(["/api/genres"]),
            verdicts=_verdict_record(["/api/genres"]),
            api_doc="# The API\n\nnothing about that path here\n",
        )
        done = _run_doc_refs(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "does not carry the path" in done.stdout

    def test_it_fails_when_the_title_count_and_the_record_disagree(
        self, tmp_path: Path
    ) -> None:
        """With no route sweep to hand, the count in the title is checked against
        the disposition record — the source the sweep's number became."""
        paths = ["/api/genres", "/api/search", "/api/stats"]
        _write_fixture_tree(
            tmp_path,
            roadmap=_KI017_ROADMAP,
            ki=_CLEAN_KI
            + _disposition_block(
                paths,
                title="### KI-017 · Fifteen API paths are decided (E-11)",
            ),
            verdicts=_verdict_record(paths),
            api_doc=_api_doc_fixture(paths),
        )
        done = _run_doc_refs(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "the E-11 disposition record lists 3" in done.stdout


# ── 2. every documented count, against the database ──────────────────────────


class TestDocumentedCounts:
    def test_the_registry_covers_the_counts_the_item_names(self) -> None:
        covered = {fact for claim in CLAIMS for fact in claim.facts.values()}
        assert NAMED_COUNTS <= covered, sorted(NAMED_COUNTS - covered)

    @pytest.mark.parametrize("claim", CLAIMS, ids=lambda c: f"{c.doc}:{c.pattern[:48]}")
    def test_the_claim_is_still_stated_in_its_document(self, claim: Claim) -> None:
        """A pattern that matches nothing means the claim moved and is no longer
        checked — fail rather than silently cover less."""
        assert _matches(claim), (
            f"{claim.doc}: the registry pattern no longer matches anything — the "
            "documented number was reworded or deleted, so it is no longer checked:\n"
            f"  {claim.pattern}"
        )

    @pytest.mark.parametrize("claim", CLAIMS, ids=lambda c: f"{c.doc}:{c.pattern[:48]}")
    def test_the_count_agrees_with_the_database(
        self, live: tuple[dict[str, Any], int], claim: Claim
    ) -> None:
        facts, tolerance = live
        matches = _matches(claim)
        if not matches:
            pytest.fail(
                f"{claim.doc}: registry pattern matches nothing (see the guard test)"
            )
        stale: list[str] = []
        for match in matches:
            line = _line_of(claim, match)
            for group, fact in claim.facts.items():
                kind = KIND[fact]
                denominator = None
                if kind == "percent":
                    denominator = facts[PERCENT[fact][1]]
                ok, detail = _verdict(
                    kind, match.group(group), facts[fact], tolerance, denominator
                )
                if not ok:
                    stale.append(
                        f"{claim.doc}:{line}: {fact} is stale — {detail}\n"
                        f"    {match.group(0).strip()[:150]}"
                    )
        assert not stale, (
            "documented counts disagree with the database "
            f"(tolerance = {tolerance:,} plays):\n  " + "\n  ".join(stale)
        )

    def test_env_checks_own_counters_agree_with_this_modules(self, live) -> None:
        """Both read the same tables through the same rule; a divergence means one
        of the two queries is wrong."""
        facts, tolerance = live
        from spotify_ai.db.session import sync_engine

        env_facts, env_tolerance = env_check.collect_facts(sync_engine)
        assert env_tolerance == tolerance
        assert env_facts["count_listening_history"]["value"] == facts["plays"]
        assert env_facts["count_tracks"]["value"] == facts["tracks"]
        assert env_facts["count_track_features"]["value"] == facts["track_features"]
        assert env_facts["count_playlist_tracks"]["value"] == facts["playlist_tracks"]
