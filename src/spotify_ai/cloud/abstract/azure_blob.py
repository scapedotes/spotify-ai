"""Azure Blob Storage implementation of the cloud storage abstraction layer."""

import json
from typing import Any, Dict, List, Optional, Union
from io import BytesIO

from spotify_ai.cloud.abstract.interfaces import CloudStorageClient, CloudStorageConfig


class AzureBlobConfig(CloudStorageConfig):
    """Configuration for Azure Blob Storage."""

    def __init__(
        self,
        account_name: str,
        container_name: str,
        account_key: Optional[str] = None,
        sas_token: Optional[str] = None,
        prefix: str = "spotify-ai/",
    ):
        self.account_name = account_name
        self.container_name = container_name
        self.account_key = account_key
        self.sas_token = sas_token
        self.prefix = prefix.rstrip("/") + "/"

    def get_config(self) -> Dict[str, Any]:
        """Return the configuration dictionary for Azure Blob Storage client."""
        return {
            "account_name": self.account_name,
            "container_name": self.container_name,
            "account_key": self.account_key,
            "sas_token": self.sas_token,
            "prefix": self.prefix,
        }


class AzureBlobClient(CloudStorageClient):
    """Azure Blob Storage client implementation."""

    def __init__(self, config: Dict[str, Any]):
        self._account_name = config.get("account_name", "")
        self._container_name = config.get("container_name", "")
        self._prefix = config.get("prefix", "spotify-ai/").rstrip("/") + "/"
        self._account_key = config.get("account_key")
        self._sas_token = config.get("sas_token")

        try:
            from azure.storage.blob import BlobServiceClient
        except ModuleNotFoundError as exc:
            msg = (
                "azure-storage-blob is not installed. Install it with: "
                "pip install azure-storage-blob"
            )
            raise RuntimeError(msg) from exc

        # Initialize the Blob Service client
        if self._account_key:
            connection_string = f"DefaultEndpointsProtocol=https;AccountName={self._account_name};AccountKey={self._account_key};EndpointSuffix=core.windows.net"
            self._client = BlobServiceClient.from_connection_string(connection_string)
        elif self._sas_token:
            account_url = f"https://{self._account_name}.blob.core.windows.net"
            self._client = BlobServiceClient(
                account_url=account_url, credential=self._sas_token
            )
        else:
            # Assume managed identity or other authentication method
            account_url = f"https://{self._account_name}.blob.core.windows.net"
            from azure.identity import DefaultAzureCredential

            credential = DefaultAzureCredential()
            self._client = BlobServiceClient(
                account_url=account_url, credential=credential
            )

        self._container_client = self._client.get_container_client(self._container_name)

    def _full_key(self, key: str) -> str:
        """Prepend the configured prefix to *key*."""
        return self._prefix + key.lstrip("/")

    def upload_fileobj(self, file_obj: Union[BytesIO, Any], key: str) -> None:
        """Upload a file-like object to Azure Blob Storage under *key*."""
        blob_client = self._container_client.get_blob_client(self._full_key(key))

        # Read the file object content
        if hasattr(file_obj, "getvalue"):
            content = file_obj.getvalue()
        elif hasattr(file_obj, "read"):
            content = file_obj.read()
        else:
            content = file_obj

        blob_client.upload_blob(content, overwrite=True)

    def upload_json(self, data: Union[Dict[str, Any], List[Any]], key: str) -> None:
        """Serialize *data* as JSON and upload it to Azure Blob Storage."""
        body = json.dumps(data, default=str, indent=2).encode("utf-8")
        blob_client = self._container_client.get_blob_client(self._full_key(key))
        blob_client.upload_blob(body, overwrite=True)

    def download_json(self, key: str) -> Any:
        """Download a JSON object from Azure Blob Storage and deserialize it."""
        blob_client = self._container_client.get_blob_client(self._full_key(key))
        blob_data = blob_client.download_blob().readall()
        return json.loads(blob_data.decode("utf-8"))

    def list_objects(self, prefix: Optional[str] = None) -> List[Dict[str, Any]]:
        """List objects in Azure Blob Storage with optional prefix filtering."""
        full_prefix = self._prefix
        if prefix:
            full_prefix += prefix.lstrip("/")

        # List blobs in the container
        blob_list = self._container_client.list_blobs(name_starts_with=full_prefix)

        objects: List[Dict[str, Any]] = []
        for blob in blob_list:
            objects.append(
                {
                    "key": blob.name,
                    "size": blob.size,
                    "last_modified": blob.last_modified.isoformat()
                    if blob.last_modified
                    else None,
                }
            )

        return objects

    def delete_object(self, key: str) -> bool:
        """Delete an object from Azure Blob Storage."""
        try:
            blob_client = self._container_client.get_blob_client(self._full_key(key))
            blob_client.delete_blob()
            return True
        except Exception:
            return False

    def health_check(self) -> bool:
        """Check if the Azure Blob Storage connection is healthy."""
        try:
            # Try to list blobs with a limit of 1 to check connectivity
            list(self._container_client.list_blobs(results_per_page=1))
            return True
        except Exception:
            return False
