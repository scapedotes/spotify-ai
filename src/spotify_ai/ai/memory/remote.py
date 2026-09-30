"""Bounded remote memory recall with the F-5 Postgres path as fallback."""

import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)


class RemoteMemoryStore:
    """Use the optional F-6 service for recall; keep F-5 for every failure."""

    def __init__(self, local: Any, url: str, token: str) -> None:
        if not url.startswith("https://"):
            raise ValueError("semantic memory service URL must use HTTPS")
        if not token:
            raise ValueError("semantic memory service token is required")
        self.local = local
        self.url = url.rstrip("/")
        self.token = token

    async def recall_hybrid(
        self, *, session_id: str, query_text: str, top_k: int = 5
    ) -> list[dict[str, Any]]:
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                response = await client.post(
                    f"{self.url}/recall",
                    json={
                        "session_id": session_id,
                        "query_text": query_text,
                        "top_k": top_k,
                    },
                    headers={"Authorization": f"Bearer {self.token}"},
                )
                response.raise_for_status()
                data = response.json()
                if not isinstance(data, list) or not all(
                    isinstance(row, dict)
                    and isinstance(row.get("id"), int)
                    and isinstance(row.get("memory_type"), str)
                    and isinstance(row.get("memory_text"), str)
                    for row in data
                ):
                    raise ValueError("invalid semantic-memory recall response")
                return data
        except httpx.HTTPError, ValueError, TypeError:
            logger.warning(
                "Semantic-memory service unavailable; using F-5 Postgres recall",
                exc_info=True,
            )
            return await self.local.recall_hybrid(
                session_id=session_id, query_text=query_text, top_k=top_k
            )

    def __getattr__(self, name: str) -> Any:
        # ponytail: all non-recall operations stay on F-5 until the service owns
        # a complete provenance-preserving write path.
        return getattr(self.local, name)
