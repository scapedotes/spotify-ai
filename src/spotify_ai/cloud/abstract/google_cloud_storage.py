"""Google Cloud Storage implementation of the cloud storage abstraction layer."""

import json
from typing import Any, Dict, List, Optional, Union
from io import BytesIO

from spotify_ai.cloud.abstract.interfaces import CloudStorageClient, CloudStorageConfig


class GoogleCloudStorageConfig(CloudStorageConfig):
    """Configuration for Google Cloud Storage."""

    def __init__(self, bucket_name: str, project_id: str, prefix: str = "spotify-ai/"):
        self.bucket_name = bucket_name
        self.project_id = project_id
        self.prefix = prefix.rstrip("/") + "/"

    def get_config(self) -> Dict[str, Any]:
        """Return the configuration dictionary for Google Cloud Storage client."""
        return {
            "bucket_name": self.bucket_name,
            "project_id": self.project_id,
            "prefix": self.prefix,
        }


class GoogleCloudStorageClient(CloudStorageClient):
    """Google Cloud Storage client implementation."""

    def __init__(self, config: Dict[str, Any]):
        self._bucket_name = config.get("bucket_name", "")
        self._project_id = config.get("project_id", "")
        self._prefix = config.get("prefix", "spotify-ai/").rstrip("/") + "/"

        try:
            from google.cloud import storage
        except ModuleNotFoundError as exc:
            msg = (
                "google-cloud-storage is not installed. Install it with: "
                "pip install google-cloud-storage"
            )
            raise RuntimeError(msg) from exc

        # Initialize the Storage client
        self._client = storage.Client(project=self._project_id)
        self._bucket = self._client.bucket(self._bucket_name)

    def _full_key(self, key: str) -> str:
        """Prepend the configured prefix to *key*."""
        return self._prefix + key.lstrip("/")

    def upload_fileobj(self, file_obj: Union[BytesIO, Any], key: str) -> None:
        """Upload a file-like object to Google Cloud Storage under *key*."""
        blob = self._bucket.blob(self._full_key(key))

        # Read the file object content
        if hasattr(file_obj, "getvalue"):
            content = file_obj.getvalue()
        elif hasattr(file_obj, "read"):
            content = file_obj.read()
        else:
            content = file_obj

        blob.upload_from_string(content)

    def upload_json(self, data: Union[Dict[str, Any], List[Any]], key: str) -> None:
        """Serialize *data* as JSON and upload it to Google Cloud Storage."""
        body = json.dumps(data, default=str, indent=2).encode("utf-8")
        blob = self._bucket.blob(self._full_key(key))
        blob.upload_from_string(body, content_type="application/json")

    def download_json(self, key: str) -> Any:
        """Download a JSON object from Google Cloud Storage and deserialize it."""
        blob = self._bucket.blob(self._full_key(key))
        blob_data = blob.download_as_bytes()
        return json.loads(blob_data.decode("utf-8"))

    def list_objects(self, prefix: Optional[str] = None) -> List[Dict[str, Any]]:
        """List objects in Google Cloud Storage with optional prefix filtering."""
        full_prefix = self._prefix
        if prefix:
            full_prefix += prefix.lstrip("/")

        # List blobs in the bucket
        blobs = self._client.list_blobs(self._bucket, prefix=full_prefix)

        objects: List[Dict[str, Any]] = []
        for blob in blobs:
            objects.append(
                {
                    "key": blob.name,
                    "size": blob.size,
                    "last_modified": blob.updated.isoformat() if blob.updated else None,
                }
            )

        return objects

    def delete_object(self, key: str) -> bool:
        """Delete an object from Google Cloud Storage."""
        try:
            blob = self._bucket.blob(self._full_key(key))
            blob.delete()
            return True
        except Exception:
            return False

    def health_check(self) -> bool:
        """Check if the Google Cloud Storage connection is healthy."""
        try:
            # Try to access the bucket to check connectivity
            self._bucket.reload()
            return True
        except Exception:
            return False
