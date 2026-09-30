"""F-6 semantic-memory service; the app retains F-5 as its fallback."""

import os
import secrets
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from spotify_ai.ai.embedding import EmbeddingService
from spotify_ai.ai.memory.retrieval import HybridRetriever
from spotify_ai.ai.memory.store import MemoryStore
from spotify_ai.ai.memory.write_back import MemoryWriteBack
from spotify_ai.db.session import async_session_factory

app = FastAPI(title="Spotify semantic memory", docs_url=None, redoc_url=None)


def authenticate(x_memory_token: str = Header(default="")) -> None:
    """Admit a caller that presents the shared secret in ``X-Memory-Token``.

    The secret does not travel in ``Authorization``: Cloud Run IAM owns that
    header and expects a Google ID token there, so one header cannot carry both.
    """
    token = os.environ.get("SEMANTIC_MEMORY_TOKEN", "")
    if not token or not secrets.compare_digest(x_memory_token, token):
        raise HTTPException(status_code=401, detail="Unauthorized")


class Recall(BaseModel):
    session_id: str = Field(min_length=1, max_length=255)
    query_text: str = Field(min_length=1, max_length=4096)
    top_k: int = Field(default=5, ge=1, le=20)


class Write(BaseModel):
    session_id: str = Field(min_length=1, max_length=255)
    memory_type: str = Field(min_length=1, max_length=64)
    content: str = Field(min_length=1, max_length=4096)
    question: str = Field(default="", max_length=4096)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/recall", dependencies=[Depends(authenticate)])
async def recall(body: Recall) -> list[dict[str, Any]]:
    # ponytail: lexical-only avoids loading a separate embedding model on cold
    # start; promote the vector lane if measured recall quality needs it.
    async with async_session_factory() as session:
        return await HybridRetriever().recall(
            session,
            session_id=body.session_id,
            query_text=body.query_text,
            query_vector=None,
            top_k=body.top_k,
        )


@app.post("/write", dependencies=[Depends(authenticate)])
async def write(body: Write) -> dict[str, int | None]:
    # Reuse F-9's provenance + F-10's merge path rather than a second writer.
    writer = MemoryWriteBack(MemoryStore(EmbeddingService()))
    memory_id = await writer.from_chat_turn(
        body.session_id, body.memory_type, body.content, question=body.question
    )
    return {"id": memory_id}
