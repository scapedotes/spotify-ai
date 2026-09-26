"""Abstract database interfaces for cloud-agnostic database operations."""

from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional
from sqlalchemy.ext.asyncio import AsyncSession


class DatabaseClient(ABC):
    """Abstract base class for database clients across cloud providers."""

    @abstractmethod
    async def connect(self) -> AsyncSession:
        """Establish a connection to the database and return an async session."""
        pass

    @abstractmethod
    async def disconnect(self) -> None:
        """Close the database connection."""
        pass

    @abstractmethod
    async def execute_query(
        self, query: str, params: Optional[Dict[str, Any]] = None
    ) -> List[Dict[str, Any]]:
        """Execute a SQL query and return results as a list of dictionaries."""
        pass

    @abstractmethod
    async def execute_query_one(
        self, query: str, params: Optional[Dict[str, Any]] = None
    ) -> Optional[Dict[str, Any]]:
        """Execute a SQL query and return a single result as a dictionary."""
        pass

    @abstractmethod
    async def health_check(self) -> bool:
        """Check if the database connection is healthy."""
        pass


class DatabaseConfig(ABC):
    """Abstract base class for database configuration across cloud providers."""

    @abstractmethod
    def get_connection_string(self) -> str:
        """Return the connection string for the database."""
        pass

    @abstractmethod
    def get_async_connection_string(self) -> str:
        """Return the async connection string for the database."""
        pass
