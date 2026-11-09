"""Memory subsystem — persistent conversation memory with vector recall.

Roadmap **F-9** added the write-back half: :mod:`provenance` (what every write
must carry) and :mod:`write_back` (which real activity is worth remembering).
**F-5** added the retrieval half: :mod:`retrieval` (Postgres full-text + pgvector,
fused and reranked) and :mod:`recall_eval` (the fixture that scores it).  Both are
re-exported here so callers have one import.
"""

from spotify_ai.ai.memory.extractor import MemoryExtractor
from spotify_ai.ai.memory.hindsight import HindsightMemoryStore
from spotify_ai.ai.memory.injector import MemoryInjector
from spotify_ai.ai.memory.provenance import (
    GLOBAL_SESSION_ID,
    MEMORY_SIGNAL,
    MemoryProvenance,
    MemorySource,
    ProvenanceError,
)
from spotify_ai.ai.memory.recall_eval import (
    HIT_AT_3_BAR,
    RecallFixture,
    evaluate,
)
from spotify_ai.ai.memory.retrieval import (
    HybridRetriever,
    hit_at_k,
    reciprocal_rank_fusion,
)
from spotify_ai.ai.memory.scorer import score_memory_text
from spotify_ai.ai.memory.store import MemoryStore
from spotify_ai.ai.memory.write_back import (
    Candidate,
    MemoryWriteBack,
    default_write_back,
)

__all__ = [
    "GLOBAL_SESSION_ID",
    "HIT_AT_3_BAR",
    "MEMORY_SIGNAL",
    "Candidate",
    "HindsightMemoryStore",
    "HybridRetriever",
    "MemoryExtractor",
    "MemoryInjector",
    "MemoryProvenance",
    "MemorySource",
    "MemoryStore",
    "MemoryWriteBack",
    "ProvenanceError",
    "RecallFixture",
    "default_write_back",
    "evaluate",
    "hit_at_k",
    "reciprocal_rank_fusion",
    "score_memory_text",
]
