"""Alibaba Cloud OSS implementation of the cloud storage abstraction layer."""

import json
from typing import Any, Dict, List, Optional, Union
from io import BytesIO

from spotify_ai.cloud.abstract.interfaces import CloudStorageClient, CloudStorageConfig


class AlibabaOSSConfig(CloudStorageConfig):
    """Configuration for Alibaba Cloud OSS storage."""

    def __init__(
        self,
        bucket_name: str,
        region: str = "oss-cn-hangzhou",
        endpoint: str = "oss-cn-hangzhou.aliyuncs.com",
        prefix: str = "spotify-ai/",
    ):
        self.bucket_name = bucket_name
        self.region = region
        self.endpoint = endpoint
        self.prefix = prefix.rstrip("/") + "/"

    def get_config(self) -> Dict[str, Any]:
        """Return the configuration dictionary for Alibaba Cloud OSS client."""
        return {
            "bucket_name": self.bucket_name,
            "region": self.region,
            "endpoint": self.endpoint,
            "prefix": self.prefix,
        }


class AlibabaOSSClient(CloudStorageClient):
    """Alibaba Cloud OSS storage client implementation."""

    def __init__(self, config: Dict[str, Any]):
        self._config = config
        self._bucket = config.get("bucket_name", "")
        self._prefix = config.get("prefix", "spotify-ai/").rstrip("/") + "/"
        self._region = config.get("region", "oss-cn-hangzhou")
        self._endpoint = config.get("endpoint", "oss-cn-hangzhou.aliyuncs.com")

        try:
            import oss2
        except ModuleNotFoundError as exc:
            msg = "oss2 is not installed. Install it with: pip install oss2"
            raise RuntimeError(msg) from exc

        # Initialize the OSS client with credentials from the config dict
        auth = oss2.Auth(
            self._config.get("access_key_id", ""),
            self._config.get("access_key_secret", ""),
        )
        self._client = oss2.Bucket(auth, self._endpoint, self._bucket)

    def _full_key(self, key: str) -> str:
        """Prepend the configured prefix to *key*."""
        return self._prefix + key.lstrip("/")

    def upload_fileobj(self, file_obj: Union[BytesIO, Any], key: str) -> None:
        """Upload a file-like object to Alibaba Cloud OSS under *key*."""
        # Read the file object content
        if hasattr(file_obj, "getvalue"):
            content = file_obj.getvalue()
        elif hasattr(file_obj, "read"):
            content = file_obj.read()
        else:
            content = file_obj

        self._client.put_object(self._full_key(key), content)

    def upload_json(self, data: Union[Dict[str, Any], List[Any]], key: str) -> None:
        """Serialize *data* as JSON and upload it to Alibaba Cloud OSS."""
        body = json.dumps(data, default=str, indent=2).encode("utf-8")
        self._client.put_object(self._full_key(key), body)

    def download_json(self, key: str) -> Any:
        """Download a JSON object from Alibaba Cloud OSS and deserialize it."""
        result = self._client.get_object(self._full_key(key))
        return json.loads(result.read())

    def list_objects(self, prefix: Optional[str] = None) -> List[Dict[str, Any]]:
        """List objects in Alibaba Cloud OSS with optional prefix filtering."""
        import oss2

        full_prefix = self._prefix
        if prefix:
            full_prefix += prefix.lstrip("/")

        # List objects in the bucket
        objects: List[Dict[str, Any]] = []
        for obj in oss2.ObjectIterator(self._client, prefix=full_prefix):
            objects.append(
                {
                    "key": obj.key,
                    "size": obj.size,
                    "last_modified": obj.last_modified,
                }
            )

        return objects

    def delete_object(self, key: str) -> bool:
        """Delete an object from Alibaba Cloud OSS."""
        try:
            self._client.delete_object(self._full_key(key))
            return True
        except Exception:
            return False

    def health_check(self) -> bool:
        """Check if the Alibaba Cloud OSS connection is healthy."""
        import oss2

        try:
            # Try to list objects with a limit of 1 to check connectivity
            list(oss2.ObjectIterator(self._client, max_keys=1))
            return True
        except Exception:
            return False
