#!/usr/bin/env python3
"""Write the real embeddings into the F-5 recall fixture.

    uv run python scripts/build_memory_recall_fixture.py
    uv run python scripts/build_memory_recall_fixture.py --path /tmp/fixture.json

The fixture text (``tests/fixtures/memory_recall_fixture.json``) is authored by
hand — the corpus, the questions, the ages.  The vectors are not: this script
embeds every memory text and every question with the configured embedder
(``EmbeddingService``, bge-base-en-v1.5 → 768 dims) and writes them back as
base64 float32.

Why the vectors are committed rather than embedded at test time: the suite must
not need a ~130 MB model download, a network or a warm cache to score retrieval,
and the F-5 measurement is about the lanes, the fusion and the rerank — the
embedder is an input, not the subject.  Committing them also pins the score: the
same fixture scores the same number on any machine.

Re-running the script is safe and idempotent — the fixture is the source of truth
for everything except ``vector_b64``, which is derived.  It needs the embedder's
model, so the first run downloads it (or reuses ``~/.cache``).
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from spotify_ai.ai.embedding import EmbeddingService, pack_vector  # noqa: E402

DEFAULT_PATH = ROOT / "tests" / "fixtures" / "memory_recall_fixture.json"


async def fill_vectors(fixture: dict[str, Any], embed: EmbeddingService) -> int:
    """Embed every text in *fixture* and set its ``vector_b64``.

    Returns:
        How many vectors were written.
    """
    written = 0
    for entry in fixture["memories"]:
        vector = await embed.embed_text(entry["memory_text"])
        entry["vector_b64"] = pack_vector(vector)
        entry["vector_dims"] = len(vector)
        written += 1
    for case in fixture["cases"]:
        vector = await embed.embed_text(case["question"])
        case["vector_b64"] = pack_vector(vector)
        case["vector_dims"] = len(vector)
        written += 1
    return written


async def build(path: Path, embed: EmbeddingService) -> tuple[int, int, str]:
    """Rebuild the fixture at *path* in place.

    Returns:
        ``(memories, cases, embedder)``.
    """
    fixture = json.loads(path.read_text(encoding="utf-8"))
    written = await fill_vectors(fixture, embed)
    fixture["dim"] = embed.dim
    fixture["embedder"] = embed.model_name
    path.write_text(
        json.dumps(fixture, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return len(fixture["memories"]), len(fixture["cases"]), f"{written} vectors"


def main() -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--path",
        type=Path,
        default=DEFAULT_PATH,
        help=f"fixture to rebuild (default: {DEFAULT_PATH.relative_to(ROOT)})",
    )
    args = parser.parse_args()

    if not args.path.exists():
        print(f"RESULT: FAIL — no fixture at {args.path}", file=sys.stderr)
        return 1

    embed = EmbeddingService()
    memories, cases, written = asyncio.run(build(args.path, embed))
    print(f"fixture: {args.path}")
    print(f"embedder: {embed.model_name} ({embed.dim} dims)")
    print(f"memories: {memories}, cases: {cases}, {written} written")
    print("RESULT: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
