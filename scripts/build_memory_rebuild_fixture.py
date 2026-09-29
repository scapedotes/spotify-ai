#!/usr/bin/env python3
"""Write the derived half of the F-7 rebuild fixture.

    uv run python scripts/build_memory_rebuild_fixture.py
    uv run python scripts/build_memory_rebuild_fixture.py --no-record

``tests/fixtures/memory_rebuild_fixture.json`` is authored by hand where it
matters — the three source tables, the recorded chat extraction, the questions
and the memory each question is about.  This script writes the rest, in this
order:

1. **the corpus** — the memories the rebuild's rules *derive* from the fixture's
   own source rows (``derive_candidates``, the job's own derivation, not a copy
   of it), keyed by the dedupe keys the job derives.
2. **the vectors** — real ``bge-base-en-v1.5`` vectors for every derived memory
   text and every question, packed as base64 float32, exactly as F-5's fixture
   does: the suite must not need a 130 MB model download to score a rebuild.
3. **the recording** (``--no-record`` skips it) — the fixture is seeded into the
   real tables inside a transaction that is rolled back, the index is built by
   the real job with only the fixture's rows in scope, every question is asked
   through the real hybrid retriever, and what the index recalled is written
   back as ``cases[].recorded`` plus the top-level ``recorded`` block.  That is
   the "recorded retrieval fixture" the item's bar is stated against.

Re-running is safe and idempotent: every derived field is recomputed from the
authored half, and the database is left exactly as it was found.
"""

import argparse
import asyncio
import json
import sys
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from spotify_ai.ai.embedding import EmbeddingService, pack_vector  # noqa: E402
from spotify_ai.ai.memory.rebuild import (  # noqa: E402
    REBUILD_SOURCES,
    dedupe_key,
    derive_candidates,
    source_for_key,
)
from spotify_ai.ai.memory.rebuild_eval import (  # noqa: E402
    DEFAULT_FIXTURE_PATH,
    RebuildFixture,
    RecordedEmbedder,
    create_scratch_index,
    fixture_extractor,
    fixture_rebuilder,
    index_rows,
    load_fixture,
    restore_report,
    seed_sources,
)
from spotify_ai.ai.memory.store import MemoryStore  # noqa: E402


async def derive_corpus(fixture: RebuildFixture) -> list[dict[str, Any]]:
    """The recorded corpus: every candidate the fixture's sources justify."""
    candidates = await derive_candidates(
        fixture.play_months(),
        fixture.chat_turns(),
        fixture.feedback_signals(),
        extractor=fixture_extractor(fixture),
        table_session_id=fixture.session_id,
    )
    corpus: list[dict[str, Any]] = []
    for candidate in candidates:
        key = dedupe_key(candidate)
        if not key:
            raise SystemExit(f"a candidate has no dedupe key: {candidate.rule}")
        corpus.append(
            {
                "key": key,
                "source": source_for_key(key),
                "rule": candidate.rule,
                "memory_type": candidate.memory_type,
                "text": candidate.memory_text,
            }
        )
    return corpus


async def fill_vectors(raw: dict[str, Any], embed: EmbeddingService) -> int:
    """Embed the derived texts and the questions into the raw fixture."""
    written = 0
    for entry in raw["memories"]:
        vector = await embed.embed_text(entry["text"])
        entry["vector_b64"] = pack_vector(vector)
        entry["vector_dims"] = len(vector)
        written += 1
    for case in raw["cases"]:
        vector = await embed.embed_text(case["question"])
        case["vector_b64"] = pack_vector(vector)
        case["vector_dims"] = len(vector)
        written += 1
    raw["dim"] = embed.dim
    raw["embedder"] = embed.model_name
    return written


@asynccontextmanager
async def _rolled_back_session():
    """A session on the live database whose transaction is always rolled back."""
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.pool import NullPool

    from spotify_ai.db.session import async_engine

    engine = create_async_engine(async_engine.url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            transaction = await conn.begin()
            try:
                session = AsyncSession(
                    bind=conn, join_transaction_mode="create_savepoint"
                )
                try:
                    yield session
                finally:
                    await session.close()
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()


async def record(fixture: RebuildFixture) -> dict[str, Any]:
    """Build the index from the fixture's sources and record what it recalls."""
    session = None

    @asynccontextmanager
    async def same_session():
        yield session

    async with _rolled_back_session() as live:
        session = live
        schema = await create_scratch_index(live)
        seeded = await seed_sources(live, fixture)
        store = MemoryStore(
            embed_service=RecordedEmbedder(fixture.vectors()),
            session_factory=same_session,
        )
        rebuilder = fixture_rebuilder(
            fixture, store=store, session_factory=same_session
        )
        report = await rebuilder.run(chat_sessions=fixture.chat_sessions)
        print("-- the recorded run " + "-" * 40)
        print(report.format_report())

        index = await index_rows(live, fixture.scope)
        by_key = {memory.key: memory.text for memory in index}
        expected = fixture.corpus
        if by_key != expected:
            missing = sorted(set(expected) - set(by_key))
            extra = sorted(set(by_key) - set(expected))
            raise SystemExit(
                "the recorded run did not derive the recorded corpus: "
                f"missing={missing} extra={extra}"
            )

        restore = await restore_report(live, fixture, top_k=3)
        per_case = [
            {
                "hit_at_1": bool(result.recalled[:1] == [case.expect]),
                "hit_at_3": bool(case.expect in result.recalled),
            }
            for case, result in zip(fixture.cases, restore.results, strict=True)
        ]
        print("-- the recording " + "-" * 44)
        print(f"  questions: {len(per_case)}")
        print(
            f"  hit@1: {len([case for case in per_case if case['hit_at_1']])}"
            f"/{len(per_case)}"
        )
        print(
            f"  hit@3: {len([case for case in per_case if case['hit_at_3']])}"
            f"/{len(per_case)}"
        )
        for case, result in zip(fixture.cases, restore.results, strict=True):
            mark = "hit " if result.recalled[:1] == [case.expect] else "    "
            print(f"    {mark}{case.question!r} → {result.recalled[:3]}")

        return {
            "schema": schema,
            "seeded": seeded,
            "cases": per_case,
            "recorded": {
                "recorded_at": datetime.now(UTC).date().isoformat(),
                "embedder": fixture.embedder,
                "corpus": len(expected),
                "questions": len(fixture.cases),
                "hit_at_1": len([case for case in per_case if case["hit_at_1"]]),
                "hit_at_3": len([case for case in per_case if case["hit_at_3"]]),
                "top_k": 3,
                "ruled": {
                    source: len(
                        [key for key in expected if source_for_key(key) == source]
                    )
                    for source in REBUILD_SOURCES
                },
            },
        }


def main() -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--path",
        type=Path,
        default=ROOT / DEFAULT_FIXTURE_PATH,
        help=f"fixture to rebuild (default: {DEFAULT_FIXTURE_PATH})",
    )
    parser.add_argument(
        "--no-record",
        action="store_true",
        help="write the corpus and the vectors only; do not touch the database",
    )
    args = parser.parse_args()

    if not args.path.exists():
        print(f"RESULT: FAIL — no fixture at {args.path}", file=sys.stderr)
        return 1

    raw = json.loads(args.path.read_text(encoding="utf-8"))
    fixture = load_fixture(args.path, validate=False)

    corpus = asyncio.run(derive_corpus(fixture))
    keys = {entry["key"] for entry in corpus}
    for case in raw["cases"]:
        if case.get("expect") and case["expect"] not in keys:
            print(
                f"RESULT: FAIL — {case['question']!r} expects {case['expect']!r}, "
                "which the rules no longer derive",
                file=sys.stderr,
            )
            return 1
    raw["memories"] = corpus

    embed = EmbeddingService()
    written = asyncio.run(fill_vectors(raw, embed))
    args.path.write_text(
        json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"fixture: {args.path}")
    print(f"embedder: {embed.model_name} ({embed.dim} dims), {written} vectors written")
    print(
        f"corpus: {len(corpus)} memories — "
        + ", ".join(
            f"{source}={len([key for key in keys if source_for_key(key) == source])}"
            for source in REBUILD_SOURCES
        )
    )

    if not args.no_record:
        recorded = asyncio.run(record(load_fixture(args.path)))
        for case, flags in zip(raw["cases"], recorded["cases"], strict=True):
            case["recorded"] = flags
        raw["recorded"] = recorded["recorded"]
        args.path.write_text(
            json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        print(
            f"recorded: hit@1 {raw['recorded']['hit_at_1']}/{raw['recorded']['questions']}, "
            f"hit@3 {raw['recorded']['hit_at_3']}/{raw['recorded']['questions']}"
        )
    else:
        print("recording: skipped (--no-record)")

    print("RESULT: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
