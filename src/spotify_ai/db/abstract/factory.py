"""Factory for creating database clients based on configuration."""

from typing import Dict, Any
from spotify_ai.db.abstract.interfaces import DatabaseClient, DatabaseConfig
from spotify_ai.db.abstract.aws_rds import AWSRDSClient, AWSRDSConfig
from spotify_ai.db.abstract.oracle_cloud import OracleCloudClient, OracleCloudConfig
from spotify_ai.db.abstract.alibaba_cloud import AlibabaCloudClient, AlibabaCloudConfig
from spotify_ai.db.abstract.azure import AzureClient, AzureConfig
from spotify_ai.db.abstract.google_cloud import GoogleCloudClient, GoogleCloudConfig


class DatabaseClientFactory:
    """Factory for creating database clients based on provider configuration."""

    @staticmethod
    def create_config(provider: str, config_dict: Dict[str, Any]) -> DatabaseConfig:
        """Create a database configuration based on the provider and config dictionary."""
        if provider.lower() == "aws":
            return AWSRDSConfig(
                host=config_dict.get("host", ""),
                port=config_dict.get("port", 5432),
                database=config_dict.get("database", ""),
                username=config_dict.get("username", ""),
                password=config_dict.get("password", ""),
                region=config_dict.get("region", "us-east-1"),
            )
        elif provider.lower() == "oracle":
            return OracleCloudConfig(
                host=config_dict.get("host", ""),
                port=config_dict.get("port", 1521),
                database=config_dict.get("database", ""),
                username=config_dict.get("username", ""),
                password=config_dict.get("password", ""),
                service_name=config_dict.get("service_name", ""),
                region=config_dict.get("region", "us-ashburn-1"),
            )
        elif provider.lower() == "alibaba":
            return AlibabaCloudConfig(
                host=config_dict.get("host", ""),
                port=config_dict.get("port", 5432),
                database=config_dict.get("database", ""),
                username=config_dict.get("username", ""),
                password=config_dict.get("password", ""),
                region=config_dict.get("region", "cn-hangzhou"),
            )
        elif provider.lower() == "azure":
            return AzureConfig(
                host=config_dict.get("host", ""),
                port=config_dict.get("port", 5432),
                database=config_dict.get("database", ""),
                username=config_dict.get("username", ""),
                password=config_dict.get("password", ""),
                region=config_dict.get("region", "eastus"),
            )
        elif provider.lower() == "google":
            return GoogleCloudConfig(
                host=config_dict.get("host", ""),
                port=config_dict.get("port", 5432),
                database=config_dict.get("database", ""),
                username=config_dict.get("username", ""),
                password=config_dict.get("password", ""),
                project_id=config_dict.get("project_id", ""),
                region=config_dict.get("region", "us-central1"),
            )
        else:
            raise ValueError(f"Unsupported database provider: {provider}")

    @staticmethod
    def create_client(provider: str, config_dict: Dict[str, Any]) -> DatabaseClient:
        """Create a database client based on the provider and config dictionary."""
        config = DatabaseClientFactory.create_config(provider, config_dict)

        if provider.lower() == "aws":
            return AWSRDSClient(config)
        elif provider.lower() == "oracle":
            return OracleCloudClient(config)
        elif provider.lower() == "alibaba":
            return AlibabaCloudClient(config)
        elif provider.lower() == "azure":
            return AzureClient(config)
        elif provider.lower() == "google":
            return GoogleCloudClient(config)
        else:
            raise ValueError(f"Unsupported database provider: {provider}")
