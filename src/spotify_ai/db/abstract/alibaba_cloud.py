"""Alibaba Cloud implementation of the database abstraction layer."""

from typing import Any, Dict, List, Optional
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker

from spotify_ai.db.abstract.interfaces import DatabaseClient, DatabaseConfig


class AlibabaCloudConfig(DatabaseConfig):
    """Configuration for Alibaba Cloud PolarDB."""

    def __init__(
        self,
        host: str,
        port: int,
        database: str,
        username: str,
        password: str,
        region: str = "cn-hangzhou",
    ):
        self.host = host
        self.port = port
        self.database = database
        self.username = username
        self.password = password
        self.region = region

    def get_connection_string(self) -> str:
        """Return the connection string for Alibaba Cloud PolarDB."""
        return f"postgresql://{self.username}:{self.password}@{self.host}:{self.port}/{self.database}"

    def get_async_connection_string(self) -> str:
        """Return the async connection string for Alibaba Cloud PolarDB."""
        return f"postgresql+asyncpg://{self.username}:{self.password}@{self.host}:{self.port}/{self.database}"


class AlibabaCloudClient(DatabaseClient):
    """Alibaba Cloud PolarDB client implementation."""

    def __init__(self, config: AlibabaCloudConfig):
        self.config = config
        self.engine = None
        self.session_factory = None

    async def connect(self) -> AsyncSession:
        """Establish a connection to Alibaba Cloud PolarDB and return an async session."""
        if self.engine is None:
            self.engine = create_async_engine(
                self.config.get_async_connection_string(),
                pool_size=5,
                max_overflow=10,
                pool_pre_ping=True,
                echo=False,
            )
            self.session_factory = async_sessionmaker(
                self.engine,
                class_=AsyncSession,
                expire_on_commit=False,
            )

        return self.session_factory()

    async def disconnect(self) -> None:
        """Close the Alibaba Cloud PolarDB connection."""
        if self.engine:
            await self.engine.dispose()
            self.engine = None
            self.session_factory = None

    async def execute_query(
        self, query: str, params: Optional[Dict[str, Any]] = None
    ) -> List[Dict[str, Any]]:
        """Execute a SQL query on Alibaba Cloud PolarDB and return results."""
        session = await self.connect()
        try:
            result = await session.execute(query, params or {})
            rows = result.fetchall()
            if not rows:
                return []
            keys = result.keys()
            return [dict(zip(keys, row)) for row in rows]
        finally:
            await session.close()

    async def execute_query_one(
        self, query: str, params: Optional[Dict[str, Any]] = None
    ) -> Optional[Dict[str, Any]]:
        """Execute a SQL query on Alibaba Cloud PolarDB and return a single result."""
        session = await self.connect()
        try:
            result = await session.execute(query, params or {})
            row = result.fetchone()
            if row is None:
                return None
            return dict(zip(result.keys(), row))
        finally:
            await session.close()

    async def health_check(self) -> bool:
        """Check if the Alibaba Cloud PolarDB connection is healthy."""
        try:
            result = await self.execute_query_one("SELECT 1 as health")
            return result is not None and result.get("health") == 1
        except Exception:
            return False
