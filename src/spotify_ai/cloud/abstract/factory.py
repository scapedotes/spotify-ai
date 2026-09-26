"""Factory for creating cloud storage clients based on configuration."""

from typing import Dict, Any
from spotify_ai.cloud.abstract.interfaces import CloudStorageClient
from spotify_ai.cloud.abstract.aws_s3 import AWSS3Client, AWSS3Config
from spotify_ai.cloud.abstract.oracle_object_storage import (
    OracleObjectStorageClient,
    OracleObjectStorageConfig,
)
from spotify_ai.cloud.abstract.alibaba_oss import AlibabaOSSClient, AlibabaOSSConfig
from spotify_ai.cloud.abstract.azure_blob import AzureBlobClient, AzureBlobConfig
from spotify_ai.cloud.abstract.google_cloud_storage import (
    GoogleCloudStorageClient,
    GoogleCloudStorageConfig,
)


class CloudStorageClientFactory:
    """Factory for creating cloud storage clients based on provider configuration."""

    @staticmethod
    def create_config(provider: str, config_dict: Dict[str, Any]):
        """Create a cloud storage configuration based on the provider and config dictionary."""
        if provider.lower() == "aws":
            return AWSS3Config(
                bucket_name=config_dict.get("bucket_name", ""),
                region=config_dict.get("region", "us-east-1"),
                prefix=config_dict.get("prefix", "spotify-ai/"),
            )
        elif provider.lower() == "oracle":
            return OracleObjectStorageConfig(
                namespace=config_dict.get("namespace", ""),
                bucket_name=config_dict.get("bucket_name", ""),
                region=config_dict.get("region", "us-ashburn-1"),
                prefix=config_dict.get("prefix", "spotify-ai/"),
            )
        elif provider.lower() == "alibaba":
            return AlibabaOSSConfig(
                bucket_name=config_dict.get("bucket_name", ""),
                region=config_dict.get("region", "oss-cn-hangzhou"),
                endpoint=config_dict.get("endpoint", "oss-cn-hangzhou.aliyuncs.com"),
                prefix=config_dict.get("prefix", "spotify-ai/"),
            )
        elif provider.lower() == "azure":
            return AzureBlobConfig(
                account_name=config_dict.get("account_name", ""),
                container_name=config_dict.get("container_name", ""),
                account_key=config_dict.get("account_key"),
                sas_token=config_dict.get("sas_token"),
                prefix=config_dict.get("prefix", "spotify-ai/"),
            )
        elif provider.lower() == "google":
            return GoogleCloudStorageConfig(
                bucket_name=config_dict.get("bucket_name", ""),
                project_id=config_dict.get("project_id", ""),
                prefix=config_dict.get("prefix", "spotify-ai/"),
            )
        else:
            raise ValueError(f"Unsupported cloud storage provider: {provider}")

    @staticmethod
    def create_client(provider: str, config_dict: Dict[str, Any]) -> CloudStorageClient:
        """Create a cloud storage client based on the provider and config dictionary."""
        if provider.lower() == "aws":
            return AWSS3Client(config_dict)
        elif provider.lower() == "oracle":
            return OracleObjectStorageClient(config_dict)
        elif provider.lower() == "alibaba":
            return AlibabaOSSClient(config_dict)
        elif provider.lower() == "azure":
            return AzureBlobClient(config_dict)
        elif provider.lower() == "google":
            return GoogleCloudStorageClient(config_dict)
        else:
            raise ValueError(f"Unsupported cloud storage provider: {provider}")
