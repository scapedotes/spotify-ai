"""AWS S3 implementation of the cloud storage abstraction layer."""

import json
from typing import Any, Dict, List, Optional, Union
from io import BytesIO

from spotify_ai.cloud.abstract.interfaces import CloudStorageClient, CloudStorageConfig


class AWSS3Config(CloudStorageConfig):
    """Configuration for AWS S3 storage."""

    def __init__(
        self, bucket_name: str, region: str = "us-east-1", prefix: str = "spotify-ai/"
    ):
        self.bucket_name = bucket_name
        self.region = region
        self.prefix = prefix.rstrip("/") + "/"

    def get_config(self) -> Dict[str, Any]:
        """Return the configuration dictionary for AWS S3 client."""
        return {
            "bucket_name": self.bucket_name,
            "region": self.region,
            "prefix": self.prefix,
        }


class AWSS3Client(CloudStorageClient):
    """AWS S3 storage client implementation."""

    def __init__(self, config: Dict[str, Any]):
        self._bucket = config.get("bucket_name", "")
        self._prefix = config.get("prefix", "spotify-ai/").rstrip("/") + "/"
        self._region = config.get("region", "us-east-1")

        try:
            import boto3
        except ModuleNotFoundError as exc:
            msg = (
                "boto3 is not installed. Install it with: "
                "uv pip install 'spotify-ai[ai]'  or  pip install 'spotify-ai[ai]'"
            )
            raise RuntimeError(msg) from exc

        self._client = boto3.client("s3", region_name=self._region)

    def _full_key(self, key: str) -> str:
        """Prepend the configured prefix to *key*."""
        return self._prefix + key.lstrip("/")

    def upload_fileobj(self, file_obj: Union[BytesIO, Any], key: str) -> None:
        """Upload a file-like object to S3 under *key*."""
        self._client.upload_fileobj(file_obj, self._bucket, self._full_key(key))

    def upload_json(self, data: Union[Dict[str, Any], List[Any]], key: str) -> None:
        """Serialize *data* as JSON and upload it to S3."""
        body = json.dumps(data, default=str, indent=2).encode("utf-8")
        self._client.put_object(
            Bucket=self._bucket,
            Key=self._full_key(key),
            Body=body,
            ContentType="application/json",
        )

    def download_json(self, key: str) -> Any:
        """Download a JSON object from S3 and deserialize it."""
        response = self._client.get_object(
            Bucket=self._bucket,
            Key=self._full_key(key),
        )
        return json.loads(response["Body"].read().decode("utf-8"))

    def list_objects(self, prefix: Optional[str] = None) -> List[Dict[str, Any]]:
        """List objects in S3 with optional prefix filtering."""
        full_prefix = self._prefix
        if prefix:
            full_prefix += prefix.lstrip("/")

        paginator = self._client.get_paginator("list_objects_v2")
        pages = paginator.paginate(Bucket=self._bucket, Prefix=full_prefix)

        objects: List[Dict[str, Any]] = [
            {
                "key": obj["Key"],
                "size": obj["Size"],
                "last_modified": obj["LastModified"].isoformat(),
            }
            for page in pages
            for obj in page.get("Contents", [])
        ]

        return objects

    def delete_object(self, key: str) -> bool:
        """Delete an object from S3."""
        try:
            self._client.delete_object(Bucket=self._bucket, Key=self._full_key(key))
            return True
        except Exception:
            return False

    def health_check(self) -> bool:
        """Check if the S3 connection is healthy."""
        try:
            self._client.head_bucket(Bucket=self._bucket)
            return True
        except Exception:
            return False
