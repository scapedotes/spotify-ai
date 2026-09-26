"""Google Cloud Storage implementation of the cloud storage abstraction layer."""

import json
from datetime import timedelta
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


#: 8 MiB resumable chunks, and a per-request ceiling generous enough for a slow
#: uplink.  Both were arrived at by watching a real 27 MB export fail.
CHUNK_SIZE_BYTES = 8 * 1024 * 1024
UPLOAD_TIMEOUT_S = 600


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
        """Prepend the configured prefix to *key*, once.

        Idempotent on purpose: ``CloudStorageFacade.export_analytics_csv``
        returns *prefixed* keys, and anything that round-trips those (the CLI's
        download URL, for one) would otherwise upload or sign
        ``spotify-ai/spotify-ai/exports/...`` — which is exactly what the first
        real export produced.
        """
        stripped = key.lstrip("/")
        if stripped.startswith(self._prefix):
            return stripped
        return self._prefix + stripped

    def upload_fileobj(self, file_obj: Union[BytesIO, Any], key: str) -> None:
        """Upload a file-like object to Google Cloud Storage under *key*.

        The upload is **resumable** and chunked.  A single-request upload of a
        multi-megabyte export is the failure mode this started with: a listening
        history export is tens of megabytes, and one long-lived request against
        a slow link ends in ``Connection aborted: The write operation timed out``
        after the client's default two minutes.  Chunks give each request its
        own timeout and its own retry.
        """
        blob = self._bucket.blob(self._full_key(key))

        # Read the file object content
        if hasattr(file_obj, "getvalue"):
            content = file_obj.getvalue()
        elif hasattr(file_obj, "read"):
            content = file_obj.read()
        else:
            content = file_obj

        blob.chunk_size = CHUNK_SIZE_BYTES
        blob.upload_from_string(content, timeout=UPLOAD_TIMEOUT_S)

    def upload_json(self, data: Union[Dict[str, Any], List[Any]], key: str) -> None:
        """Serialize *data* as JSON and upload it to Google Cloud Storage."""
        body = json.dumps(data, default=str, indent=2).encode("utf-8")
        blob = self._bucket.blob(self._full_key(key))
        blob.chunk_size = CHUNK_SIZE_BYTES
        blob.upload_from_string(
            body, content_type="application/json", timeout=UPLOAD_TIMEOUT_S
        )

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

    def signed_download_url(self, key: str, ttl_minutes: int = 15) -> str:
        """A V4 signed URL for *key*, valid for *ttl_minutes*.

        Exports live in a bucket with public access prevention enforced, so the
        only way to hand someone a file is a signed URL — it works from any
        instance, any machine and any browser, with no credentials and no
        session, and it expires on its own.

        Signing needs a private key: a service-account key file or workload
        identity.  Credentials that only carry an access token (``gcloud auth
        application-default login``, a metadata-server token) raise here, which
        is the honest outcome — there is nothing to sign with.
        """
        blob = self._bucket.blob(self._full_key(key))
        return blob.generate_signed_url(
            version="v4",
            expiration=timedelta(minutes=ttl_minutes),
            method="GET",
        )

    def health_check(self) -> bool:
        """Check if the Google Cloud Storage connection is healthy."""
        try:
            # Try to access the bucket to check connectivity
            self._bucket.reload()
            return True
        except Exception:
            return False
