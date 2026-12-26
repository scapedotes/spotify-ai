"""Continuous Spotify ingest — keeps the database current with the account.

Seven independent sources, each idempotent and each recording its own cursor in
``sync_state`` so the scheduler can ask "what is due?" and run only that:

==========================  ==================================================
recently_played             new plays into ``listening_history``
liked_songs                 Liked Songs into ``saved_tracks`` (+ a ``save`` taste signal)
playlists                   playlists and their memberships
followed_artists            followed artists
top_items                   Spotify's top artists and tracks for a time range
artist_genres               Spotify genres + popularity per artist, by play volume
new_releases                each followed artist's newest albums and singles (E-6)
==========================  ==================================================

The *second* genre source (roadmap F-13) is deliberately not one of the seven: it
is a bounded, rate-limited backfill for the artists Spotify answered with
nothing, and it runs as its own one-shot pass (``spotify-ai second-genres``, or
``GenreProvenanceService``) rather than on the ingest tick.  See
:mod:`spotify_ai.services.genre_provenance_service`.

Everything runs on synchronous sessions in a worker thread — the scheduler owns
the event loop, and a slow Spotify page must never stall a request.  Tokens come
from the Appwrite broker through :class:`SpotifySyncService`, so a rotation in the
broker is picked up on the next run without touching the app.
"""

import logging
import re
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session, object_session

from spotify_ai.caching import invalidate_on_write
from spotify_ai.services.appwrite_broker import (
    ROOT_CAUSE_BROKER_HTTP_402,
    ROOT_CAUSE_BROKER_HTTP_ERROR,
    ROOT_CAUSE_BROKER_NO_TOKEN,
    ROOT_CAUSE_BROKER_UNCONFIGURED,
    ROOT_CAUSE_BROKER_UNREACHABLE,
    ROOT_CAUSE_NO_TOKEN_ROW,
    ROOT_CAUSE_RATE_LIMITED,
    ROOT_CAUSE_SCOPE_MISSING,
    ROOT_CAUSE_SPOTIFY_ERROR,
    ROOT_CAUSE_TOKEN_EXPIRED,
    ROOT_CAUSE_TOKEN_REJECTED,
    BrokerError,
)
from spotify_ai.db.models import (
    Album,
    AppFeedback,
    Artist,
    FollowedArtist,
    LearningRun,
    ListeningHistory,
    PlaylistTrack,
    SavedTrack,
    SyncState,
    Track,
    UserPlaylist,
)
from spotify_ai.services import releases as releases_service
from spotify_ai.services.spotify_rate_limit import (
    SpotifyQuotaExceeded,
    endpoint_key,
    is_quota_blocked,
    is_quota_exceeded,
    mark_quota_blocked,
    mark_rate_limited,
    pace_spotify_request,
    parse_retry_after,
    record_spotify_call,
)
from spotify_ai.services.spotify_sync import SpotifySyncService

logger = logging.getLogger(__name__)

SPOTIFY_API = "https://api.spotify.com/v1"
PAGE_SLEEP_SECONDS = 0.2
MAX_LIKED_ITEMS = 5000

#: Sync-state row that persists a QUOTA_EXCEEDED pause across process restarts.
#: Spotify's Retry-After for a quota error can be hours; restarting the service
#: must not wipe the pause and immediately retry every source.
QUOTA_STATE_SOURCE = "spotify_quota"

#: Root cause for a Development/personal quota exhaustion (429 with
#: ``"reason": "QUOTA_EXCEEDED"``), kept distinct from a rolling rate limit.
ROOT_CAUSE_QUOTA_EXCEEDED = "quota_exceeded"


#: Why a category could not run, in the one sentence a human reads in
#: ``sync_state.last_error``.  The *codes* come from ``appwrite_broker``; these
#: are the surfaces' prose.  A category that never reached Spotify because the
#: broker is over quota must say so — ``no_token`` alone is the false comfort
#: A8 removed.
BROKER_REASONS: dict[str, str] = {
    ROOT_CAUSE_BROKER_HTTP_402: (
        "Appwrite broker answered HTTP 402 (the Appwrite project is in read-only "
        "mode / over quota) — no Spotify token can be read, so this category is "
        "blocked upstream of the worker. Fix: restore the Appwrite project quota "
        "or point SPOTIFY_BROKER_URL at a broker that can answer."
    ),
    ROOT_CAUSE_BROKER_UNCONFIGURED: (
        "Appwrite broker is not configured — set APPWRITE_ENDPOINT, "
        "APPWRITE_PROJECT_ID, APPWRITE_API_KEY and SPOTIFY_BROKER_URL, or connect "
        "Spotify through the local OAuth flow."
    ),
    ROOT_CAUSE_BROKER_UNREACHABLE: (
        "Appwrite broker is unreachable — check the network path to the broker "
        "endpoint before pressing Sync now again."
    ),
    ROOT_CAUSE_BROKER_HTTP_ERROR: (
        "Appwrite broker answered a non-200 status — the broker is reachable but "
        "refused the token read; see the message above for the status."
    ),
    ROOT_CAUSE_BROKER_NO_TOKEN: (
        "Appwrite broker holds no Spotify access_token — re-run the broker login "
        "to store one."
    ),
    ROOT_CAUSE_NO_TOKEN_ROW: (
        "No Spotify credential: the broker returned no token and spotify_tokens "
        "has no row — connect Spotify to populate one."
    ),
    ROOT_CAUSE_TOKEN_EXPIRED: (
        "The spotify_tokens row is expired and the refresh did not yield a new "
        "token — check SPOTIFY_CLIENT_ID/SPOTIFY_CLIENT_SECRET and reconnect "
        "Spotify if the refresh token was revoked."
    ),
    ROOT_CAUSE_SCOPE_MISSING: (
        "Spotify rejected the call with HTTP 403: the token is missing a required "
        "scope — reconnect Spotify granting the scopes on Settings → Spotify."
    ),
    ROOT_CAUSE_RATE_LIMITED: (
        "Spotify rate-limited the call (HTTP 429) — the next interval retries."
    ),
    ROOT_CAUSE_QUOTA_EXCEEDED: (
        "Spotify developer quota is exhausted (HTTP 429 QUOTA_EXCEEDED) — "
        "background Spotify sync is paused until the Retry-After window resets; "
        "do not retry earlier or the pause extends."
    ),
    ROOT_CAUSE_TOKEN_REJECTED: (
        "Spotify rejected the token (HTTP 401) — the stored token is no longer "
        "valid; reconnect Spotify."
    ),
}


@dataclass(frozen=True)
class TokenDiagnosis:
    """Why no Spotify token is available, as a code plus the sentence to show."""

    root_cause: str
    reason: str


#: The diagnosis of the last ``token()`` call on this thread.  The ingest runs
#: one category at a time on one worker thread, so a thread-local is enough to
#: carry the reason from :meth:`SpotifyIngestService.token` to the early return
#: without adding an out-parameter to seven methods.
_token_state = threading.local()


def classify_failure(message: str) -> TokenDiagnosis:
    """Map a Spotify/worker error string to a root cause and a diagnosis.

    The ingest catches every failure per category (it must not stop the rail),
    so the error string is the only evidence left.  This turns the bare
    ``Spotify 403 ... insufficient client scope`` into the sentence the owner
    can act on, and leaves an unrecognised failure as itself rather than
    guessing a cause.
    """
    text = str(message or "")
    low = text.lower()
    if "scope" in low and ("403" in low or "insufficient" in low or "forbidden" in low):
        return TokenDiagnosis(
            ROOT_CAUSE_SCOPE_MISSING, BROKER_REASONS[ROOT_CAUSE_SCOPE_MISSING]
        )
    if "quota_exceeded" in low:
        return TokenDiagnosis(
            ROOT_CAUSE_QUOTA_EXCEEDED, BROKER_REASONS[ROOT_CAUSE_QUOTA_EXCEEDED]
        )
    if "429" in low or "rate limit" in low or "rate-limit" in low:
        return TokenDiagnosis(
            ROOT_CAUSE_RATE_LIMITED, BROKER_REASONS[ROOT_CAUSE_RATE_LIMITED]
        )
    if "401" in low or "invalid_token" in low or "token expired" in low:
        return TokenDiagnosis(
            ROOT_CAUSE_TOKEN_REJECTED, BROKER_REASONS[ROOT_CAUSE_TOKEN_REJECTED]
        )
    return TokenDiagnosis(
        ROOT_CAUSE_SPOTIFY_ERROR,
        text[:500] or "The run failed without an error message.",
    )


def broker_diagnosis(error: BrokerError | None) -> TokenDiagnosis:
    """The diagnosis for a broker failure, with the HTTP status quoted.

    The status is part of every sentence because it is the fact an operator
    checks first; the broker's own body is appended to the stored error, not the
    headline, so a banner stays one line.
    """
    if error is None:
        return TokenDiagnosis(
            ROOT_CAUSE_NO_TOKEN_ROW, BROKER_REASONS[ROOT_CAUSE_NO_TOKEN_ROW]
        )
    reason = BROKER_REASONS.get(
        error.code, "The Appwrite broker failed without a typed reason."
    )
    if error.status_code is not None and "HTTP" not in reason:
        reason = f"{reason} (HTTP {error.status_code})"
    return TokenDiagnosis(error.code, reason)


#: Track pages fetched per ``sync_playlists`` run.  The library holds 1,000+
#: playlists / 380k+ items, so an unbounded backfill is ~2,300 Spotify calls and
#: burns the developer quota in one tick.  Once this budget is spent the run
#: ends ``partial`` (after the playlist it is on), snapshots the playlists it
#: finished, and the next tick continues from the rest.
PLAYLIST_TRACK_PAGE_BUDGET = 100

# Seconds between runs per source.  ``run_due`` compares these against the last
# recorded run in ``sync_state``; the scheduler ticks more often than the
# shortest interval so a due source is picked up promptly.
SOURCE_INTERVALS: dict[str, int] = {
    "recently_played": 900,
    "liked_songs": 1800,
    "playlists": 21600,
    "followed_artists": 21600,
    "top_items": 86400,
    "artist_genres": 21600,
    # E-6 · the release rail.  The key and the interval are the releases module's
    # own constants rather than a second spelling of them here: the surface reads
    # this category's ``sync_state`` row by that key, and the freshness it reports
    # is judged against this interval (``ingest_health.assess``).
    releases_service.SOURCE: releases_service.SOURCE_INTERVAL_SECONDS,
}


class SpotifyIngestService:
    """Pull new listening evidence from Spotify into the analytics database."""

    # ── Plumbing ────────────────────────────────────────────────────────────

    #: How long a failed credential probe is reused by the health surfaces.  A
    #: banner is rendered on every page; a broker that is down must not turn
    #: every page load into a fresh 15-second timeout.
    CREDENTIAL_DIAGNOSIS_TTL_SECONDS = 60.0

    @classmethod
    def token_status(
        cls, db: Session | None
    ) -> tuple[str | None, TokenDiagnosis | None]:
        # Resolve the local spotify_tokens row and refresh it when expiring.
        if db is not None:
            token_row = SpotifySyncService.get_stored_token(db)
            if token_row is not None and token_row.access_token:
                if not SpotifySyncService._is_token_expiring(
                    token_row.expires_at, buffer_seconds=60
                ):
                    return token_row.access_token, None
                refreshed = SpotifySyncService._refresh_access_token(db, token_row)
                if refreshed:
                    return refreshed, None
                return None, TokenDiagnosis(
                    ROOT_CAUSE_TOKEN_EXPIRED, BROKER_REASONS[ROOT_CAUSE_TOKEN_EXPIRED]
                )
        return None, TokenDiagnosis(
            ROOT_CAUSE_NO_TOKEN_ROW, BROKER_REASONS[ROOT_CAUSE_NO_TOKEN_ROW]
        )

    @classmethod
    def token(cls, db: Session) -> str | None:
        """Return a usable Spotify bearer token, or None when unavailable.

        The reason a call returns ``None`` is kept on this thread for
        :meth:`_no_token`, which records it in ``sync_state``.
        """
        token, diagnosis = cls.token_status(db)
        _token_state.diagnosis = diagnosis
        return token

    @classmethod
    def last_token_diagnosis(cls) -> TokenDiagnosis | None:
        """The diagnosis of this thread's most recent :meth:`token` call."""
        return getattr(_token_state, "diagnosis", None)

    @classmethod
    def _no_token(cls, db: Session | None, source: str) -> dict[str, Any]:
        """Report a missing credential for *source*, with its real cause.

        Writes the diagnosis to ``sync_state`` so the banner, the table and the
        Settings panel all read the same sentence — and so the category reads
        "last run failed: HTTP 402" instead of the silent ``never synced``.
        ``db is None`` is the unit-test shape: nothing to record, and the legacy
        ``{"status": "no_token"}`` return is kept byte-for-byte.
        """
        diagnosis = cls.last_token_diagnosis() or TokenDiagnosis(
            ROOT_CAUSE_NO_TOKEN_ROW, BROKER_REASONS[ROOT_CAUSE_NO_TOKEN_ROW]
        )
        result: dict[str, Any] = {"status": "no_token"}
        if db is None:
            return result
        try:
            state = cls._state(db, source)
            cls._finish_state(
                state,
                "error",
                error=diagnosis.reason,
                details={
                    "reason": diagnosis.reason,
                    "root_cause": diagnosis.root_cause,
                },
                root_cause=diagnosis.root_cause,
            )
            db.commit()
        except Exception:  # noqa: BLE001 — reporting the cause must not raise
            logger.exception(
                "Could not record the missing-token diagnosis for %s", source
            )
            db.rollback()
        result["reason"] = diagnosis.reason
        result["root_cause"] = diagnosis.root_cause
        return result

    @staticmethod
    def _headers(token: str) -> dict[str, str]:
        """Build the Spotify request headers for *token*."""
        return {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": "spotify-ai/1.0",
        }

    @staticmethod
    def _get(
        client: httpx.Client, url: str, token: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """GET a Spotify URL with shared pacing and honest 429/quota handling.

        - Checks the global Development-Mode QUOTA_EXCEEDED breaker first and
          fails fast with :class:`SpotifyQuotaExceeded` (no HTTP call).
        - Paces real clients through the same token bucket as the rest of the app.
        - A 429 whose body says ``QUOTA_EXCEEDED`` trips the global breaker and
          aborts immediately — retrying a daily quota ban only lengthens it.
        - Rolling 429s respect ``Retry-After`` only up to 30 s; a longer wait is
          reported rather than slept through.
        - HTTP 5xx and transport errors keep the short exponential backoff.
        """
        headers = SpotifyIngestService._headers(token)
        max_attempts = 4
        retryable_statuses = {429, 500, 502, 503, 504}

        for attempt in range(max_attempts):
            blocked_s = is_quota_blocked()
            if blocked_s > 0:
                raise SpotifyQuotaExceeded(
                    f"Spotify QUOTA_EXCEEDED breaker active for {blocked_s:.0f}s; "
                    f"skipping {url}"
                )

            record_spotify_call(endpoint_key(url))
            pace_spotify_request(client)
            try:
                response = client.get(url, headers=headers, params=params)
            except httpx.TransportError as exc:
                if attempt == max_attempts - 1:
                    logger.error(
                        "Spotify transport error on %s after %d attempts: %s",
                        url,
                        max_attempts,
                        exc,
                    )
                    raise
                backoff = min(1.0 * (2**attempt), 30.0)
                logger.warning(
                    "Spotify transport error on %s (attempt %d/%d) — sleeping %.1fs: %s",
                    url,
                    attempt + 1,
                    max_attempts,
                    backoff,
                    exc,
                )
                time.sleep(backoff)
                continue

            # QUOTA_EXCEEDED is a quota error, not a rolling rate limit:
            # Spotify's docs say stop and do NOT retry automatically. Tripping
            # the breaker + raising immediately avoids extending the ban.
            if response.status_code == 429 and is_quota_exceeded(response):
                retry_after = parse_retry_after(response, attempt + 1)
                block_s = mark_quota_blocked(retry_after)
                logger.error(
                    "Spotify developer quota exhausted (QUOTA_EXCEEDED) on %s "
                    "— pausing Spotify sync for %.0fs (no retry)",
                    url,
                    block_s,
                )
                raise SpotifyQuotaExceeded(
                    f"Spotify 429 QUOTA_EXCEEDED on {url} "
                    f"(retry_after={int(block_s)}): {response.text[:200]}"
                )

            if response.status_code in retryable_statuses:
                if attempt == max_attempts - 1:
                    msg = f"Spotify {response.status_code} on {url}: {response.text[:200]}"
                    raise RuntimeError(msg)

                if response.status_code == 429:
                    retry_after = parse_retry_after(response, attempt + 1)
                    if retry_after > 30.0:
                        msg = (
                            f"Spotify 429 on {url}: Retry-After {retry_after:.0f}s "
                            "exceeds the 30s cap"
                        )
                        mark_rate_limited(30.0)
                        logger.warning(msg)
                        raise RuntimeError(msg)
                    sleep_s = max(retry_after, 1.0)
                    mark_rate_limited(sleep_s)
                    logger.warning(
                        "Spotify rate limit on %s (attempt %d/%d) — sleeping %.1fs",
                        url,
                        attempt + 1,
                        max_attempts,
                        sleep_s,
                    )
                else:
                    sleep_s = min(1.0 * (2**attempt), 30.0)
                    logger.warning(
                        "Spotify %s on %s (attempt %d/%d) — sleeping %.1fs",
                        response.status_code,
                        url,
                        attempt + 1,
                        max_attempts,
                        sleep_s,
                    )
                time.sleep(sleep_s)
                continue

            if response.status_code >= 400:
                msg = f"Spotify {response.status_code} on {url}: {response.text[:200]}"
                raise RuntimeError(msg)

            return response.json()

        msg = f"Spotify request failed after {max_attempts} attempts: {url}"
        raise RuntimeError(msg)

    @classmethod
    def _paged(
        cls,
        client: httpx.Client,
        url: str,
        token: str,
        params: dict[str, Any] | None,
        max_items: int = 0,
    ) -> list[dict[str, Any]]:
        """Follow ``next`` links collecting items, up to *max_items* (0 = all)."""
        collected: list[dict[str, Any]] = []
        payload = cls._get(client, url, token, params)
        while True:
            collected.extend(payload.get("items") or [])
            if max_items and len(collected) >= max_items:
                return collected[:max_items]
            next_url = payload.get("next")
            if not next_url:
                return collected
            time.sleep(PAGE_SLEEP_SECONDS)
            payload = cls._get(client, next_url, token, None)

    @staticmethod
    def _state(db: Session, source: str) -> SyncState:
        """Fetch or create the ``sync_state`` row for *source*."""
        row = db.get(SyncState, source)
        if row is None:
            row = SyncState(source=source, items_total=0, details={})
            db.add(row)
            db.flush()
        return row

    @staticmethod
    def _extract_retry_after_seconds(message: str | None) -> int | None:
        """Extract an explicit Retry-After duration in seconds from an error string."""
        if not message:
            return None
        match = re.search(r"retry[-_ ]after\D{0,3}(\d+)", str(message), re.I)
        if not match:
            return None
        return int(match.group(1))

    @staticmethod
    def _active_cooldown_until(row: SyncState | None, now: datetime) -> datetime | None:
        """Return the latest active cooldown timestamp recorded on *row*, if any."""
        if row is None or not isinstance(row.details, dict):
            return None
        latest: datetime | None = None
        for key in ("quota_blocked_until", "retry_after_until"):
            raw = row.details.get(key)
            if not isinstance(raw, str) or not raw:
                continue
            try:
                parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except ValueError:
                continue
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            if parsed > now and (latest is None or parsed > latest):
                latest = parsed
        return latest

    @staticmethod
    def _finish_state(
        row: SyncState,
        status: str,
        items_total: int | None = None,
        cursor: str | None = None,
        details: dict[str, Any] | None = None,
        error: str | None = None,
        root_cause: str | None = None,
    ) -> None:
        """Record the outcome of a source run.

        A failed run stores a *diagnosis*, not the raw exception: the string is
        classified into a root cause (:func:`classify_failure`) and both the
        sentence (``last_error``) and the code (``details.root_cause``) are
        written, so the health surfaces and the sync-now JSON can print the same
        reason.  A caller that already knows the cause (the broker's) passes
        *root_cause* and keeps its own sentence verbatim.
        """
        now = datetime.now(UTC)
        row.last_run_at = now
        row.last_status = status
        if error is not None and status in ("error", "quota_exceeded"):
            diagnosis = classify_failure(error)
            if root_cause is not None:
                diagnosis = TokenDiagnosis(root_cause, error)
            merged = dict(details if details is not None else (row.details or {}))
            merged["reason"] = diagnosis.reason
            merged["root_cause"] = diagnosis.root_cause
            retry_s = SpotifyIngestService._extract_retry_after_seconds(error)
            if diagnosis.root_cause == ROOT_CAUSE_QUOTA_EXCEEDED:
                cooldown_s = max(retry_s if retry_s is not None else 3600, 60)
                block_until = now + timedelta(seconds=cooldown_s)
                merged["quota_blocked_until"] = block_until.isoformat()
                merged["retry_after_until"] = block_until.isoformat()
            elif diagnosis.root_cause == ROOT_CAUSE_RATE_LIMITED:
                cooldown_s = max(retry_s if retry_s is not None else 3600, 60)
                retry_until = now + timedelta(seconds=cooldown_s)
                merged["retry_after_until"] = retry_until.isoformat()
                merged.pop("quota_blocked_until", None)
            else:
                merged.pop("quota_blocked_until", None)
                merged.pop("retry_after_until", None)
            row.last_error = diagnosis.reason
            row.details = merged
        else:
            row.last_error = error
            if details is not None:
                cleaned = dict(details)
                if status == "success":
                    cleaned.pop("quota_blocked_until", None)
                    cleaned.pop("retry_after_until", None)
                    cleaned.pop("root_cause", None)
                row.details = cleaned
            elif isinstance(row.details, dict):
                row.details.pop("quota_blocked_until", None)
                row.details.pop("retry_after_until", None)
                row.details.pop("root_cause", None)
        if items_total is not None:
            row.items_total = items_total
        if cursor is not None:
            row.cursor = cursor

    @staticmethod
    def _persist_quota_block(row: Any, block_until: datetime, reason: str) -> None:
        """Store a QUOTA_EXCEEDED pause in ``sync_state`` so restarts honour it.

        The in-memory breaker dies with the process; a restart in the middle of
        a long Retry-After window used to trigger an immediate ingest retry and
        extend the ban. A dedicated ``spotify_quota`` row is shared by all
        sources and checked by :meth:`due_sources` / :meth:`run_due`.
        """
        try:
            session = object_session(row)
            if session is None:
                return
            quota_row = session.get(SyncState, QUOTA_STATE_SOURCE)
            if quota_row is None:
                quota_row = SyncState(
                    source=QUOTA_STATE_SOURCE, items_total=0, details={}
                )
                session.add(quota_row)
            quota_row.last_run_at = datetime.now(UTC)
            quota_row.last_status = "blocked"
            quota_row.last_error = reason
            quota_row.details = {
                "quota_blocked_until": block_until.isoformat(),
                "reason": reason,
            }
        except Exception:  # noqa: BLE001 — bookkeeping must not mask the error
            logger.warning("Could not persist Spotify quota block", exc_info=True)

    @staticmethod
    def _quota_blocked_until(db: Session | None, now: datetime) -> datetime | None:
        """Return the active persisted quota-block deadline, or ``None``."""
        if db is None:
            return None
        try:
            row = db.get(SyncState, QUOTA_STATE_SOURCE)
        except Exception:  # noqa: BLE001 — a stub/read-only session has no block
            return None
        if row is None:
            return None
        details = getattr(row, "details", None)
        if not isinstance(details, dict):
            return None
        raw = details.get("quota_blocked_until")
        if not isinstance(raw, str) or not raw:
            return None
        try:
            until = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
        if until.tzinfo is None:
            until = until.replace(tzinfo=UTC)
        return until if until > now else None

    @staticmethod
    def _learning_run(
        db: Session,
        kind: str,
        status: str,
        processed: int,
        created: int,
        details: dict[str, Any],
    ) -> None:
        """Write one audit row for the job."""
        db.add(
            LearningRun(
                kind=kind,
                status=status,
                started_at=datetime.now(UTC),
                finished_at=datetime.now(UTC),
                items_processed=processed,
                items_created=created,
                details=details,
            )
        )

    @staticmethod
    def _known_artist_id(db: Session, uri: str, name: str | None = None) -> int | None:
        """Resolve an artist by Spotify URI, creating the row when unknown."""
        artist_id = db.execute(
            select(Artist.id).where(Artist.spotify_uri == uri)
        ).scalar_one_or_none()
        if artist_id is not None:
            return int(artist_id)
        artist = Artist(spotify_uri=uri, name=name or "Unknown Artist")
        db.add(artist)
        db.flush()
        return int(artist.id)

    @staticmethod
    def _known_album_id(db: Session, uri: str, name: str | None = None) -> int | None:
        """Resolve an album by Spotify URI, creating the row when unknown."""
        album_id = db.execute(
            select(Album.id).where(Album.spotify_uri == uri)
        ).scalar_one_or_none()
        if album_id is not None:
            return int(album_id)
        album = Album(spotify_uri=uri, name=name or "Unknown Album")
        db.add(album)
        db.flush()
        return int(album.id)

    @classmethod
    def _resolve_track(cls, db: Session, track_data: dict[str, Any]) -> int | None:
        """Return the local ``tracks.id`` for a Spotify track payload.

        Resolves artist and album too, so tracks discovered through the API carry
        the relationships the analytics queries join on.
        """
        uri = track_data.get("uri")
        if not uri:
            return None
        existing = db.execute(
            select(Track.id).where(Track.spotify_uri == uri)
        ).scalar_one_or_none()
        if existing:
            return int(existing)

        artist_id = None
        artists = track_data.get("artists") or []
        if artists and artists[0].get("uri"):
            artist_id = cls._known_artist_id(
                db, artists[0]["uri"], artists[0].get("name")
            )

        album_id = None
        album_data = track_data.get("album") or {}
        if album_data.get("uri"):
            album_id = cls._known_album_id(
                db, album_data["uri"], album_data.get("name")
            )

        track = Track(
            spotify_uri=uri,
            name=track_data.get("name", "Unknown Track"),
            artist_id=artist_id,
            album_id=album_id,
            duration_ms=track_data.get("duration_ms"),
        )
        db.add(track)
        db.flush()
        return int(track.id)

    @staticmethod
    def _spotify_id_from_uri(uri: str | None) -> str | None:
        """Return a real Spotify artist ID from a URI, or None when synthetic.

        Imported history identifies artists with ``local:artist:<hash>`` URIs that
        no Spotify endpoint accepts, so those are resolved by name instead.
        """
        if not uri:
            return None
        if uri.startswith("spotify:artist:"):
            return uri.split(":")[-1]
        if uri.isalnum() and len(uri) == 22:
            return uri
        if "/artist/" in uri:
            return uri.rsplit("/artist/", 1)[-1].split("?")[0]
        return None

    @classmethod
    def resolve_artist_id(
        cls, client: httpx.Client, token: str, artist: Artist
    ) -> str | None:
        """Return the real Spotify ID for *artist*, searching by name if needed.

        The resolved ID is cached on the row, so an artist is searched at most
        once no matter how often the genre sync runs.
        """
        if artist.spotify_id:
            return artist.spotify_id

        direct = cls._spotify_id_from_uri(artist.spotify_uri)
        if direct:
            artist.spotify_id = direct
            return direct

        name = (artist.name or "").strip()
        if not name:
            return None
        try:
            payload = cls._get(
                client,
                f"{SPOTIFY_API}/search",
                token,
                {"q": f'artist:"{name}"', "type": "artist", "limit": 1},
            )
        except Exception as exc:  # noqa: BLE001 — unresolved artists retry later
            logger.warning("Artist search failed for %r: %s", name, exc)
            return None
        items = ((payload.get("artists") or {}).get("items")) or []
        if not items:
            return None
        artist.spotify_id = items[0].get("id")
        return artist.spotify_id

    @staticmethod
    def _parse_ts(value: Any) -> datetime | None:
        """Parse a Spotify ISO-8601 timestamp, returning None on bad input."""
        if not isinstance(value, str) or not value:
            return None
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None

    # ── Sources ─────────────────────────────────────────────────────────────

    @classmethod
    def sync_liked_songs(cls, db: Session, limit: int = 0) -> dict[str, Any]:
        """Import Liked Songs into ``saved_tracks`` and record save signals.

        Args:
            db: Sync session.
            limit: Maximum tracks to read (0 = all, capped at 5,000).

        Returns:
            Summary dict with fetched/inserted/skipped counts.
        """
        if is_quota_blocked() > 0:
            return {
                "status": "quota_exceeded",
                "reason": "quota_exceeded",
                "error": "Spotify Development Mode quota is exhausted; skipping liked-songs sync.",
                "fetched": 0,
                "inserted": 0,
            }
        token = cls.token(db)
        if not token:
            return cls._no_token(db, "liked_songs")

        max_items = min(limit, MAX_LIKED_ITEMS) if limit else MAX_LIKED_ITEMS
        existing_total = db.execute(select(func.count(SavedTrack.id))).scalar() or 0
        incremental = existing_total > 0 and limit == 0

        fetched: list[dict[str, Any]] = []
        inserted = 0
        skipped = 0
        recent_saves: list[dict[str, str]] = []
        position = 0

        try:
            with httpx.Client(timeout=20.0) as client:
                next_url: str | None = f"{SPOTIFY_API}/me/tracks"
                next_params: dict[str, Any] | None = {"limit": 50}
                while next_url and len(fetched) < max_items:
                    payload = cls._get(client, next_url, token, next_params)
                    page_items = payload.get("items") or []
                    if not page_items:
                        break
                    page_inserted = 0
                    for item in page_items:
                        if len(fetched) >= max_items:
                            break
                        fetched.append(item)
                        track_data = item.get("track") or item
                        track_id = cls._resolve_track(db, track_data)
                        if track_id is None:
                            skipped += 1
                            position += 1
                            continue
                        exists = db.execute(
                            select(SavedTrack.id).where(SavedTrack.track_id == track_id)
                        ).scalar_one_or_none()
                        if exists:
                            skipped += 1
                            position += 1
                            continue
                        artist_id = db.execute(
                            select(Track.artist_id).where(Track.id == track_id)
                        ).scalar_one_or_none()
                        added_ts = cls._parse_ts(item.get("added_at"))
                        db.add(
                            SavedTrack(
                                track_id=track_id,
                                added_at=added_ts,
                                position=position,
                            )
                        )
                        db.add(
                            AppFeedback(
                                signal="save",
                                track_id=track_id,
                                artist_id=artist_id,
                                weight=1.5,
                                source="spotify_sync",
                                context={"source": "liked_songs"},
                            )
                        )
                        if len(recent_saves) < 10 and isinstance(track_data, dict):
                            t_name = str(track_data.get("name") or "").strip()
                            t_artists = ", ".join(
                                str(a.get("name") or "").strip()
                                for a in (track_data.get("artists") or [])
                                if isinstance(a, dict) and a.get("name")
                            )
                            if t_name:
                                recent_saves.append(
                                    {
                                        "name": t_name,
                                        "artist": t_artists,
                                        "added_at": added_ts.isoformat()
                                        if added_ts
                                        else "",
                                    }
                                )
                        inserted += 1
                        page_inserted += 1
                        position += 1

                    # Spotify /me/tracks is ordered newest-first (added_at DESC).
                    # On incremental syncs, stop as soon as a full page has zero
                    # new saves instead of crawling all 5,000 tracks every 30 min.
                    if incremental and page_inserted == 0:
                        break
                    next_url = payload.get("next")
                    next_params = None
                    if next_url and len(fetched) < max_items:
                        time.sleep(PAGE_SLEEP_SECONDS)
        except Exception as exc:  # noqa: BLE001 — reported, not raised
            status = (
                "quota_exceeded" if isinstance(exc, SpotifyQuotaExceeded) else "error"
            )
            state = cls._state(db, "liked_songs")
            cls._finish_state(state, status, error=str(exc)[:500])
            cls._learning_run(
                db,
                "ingest.liked",
                status,
                len(fetched),
                inserted,
                {"error": str(exc)[:500]},
            )
            db.commit()
            return {"status": status, "error": str(exc)[:500]}

        state = cls._state(db, "liked_songs")
        cls._finish_state(
            state,
            "success",
            items_total=db.execute(select(func.count(SavedTrack.id))).scalar() or 0,
            details={
                "last_fetched": len(fetched),
                "inserted": inserted,
                "skipped": skipped,
                "incremental": incremental,
            },
        )
        cls._learning_run(
            db,
            "ingest.liked",
            "success",
            len(fetched),
            inserted,
            {"skipped": skipped, "incremental": incremental},
        )
        db.commit()
        if inserted:
            # I-10: saved_tracks/app_feedback changed, so the aggregates that
            # read them are wrong now.  Guarded: an idle re-sync polls this
            # method every few hours and must not clear a warm cache (A-13).
            invalidate_on_write("ingest.liked_songs")
        return {
            "status": "success",
            "fetched": len(fetched),
            "inserted": inserted,
            "skipped": skipped,
            "incremental": incremental,
            "recent_saves": recent_saves,
        }

    @classmethod
    def sync_playlists(cls, db: Session, limit: int = 0) -> dict[str, Any]:
        """Sync the account's playlists and their memberships (snapshot-delta aware)."""
        if is_quota_blocked() > 0:
            return {
                "status": "quota_exceeded",
                "reason": "quota_exceeded",
                "error": "Spotify Development Mode quota is exhausted; skipping playlist sync.",
                "playlists": 0,
                "memberships": 0,
            }
        token = cls.token(db)
        if not token:
            return cls._no_token(db, "playlists")

        state = cls._state(db, "playlists")
        prev_details = state.details if isinstance(state.details, dict) else {}
        stored_snapshots: dict[str, str] = dict(
            prev_details.get("playlist_snapshots") or {}
        )
        updated_snapshots: dict[str, str] = dict(stored_snapshots)

        playlist_count = 0
        membership_count = 0
        skipped_unchanged = 0
        quota_aborted = False
        budget_exhausted = False
        track_pages_fetched = 0
        try:
            with httpx.Client(timeout=20.0) as client:
                playlists = cls._paged(
                    client,
                    f"{SPOTIFY_API}/me/playlists",
                    token,
                    {"limit": 50},
                    max_items=limit,
                )
                for playlist in playlists:
                    if track_pages_fetched >= PLAYLIST_TRACK_PAGE_BUDGET:
                        budget_exhausted = True
                        break
                    if limit and playlist_count >= limit:
                        break
                    spotify_id = playlist.get("uri") or playlist.get("id")
                    if not spotify_id:
                        continue
                    row = db.execute(
                        select(UserPlaylist).where(
                            UserPlaylist.spotify_id == spotify_id
                        )
                    ).scalar_one_or_none()
                    if row is None:
                        row = UserPlaylist(
                            spotify_id=spotify_id,
                            name=playlist.get("name") or "Untitled",
                        )
                        db.add(row)
                        db.flush()
                    row.name = playlist.get("name") or row.name
                    row.description = playlist.get("description") or row.description
                    remote_total = int((playlist.get("tracks") or {}).get("total") or 0)
                    row.track_count = remote_total or row.track_count
                    playlist_count += 1

                    playlist_id = playlist.get("id")
                    if not playlist_id:
                        continue
                    remote_snapshot = str(playlist.get("snapshot_id") or "")
                    # Delta skip BEFORE touching playlist_tracks: an unchanged
                    # snapshot or empty playlist costs zero DB membership reads
                    # and zero /playlists/{id}/tracks requests.
                    if (
                        remote_snapshot
                        and stored_snapshots.get(playlist_id) == remote_snapshot
                    ):
                        skipped_unchanged += 1
                        continue
                    if remote_total == 0:
                        if remote_snapshot:
                            updated_snapshots[playlist_id] = remote_snapshot
                        skipped_unchanged += 1
                        continue
                    existing_positions = set(
                        db.execute(
                            select(PlaylistTrack.position).where(
                                PlaylistTrack.playlist_id == row.id
                            )
                        ).scalars()
                    )
                    if len(existing_positions) >= remote_total:
                        if remote_snapshot:
                            updated_snapshots[playlist_id] = remote_snapshot
                        skipped_unchanged += 1
                        continue

                    try:
                        offset = 0
                        while True:
                            track_pages_fetched += 1
                            page = cls._get(
                                client,
                                f"{SPOTIFY_API}/playlists/{playlist_id}/items",
                                token,
                                {"limit": 100, "offset": offset},
                            )
                            items = page.get("items") or []
                            for offset_item, item in enumerate(items):
                                position = offset + offset_item
                                if position in existing_positions:
                                    continue
                                track_data = item.get("item") or item.get("track") or {}
                                if not track_data.get("uri"):
                                    continue
                                track_id = cls._resolve_track(db, track_data)
                                if track_id is None:
                                    continue
                                db.add(
                                    PlaylistTrack(
                                        playlist_id=row.id,
                                        track_id=track_id,
                                        position=position,
                                        added_at=cls._parse_ts(item.get("added_at")),
                                        added_by=(item.get("added_by") or {}).get("id"),
                                    )
                                )
                                membership_count += 1
                            if not page.get("next") or not items:
                                break
                            offset += len(items)
                            time.sleep(PAGE_SLEEP_SECONDS)
                        if remote_snapshot:
                            updated_snapshots[playlist_id] = remote_snapshot
                    except Exception as pl_exc:  # noqa: BLE001
                        err_text = str(pl_exc)
                        logger.warning(
                            "Failed to fetch tracks for playlist %s (%s): %s",
                            playlist_id,
                            row.name,
                            pl_exc,
                        )
                        if "429" in err_text or "QUOTA_EXCEEDED" in err_text.upper():
                            logger.error(
                                "Aborting playlist track sync immediately on HTTP 429 to protect Spotify quota"
                            )
                            quota_aborted = True
                            break
                        continue
        except Exception as exc:  # noqa: BLE001 — reported, not raised
            status = (
                "quota_exceeded" if isinstance(exc, SpotifyQuotaExceeded) else "error"
            )
            state = cls._state(db, "playlists")
            # Preserve snapshots/memberships already fetched before a later page
            # failed (e.g. /me/playlists page 2 hit QUOTA_EXCEEDED). Without
            # this the next run re-fetches every playlist from scratch.
            cls._finish_state(
                state,
                status,
                error=str(exc)[:500],
                details={
                    "memberships_added": membership_count,
                    "skipped_unchanged": skipped_unchanged,
                    "quota_aborted": quota_aborted,
                    "budget_exhausted": budget_exhausted,
                    "track_pages_fetched": track_pages_fetched,
                    "playlist_snapshots": updated_snapshots,
                },
            )
            cls._learning_run(
                db,
                "ingest.playlists",
                status,
                playlist_count,
                membership_count,
                {
                    "error": str(exc)[:500],
                    "skipped_unchanged": skipped_unchanged,
                    "memberships_added": membership_count,
                    "track_pages_fetched": track_pages_fetched,
                },
            )
            db.commit()
            return {
                "status": status,
                "error": str(exc)[:500],
                "playlists": playlist_count,
            }

        state = cls._state(db, "playlists")
        partial = quota_aborted or budget_exhausted
        cls._finish_state(
            state,
            "partial" if partial else "success",
            items_total=playlist_count,
            details={
                "memberships_added": membership_count,
                "skipped_unchanged": skipped_unchanged,
                "quota_aborted": quota_aborted,
                "budget_exhausted": budget_exhausted,
                "track_pages_fetched": track_pages_fetched,
                "playlist_snapshots": updated_snapshots,
            },
        )
        cls._learning_run(
            db,
            "ingest.playlists",
            "partial" if partial else "success",
            playlist_count,
            membership_count,
            {
                "skipped_unchanged": skipped_unchanged,
                "quota_aborted": quota_aborted,
                "budget_exhausted": budget_exhausted,
                "track_pages_fetched": track_pages_fetched,
            },
        )
        db.commit()
        if membership_count:
            # I-10: playlists/memberships moved; anything counting library rows
            # is stale.  Guarded — an unchanged sync clears nothing.
            invalidate_on_write("ingest.playlists")
        return {
            "status": "partial" if partial else "success",
            "playlists": playlist_count,
            "memberships_added": membership_count,
            "skipped_unchanged": skipped_unchanged,
            "quota_aborted": quota_aborted,
            "budget_exhausted": budget_exhausted,
            "track_pages_fetched": track_pages_fetched,
        }

    @classmethod
    def sync_followed_artists(cls, db: Session) -> dict[str, Any]:
        """Sync followed artists into ``followed_artists``."""
        if is_quota_blocked() > 0:
            return {
                "status": "quota_exceeded",
                "reason": "quota_exceeded",
                "error": "Spotify Development Mode quota is exhausted; skipping followed-artists sync.",
                "fetched": 0,
                "added": 0,
            }
        token = cls.token(db)
        if not token:
            return cls._no_token(db, "followed_artists")

        try:
            with httpx.Client(timeout=20.0) as client:
                payload = cls._get(
                    client,
                    f"{SPOTIFY_API}/me/following",
                    token,
                    {"type": "artist", "limit": 50},
                )
                artists = ((payload.get("artists") or {}).get("items")) or []
        except Exception as exc:  # noqa: BLE001
            state = cls._state(db, "followed_artists")
            cls._finish_state(state, "error", error=str(exc)[:500])
            cls._learning_run(
                db, "ingest.followed", "error", 0, 0, {"error": str(exc)[:500]}
            )
            db.commit()
            return {"status": "error", "error": str(exc)[:500]}

        added = 0
        for item in artists:
            uri = item.get("uri")
            if not uri:
                continue
            artist_id = cls._known_artist_id(db, uri, item.get("name"))
            exists = db.execute(
                select(FollowedArtist.id).where(FollowedArtist.artist_id == artist_id)
            ).scalar_one_or_none()
            if exists:
                continue
            db.add(FollowedArtist(artist_id=artist_id))
            added += 1

        state = cls._state(db, "followed_artists")
        cls._finish_state(
            state,
            "success",
            items_total=db.execute(select(func.count(FollowedArtist.id))).scalar() or 0,
            details={"fetched": len(artists), "added": added},
        )
        cls._learning_run(db, "ingest.followed", "success", len(artists), added, {})
        db.commit()
        if added:
            # I-10: followed_artists changed.
            invalidate_on_write("ingest.followed_artists")
        return {"status": "success", "fetched": len(artists), "added": added}

    @classmethod
    def sync_top_items(
        cls, db: Session, time_range: str = "medium_term"
    ) -> dict[str, Any]:
        """Store Spotify's ranked top artists and tracks for *time_range*."""
        if is_quota_blocked() > 0:
            return {
                "status": "quota_exceeded",
                "reason": "quota_exceeded",
                "error": "Spotify Development Mode quota is exhausted; skipping top-items sync.",
                "artists": 0,
                "tracks": 0,
            }
        token = cls.token(db)
        if not token:
            return cls._no_token(db, "top_items")

        try:
            with httpx.Client(timeout=20.0) as client:
                artist_items = (
                    cls._get(
                        client,
                        f"{SPOTIFY_API}/me/top/artists",
                        token,
                        {"time_range": time_range, "limit": 50},
                    ).get("items")
                    or []
                )
                track_items = (
                    cls._get(
                        client,
                        f"{SPOTIFY_API}/me/top/tracks",
                        token,
                        {"time_range": time_range, "limit": 50},
                    ).get("items")
                    or []
                )
        except Exception as exc:  # noqa: BLE001
            state = cls._state(db, "top_items")
            cls._finish_state(state, "error", error=str(exc)[:500])
            cls._learning_run(
                db, "ingest.top", "error", 0, 0, {"error": str(exc)[:500]}
            )
            db.commit()
            return {"status": "error", "error": str(exc)[:500]}

        details = {
            "time_range": time_range,
            "artists": [
                {"rank": rank, "name": a.get("name"), "id": a.get("id")}
                for rank, a in enumerate(artist_items, start=1)
            ],
            "tracks": [
                {
                    "rank": rank,
                    "name": t.get("name"),
                    "artist": (t.get("artists") or [{}])[0].get("name"),
                    "id": t.get("id"),
                }
                for rank, t in enumerate(track_items, start=1)
            ],
            "fetched_at": datetime.now(UTC).isoformat(),
        }
        state = cls._state(db, "top_items")
        cls._finish_state(
            state,
            "success",
            items_total=len(artist_items) + len(track_items),
            details=details,
        )
        cls._learning_run(
            db,
            "ingest.top",
            "success",
            len(artist_items) + len(track_items),
            0,
            details,
        )
        db.commit()
        return {
            "status": "success",
            "artists": len(artist_items),
            "tracks": len(track_items),
        }

    @staticmethod
    def _play_counts_subquery(min_plays: int) -> Any:
        """Per-artist play counts, restricted to artists at or above *min_plays*.

        Counted from ``listening_history``: an artist heard ninety times off one
        imported album is a real listening target, while five unplayed rows in
        ``tracks`` are not.
        """
        return (
            select(
                Track.artist_id.label("artist_id"),
                func.count(ListeningHistory.id).label("plays"),
            )
            .join(ListeningHistory, ListeningHistory.track_id == Track.id)
            .where(Track.artist_id.is_not(None))
            .group_by(Track.artist_id)
            .having(func.count(ListeningHistory.id) >= min_plays)
            .subquery()
        )

    @classmethod
    def _genre_pending_statement(cls, min_plays: int, max_artists: int = 0) -> Any:
        """Artists still missing genres, most-played first.

        An artist the *second* genre source has already answered is skipped: an
        empty answer from Spotify is exactly what sent it to the second source,
        and asking Spotify again would overwrite the genres that source found
        with the same empty list (roadmap F-13).
        """
        from spotify_ai.db.models import ArtistGenreSource

        play_counts = cls._play_counts_subquery(min_plays)
        answered_elsewhere = select(ArtistGenreSource.artist_id).where(
            ArtistGenreSource.source != "spotify"
        )
        stmt = (
            select(Artist)
            .join(play_counts, play_counts.c.artist_id == Artist.id)
            .where(Artist.genre_synced_at.is_(None))
            .where(Artist.id.not_in(answered_elsewhere))
            .order_by(play_counts.c.plays.desc())
        )
        if max_artists:
            stmt = stmt.limit(max_artists)
        return stmt

    @classmethod
    def sync_artist_genres(
        cls,
        db: Session,
        batch_size: int = 50,
        max_artists: int = 0,
        min_plays: int = 5,
    ) -> dict[str, Any]:
        """Fetch Spotify genres and popularity for artists still missing them.

        Only artists with at least *min_plays* plays are considered — the long
        tail of one-play artists would cost thousands of searches for a genre
        distribution it barely changes.  Plays are counted from
        ``listening_history``, not from the size of the local library: an artist
        heard ninety times off a single imported album matters more than one
        with five unplayed rows in ``tracks``.  Artists are processed in play-volume
        order so the most-listened names get genres first.  Imported rows carry
        synthetic ``local:artist:<hash>`` URIs, so a real ID is resolved by name
        once and cached; artists that cannot be resolved are marked synced so no
        run ever loops over them again.
        """
        if is_quota_blocked() > 0:
            return {
                "status": "quota_exceeded",
                "reason": "quota_exceeded",
                "error": "Spotify Development Mode quota is exhausted; skipping artist-genres sync.",
                "artists_updated": 0,
            }
        token = cls.token(db)
        if not token:
            return cls._no_token(db, "artist_genres")

        play_counts = cls._play_counts_subquery(min_plays)
        stmt = cls._genre_pending_statement(min_plays, max_artists)
        pending = db.execute(stmt).scalars().all()
        if not pending:
            state = cls._state(db, "artist_genres")
            cls._finish_state(state, "success", details={"pending": 0})
            cls._learning_run(db, "ingest.genres", "success", 0, 0, {"pending": 0})
            db.commit()
            return {"status": "success", "artists_updated": 0, "pending": 0}

        updated = 0
        unresolved = 0
        try:
            with httpx.Client(timeout=20.0) as client:
                resolved: dict[str, Artist] = {}
                for artist in pending:
                    spotify_id = cls.resolve_artist_id(client, token, artist)
                    if not spotify_id:
                        artist.genre_synced_at = datetime.now(UTC)
                        unresolved += 1
                        continue
                    resolved[spotify_id] = artist

                ids = list(resolved)
                for start in range(0, len(ids), batch_size):
                    batch = ids[start : start + batch_size]
                    payload = cls._get(
                        client,
                        f"{SPOTIFY_API}/artists",
                        token,
                        {"ids": ",".join(batch[:50])},
                    )
                    by_id = {
                        item.get("id"): item
                        for item in (payload.get("artists") or [])
                        if item
                    }
                    for spotify_id in batch:
                        artist = resolved[spotify_id]
                        item = by_id.get(spotify_id)
                        artist.genre_synced_at = datetime.now(UTC)
                        if not item:
                            unresolved += 1
                            continue
                        artist.genres = list(item.get("genres") or [])
                        artist.popularity = item.get("popularity")
                        if item.get("name"):
                            artist.name = item["name"]
                        updated += 1
                    time.sleep(PAGE_SLEEP_SECONDS)
        except Exception as exc:  # noqa: BLE001 — partial progress is kept
            status = (
                "quota_exceeded" if isinstance(exc, SpotifyQuotaExceeded) else "error"
            )
            db.commit()
            state = cls._state(db, "artist_genres")
            cls._finish_state(
                state, status, error=str(exc)[:500], details={"updated": updated}
            )
            cls._learning_run(
                db,
                "ingest.genres",
                status,
                len(pending),
                updated,
                {"error": str(exc)[:500]},
            )
            db.commit()
            if updated:
                # I-10: genres written before the failure are still new genres.
                invalidate_on_write("ingest.artist_genres")
            return {
                "status": status,
                "error": str(exc)[:500],
                "artists_updated": updated,
            }

        remaining = (
            db.execute(
                select(func.count(Artist.id))
                .join(play_counts, play_counts.c.artist_id == Artist.id)
                .where(Artist.genre_synced_at.is_(None))
            ).scalar()
            or 0
        )
        state = cls._state(db, "artist_genres")
        cls._finish_state(
            state,
            "success",
            items_total=updated,
            details={"pending": int(remaining), "unresolved": unresolved},
        )
        cls._learning_run(
            db,
            "ingest.genres",
            "success",
            len(pending),
            updated,
            {"pending": int(remaining), "unresolved": unresolved},
        )
        db.commit()
        if updated:
            # I-10: artists.genres is exactly what genre_distribution selects.
            invalidate_on_write("ingest.artist_genres")
        return {
            "status": "success",
            "artists_updated": updated,
            "unresolved": unresolved,
            "pending": int(remaining),
        }

    @classmethod
    def sync_recently_played(cls, db: Session, limit: int = 50) -> dict[str, Any]:
        """Delegate to the play-history sync and record its outcome."""
        if is_quota_blocked() > 0:
            return {
                "status": "quota_exceeded",
                "reason": "quota_exceeded",
                "error": "Spotify Development Mode quota is exhausted; skipping recently-played sync.",
                "fetched": 0,
                "inserted": 0,
            }
        token = cls.token(db)
        if not token:
            return cls._no_token(db, "recently_played")

        result = SpotifySyncService.sync_recently_played(db, limit=limit)
        summary = {
            "status": result.status,
            "fetched": result.fetched_count,
            "inserted": result.inserted_count,
            "duplicates": result.duplicate_count,
            "errors": result.errors[:3],
        }
        state = cls._state(db, "recently_played")
        cls._finish_state(state, result.status, items_total=None, details=summary)
        cls._learning_run(
            db,
            "ingest.recent",
            result.status,
            result.fetched_count,
            result.inserted_count,
            summary,
        )
        db.commit()
        if result.inserted_count:
            # I-10: this is the writer that feeds every listening aggregate, and
            # the data anchor itself.  A poll that found no new plays inserted
            # nothing and leaves the cache warm (A-13).
            invalidate_on_write("ingest.recently_played")
        return summary

    @classmethod
    def sync_new_releases(cls, db: Session) -> dict[str, Any]:
        """E-6 · store each followed artist's newest albums and singles.

        The fetching and the parsing live in :mod:`spotify_ai.services.releases`
        — one ``/artists/{id}/albums`` call per followed artist (85 today), with
        the per-artist failures collected rather than raised — because the surface
        that renders the result and the run that fills it have to agree on the
        record's keys.  This method is the rail's half: it hands the module the
        rail's own ``_get`` (so rate limiting and error handling are one
        implementation), then records the outcome in ``sync_state`` under the
        category's own ``SOURCE``, which is the row the stale-ingest banner reads.

        No backfill lives here.  The run asks only for each artist's newest page
        and stores at most ``MAX_STORED_RELEASES`` records; it deliberately does
        **not** walk the 44,581 albums this catalogue already holds to fill in
        release dates — that is the "N API calls" the roadmap forbids, and it is
        why ``db.queries.ALBUM_RELEASE_DATE_AVAILABLE`` is an explicit flag rather
        than a silent COALESCE.
        """
        if is_quota_blocked() > 0:
            return {
                "status": "quota_exceeded",
                "reason": "quota_exceeded",
                "error": "Spotify Development Mode quota is exhausted; skipping releases sync.",
                "stored": 0,
            }
        now = datetime.now(UTC)
        existing_state = db.get(SyncState, releases_service.SOURCE)
        cooldown_until = cls._active_cooldown_until(existing_state, now)
        if cooldown_until is not None:
            return {
                "status": "rate_limited",
                "reason": "rate_limited",
                "retry_after_until": cooldown_until.isoformat(),
                "error": (
                    f"Spotify releases sync is cooling down until "
                    f"{cooldown_until.isoformat()}; skipping run."
                ),
                "stored": 0,
            }
        token = cls.token(db)
        if not token:
            return cls._no_token(db, "new_releases")

        try:
            with httpx.Client(timeout=20.0) as client:

                def fetch(url: str, params: dict[str, Any]) -> dict[str, Any]:
                    return cls._get(client, url, token, params)

                summary = releases_service.sync(db, token, fetch)
        except Exception as exc:  # noqa: BLE001 — the rail records, never crashes
            status = (
                "quota_exceeded" if isinstance(exc, SpotifyQuotaExceeded) else "error"
            )
            state = cls._state(db, releases_service.SOURCE)
            cls._finish_state(state, status, error=str(exc)[:500])
            cls._learning_run(
                db, "ingest.releases", status, 0, 0, {"error": str(exc)[:500]}
            )
            db.commit()
            return {"status": status, "error": str(exc)[:500]}

        state = cls._state(db, releases_service.SOURCE)
        errors_list = summary.get("errors") or []
        error_text: str | None = None
        if summary["status"] == "error" and errors_list:
            parts = [
                f"{e.get('artist', '')}: {e.get('error', '')}".strip(": ")
                for e in errors_list
                if isinstance(e, dict) and e.get("error")
            ]
            error_text = "; ".join(parts)[:500] if parts else None
        status = summary["status"]
        if error_text and "quota_exceeded" in error_text.lower():
            status = "quota_exceeded"
        details_payload = dict(summary["details"])
        retry_after_s = summary.get("retry_after_seconds")
        if isinstance(retry_after_s, int) and retry_after_s > 0:
            retry_until = datetime.now(UTC) + timedelta(seconds=max(retry_after_s, 60))
            details_payload["retry_after_until"] = retry_until.isoformat()
        cls._finish_state(
            state,
            status,
            items_total=summary["stored"],
            details=details_payload,
            error=error_text,
        )
        cls._learning_run(
            db,
            "ingest.releases",
            status,
            summary["fetched"],
            summary["stored"],
            {"artists": summary["artists"], "errors": errors_list},
        )
        db.commit()
        return summary

    # ── Orchestration ───────────────────────────────────────────────────────

    @classmethod
    def due_sources(cls, db: Session, now: datetime | None = None) -> list[str]:
        """Return the sources whose interval has elapsed.

        While the global Development-Mode QUOTA_EXCEEDED breaker is open no
        source is due: the next tick must not touch Spotify at all.
        """
        if is_quota_blocked() > 0:
            return []
        now = now or datetime.now(UTC)
        due: list[str] = []
        for source, interval in SOURCE_INTERVALS.items():
            row = db.get(SyncState, source)
            if cls._active_cooldown_until(row, now) is not None:
                continue
            if row is None or row.last_run_at is None:
                due.append(source)
                continue
            last = row.last_run_at
            if last.tzinfo is None:
                last = last.replace(tzinfo=UTC)
            details = row.details if isinstance(row.details, dict) else {}
            if row.last_status == "success":
                effective_interval = max(0, interval - 120)
            elif details.get("root_cause") in (
                ROOT_CAUSE_RATE_LIMITED,
                ROOT_CAUSE_QUOTA_EXCEEDED,
            ):
                # A 429 failure must NOT be retried in a 5-minute loop: that
                # keeps the rolling window / quota saturated. Wait at least an
                # hour (or the source's own interval if longer).
                effective_interval = max(interval, 3600)
            else:
                effective_interval = 300
            if (now - last).total_seconds() >= effective_interval:
                due.append(source)
        return due

    @classmethod
    def source_handlers(cls, db: Session) -> dict[str, Any]:
        """Every category's run, keyed by the ``sync_state`` source it writes.

        One mapping, read by ``run_due`` and by the test that pins the two tables
        together: a source added to :data:`SOURCE_INTERVALS` without a handler
        here would be "due" on every tick and fail inside the loop, which is a
        silent stall of exactly the kind the ingest-health surface exists to
        catch.  E-6's release category is the seventh entry, and the pin covers it
        like the six before it.
        """
        return {
            "recently_played": lambda: cls.sync_recently_played(db),
            "liked_songs": lambda: cls.sync_liked_songs(db),
            "playlists": lambda: cls.sync_playlists(db),
            "followed_artists": lambda: cls.sync_followed_artists(db),
            "top_items": lambda: cls.sync_top_items(db),
            "artist_genres": lambda: cls.sync_artist_genres(db),
            releases_service.SOURCE: lambda: cls.sync_new_releases(db),
        }

    @classmethod
    def run_due(
        cls, db: Session, now: datetime | None = None, force: bool = False
    ) -> dict[str, Any]:
        """Run every source that is due, then refresh materialized views once.

        Args:
            db: Sync session.
            now: Override for "now" (tests).
            force: Run every category regardless of its interval.  The manual
                route sets this: a person pressing *Sync now* asked for all of
                them, and a per-category report that says "skipped" for seven
                categories reports nothing about the credential it was pressed
                to diagnose.

        Returns:
            ``{"ran": [...], "skipped": [...], "results": {...}}``.
        """
        now = now or datetime.now(UTC)
        due = list(SOURCE_INTERVALS) if force else cls.due_sources(db, now=now)
        for source in list(due):
            row = db.get(SyncState, source)
            details = (
                row.details if row is not None and isinstance(row.details, dict) else {}
            )
            qbu = details.get("quota_blocked_until")
            if isinstance(qbu, str) and qbu:
                try:
                    quntil = datetime.fromisoformat(qbu.replace("Z", "+00:00"))
                    if quntil.tzinfo is None:
                        quntil = quntil.replace(tzinfo=UTC)
                    if quntil > now:
                        due.remove(source)
                except ValueError:
                    pass
        skipped = [source for source in SOURCE_INTERVALS if source not in due]

        handlers = cls.source_handlers(db)

        results: dict[str, Any] = {}
        touched_plays = False
        for source in due:
            try:
                results[source] = handlers[source]()
            except Exception as exc:  # noqa: BLE001 — one source must not stop the rest
                logger.exception("Ingest source %s failed", source)
                results[source] = {"status": "error", "error": str(exc)[:500]}
            if source == "recently_played" and results[source].get("inserted"):
                touched_plays = True

        if touched_plays:
            try:
                from spotify_ai.db.matviews import refresh_matviews
                from spotify_ai.db.session import sync_engine

                with sync_engine.begin() as conn:
                    refresh_matviews(conn)
                results["_matviews_refreshed"] = True
            except Exception as exc:  # noqa: BLE001 — the ingest itself succeeded
                logger.warning("Materialized view refresh failed: %s", exc)
                results["_matviews_refreshed"] = False

        return {"ran": due, "skipped": skipped, "results": results}


#: Successful run statuses, as the sync-now report spells them.
SUCCESS_RUN_STATUSES: frozenset[str] = frozenset({"success", "partial"})

_credential_cache: dict[str, Any] = {"at": 0.0, "valid": False, "diagnosis": None}


def credential_diagnosis(settings: Any = None) -> TokenDiagnosis | None:
    # Why no local Spotify token is usable right now, or None when one is.
    now = time.monotonic()
    if (
        _credential_cache["valid"]
        and now - float(_credential_cache["at"])
        < SpotifyIngestService.CREDENTIAL_DIAGNOSIS_TTL_SECONDS
    ):
        return _credential_cache["diagnosis"]

    from spotify_ai.db.session import sync_session_factory

    try:
        with sync_session_factory() as db:
            token, diagnosis = SpotifyIngestService.token_status(db)
        diagnosis = None if token else diagnosis
    except Exception as exc:  # noqa: BLE001
        diagnosis = TokenDiagnosis(
            ROOT_CAUSE_SPOTIFY_ERROR, f"Local Spotify token check failed: {exc}"
        )
    _credential_cache.update({"at": now, "valid": True, "diagnosis": diagnosis})
    return diagnosis


def run_report(outcome: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Turn ``run_due``'s result into the per-category rows Sync now reports.

    Each row is ``{category, ok, reason, status}``: ``ok`` is true only for a
    run that stored rows (``success``/``partial``), and ``reason`` is the same
    diagnosis that was written to ``sync_state`` — one truth, two readers.
    """
    results = (outcome or {}).get("results") or {}
    report: list[dict[str, Any]] = []
    for source in SOURCE_INTERVALS:
        if source not in results:
            continue
        result = results[source] or {}
        status = str(result.get("status") or "error")
        ok = status in SUCCESS_RUN_STATUSES
        reason = None
        if not ok:
            reason = (
                result.get("reason")
                or result.get("error")
                or "The run failed without recording a reason."
            )
        report.append(
            {"category": source, "ok": ok, "reason": reason, "status": status}
        )
    return report


#: The next step a human should take, per root cause.  Read by the banner's
#: "Read more" disclosure and the per-category table row.
REMEDIATION_BY_ROOT_CAUSE: dict[str, str] = {
    ROOT_CAUSE_BROKER_HTTP_402: (
        "Restore the Appwrite project's quota (the broker is in read-only mode), "
        "or point SPOTIFY_BROKER_URL at a broker that can answer — then press Sync now."
    ),
    ROOT_CAUSE_BROKER_UNCONFIGURED: (
        "Set APPWRITE_ENDPOINT, APPWRITE_PROJECT_ID, APPWRITE_API_KEY and "
        "SPOTIFY_BROKER_URL in .env, or connect Spotify through the local OAuth flow."
    ),
    ROOT_CAUSE_BROKER_UNREACHABLE: (
        "Check the network path to the broker endpoint (DNS, firewall, VPN), then retry."
    ),
    ROOT_CAUSE_BROKER_HTTP_ERROR: (
        "Read the broker status in the error above; the broker is reachable but "
        "refused the read."
    ),
    ROOT_CAUSE_BROKER_NO_TOKEN: "Re-run the broker login so it stores an access_token.",
    ROOT_CAUSE_NO_TOKEN_ROW: "Connect Spotify so spotify_tokens holds a token.",
    ROOT_CAUSE_TOKEN_EXPIRED: (
        "Check SPOTIFY_CLIENT_ID/SPOTIFY_CLIENT_SECRET and reconnect Spotify if the "
        "refresh token was revoked."
    ),
    ROOT_CAUSE_SCOPE_MISSING: (
        "Reconnect Spotify and grant the scopes listed on Settings → Spotify."
    ),
    ROOT_CAUSE_RATE_LIMITED: "No action — the next interval retries after the backoff.",
    ROOT_CAUSE_QUOTA_EXCEEDED: (
        "Wait for the quota Retry-After window to reset — background sync is paused "
        "automatically and retrying early extends the pause."
    ),
    ROOT_CAUSE_TOKEN_REJECTED: "Reconnect Spotify to replace the rejected token.",
}


def remediation_for(root_cause: str | None) -> str:
    """The next step for *root_cause*, or a generic one when it is unknown."""
    return REMEDIATION_BY_ROOT_CAUSE.get(
        root_cause or "",
        "Open Settings → Ingest health and press Sync now after fixing the cause above.",
    )
