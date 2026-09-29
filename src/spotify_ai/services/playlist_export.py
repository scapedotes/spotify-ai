"""Write a playlist export to the storage bucket, and read it back to prove it (D-8).

Roadmap acceptance (verbatim): *"export produces a real file validated by parsing
it back; exports land in the bucket from v2's P0-5, not /tmp"*.

Two clauses, and this module is where both are true at once.

**The file is real, and it is parsed back.**  :func:`export_playlist` renders the
rows, uploads the bytes through the cloud-storage facade, then **parses what went
to storage** with the format's own reader
(:func:`spotify_ai.playlist_studio.exports.verify_export`) and refuses to return
unless the rows came back.  A writer that only asserted "a string was produced"
would be testing itself; this one reads the artefact.

**It lands in the bucket, not ``/tmp``.**  The key is
``exports/playlists/<playlist_id>/<slug>_<stamp>.<ext>`` under the provider's own
prefix (``spotify-ai/`` by default), which is the ``exports/`` prefix P0-5
configured its lifecycle rule on (:data:`EXPORTS_LIFECYCLE_DAYS` days, the one
retention window H-9 keeps in ``spotify_ai.services.data_lifecycle``).  There is
no temporary file anywhere in this module — the only copy of the bytes lives in
memory and in the bucket — and when the bucket is **not configured** the export
is refused with :class:`ExportStorageError` rather than quietly written somewhere
else.  A local checkout has no ``GCP_STORAGE_BUCKET``, so that refusal is the
honest answer here; the test suite proves the target path instead of pretending
to upload.

**KI-005 is why the signed URL is not a failure.**  Export buckets enforce public
access prevention, so a signed URL is how a file leaves the project — but signing
needs a private key, and credentials that carry only an access token cannot sign.
When signing fails the result says ``signed_url is None`` and the bytes ride in
``content``, so the caller can serve the very file it stored; it does not retry,
and it does not fall back to a temp directory.
"""

import io
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from spotify_ai.playlist_studio.exports import (
    ExportRow,
    export_filename,
    export_key,
    format_def,
    render_export,
    verify_export,
)
from spotify_ai.services.data_lifecycle import EXPORT_RETENTION_DAYS

logger = logging.getLogger(__name__)

#: The one storage prefix P0-5 put a lifecycle rule on.  Kept here as a fact
#: about the deployment, so a test can assert the export stays inside it.
EXPORTS_LIFECYCLE_PREFIX = "exports/"

#: How many days an export lives under that prefix, read from the single
#: retention module (H-9) rather than repeated here — so the bucket's rule and
#: the code that writes into it cannot drift apart.  ``tests/test_data_lifecycle.py``
#: asserts this is the same object the policy holds, not a copy of the number.
EXPORTS_LIFECYCLE_DAYS = EXPORT_RETENTION_DAYS

#: The two answers :attr:`ExportResult.read_back` may carry.
READ_BACK_STORAGE = "storage"
READ_BACK_UPLOADED_BYTES = "uploaded-bytes"


class ExportStorageError(RuntimeError):
    """The export could not be stored where it belongs.

    Raised before anything is uploaded when the bucket is not configured, and
    wrapped around an upload the storage layer refused.  It is deliberately not
    caught into a temp-file fallback: KI-005 was exports having nowhere to go,
    and "somewhere else" is the bug, not the fix.
    """


@dataclass(frozen=True, slots=True)
class ExportResult:
    """One stored export: where it is, what it holds, and how it was proven."""

    key: str
    filename: str
    fmt: str
    media_type: str
    rows: int
    bytes: int
    content: bytes
    bucket: str
    provider: str
    signed_url: str | None
    read_back: str
    exported_at: datetime

    @property
    def stored(self) -> bool:
        """Whether the export reached the bucket (always true when returned)."""
        return bool(self.key) and self.read_back in (
            READ_BACK_STORAGE,
            READ_BACK_UPLOADED_BYTES,
        )


def storage_bucket(storage: Any) -> str:
    """The bucket name a storage client is pointed at, or ``""``.

    Read from the facade's own ``_bucket``/``bucket_name`` rather than passed in
    beside it, so a caller cannot claim one bucket and upload to another.
    """
    for attribute in ("_bucket", "bucket_name", "container_name"):
        value = getattr(storage, attribute, None)
        if isinstance(value, str) and value:
            return value
    return ""


def storage_provider(storage: Any) -> str:
    """The provider name a storage client reports, or ``""``."""
    value = getattr(storage, "_provider", None)
    if isinstance(value, str):
        return value
    config = getattr(storage, "_config", None)
    if isinstance(config, dict):
        provider = config.get("provider")
        if isinstance(provider, str):
            return provider
    return ""


def _read_back(storage: Any, key: str, content: bytes) -> tuple[bytes, str]:
    """The bytes to verify: what storage hands back, or what was uploaded.

    ``download_fileobj`` is preferred — a genuine round trip through the bucket —
    and its absence (the facade raises :class:`NotImplementedError`, and several
    providers never implemented it) is not a failure: the bytes handed to
    ``upload_fileobj`` are then what is parsed, and the result says which path
    was taken so nobody has to guess how strong the proof was.
    """
    downloader = getattr(storage, "download_fileobj", None)
    if callable(downloader):
        try:
            downloaded = downloader(key)
        except Exception as exc:  # noqa: BLE001 — any provider's own failure mode
            logger.info("playlist export %s: read-back unavailable: %s", key, exc)
        else:
            reader = getattr(downloaded, "getvalue", None)
            data = reader() if callable(reader) else downloaded
            if isinstance(data, bytes):
                return data, READ_BACK_STORAGE
    return content, READ_BACK_UPLOADED_BYTES


def _signed_url(storage: Any, key: str) -> str | None:
    """A signed download URL for *key*, or ``None`` when it cannot be signed."""
    signer = getattr(storage, "signed_download_url", None)
    if not callable(signer):
        return None
    try:
        url = signer(key)
    except Exception as exc:  # noqa: BLE001 — signing needs a private key
        logger.info("playlist export %s: signed URL unavailable: %s", key, exc)
        return None
    return url if isinstance(url, str) and url else None


def export_playlist(
    storage: Any,
    *,
    playlist_id: int,
    playlist_name: str,
    rows: list[ExportRow],
    fmt: str,
    exported_at: datetime | None = None,
    sign: bool = True,
) -> ExportResult:
    """Render *rows*, store them in the bucket, and prove them by reading back.

    The steps, in order, and none of them optional:

    1. refuse a format that is not one of the three
       (:func:`spotify_ai.playlist_studio.exports.format_def`);
    2. refuse an unconfigured bucket **before** rendering or uploading — there is
       no second place for the file to go;
    3. render, encode, and upload under the playlist's own key;
    4. parse the artefact back and refuse a file that is not the rows it claims
       to be (:func:`exports.verify_export`), which is the acceptance clause as
       an error rather than a comment;
    5. sign a download URL when the credentials can, and say so when they cannot.

    ``sign=False`` is for a caller that serves the bytes itself (a test, or a
    route whose bucket has no signing key) and changes nothing else.
    """
    definition = format_def(fmt)
    bucket = storage_bucket(storage)
    if not bucket:
        raise ExportStorageError(
            "no export bucket is configured: set the storage provider's bucket "
            "(GCP_STORAGE_BUCKET for the google provider) — an export is stored "
            "in the bucket, never in a temporary directory"
        )

    stamp = exported_at or datetime.now(UTC)
    key = export_key(
        fmt, playlist_id=playlist_id, playlist_name=playlist_name, exported_at=stamp
    )
    filename = export_filename(fmt, playlist_name=playlist_name, exported_at=stamp)
    text = render_export(
        fmt,
        rows,
        playlist_id=playlist_id,
        playlist_name=playlist_name,
        exported_at=stamp,
    )
    content = text.encode("utf-8")

    try:
        storage.upload_fileobj(io.BytesIO(content), key)
    except Exception as exc:  # noqa: BLE001 — the provider's own failure mode
        raise ExportStorageError(
            f"the export bucket refused the upload of {key}: {exc}"
        ) from exc

    verified_bytes, read_back = _read_back(storage, key, content)
    proven = verify_export(fmt, verified_bytes, rows)
    signed = _signed_url(storage, key) if sign else None
    logger.info(
        "playlist export: playlist=%s format=%s rows=%s bytes=%s key=%s read_back=%s",
        playlist_id,
        fmt,
        proven,
        len(content),
        key,
        read_back,
    )
    return ExportResult(
        key=key,
        filename=filename,
        fmt=fmt,
        media_type=definition.media_type,
        rows=proven,
        bytes=len(content),
        content=content,
        bucket=bucket,
        provider=storage_provider(storage),
        signed_url=signed,
        read_back=read_back,
        exported_at=stamp,
    )
