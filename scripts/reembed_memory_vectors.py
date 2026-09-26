"""One-shot backfill: re-embed conversation_memory rows with the real embedder.

Run after applying migration 008 (memory_vector → vector(768)). The migration
drops the old LLM-prompted vectors, so this fills every row with a fresh
embedding from the configured model (default BAAI/bge-base-en-v1.5, 768-dim).

Usage::

    uv run python scripts/reembed_memory_vectors.py [--limit N]

Idempotent: skips rows that already have a memory_vector, so it can be re-run
after a partial failure.
"""

import argparse
import asyncio
import logging

from sqlalchemy import select, update

from spotify_ai.ai.embedding import EmbeddingService
from spotify_ai.db.models import ConversationMemory
from spotify_ai.db.session import async_session_factory

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


async def reembed(limit: int | None = None) -> int:
    """Embed memory_text for all rows lacking a memory_vector. Returns rows done."""
    embedder = EmbeddingService()
    done = 0
    async with async_session_factory() as session:
        stmt = select(ConversationMemory.id, ConversationMemory.memory_text).where(
            ConversationMemory.memory_vector.is_(None)
        )
        if limit is not None:
            stmt = stmt.limit(limit)
        rows = (await session.execute(stmt)).all()

        for mem_id, memory_text in rows:
            try:
                vector = await embedder.embed_text(memory_text)
            except Exception:
                logger.exception("embed failed for memory id=%s", mem_id)
                continue
            await session.execute(
                update(ConversationMemory)
                .where(ConversationMemory.id == mem_id)
                .values(memory_vector=vector)
            )
            done += 1
        await session.commit()
    logger.info("Re-embedded %d conversation_memory rows", done)
    return done


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=None, help="Max rows to embed")
    args = parser.parse_args()
    asyncio.run(reembed(limit=args.limit))


if __name__ == "__main__":
    main()
