"""Memory subsystem — persistent conversation memory with vector recall.

Roadmap **F-9** added the write-back half: :mod:`provenance` (what every write
must carry) and :mod:`write_back` (which real activity is worth remembering).
Both are re-exported here so callers have one import.
"""

from spotify_ai.ai.memory.extractor import MemoryExtractor
from spotify_ai.ai.memory.injector import MemoryInjector
from spotify_ai.ai.memory.provenance import (
    GLOBAL_SESSION_ID,
    MEMORY_SIGNAL,
    MemoryProvenance,
    MemorySource,
    ProvenanceError,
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
    "MEMORY_SIGNAL",
    "Candidate",
    "MemoryExtractor",
    "MemoryInjector",
    "MemoryProvenance",
    "MemorySource",
    "MemoryStore",
    "MemoryWriteBack",
    "ProvenanceError",
    "default_write_back",
    "score_memory_text",
]
