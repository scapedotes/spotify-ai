"""Abstract cloud storage interfaces for cloud-agnostic storage operations."""

from spotify_ai.cloud.abstract.alibaba_oss import AlibabaOSSClient, AlibabaOSSConfig
from spotify_ai.cloud.abstract.aws_s3 import AWSS3Client, AWSS3Config
from spotify_ai.cloud.abstract.azure_blob import AzureBlobClient, AzureBlobConfig
from spotify_ai.cloud.abstract.google_cloud_storage import (
    GoogleCloudStorageClient,
    GoogleCloudStorageConfig,
)
from spotify_ai.cloud.abstract.oracle_object_storage import (
    OracleObjectStorageClient,
    OracleObjectStorageConfig,
)

__all__ = [
    "AWSS3Client",
    "AWSS3Config",
    "AlibabaOSSClient",
    "AlibabaOSSConfig",
    "AzureBlobClient",
    "AzureBlobConfig",
    "GoogleCloudStorageClient",
    "GoogleCloudStorageConfig",
    "OracleObjectStorageClient",
    "OracleObjectStorageConfig",
]
