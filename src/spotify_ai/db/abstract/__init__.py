"""Abstract database interfaces for cloud-agnostic database operations."""

from spotify_ai.db.abstract.alibaba_cloud import AlibabaCloudClient, AlibabaCloudConfig
from spotify_ai.db.abstract.aws_rds import AWSRDSClient, AWSRDSConfig
from spotify_ai.db.abstract.azure import AzureClient, AzureConfig
from spotify_ai.db.abstract.google_cloud import GoogleCloudClient, GoogleCloudConfig
from spotify_ai.db.abstract.oracle_cloud import OracleCloudClient, OracleCloudConfig

__all__ = [
    "AWSRDSClient",
    "AWSRDSConfig",
    "AlibabaCloudClient",
    "AlibabaCloudConfig",
    "AzureClient",
    "AzureConfig",
    "GoogleCloudClient",
    "GoogleCloudConfig",
    "OracleCloudClient",
    "OracleCloudConfig",
]
