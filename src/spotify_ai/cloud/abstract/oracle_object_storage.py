"""Oracle Object Storage implementation of the cloud storage abstraction layer."""

import json
from typing import Any, Dict, List, Optional, Union
from io import BytesIO

from spotify_ai.cloud.abstract.interfaces import CloudStorageClient, CloudStorageConfig


class OracleObjectStorageConfig(CloudStorageConfig):
    """Configuration for Oracle Object Storage."""

    def __init__(
        self,
        namespace: str,
        bucket_name: str,
        region: str = "us-ashburn-1",
        prefix: str = "spotify-ai/",
    ):
        self.namespace = namespace
        self.bucket_name = bucket_name
        self.region = region
        self.prefix = prefix.rstrip("/") + "/"

    def get_config(self) -> Dict[str, Any]:
        """Return the configuration dictionary for Oracle Object Storage client."""
        return {
            "namespace": self.namespace,
            "bucket_name": self.bucket_name,
            "region": self.region,
            "prefix": self.prefix,
        }


class OracleObjectStorageClient(CloudStorageClient):
    """Oracle Object Storage client implementation."""

    def __init__(self, config: Dict[str, Any]):
        self._namespace = config.get("namespace", "")
        self._bucket = config.get("bucket_name", "")
        self._prefix = config.get("prefix", "spotify-ai/").rstrip("/") + "/"
        self._region = config.get("region", "us-ashburn-1")

        try:
            import oci
        except ModuleNotFoundError as exc:
            msg = "oci is not installed. Install it with: pip install oci"
            raise RuntimeError(msg) from exc

        # Initialize the Object Storage client
        self._client = oci.object_storage.ObjectStorageClient(oci.config.from_file())

    def _full_key(self, key: str) -> str:
        """Prepend the configured prefix to *key*."""
        return self._prefix + key.lstrip("/")

    def upload_fileobj(self, file_obj: Union[BytesIO, Any], key: str) -> None:
        """Upload a file-like object to Oracle Object Storage under *key*."""
        # Read the file object content
        if hasattr(file_obj, "getvalue"):
            content = file_obj.getvalue()
        elif hasattr(file_obj, "read"):
            content = file_obj.read()
        else:
            content = file_obj

        self._client.put_object(
            namespace_name=self._namespace,
            bucket_name=self._bucket,
            object_name=self._full_key(key),
            put_object_body=content,
        )

    def upload_json(self, data: Union[Dict[str, Any], List[Any]], key: str) -> None:
        """Serialize *data* as JSON and upload it to Oracle Object Storage."""
        body = json.dumps(data, default=str, indent=2).encode("utf-8")
        self._client.put_object(
            namespace_name=self._namespace,
            bucket_name=self._bucket,
            object_name=self._full_key(key),
            put_object_body=body,
            content_type="application/json",
        )

    def download_json(self, key: str) -> Any:
        """Download a JSON object from Oracle Object Storage and deserialize it."""
        response = self._client.get_object(
            namespace_name=self._namespace,
            bucket_name=self._bucket,
            object_name=self._full_key(key),
        )
        return json.loads(response.data.text)

    def list_objects(self, prefix: Optional[str] = None) -> List[Dict[str, Any]]:
        """List objects in Oracle Object Storage with optional prefix filtering."""
        full_prefix = self._prefix
        if prefix:
            full_prefix += prefix.lstrip("/")

        # List objects in the bucket
        object_list = self._client.list_objects(
            namespace_name=self._namespace, bucket_name=self._bucket, prefix=full_prefix
        )

        objects: List[Dict[str, Any]] = []
        for obj in object_list.data.objects:
            objects.append(
                {
                    "key": obj.name,
                    "size": obj.size,
                    "last_modified": obj.time_created.isoformat()
                    if obj.time_created
                    else None,
                }
            )

        return objects

    def delete_object(self, key: str) -> bool:
        """Delete an object from Oracle Object Storage."""
        try:
            self._client.delete_object(
                namespace_name=self._namespace,
                bucket_name=self._bucket,
                object_name=self._full_key(key),
            )
            return True
        except Exception:
            return False

    def health_check(self) -> bool:
        """Check if the Oracle Object Storage connection is healthy."""
        try:
            self._client.head_bucket(
                namespace_name=self._namespace, bucket_name=self._bucket
            )
            return True
        except Exception:
            return False
