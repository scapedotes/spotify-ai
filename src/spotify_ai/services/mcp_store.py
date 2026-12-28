"""Postgres persistence for runtime MCP server configs (Roadmap v6 P5.2)."""

from __future__ import annotations

import logging

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.ai.mcp_client import MCPServerConfig, RuntimeMCPRegistry
from spotify_ai.db.models import McpServer

logger = logging.getLogger(__name__)


def _to_config(row: McpServer) -> MCPServerConfig:
    return MCPServerConfig(
        name=row.name,
        url=row.url,
        enabled=bool(row.enabled),
        bearer_token=row.bearer_token or "",
        description=row.description or "",
    )


async def list_persisted(db: AsyncSession) -> list[McpServer]:
    return list(
        (await db.execute(select(McpServer).order_by(McpServer.name.asc())))
        .scalars()
        .all()
    )


async def load_into_registry(db: AsyncSession, registry: RuntimeMCPRegistry) -> int:
    rows = await list_persisted(db)
    for row in rows:
        registry.register_server(_to_config(row))
    return len(rows)


async def upsert_server(
    db: AsyncSession,
    *,
    name: str,
    url: str,
    enabled: bool = True,
    bearer_token: str = "",
    description: str = "",
) -> McpServer:
    key = name.strip().lower()[:64]
    if not key:
        raise ValueError("MCP server name must be non-empty")
    row = (
        await db.execute(select(McpServer).where(McpServer.name == key).limit(1))
    ).scalar_one_or_none()
    if row is None:
        row = McpServer(
            name=key,
            url=url[:512],
            enabled=bool(enabled),
            bearer_token=(bearer_token or "")[:512],
            description=(description or "")[:200],
        )
        db.add(row)
    else:
        row.url = url[:512]
        row.enabled = bool(enabled)
        if bearer_token is not None:
            row.bearer_token = (bearer_token or "")[:512]
        row.description = (description or "")[:200]
    await db.flush()
    return row


async def update_server(
    db: AsyncSession,
    name: str,
    *,
    url: str | None = None,
    enabled: bool | None = None,
    bearer_token: str | None = None,
    description: str | None = None,
) -> McpServer | None:
    key = name.strip().lower()
    row = (
        await db.execute(select(McpServer).where(McpServer.name == key).limit(1))
    ).scalar_one_or_none()
    if row is None:
        return None
    if url is not None:
        row.url = url[:512]
    if enabled is not None:
        row.enabled = bool(enabled)
    if bearer_token is not None:
        row.bearer_token = bearer_token[:512]
    if description is not None:
        row.description = description[:200]
    await db.flush()
    return row


async def delete_server(db: AsyncSession, name: str) -> bool:
    result = await db.execute(
        delete(McpServer).where(McpServer.name == name.strip().lower())
    )
    return bool(result.rowcount)


async def registry_from_db(registry: RuntimeMCPRegistry, db: AsyncSession) -> None:
    """Best-effort reload of persisted servers over the env-seeded registry."""
    try:
        await load_into_registry(db, registry)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Persisted MCP servers could not be loaded: %s", exc)
