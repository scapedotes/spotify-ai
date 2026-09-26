"""Abstract cloud storage interfaces for cloud-agnostic storage operations."""

from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Union
from io import BytesIO


class CloudStorageClient(ABC):
    """Abstract base class for cloud storage clients across providers."""

    @abstractmethod
    def __init__(self, config: Dict[str, Any]) -> None:
        """Initialize the cloud storage client with configuration."""
        pass

    @abstractmethod
    def upload_fileobj(self, file_obj: Union[BytesIO, Any], key: str) -> None:
        """Upload a file-like object to cloud storage under *key*."""
        pass

    @abstractmethod
    def upload_json(self, data: Union[Dict[str, Any], List[Any]], key: str) -> None:
        """Serialize *data* as JSON and upload it to cloud storage."""
        pass

    @abstractmethod
    def download_json(self, key: str) -> Any:
        """Download a JSON object from cloud storage and deserialize it."""
        pass

    @abstractmethod
    def list_objects(self, prefix: Optional[str] = None) -> List[Dict[str, Any]]:
        """List objects in cloud storage with optional prefix filtering."""
        pass

    @abstractmethod
    def delete_object(self, key: str) -> bool:
        """Delete an object from cloud storage."""
        pass

    @abstractmethod
    def health_check(self) -> bool:
        """Check if the cloud storage connection is healthy."""
        pass


class CloudStorageConfig(ABC):
    """Abstract base class for cloud storage configuration across providers."""

    @abstractmethod
    def get_config(self) -> Dict[str, Any]:
        """Return the configuration dictionary for the cloud storage client."""
        pass
