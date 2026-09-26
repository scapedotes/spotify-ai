"""Google Cloud implementation of the database abstraction layer."""

from typing import Any, Dict, List, Optional
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker

from spotify_ai.db.abstract.interfaces import DatabaseClient, DatabaseConfig


class GoogleCloudConfig(DatabaseConfig):
    """Configuration for Google Cloud SQL for PostgreSQL."""

    def __init__(
        self,
        host: str,
        port: int,
        database: str,
        username: str,
        password: str,
        project_id: str,
        region: str = "us-central1",
    ):
        self.host = host
        self.port = port
        self.database = database
        self.username = username
        self.password = password
        self.project_id = project_id
        self.region = region

    def get_connection_string(self) -> str:
        """Return the connection string for Google Cloud SQL for PostgreSQL."""
        return f"postgresql://{self.username}:{self.password}@{self.host}:{self.port}/{self.database}"

    def get_async_connection_string(self) -> str:
        """Return the async connection string for Google Cloud SQL for PostgreSQL."""
        return f"postgresql+asyncpg://{self.username}:{self.password}@{self.host}:{self.port}/{self.database}"


class GoogleCloudClient(DatabaseClient):
    """Google Cloud SQL for PostgreSQL client implementation."""

    def __init__(self, config: GoogleCloudConfig):
        self.config = config
        self.engine = None
        self.session_factory = None

    async def connect(self) -> AsyncSession:
        """Establish a connection to Google Cloud SQL for PostgreSQL and return an async session."""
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
        """Close the Google Cloud SQL for PostgreSQL connection."""
        if self.engine:
            await self.engine.dispose()
            self.engine = None
            self.session_factory = None

    async def execute_query(
        self, query: str, params: Optional[Dict[str, Any]] = None
    ) -> List[Dict[str, Any]]:
        """Execute a SQL query on Google Cloud SQL for PostgreSQL and return results."""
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
        """Execute a SQL query on Google Cloud SQL for PostgreSQL and return a single result."""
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
        """Check if the Google Cloud SQL for PostgreSQL connection is healthy."""
        try:
            result = await self.execute_query_one("SELECT 1 as health")
            return result is not None and result.get("health") == 1
        except Exception:
            return False
