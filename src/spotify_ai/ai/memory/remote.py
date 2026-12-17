"""Bounded remote memory recall with the F-5 Postgres path as fallback."""

import asyncio
import base64
import binascii
import json
import logging
import time
from collections.abc import Callable
from typing import Any

import httpx

logger = logging.getLogger(__name__)

#: The service's own shared secret travels here; ``Authorization`` belongs to
#: Cloud Run IAM and carries the caller's Google ID token.
SECRET_HEADER = "X-Memory-Token"

#: Refresh the cached ID token this many seconds before it actually expires.
_ID_TOKEN_REFRESH_SKEW = 300.0
#: Cache lifetime used when a fetched token carries no readable ``exp`` claim.
_ID_TOKEN_FALLBACK_TTL = 3000.0


class IdTokenUnavailableError(RuntimeError):
    """A Google ID token for the memory service could not be obtained."""


def _fetch_google_id_token(audience: str) -> str:
    """Fetch a Google-signed ID token for ``audience`` from ambient credentials.

    google-auth is imported here rather than at module scope so that a local
    install without it can still import this module; the caller turns any
    failure into the F-5 fallback.
    """
    import google.auth.transport.requests
    import google.oauth2.id_token

    token = google.oauth2.id_token.fetch_id_token(
        google.auth.transport.requests.Request(), audience
    )
    if not isinstance(token, str) or not token:
        raise IdTokenUnavailableError("google-auth returned no ID token")
    return token


def _token_expiry(token: str) -> float | None:
    """Return the unix ``exp`` claim of a JWT, or ``None`` when it cannot be read.

    The token comes from google-auth, so this only decodes the payload to decide
    when to refresh — it is not a verification step.
    """
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload))
        exp = claims.get("exp")
        return float(exp) if isinstance(exp, (int, float)) else None
    except ValueError, TypeError, KeyError, IndexError, binascii.Error:
        return None


class RemoteMemoryStore:
    """Use the optional F-6 service for recall; keep F-5 for every failure.

    The service sits behind Cloud Run IAM, so a call carries two credentials: a
    Google ID token in ``Authorization`` (audience = the service base URL, which
    is what Cloud Run admits) and the shared secret in ``X-Memory-Token`` (which
    is what the service itself admits). ``google_id_token=False`` is the
    local/test mode — it sends the shared secret alone, for a service that is not
    behind IAM. An ID token that cannot be obtained is a failure like any other:
    it never escapes ``recall_hybrid`` and never becomes an unauthenticated call.
    """

    def __init__(
        self,
        local: Any,
        url: str,
        token: str,
        *,
        google_id_token: bool = True,
        id_token_provider: Callable[[str], str] | None = None,
    ) -> None:
        if not url.startswith("https://"):
            raise ValueError("semantic memory service URL must use HTTPS")
        if not token:
            raise ValueError("semantic memory service token is required")
        self.local = local
        self.url = url.rstrip("/")
        self.token = token
        self.google_id_token = google_id_token
        self._id_token_provider = id_token_provider or _fetch_google_id_token
        self._id_token: str | None = None
        self._id_token_expiry = 0.0

    def _authorization(self) -> str:
        """Return a cached ``Bearer`` ID token for the service, refreshed near expiry."""
        now = time.time()
        if self._id_token is None or now >= self._id_token_expiry:
            try:
                token = self._id_token_provider(self.url)
            except Exception as exc:  # noqa: BLE001 - every ID-token failure is the fallback
                # google-auth raises several unrelated types and a missing
                # google-auth raises ImportError; the contract is that none of
                # them escapes, so they all normalize to one caught type.
                raise IdTokenUnavailableError(
                    "could not obtain a Google ID token for the memory service"
                ) from exc
            if not token:
                raise IdTokenUnavailableError(
                    "identity-token provider returned no token"
                )
            expiry = _token_expiry(token)
            self._id_token = token
            self._id_token_expiry = (
                expiry - _ID_TOKEN_REFRESH_SKEW
                if expiry is not None
                else now + _ID_TOKEN_FALLBACK_TTL
            )
        return f"Bearer {self._id_token}"

    async def recall_hybrid(
        self, *, session_id: str, query_text: str, top_k: int = 5
    ) -> list[dict[str, Any]]:
        try:
            headers = {SECRET_HEADER: self.token}
            if self.google_id_token:
                # Minting the ID token is a blocking credential call, so it runs
                # off the event loop; its failure falls into the except below.
                headers["Authorization"] = await asyncio.to_thread(self._authorization)
            async with httpx.AsyncClient(timeout=2.0) as client:
                response = await client.post(
                    f"{self.url}/recall",
                    json={
                        "session_id": session_id,
                        "query_text": query_text,
                        "top_k": top_k,
                    },
                    headers=headers,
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
        except httpx.HTTPError, ValueError, TypeError, IdTokenUnavailableError:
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
