"""Tests for the cloud-agnostic database abstraction layer.

Tests the interfaces, factory, config, and service modules — without
requiring a real database connection.
"""

from unittest.mock import AsyncMock, MagicMock

from spotify_ai.db.abstract.factory import DatabaseClientFactory
from spotify_ai.db.abstract.interfaces import DatabaseClient, DatabaseConfig
from spotify_ai.db.abstract.service import UniversalDatabaseService


class TestDatabaseInterfaces:
    """Verify DatabaseClient and DatabaseConfig abstract interfaces."""

    def test_database_client_is_abstract(self):
        """DatabaseClient cannot be instantiated directly."""
        try:
            DatabaseClient()  # type: ignore[abstract]
            assert False, "Expected TypeError"
        except TypeError:
            pass

    def test_database_config_is_abstract(self):
        """DatabaseConfig cannot be instantiated directly."""
        try:
            DatabaseConfig()  # type: ignore[abstract]
            assert False, "Expected TypeError"
        except TypeError:
            pass


class TestAwsRDSConfig:
    """Verify AWS RDS config produces correct connection strings."""

    def test_sync_connection_string(self):
        cfg = DatabaseClientFactory.create_config(
            "aws",
            {
                "host": "myhost.us-east-1.rds.amazonaws.com",
                "port": 5432,
                "database": "spotify",
                "username": "admin",
                "password": "secret",
                "region": "us-east-1",
            },
        )
        dsn = cfg.get_connection_string()
        assert "postgresql://" in dsn
        assert "admin:secret" in dsn
        assert "myhost.us-east-1.rds.amazonaws.com:5432" in dsn

    def test_async_connection_string(self):
        cfg = DatabaseClientFactory.create_config(
            "aws",
            {
                "host": "myhost.us-east-1.rds.amazonaws.com",
                "port": 5432,
                "database": "spotify",
                "username": "admin",
                "password": "secret",
                "region": "us-east-1",
            },
        )
        dsn = cfg.get_async_connection_string()
        assert "postgresql+asyncpg://" in dsn


class TestOracleConfig:
    """Verify Oracle config produces correct connection strings."""

    def test_connection_string(self):
        cfg = DatabaseClientFactory.create_config(
            "oracle",
            {
                "host": "myhost.oracle.com",
                "port": 1521,
                "database": "spotify",
                "username": "admin",
                "password": "secret",
                "service_name": "spotify_svc",
                "region": "us-ashburn-1",
            },
        )
        dsn = cfg.get_connection_string()
        assert "oracle+oracledb://" in dsn
        assert "spotify_svc" in dsn

    def test_async_connection_string(self):
        cfg = DatabaseClientFactory.create_config(
            "oracle",
            {
                "host": "myhost.oracle.com",
                "port": 1521,
                "database": "spotify",
                "username": "admin",
                "password": "secret",
                "service_name": "spotify_svc",
            },
        )
        dsn = cfg.get_async_connection_string()
        assert "oracle+oracledb_async://" in dsn


class TestAlibabaConfig:
    """Verify Alibaba Cloud config."""

    def test_connection_string(self):
        cfg = DatabaseClientFactory.create_config(
            "alibaba",
            {
                "host": "pgm-bp1.pg.rds.aliyuncs.com",
                "port": 5432,
                "database": "spotify",
                "username": "admin",
                "password": "secret",
            },
        )
        dsn = cfg.get_connection_string()
        assert "postgresql://" in dsn
        assert "pgm-bp1" in dsn


class TestAzureConfig:
    """Verify Azure config."""

    def test_connection_string(self):
        cfg = DatabaseClientFactory.create_config(
            "azure",
            {
                "host": "myserver.postgres.database.azure.com",
                "port": 5432,
                "database": "spotify",
                "username": "admin",
                "password": "secret",
            },
        )
        dsn = cfg.get_connection_string()
        assert "postgresql://" in dsn
        assert "azure.com" in dsn


class TestGoogleConfig:
    """Verify Google Cloud config."""

    def test_connection_string(self):
        cfg = DatabaseClientFactory.create_config(
            "google",
            {
                "host": "10.0.0.1",
                "port": 5432,
                "database": "spotify",
                "username": "admin",
                "password": "secret",
                "project_id": "my-project",
            },
        )
        dsn = cfg.get_connection_string()
        assert "postgresql://" in dsn
        assert "10.0.0.1:5432" in dsn


class TestFactory:
    """Verify DatabaseClientFactory mappings."""

    def test_create_config_aws(self):
        cfg = DatabaseClientFactory.create_config(
            "aws",
            {
                "host": "h",
                "port": 5432,
                "database": "d",
                "username": "u",
                "password": "p",
            },
        )
        from spotify_ai.db.abstract.aws_rds import AWSRDSConfig

        assert isinstance(cfg, AWSRDSConfig)

    def test_create_config_oracle(self):
        cfg = DatabaseClientFactory.create_config(
            "oracle",
            {
                "host": "h",
                "port": 1521,
                "database": "d",
                "username": "u",
                "password": "p",
                "service_name": "s",
            },
        )
        from spotify_ai.db.abstract.oracle_cloud import OracleCloudConfig

        assert isinstance(cfg, OracleCloudConfig)

    def test_create_config_alibaba(self):
        cfg = DatabaseClientFactory.create_config(
            "alibaba",
            {
                "host": "h",
                "port": 5432,
                "database": "d",
                "username": "u",
                "password": "p",
            },
        )
        from spotify_ai.db.abstract.alibaba_cloud import AlibabaCloudConfig

        assert isinstance(cfg, AlibabaCloudConfig)

    def test_create_config_azure(self):
        cfg = DatabaseClientFactory.create_config(
            "azure",
            {
                "host": "h",
                "port": 5432,
                "database": "d",
                "username": "u",
                "password": "p",
            },
        )
        from spotify_ai.db.abstract.azure import AzureConfig

        assert isinstance(cfg, AzureConfig)

    def test_create_config_google(self):
        cfg = DatabaseClientFactory.create_config(
            "google",
            {
                "host": "h",
                "port": 5432,
                "database": "d",
                "username": "u",
                "password": "p",
                "project_id": "p",
            },
        )
        from spotify_ai.db.abstract.google_cloud import GoogleCloudConfig

        assert isinstance(cfg, GoogleCloudConfig)

    def test_create_client_returns_database_client(self):
        client = DatabaseClientFactory.create_client(
            "aws",
            {
                "host": "h",
                "port": 5432,
                "database": "d",
                "username": "u",
                "password": "p",
            },
        )
        assert isinstance(client, DatabaseClient)

    def test_create_client_oracle(self):
        client = DatabaseClientFactory.create_client(
            "oracle",
            {
                "host": "h",
                "port": 1521,
                "database": "d",
                "username": "u",
                "password": "p",
                "service_name": "s",
            },
        )
        assert isinstance(client, DatabaseClient)

    def test_create_client_alibaba(self):
        client = DatabaseClientFactory.create_client(
            "alibaba",
            {
                "host": "h",
                "port": 5432,
                "database": "d",
                "username": "u",
                "password": "p",
            },
        )
        assert isinstance(client, DatabaseClient)

    def test_create_client_azure(self):
        client = DatabaseClientFactory.create_client(
            "azure",
            {
                "host": "h",
                "port": 5432,
                "database": "d",
                "username": "u",
                "password": "p",
            },
        )
        assert isinstance(client, DatabaseClient)

    def test_create_client_google(self):
        client = DatabaseClientFactory.create_client(
            "google",
            {
                "host": "h",
                "port": 5432,
                "database": "d",
                "username": "u",
                "password": "p",
                "project_id": "p",
            },
        )
        assert isinstance(client, DatabaseClient)

    def test_create_config_raises_for_unknown(self):
        try:
            DatabaseClientFactory.create_config("nonexistent", {})
            assert False
        except ValueError:
            pass

    def test_create_client_raises_for_unknown(self):
        try:
            DatabaseClientFactory.create_client("nonexistent", {})
            assert False
        except ValueError:
            pass


class TestAwsRDSClient:
    """Verify AWS RDS client construction and health check (mocked)."""

    def test_health_check_mocked(self):
        """Verify health check returns bool without a real DB."""
        from spotify_ai.db.abstract.aws_rds import AWSRDSClient, AWSRDSConfig

        cfg = AWSRDSConfig(
            host="localhost",
            port=5432,
            database="test",
            username="test",
            password="test",
        )
        client = AWSRDSClient(cfg)

        # health_check should return False when no engine is connected
        async def run():
            result = await client.health_check()
            # Without a real DB connection, health_check returns False
            assert isinstance(result, bool)

        import asyncio

        asyncio.run(run())


class TestUniversalDatabaseService:
    """Verify UniversalDatabaseService delegates correctly."""

    def test_get_provider_info(self):
        svc = UniversalDatabaseService(
            "aws",
            {
                "host": "h",
                "port": 5432,
                "database": "d",
                "username": "u",
                "password": "p",
            },
        )

        async def run():
            info = await svc.get_provider_info()
            assert info["provider"] == "aws"

        import asyncio

        asyncio.run(run())

    def test_execute_query_with_mock(self):
        """Verify execute_query works with a properly mocked DatabaseClient."""
        mock_client = MagicMock(spec=DatabaseClient)
        mock_client.execute_query = AsyncMock(return_value=[{"col": "val"}])

        svc = UniversalDatabaseService("aws", {"host": "h"})
        svc.client = mock_client

        async def run():
            result = await svc.execute_query("SELECT 1")
            assert result == [{"col": "val"}]

        import asyncio

        asyncio.run(run())

    def test_execute_query_one_with_mock(self):
        mock_client = MagicMock(spec=DatabaseClient)
        mock_client.execute_query_one = AsyncMock(return_value={"col": "val"})

        svc = UniversalDatabaseService("aws", {"host": "h"})
        svc.client = mock_client

        async def run():
            result = await svc.execute_query_one("SELECT 1")
            assert result == {"col": "val"}

        import asyncio

        asyncio.run(run())

    def test_connect_disconnect(self):
        mock_client = MagicMock(spec=DatabaseClient)
        mock_client.connect = AsyncMock()
        mock_client.disconnect = AsyncMock()

        svc = UniversalDatabaseService("aws", {"host": "h"})
        svc.client = mock_client

        async def run():
            await svc.connect()
            mock_client.connect.assert_called_once()
            await svc.disconnect()
            mock_client.disconnect.assert_called_once()

        import asyncio

        asyncio.run(run())


class TestSessionWiring:
    """Verify session.py uses cloud provider config correctly."""

    def test_session_get_universal_db_service_aws(self, monkeypatch):
        from spotify_ai.db import session as session_module
        from spotify_ai.db.session import get_universal_db_service

        # The module reads CLOUD_PROVIDER from the environment at import time;
        # pin the AWS default this test is about rather than depending on an
        # unconfigured working tree.
        monkeypatch.setattr(
            session_module._settings, "cloud_provider", "aws", raising=False
        )

        svc = get_universal_db_service()
        assert svc.provider == "aws"

    def test_session_get_universal_db_service_returns_service(self):
        from spotify_ai.db.session import get_universal_db_service

        svc = get_universal_db_service()
        from spotify_ai.db.abstract.service import UniversalDatabaseService

        assert isinstance(svc, UniversalDatabaseService)
