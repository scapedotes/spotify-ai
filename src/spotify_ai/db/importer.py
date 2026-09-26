"""CLI tool for importing Spotify streaming history JSON files.

Supports two formats:

- **StreamingHistory** (``endTime``, ``artistName``, ``trackName``, ``msPlayed``)
- **Endsong** (``ts``, ``master_metadata_track_name``,
  ``master_metadata_album_artist_name``, ``ms_played``)

Format is auto-detected from the first record's keys.
"""

import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from spotify_ai.db.models import Artist, ListeningHistory, Track

logger = logging.getLogger(__name__)

# Namespace UUIDs for deterministic local-only URIs used for imported tracks
# and artists.  Using a distinct namespace avoids collisions with real Spotify
# URIs fetched from the API.
_ARTIST_NS = uuid.uuid5(uuid.NAMESPACE_DNS, "spotify-ai.local.artist")
_TRACK_NS = uuid.uuid5(uuid.NAMESPACE_DNS, "spotify-ai.local.track")

_BATCH_SIZE = 500


# ---------------------------------------------------------------------------
# ImportResult
# ---------------------------------------------------------------------------


@dataclass
class ImportResult:
    """Summary of a streaming history import operation."""

    tracks_imported: int = 0
    tracks_skipped: int = 0
    errors: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Timestamp parsing
# ---------------------------------------------------------------------------


def _parse_ts(value: str) -> datetime:
    """Parse a timestamp string to a timezone-aware ``datetime``.

    Handles:
    - ``"2026-03-15"`` — date only (midnight UTC)
    - ``"2026-03-15T08:30:00Z"`` — ISO 8601 with Z
    - ``"2026-03-15T08:30:00+00:00"`` — ISO 8601 with offset
    - ``"2026-03-15 08:30"`` — date + time (assumed UTC)
    """
    value = value.strip()
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S.%f%z"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    for fmt in (
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
    ):
        try:
            return datetime.strptime(value, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    raise ValueError(f"Could not parse timestamp: {value!r}")


# ---------------------------------------------------------------------------
# Format detection
# ---------------------------------------------------------------------------


def _detect_format(records: list[dict[str, Any]]) -> str:
    """Detect format of *records*.

    Returns ``"streaming_history"``, ``"endsong"``, or ``"unknown"``.
    """
    if not records:
        return "unknown"
    first = records[0]
    if "endTime" in first:
        return "streaming_history"
    if "ts" in first and "ms_played" in first:
        return "endsong"
    return "unknown"


# ---------------------------------------------------------------------------
# Artist / Track resolution
# ---------------------------------------------------------------------------


def _resolve_or_create_artist(session: Session, name: str) -> Artist:
    """Look up an artist by name (case-insensitive), creating one if needed."""
    artist = session.execute(
        select(Artist).where(Artist.name.ilike(name))
    ).scalar_one_or_none()
    if artist is None:
        artist_uri = str(uuid.uuid5(_ARTIST_NS, name))
        artist = Artist(name=name, spotify_uri=artist_uri)
        session.add(artist)
        session.flush()
    return artist


def _resolve_or_create_track(
    session: Session,
    track_name: str,
    artist: Artist,
    duration_ms: int | None = None,
) -> Track:
    """Look up a track by name + artist, creating one if needed."""
    track = session.execute(
        select(Track).where(Track.name.ilike(track_name), Track.artist_id == artist.id)
    ).scalar_one_or_none()
    if track is None:
        track_uri = str(uuid.uuid5(_TRACK_NS, f"{artist.id}:{track_name}"))
        track = Track(
            name=track_name,
            spotify_uri=track_uri,
            artist_id=artist.id,
            duration_ms=duration_ms,
        )
        session.add(track)
        session.flush()
    return track


# ---------------------------------------------------------------------------
# Duplicate check
# ---------------------------------------------------------------------------


def _record_exists(session: Session, ts: datetime, track_id: int) -> bool:
    """Return ``True`` if a ``ListeningHistory`` row with *(ts, track_id)*
    already exists."""
    return (
        session.execute(
            select(ListeningHistory.id)
            .where(
                ListeningHistory.ts == ts,
                ListeningHistory.track_id == track_id,
            )
            .limit(1)
        ).first()
        is not None
    )


# ---------------------------------------------------------------------------
# Main import function
# ---------------------------------------------------------------------------


def import_streaming_history(file_path: str, session: Session) -> ImportResult:
    """Import a Spotify streaming history JSON file into the database.

    Supports both the simple ``StreamingHistory_*.json`` format and the
    extended ``endsong_*.json`` format, auto-detecting which one is in use.

    Args:
        file_path: Path to the JSON file.
        session: An active SQLAlchemy ``Session``.

    Returns:
        An ``ImportResult`` with counts and any errors encountered.
    """
    result = ImportResult()

    path = Path(file_path)
    if not path.is_file():
        result.errors.append(f"File not found: {file_path}")
        return result

    with open(file_path, encoding="utf-8") as f:
        records: list[dict[str, Any]] = json.load(f)

    if not isinstance(records, list):
        result.errors.append(f"Expected a JSON array, got {type(records).__name__}")
        return result

    fmt = _detect_format(records)
    if fmt == "unknown":
        msg = (
            f"Unrecognised format (first record keys: {list(records[0].keys())})"
            if records
            else "File contains an empty array"
        )
        result.errors.append(msg)
        return result

    logger.info("Detected format: %s (%d records)", fmt, len(records))

    imported = 0
    skipped = 0

    for i, record in enumerate(records):
        try:
            if fmt == "streaming_history":
                ts = _parse_ts(record["endTime"])
                artist_name = record["artistName"]
                track_name = record["trackName"]
                ms_played = record["msPlayed"]
            else:  # endsong
                ts = _parse_ts(record["ts"])
                artist_name = record.get("master_metadata_album_artist_name")
                track_name = record.get("master_metadata_track_name")
                ms_played = record.get("ms_played", 0)

            # Skip rows without meaningful metadata (podcasts, ads, etc.)
            if not artist_name or not track_name:
                skipped += 1
                continue

            artist = _resolve_or_create_artist(session, artist_name)
            track = _resolve_or_create_track(session, track_name, artist)

            if _record_exists(session, ts, track.id):
                skipped += 1
                continue

            entry = ListeningHistory(
                ts=ts,
                track_id=track.id,
                ms_played=ms_played,
                platform="spotify",
                data_source="streaming_history_import",
            )

            # Endsong format carries additional per-play fields
            if fmt == "endsong":
                entry.reason_start = record.get("reason_start")
                entry.reason_end = record.get("reason_end")
                entry.shuffle = record.get("shuffle")
                entry.skipped = record.get("skipped")
                entry.offline = record.get("offline")
                entry.incognito_mode = record.get("incognito_mode")
                entry.conn_country = record.get("conn_country")

            session.add(entry)
            imported += 1

            if imported % _BATCH_SIZE == 0:
                session.flush()
                logger.info(
                    "Processed %d / %d records...",
                    imported + skipped,
                    len(records),
                )

        except Exception as exc:
            result.errors.append(f"Row {i}: {exc}")
            logger.warning("Skipping row %d: %s", i, exc)

    session.flush()
    result.tracks_imported = imported
    result.tracks_skipped = skipped

    logger.info(
        "Import complete: %d imported, %d skipped, %d errors",
        imported,
        skipped,
        len(result.errors),
    )
    return result
