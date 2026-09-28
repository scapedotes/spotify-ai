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

Connect attempts are bounded (KI-022).  A host that blackholes packets — neither
refusing nor answering — would otherwise block the connect forever and the app
would never answer at all.  Every engine this module builds (async and sync)
carries the driver-appropriate connect timeout from
``Settings.db_connect_timeout_seconds`` (default 5 s), applied through the single
``_connect_args`` definition so a refactor cannot drop it for one engine only.
With that bound in place a hanging host raises within a few seconds and reaches
the same honest "Database unavailable" degradation the refused case already
reaches, instead of a request that never returns.
"""

from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session, sessionmaker

from spotify_ai.config.settings import Settings, dsn_for
from spotify_ai.db.abstract.service import UniversalDatabaseService
from spotify_ai.observability.instruments import instrument_engine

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
    """The async-driver DSN for the active provider — see ``config.settings.dsn_for``."""
    return dsn_for(_settings, async_driver=True)


def _connect_args(dsn: str) -> dict[str, Any]:
    """Driver-appropriate connect arguments — the ONE bounded-connect definition.

    KI-022: a host that drops packets is neither refused nor answered, so an
    unbounded connect attempt blocks forever and the app never answers.  The
    bound comes from ``Settings.db_connect_timeout_seconds`` (default 5 s) and
    is named the way the DSN's driver expects:

    * ``postgresql+asyncpg`` → ``timeout`` (float seconds);
    * ``postgresql`` (psycopg2 / libpq) → ``connect_timeout`` (int seconds);
    * ``oracle`` (python-oracledb) → ``tcp_connect_timeout`` (int seconds).

    A statement/command timeout is deliberately *not* set: analytics queries
    legitimately run longer than a handshake, and bounding them would turn a
    slow report into a false outage.  Only the connect attempt — the thing that
    hangs on a blackholed host — is bounded.
    """
    timeout = _settings.db_connect_timeout_seconds
    scheme = dsn.split("://", 1)[0] if "://" in dsn else ""
    if scheme.endswith("+asyncpg"):
        return {"timeout": float(timeout)}
    if scheme.startswith("postgresql"):
        return {"connect_timeout": int(timeout)}
    if scheme.startswith("oracle"):
        return {"tcp_connect_timeout": int(timeout)}
    return {}


def _build_async_engine():
    """Return a configured async SQLAlchemy engine."""
    dsn = _get_async_dsn()
    return create_async_engine(
        dsn,
        pool_size=_settings.db_pool_size,
        max_overflow=_settings.db_max_overflow,
        pool_pre_ping=True,
        pool_recycle=1800,
        connect_args=_connect_args(dsn),
        echo=False,
    )


def _get_sync_dsn() -> str:
    """The sync-driver DSN for the active provider — see ``config.settings.dsn_for``."""
    return dsn_for(_settings)


def _build_sync_engine():
    """Return a configured synchronous SQLAlchemy engine."""
    dsn = _get_sync_dsn()
    return create_engine(
        dsn,
        pool_size=_settings.db_pool_size,
        max_overflow=_settings.db_max_overflow,
        pool_pre_ping=True,
        pool_recycle=1800,
        connect_args=_connect_args(dsn),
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

# I-13: every statement these engines run is timed, counted and traced, through
# SQLAlchemy's own cursor events.  Done here — once, at the engines — so the ORM,
# the raw text() queries and the generated NL→SQL all get one treatment, and
# idempotent, so importing this module twice cannot double-count anything.
instrument_engine(async_engine)
instrument_engine(sync_engine)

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
