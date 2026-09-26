"""Unified database service that works with any cloud provider implementation."""

from typing import Any, Dict, List, Optional
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.db.abstract.interfaces import DatabaseClient
from spotify_ai.db.abstract.factory import DatabaseClientFactory


class UniversalDatabaseService:
    """Unified database service that abstracts cloud provider differences."""

    def __init__(self, provider: str, config_dict: Dict[str, Any]):
        """Initialize the database service with a specific provider and configuration."""
        self.provider = provider
        self.client: DatabaseClient = DatabaseClientFactory.create_client(
            provider, config_dict
        )

    async def connect(self) -> AsyncSession:
        """Establish a connection to the database and return an async session."""
        return await self.client.connect()

    async def disconnect(self) -> None:
        """Close the database connection."""
        await self.client.disconnect()

    async def execute_query(
        self, query: str, params: Optional[Dict[str, Any]] = None
    ) -> List[Dict[str, Any]]:
        """Execute a SQL query and return results as a list of dictionaries."""
        return await self.client.execute_query(query, params)

    async def execute_query_one(
        self, query: str, params: Optional[Dict[str, Any]] = None
    ) -> Optional[Dict[str, Any]]:
        """Execute a SQL query and return a single result as a dictionary."""
        return await self.client.execute_query_one(query, params)

    async def health_check(self) -> bool:
        """Check if the database connection is healthy."""
        return await self.client.health_check()

    async def get_provider_info(self) -> Dict[str, str]:
        """Return information about the current database provider."""
        return {
            "provider": self.provider,
            "status": "connected" if await self.health_check() else "disconnected",
        }
