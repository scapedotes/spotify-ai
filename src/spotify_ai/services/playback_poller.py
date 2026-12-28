"""Centralized adaptive Spotify playback poller and real-time scrobbler (Roadmap v5 P2).

Replaces uncoordinated per-tab browser polling with a single process-wide
playback snapshot + transition detector:

* **Adaptive cadence**: polls every ``20s`` while a track is actively playing,
  backs off to ``180s`` when paused or idle, and pauses cleanly whenever
  :mod:`spotify_ai.services.spotify_rate_limit` reports a quota/429 window.
* **Real-time play / skip / repeat detection**: tracks consecutive
  :class:`~spotify_ai.services.playback.PlaybackState` snapshots via
  :class:`PlaybackTransitionTracker` and emits :class:`ScrobbleEvent` records
  into ``listening_history`` (``data_source="live_poller"``) and
  ``app_feedback`` (via :class:`~spotify_ai.services.feedback_service.FeedbackService`).
"""

import asyncio
import contextlib
import logging
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from spotify_ai.ai.memory.write_back import default_write_back
from spotify_ai.db.models import ListeningHistory, Track
from spotify_ai.db.session import async_session_factory
from spotify_ai.services import spotify_rate_limit
from spotify_ai.services.feedback_service import FeedbackService
from spotify_ai.services.playback import ConnectPlaybackClient, PlaybackState
from spotify_ai.services.spotify_token_bridge import SpotifyTokenBridge

logger = logging.getLogger(__name__)

DEFAULT_ACTIVE_INTERVAL_SECONDS = 20.0
DEFAULT_IDLE_INTERVAL_SECONDS = 180.0
DEFAULT_QUOTA_BACKOFF_SECONDS = 60.0
MIN_PLAY_MS = 30_000
MIN_SKIP_MS = 2_000
REPEAT_RESTART_MAX_MS = 10_000
DEDUPE_WINDOW_SECONDS = 60


@dataclass(frozen=True)
class ScrobbleEvent:
    """A completed play, skip, or immediate repeat detected from live playback."""

    track_uri: str
    spotify_track_id: str | None
    track_name: str
    artist_name: str
    ms_played: int
    duration_ms: int
    signal: str  # "play" | "skip" | "repeat"
    skipped: bool
    reason_end: str  # "trackdone" | "fwdbtn"
    platform: str
    played_at: datetime


@dataclass
class _ActiveTrack:
    track_uri: str
    spotify_track_id: str | None
    track_name: str
    artist_name: str
    duration_ms: int
    last_progress_ms: int
    max_progress_ms: int
    is_playing: bool
    platform: str
    started_at: datetime
    last_seen_monotonic: float


def _spotify_id_from_uri(uri: str | None) -> str | None:
    if not uri:
        return None
    parts = uri.split(":")
    if len(parts) == 3 and parts[0] == "spotify" and parts[1] == "track" and parts[2]:
        return parts[2]
    return None


class PlaybackTransitionTracker:
    """Pure state machine turning consecutive ``PlaybackState`` reads into scrobble events."""

    def __init__(self) -> None:
        self._active: _ActiveTrack | None = None

    @property
    def active_uri(self) -> str | None:
        return self._active.track_uri if self._active else None

    def observe(
        self,
        state: PlaybackState,
        *,
        now: datetime | None = None,
        monotonic_now: float | None = None,
    ) -> list[ScrobbleEvent]:
        """Process one playback snapshot and return any detected scrobble events."""
        if not state.available:
            return []

        ts = now or datetime.now(UTC)
        mono = monotonic_now if monotonic_now is not None else time.monotonic()
        events: list[ScrobbleEvent] = []

        track = state.track
        curr_uri = track.uri if track and track.uri else None
        curr_progress = max(0, int(state.progress_ms or 0))
        curr_duration = max(0, int(track.duration_ms or 0)) if track else 0
        curr_platform = (
            state.device.kind if state.device and state.device.kind else "spotify"
        )

        prev = self._active
        if prev is not None and curr_uri != prev.track_uri:
            ev = self._finalize_previous(
                prev,
                ts,
                mono,
                next_track_progress_ms=curr_progress if curr_uri is not None else 0,
            )
            if ev is not None:
                events.append(ev)
            self._active = None
            prev = None

        if curr_uri is None or track is None:
            return events

        if prev is None:
            self._active = _ActiveTrack(
                track_uri=curr_uri,
                spotify_track_id=track.spotify_id or _spotify_id_from_uri(curr_uri),
                track_name=track.name or "",
                artist_name=track.artists or "",
                duration_ms=curr_duration,
                last_progress_ms=curr_progress,
                max_progress_ms=curr_progress,
                is_playing=bool(state.is_playing),
                platform=curr_platform,
                started_at=ts,
                last_seen_monotonic=mono,
            )
            return events

        # Same track URI — check for immediate repeat (restarted from near 0 after >=30s)
        if (
            prev.max_progress_ms >= MIN_PLAY_MS
            and curr_progress <= REPEAT_RESTART_MAX_MS
            and state.is_playing
        ):
            events.append(
                ScrobbleEvent(
                    track_uri=prev.track_uri,
                    spotify_track_id=prev.spotify_track_id,
                    track_name=prev.track_name,
                    artist_name=prev.artist_name,
                    ms_played=min(
                        prev.max_progress_ms,
                        prev.duration_ms or prev.max_progress_ms,
                    ),
                    duration_ms=prev.duration_ms,
                    signal="repeat",
                    skipped=False,
                    reason_end="trackdone",
                    platform=prev.platform,
                    played_at=ts,
                )
            )
            prev.max_progress_ms = curr_progress
            prev.started_at = ts

        prev.last_progress_ms = curr_progress
        if curr_progress > prev.max_progress_ms:
            prev.max_progress_ms = curr_progress
        if curr_duration > 0:
            prev.duration_ms = curr_duration
        prev.is_playing = bool(state.is_playing)
        prev.platform = curr_platform
        prev.last_seen_monotonic = mono
        return events

    def _finalize_previous(
        self,
        prev: _ActiveTrack,
        ts: datetime,
        mono: float,
        *,
        next_track_progress_ms: int = 0,
    ) -> ScrobbleEvent | None:
        elapsed_ms = (
            max(0, int((mono - prev.last_seen_monotonic) * 1000))
            if prev.is_playing
            else 0
        )
        # Subtract the time already spent playing the next track so a skip
        # during a 20s poll gap is not inflated into a completed play.
        remaining_gap_ms = max(0, elapsed_ms - max(0, next_track_progress_ms))
        estimated_ms = prev.max_progress_ms + min(remaining_gap_ms, 30_000)
        if prev.duration_ms > 0:
            ms_played = min(estimated_ms, prev.duration_ms)
        else:
            ms_played = estimated_ms

        reached_half = prev.duration_ms > 0 and ms_played >= (prev.duration_ms * 0.5)
        if ms_played >= MIN_PLAY_MS or reached_half:
            return ScrobbleEvent(
                track_uri=prev.track_uri,
                spotify_track_id=prev.spotify_track_id,
                track_name=prev.track_name,
                artist_name=prev.artist_name,
                ms_played=ms_played,
                duration_ms=prev.duration_ms,
                signal="play",
                skipped=False,
                reason_end="trackdone",
                platform=prev.platform,
                played_at=ts,
            )
        if prev.is_playing and ms_played >= MIN_SKIP_MS:
            return ScrobbleEvent(
                track_uri=prev.track_uri,
                spotify_track_id=prev.spotify_track_id,
                track_name=prev.track_name,
                artist_name=prev.artist_name,
                ms_played=ms_played,
                duration_ms=prev.duration_ms,
                signal="skip",
                skipped=True,
                reason_end="fwdbtn",
                platform=prev.platform,
                played_at=ts,
            )
        return None


async def persist_scrobble_event(db: AsyncSession, event: ScrobbleEvent) -> bool:
    """Persist a live scrobble event into ``listening_history`` and ``app_feedback``.

    Returns True when a new history/feedback record was written, False when
    deduplicated or when no matching track exists yet in ``tracks``.
    """
    track_id: int | None = None
    if event.track_uri:
        res = await db.execute(
            select(Track.id).where(Track.spotify_uri == event.track_uri).limit(1)
        )
        track_id = res.scalar_one_or_none()

    wrote_history = False
    if track_id is not None:
        cutoff = event.played_at - timedelta(seconds=DEDUPE_WINDOW_SECONDS)
        dup = await db.execute(
            select(ListeningHistory.id)
            .where(
                ListeningHistory.track_id == track_id,
                ListeningHistory.ts >= cutoff,
            )
            .limit(1)
        )
        if dup.scalar_one_or_none() is None:
            db.add(
                ListeningHistory(
                    ts=event.played_at,
                    platform=event.platform[:255],
                    ms_played=event.ms_played,
                    track_id=track_id,
                    reason_end=event.reason_end,
                    skipped=event.skipped,
                    data_source="live_poller",
                )
            )
            wrote_history = True

    feedback = FeedbackService()
    await feedback.record(
        db,
        signal=event.signal,
        track_id=track_id,
        track_uri=event.track_uri,
        source="live_poller",
        context={
            "track_name": event.track_name,
            "artist_name": event.artist_name,
            "ms_played": event.ms_played,
            "duration_ms": event.duration_ms,
            "skipped": event.skipped,
            "platform": event.platform,
        },
    )
    await db.commit()
    if event.signal in ("repeat", "skip") and event.track_name:
        try:
            wb = default_write_back()
            await wb.from_live_playback(
                event.signal,
                event.track_name,
                event.artist_name,
                ms_played=event.ms_played,
                platform=event.platform,
                at=event.played_at,
            )
        except Exception as exc:  # noqa: BLE001 - write-back never breaks scrobbling
            logger.debug("Live playback memory write-back skipped (%s).", exc)
    return wrote_history


class AdaptivePlaybackPoller:
    """Single process-wide adaptive Spotify playback poller and state cache."""

    def __init__(
        self,
        *,
        reader: Callable[[], Awaitable[PlaybackState | None]] | None = None,
        on_event: Callable[[ScrobbleEvent], Awaitable[Any]] | None = None,
        active_interval_s: float = DEFAULT_ACTIVE_INTERVAL_SECONDS,
        idle_interval_s: float = DEFAULT_IDLE_INTERVAL_SECONDS,
        quota_backoff_s: float = DEFAULT_QUOTA_BACKOFF_SECONDS,
    ) -> None:
        self._reader = reader
        self._on_event = on_event
        self._active_interval_s = max(5.0, active_interval_s)
        self._idle_interval_s = max(self._active_interval_s, idle_interval_s)
        self._quota_backoff_s = max(15.0, quota_backoff_s)
        self._tracker = PlaybackTransitionTracker()
        self._snapshot: PlaybackState | None = None
        self._snapshot_at: float = 0.0
        self._next_interval_s: float = self._idle_interval_s
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()

    @property
    def next_interval_s(self) -> float:
        return self._next_interval_s

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def get_snapshot(self, *, max_age_s: float = 25.0) -> PlaybackState | None:
        """Return the cached ``PlaybackState`` if fresh enough, else ``None``."""
        if self._snapshot is None:
            return None
        if (time.monotonic() - self._snapshot_at) > max_age_s:
            return None
        return self._snapshot

    def observe_state(self, state: PlaybackState) -> list[ScrobbleEvent]:
        """Update the shared snapshot from any live read and detect transitions."""
        now_mono = time.monotonic()
        self._snapshot = state
        self._snapshot_at = now_mono
        if not state.available:
            remaining = spotify_rate_limit.is_quota_blocked("read") or 0
            if remaining > 0 or "429" in str(state.error or ""):
                self._next_interval_s = max(float(remaining), self._quota_backoff_s)
            else:
                self._next_interval_s = self._idle_interval_s
            return []

        self._next_interval_s = (
            self._active_interval_s if state.is_playing else self._idle_interval_s
        )
        return self._tracker.observe(state, monotonic_now=now_mono)

    async def observe_and_dispatch(self, state: PlaybackState) -> list[ScrobbleEvent]:
        """Observe *state* and persist any emitted scrobble events via ``on_event``."""
        events = self.observe_state(state)
        if events and self._on_event is not None:
            for ev in events:
                try:
                    await self._on_event(ev)
                except Exception as exc:  # noqa: BLE001 - never crash caller/poller
                    logger.warning("Live scrobble persist failed (%s).", exc)
        return events

    async def poll_once(self) -> list[ScrobbleEvent]:
        """Execute one quota-aware poll cycle and dispatch any scrobble events."""
        remaining = spotify_rate_limit.is_quota_blocked("read") or 0
        if remaining > 0:
            self._next_interval_s = max(float(remaining), self._quota_backoff_s)
            return []
        if self._reader is None:
            return []
        state = await self._reader()
        if state is None:
            self._next_interval_s = self._idle_interval_s
            return []
        return await self.observe_and_dispatch(state)

    async def start(self) -> None:
        """Start the background adaptive polling task if enabled."""
        if self.running or self._reader is None:
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._loop(), name="adaptive-playback-poller")

    async def stop(self) -> None:
        """Stop the background polling task cleanly."""
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("Adaptive playback poll tick failed (%s).", exc)
                self._next_interval_s = self._idle_interval_s
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(), timeout=self._next_interval_s
                )
            except TimeoutError:
                continue


def build_live_poller() -> AdaptivePlaybackPoller:
    """Build the production poller wired to the owner's Spotify token and Postgres."""
    bridge = SpotifyTokenBridge()

    async def _read_live_state() -> PlaybackState | None:
        token = await run_in_threadpool(bridge.ensure_valid_token)
        if not token:
            return None
        client = ConnectPlaybackClient(token=token)
        return await run_in_threadpool(client.read_state)

    async def _persist_event(event: ScrobbleEvent) -> None:
        async with async_session_factory() as db:
            await persist_scrobble_event(db, event)

    return AdaptivePlaybackPoller(
        reader=_read_live_state,
        on_event=_persist_event,
    )


def poller_enabled_by_env() -> bool:
    """Return True when ``ENABLE_LIVE_PLAYBACK_POLLER`` is explicitly enabled."""
    val = os.getenv("ENABLE_LIVE_PLAYBACK_POLLER", "").strip().lower()
    return val in ("1", "true", "yes", "on")
