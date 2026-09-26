"""Unified cloud storage service that works with any cloud provider implementation."""

from typing import Any, Dict, List, Optional, Union
from io import BytesIO

from spotify_ai.cloud.abstract.interfaces import CloudStorageClient
from spotify_ai.cloud.abstract.factory import CloudStorageClientFactory


class UniversalCloudStorageService:
    """Unified cloud storage service that abstracts cloud provider differences."""

    def __init__(self, provider: str, config_dict: Dict[str, Any]):
        """Initialize the cloud storage service with a specific provider and configuration."""
        self.provider = provider
        self.client: CloudStorageClient = CloudStorageClientFactory.create_client(
            provider, config_dict
        )

    def upload_fileobj(self, file_obj: Union[BytesIO, Any], key: str) -> None:
        """Upload a file-like object to cloud storage under *key*."""
        self.client.upload_fileobj(file_obj, key)

    def upload_json(self, data: Union[Dict[str, Any], List[Any]], key: str) -> None:
        """Serialize *data* as JSON and upload it to cloud storage."""
        self.client.upload_json(data, key)

    def download_json(self, key: str) -> Any:
        """Download a JSON object from cloud storage and deserialize it."""
        return self.client.download_json(key)

    def list_objects(self, prefix: Optional[str] = None) -> List[Dict[str, Any]]:
        """List objects in cloud storage with optional prefix filtering."""
        return self.client.list_objects(prefix)

    def delete_object(self, key: str) -> bool:
        """Delete an object from cloud storage."""
        return self.client.delete_object(key)

    def health_check(self) -> bool:
        """Check if the cloud storage connection is healthy."""
        return self.client.health_check()

    def signed_download_url(self, key: str, ttl_minutes: int = 15) -> str:
        """A time-limited credential-free URL for *key*."""
        return self.client.signed_download_url(key, ttl_minutes=ttl_minutes)

    def get_provider_info(self) -> Dict[str, str]:
        """Return information about the current cloud storage provider."""
        return {
            "provider": self.provider,
            "status": "connected" if self.health_check() else "disconnected",
        }
