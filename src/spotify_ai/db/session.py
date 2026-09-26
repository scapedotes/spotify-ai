"""SQLAlchemy async engine and session lifecycle with cloud provider abstraction.

Usage (FastAPI dependency)::

    @app.get("/stats")
    async def stats(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
        ...

Usage (synchronous / CLI context)::

    from spotify_ai.db.session import get_connection_sync
    conn = next(get_connection_sync())
    ...

Usage (universal / multi-cloud)::

    from spotify_ai.db.session import get_universal_db_service
    db_service = get_universal_db_service()
    result = await db_service.execute_query("SELECT 1")
"""

from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager

from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session, sessionmaker

from spotify_ai.config.settings import Settings
from spotify_ai.db.abstract.service import UniversalDatabaseService

__all__ = [
    "async_engine",
    "async_session_factory",
    "get_connection_sync",
    "get_db",
    "sync_engine",
    "get_universal_db_service",
]

# ---------------------------------------------------------------------------
# Lazy initialisation - engine is created on first module access so that env
# vars (loaded by Settings) are available even when this module is imported at
# module level.
# ---------------------------------------------------------------------------

_settings = Settings()


def _get_async_dsn() -> str:
    provider = _settings.cloud_provider.lower()
    if provider == "aws":
        return _settings.rds_async_dsn
    cfg = _settings.get_db_config()
    if provider == "oracle":
        return f"oracle+oracledb_async://{cfg['username']}:{cfg['password']}@{cfg['host']}:{cfg['port']}/{cfg.get('service_name', cfg['database'])}"
    return f"postgresql+asyncpg://{cfg['username']}:{cfg['password']}@{cfg['host']}:{cfg['port']}/{cfg['database']}"


def _build_async_engine():
    """Return a configured async SQLAlchemy engine."""
    return create_async_engine(
        _get_async_dsn(),
        pool_size=_settings.db_pool_size,
        max_overflow=_settings.db_max_overflow,
        pool_pre_ping=True,
        pool_recycle=1800,
        echo=False,
    )


def _get_sync_dsn() -> str:
    provider = _settings.cloud_provider.lower()
    if provider == "aws":
        return _settings.rds_dsn
    cfg = _settings.get_db_config()
    if provider == "oracle":
        return f"oracle+oracledb://{cfg['username']}:{cfg['password']}@{cfg['host']}:{cfg['port']}/{cfg.get('service_name', cfg['database'])}"
    return f"postgresql://{cfg['username']}:{cfg['password']}@{cfg['host']}:{cfg['port']}/{cfg['database']}"


def _build_sync_engine():
    """Return a configured synchronous SQLAlchemy engine."""
    return create_engine(
        _get_sync_dsn(),
        pool_size=_settings.db_pool_size,
        max_overflow=_settings.db_max_overflow,
        pool_pre_ping=True,
        pool_recycle=1800,
        echo=False,
    )


# ── Universal database service ─────────────────────────────────────────────


def get_universal_db_service() -> UniversalDatabaseService:
    provider = _settings.cloud_provider
    config_dict = _settings.get_db_config()
    return UniversalDatabaseService(provider, config_dict)


# ── Engines (module-level singletons) ──────────────────────────────────────

async_engine = _build_async_engine()
sync_engine = _build_sync_engine()

async_session_factory = async_sessionmaker(
    async_engine,
    class_=AsyncSession,
    expire_on_commit=False,
)

sync_session_factory = sessionmaker(
    sync_engine,
    class_=Session,
    expire_on_commit=False,
)


# ── FastAPI dependency ──────────────────────────────────────────────────────


async def get_db() -> AsyncGenerator[AsyncSession]:
    """FastAPI dependency that yields an async database session.

    The session is closed and the connection returned to the pool when the
    request handler finishes.
    """
    async with async_session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


# ── Synchronous context helper (CLI / Celery) ───────────────────────────────


def get_connection_sync() -> Generator[Session]:
    """Yield a synchronous SQLAlchemy session for CLI or background tasks.

    Usage::

        with next(get_connection_sync()) as session:
            ...
    """
    session = sync_session_factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


# ── Convenient context manager alternative ──────────────────────────────────


@asynccontextmanager
async def get_connection_async() -> AsyncGenerator[AsyncSession]:
    """Async context manager for ad-hoc queries outside of FastAPI.

    Usage::

        async with get_connection_async() as session:
            result = await session.execute(text("SELECT 1"))
    """
    async with async_session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


# ── Universal database service context manager ──────────────────────────────


@asynccontextmanager
async def get_universal_db() -> AsyncGenerator[UniversalDatabaseService]:
    """Async context manager for universal database service.

    Usage::

        async with get_universal_db() as db_service:
            result = await db_service.execute_query("SELECT 1")
    """
    db_service = get_universal_db_service()
    try:
        yield db_service
    finally:
        await db_service.disconnect()
