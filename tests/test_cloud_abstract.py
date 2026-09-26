"""Tests for the cloud-agnostic cloud storage abstraction layer.

Tests the interfaces, factory, config, and service modules — without
requiring a real cloud storage endpoint.
"""

from unittest.mock import MagicMock
from io import BytesIO

from spotify_ai.cloud.abstract.factory import CloudStorageClientFactory
from spotify_ai.cloud.abstract.interfaces import CloudStorageClient, CloudStorageConfig
from spotify_ai.cloud.abstract.service import UniversalCloudStorageService


class TestCloudStorageInterfaces:
    """Verify CloudStorageClient and CloudStorageConfig abstract interfaces."""

    def test_cloud_storage_client_is_abstract(self):
        try:
            CloudStorageClient({})  # type: ignore[abstract]
            assert False, "Expected TypeError"
        except TypeError:
            pass

    def test_cloud_storage_config_is_abstract(self):
        try:
            CloudStorageConfig()  # type: ignore[abstract]
            assert False, "Expected TypeError"
        except TypeError:
            pass


class TestFactory:
    """Verify CloudStorageClientFactory mappings."""

    def test_create_config_aws(self):
        cfg = CloudStorageClientFactory.create_config(
            "aws",
            {
                "bucket_name": "my-bucket",
                "region": "us-east-1",
            },
        )
        from spotify_ai.cloud.abstract.aws_s3 import AWSS3Config

        assert isinstance(cfg, AWSS3Config)

    def test_create_config_oracle(self):
        cfg = CloudStorageClientFactory.create_config(
            "oracle",
            {
                "namespace": "myns",
                "bucket_name": "my-bucket",
                "region": "us-ashburn-1",
            },
        )
        from spotify_ai.cloud.abstract.oracle_object_storage import (
            OracleObjectStorageConfig,
        )

        assert isinstance(cfg, OracleObjectStorageConfig)

    def test_create_config_alibaba(self):
        cfg = CloudStorageClientFactory.create_config(
            "alibaba",
            {
                "bucket_name": "my-bucket",
                "region": "oss-cn-hangzhou",
                "endpoint": "oss-cn-hangzhou.aliyuncs.com",
            },
        )
        from spotify_ai.cloud.abstract.alibaba_oss import AlibabaOSSConfig

        assert isinstance(cfg, AlibabaOSSConfig)

    def test_create_config_azure(self):
        cfg = CloudStorageClientFactory.create_config(
            "azure",
            {
                "account_name": "myaccount",
                "container_name": "mycontainer",
            },
        )
        from spotify_ai.cloud.abstract.azure_blob import AzureBlobConfig

        assert isinstance(cfg, AzureBlobConfig)

    def test_create_config_google(self):
        cfg = CloudStorageClientFactory.create_config(
            "google",
            {
                "bucket_name": "my-bucket",
                "project_id": "my-project",
            },
        )
        from spotify_ai.cloud.abstract.google_cloud_storage import (
            GoogleCloudStorageConfig,
        )

        assert isinstance(cfg, GoogleCloudStorageConfig)

    def test_create_client_returns_storage_client(self):
        client = CloudStorageClientFactory.create_client(
            "aws",
            {
                "bucket_name": "b",
                "region": "us-east-1",
            },
        )
        assert isinstance(client, CloudStorageClient)

    def test_create_client_raises_for_unknown(self):
        try:
            CloudStorageClientFactory.create_client("nonexistent", {})
            assert False
        except ValueError:
            pass


class TestAwsS3Config:
    """Verify AWS S3 config."""

    def test_get_config(self):
        cfg = CloudStorageClientFactory.create_config(
            "aws",
            {
                "bucket_name": "my-bucket",
                "region": "us-east-1",
                "prefix": "spotify-ai/",
            },
        )
        result = cfg.get_config()
        assert result["bucket_name"] == "my-bucket"
        assert result["region"] == "us-east-1"


class TestOracleObjectStorageConfig:
    """Verify Oracle config."""

    def test_get_config(self):
        cfg = CloudStorageClientFactory.create_config(
            "oracle",
            {
                "namespace": "myns",
                "bucket_name": "mybucket",
                "region": "us-ashburn-1",
            },
        )
        result = cfg.get_config()
        assert result["namespace"] == "myns"
        assert result["bucket_name"] == "mybucket"


class TestAlibabaOSSConfig:
    """Verify Alibaba OSS config."""

    def test_get_config(self):
        cfg = CloudStorageClientFactory.create_config(
            "alibaba",
            {
                "bucket_name": "mybucket",
                "region": "oss-cn-hangzhou",
                "endpoint": "oss-cn-hangzhou.aliyuncs.com",
            },
        )
        result = cfg.get_config()
        assert result["bucket_name"] == "mybucket"
        assert "aliyuncs.com" in result["endpoint"]


class TestAzureBlobConfig:
    """Verify Azure Blob config."""

    def test_get_config(self):
        cfg = CloudStorageClientFactory.create_config(
            "azure",
            {
                "account_name": "myaccount",
                "container_name": "mycontainer",
                "account_key": "key123",
            },
        )
        result = cfg.get_config()
        assert result["account_name"] == "myaccount"
        assert result["container_name"] == "mycontainer"


class TestGoogleCloudStorageConfig:
    """Verify Google config."""

    def test_get_config(self):
        cfg = CloudStorageClientFactory.create_config(
            "google",
            {
                "bucket_name": "mybucket",
                "project_id": "my-project",
            },
        )
        result = cfg.get_config()
        assert result["bucket_name"] == "mybucket"
        assert result["project_id"] == "my-project"


class TestUniversalCloudStorageService:
    """Verify UniversalCloudStorageService delegates correctly."""

    def test_get_provider_info(self):
        mock_client = MagicMock(spec=CloudStorageClient)
        mock_client.health_check.return_value = True

        svc = UniversalCloudStorageService("aws", {})
        svc.client = mock_client

        info = svc.get_provider_info()
        assert info["provider"] == "aws"
        assert info["status"] == "connected"

    def test_upload_json_uploads(self):
        mock_client = MagicMock(spec=CloudStorageClient)

        svc = UniversalCloudStorageService("aws", {})
        svc.client = mock_client

        svc.upload_json({"key": "value"}, "test.json")
        mock_client.upload_json.assert_called_once()

    def test_upload_fileobj_uploads(self):
        mock_client = MagicMock(spec=CloudStorageClient)

        svc = UniversalCloudStorageService("aws", {})
        svc.client = mock_client

        svc.upload_fileobj(BytesIO(b"data"), "test.bin")
        mock_client.upload_fileobj.assert_called_once()

    def test_download_json_downloads(self):
        mock_client = MagicMock(spec=CloudStorageClient)
        mock_client.download_json.return_value = {"key": "value"}

        svc = UniversalCloudStorageService("aws", {})
        svc.client = mock_client

        result = svc.download_json("test.json")
        assert result == {"key": "value"}

    def test_list_objects_lists(self):
        mock_client = MagicMock(spec=CloudStorageClient)
        mock_client.list_objects.return_value = [{"key": "a", "size": 1}]

        svc = UniversalCloudStorageService("aws", {})
        svc.client = mock_client

        result = svc.list_objects()
        assert len(result) == 1

    def test_delete_object_deletes(self):
        mock_client = MagicMock(spec=CloudStorageClient)

        svc = UniversalCloudStorageService("aws", {})
        svc.client = mock_client

        svc.delete_object("test.json")
        mock_client.delete_object.assert_called_once_with("test.json")

    def test_health_check(self):
        mock_client = MagicMock(spec=CloudStorageClient)
        mock_client.health_check.return_value = True

        svc = UniversalCloudStorageService("aws", {})
        svc.client = mock_client

        assert svc.health_check() is True


class TestCloudStorageFacadeIntegration:
    """Verify the concrete CloudStorageFacade in s3.py works with settings."""

    def test_cloud_storage_facade_defaults_from_settings(self, monkeypatch):
        """The facade reads its provider and config from Settings.

        ``CLOUD_STORAGE_PROVIDER`` (not ``CLOUD_PROVIDER``) is pinned: the
        database DSN derives from the latter, and overriding it would send the
        engines at an unconfigured provider.
        """
        monkeypatch.setenv("CLOUD_STORAGE_PROVIDER", "aws")

        from spotify_ai.cloud.s3 import CloudStorageFacade

        client = CloudStorageFacade()
        assert client._provider == "aws"
        assert "prefix" in client._config

    def test_cloud_storage_facade_explicit_config(self):
        from spotify_ai.cloud.s3 import CloudStorageFacade

        client = CloudStorageFacade(
            config={
                "bucket_name": "mybucket",
                "region": "us-east-1",
            },
            provider="aws",
        )
        assert client._provider == "aws"
        assert client._config["bucket_name"] == "mybucket"
