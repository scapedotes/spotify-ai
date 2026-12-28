"""Tests for Roadmap v5 Phase 2 — Adaptive Spotify Poller & Real-Time Scrobbler."""

import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

from spotify_ai.services import spotify_rate_limit
from spotify_ai.services.playback import (
    PlaybackDevice,
    PlaybackState,
    TrackInfo,
)
from spotify_ai.services.playback_poller import (
    AdaptivePlaybackPoller,
    PlaybackTransitionTracker,
    ScrobbleEvent,
    build_live_poller,
    persist_scrobble_event,
)


def _state(
    uri: str | None,
    *,
    name: str = "Track A",
    artist: str = "Metric",
    progress_ms: int = 0,
    duration_ms: int = 200_000,
    is_playing: bool = True,
    available: bool = True,
    error: str | None = None,
) -> PlaybackState:
    track = (
        TrackInfo(
            uri=uri,
            spotify_id=uri.split(":")[-1] if uri else None,
            name=name,
            artists=artist,
            duration_ms=duration_ms,
        )
        if uri
        else None
    )
    device = PlaybackDevice(
        id="dev-1",
        name="Phone",
        kind="Smartphone",
        is_active=True,
        volume_percent=70,
    )
    return PlaybackState(
        available=available,
        is_playing=is_playing,
        device=device if available else None,
        track=track,
        progress_ms=progress_ms,
        error=error,
    )


def test_tracker_detects_completed_play_skip_and_repeat() -> None:
    """PlaybackTransitionTracker distinguishes completed plays, skips, and immediate repeats."""
    tracker = PlaybackTransitionTracker()
    t0 = datetime(2026, 12, 28, 10, 0, 0, tzinfo=UTC)

    # 1. Start track A and play 45s -> switch to track B => completed "play"
    assert (
        tracker.observe(
            _state("spotify:track:aaa", name="Gold Guns Girls", progress_ms=5_000),
            now=t0,
            monotonic_now=100.0,
        )
        == []
    )
    assert (
        tracker.observe(
            _state("spotify:track:aaa", name="Gold Guns Girls", progress_ms=45_000),
            now=t0,
            monotonic_now=140.0,
        )
        == []
    )
    play_events = tracker.observe(
        _state("spotify:track:bbb", name="Help I'm Alive", progress_ms=1_000),
        now=t0,
        monotonic_now=150.0,
    )
    assert len(play_events) == 1
    assert play_events[0].signal == "play"
    assert play_events[0].skipped is False
    assert play_events[0].spotify_track_id == "aaa"
    assert play_events[0].ms_played >= 45_000

    # 2. Track B played only 8s -> switch to track C => "skip"
    tracker.observe(
        _state("spotify:track:bbb", name="Help I'm Alive", progress_ms=8_000),
        now=t0,
        monotonic_now=157.0,
    )
    skip_events = tracker.observe(
        _state("spotify:track:ccc", name="Breathing Underwater", progress_ms=0),
        now=t0,
        monotonic_now=158.0,
    )
    assert len(skip_events) == 1
    assert skip_events[0].signal == "skip"
    assert skip_events[0].skipped is True
    assert skip_events[0].spotify_track_id == "bbb"

    # 3. Track C reaches 60s then restarts at 2s => "repeat"
    tracker.observe(
        _state("spotify:track:ccc", name="Breathing Underwater", progress_ms=60_000),
        now=t0,
        monotonic_now=218.0,
    )
    repeat_events = tracker.observe(
        _state("spotify:track:ccc", name="Breathing Underwater", progress_ms=2_000),
        now=t0,
        monotonic_now=220.0,
    )
    assert len(repeat_events) == 1
    assert repeat_events[0].signal == "repeat"
    assert repeat_events[0].skipped is False
    assert repeat_events[0].spotify_track_id == "ccc"


def test_adaptive_poller_cadence_and_quota_backoff(monkeypatch) -> None:
    """Poller uses active interval while playing, idle when paused, and skips calls during 429 quota blocks."""
    monkeypatch.setattr(spotify_rate_limit, "is_quota_blocked", lambda kind="read": 0)

    states = [
        _state("spotify:track:aaa", progress_ms=40_000, is_playing=True),
        _state("spotify:track:bbb", progress_ms=1_000, is_playing=False),
    ]
    calls = 0
    captured: list[ScrobbleEvent] = []

    async def reader() -> PlaybackState | None:
        nonlocal calls
        calls += 1
        return states.pop(0) if states else None

    async def on_event(ev: ScrobbleEvent) -> None:
        captured.append(ev)

    poller = AdaptivePlaybackPoller(
        reader=reader,
        on_event=on_event,
        active_interval_s=20.0,
        idle_interval_s=180.0,
        quota_backoff_s=60.0,
    )

    async def _run() -> None:
        await poller.poll_once()
        assert poller.next_interval_s == 20.0
        assert poller.get_snapshot() is not None

        await poller.poll_once()
        assert poller.next_interval_s == 180.0
        assert len(captured) == 1
        assert captured[0].signal == "play"

        # Now simulate an active Spotify 429 quota block — poller must NOT call reader.
        monkeypatch.setattr(
            spotify_rate_limit, "is_quota_blocked", lambda kind="read": 95
        )
        prev_calls = calls
        await poller.poll_once()
        assert calls == prev_calls
        assert poller.next_interval_s == 95.0

    asyncio.run(_run())


def test_persist_scrobble_event_writes_history_and_feedback() -> None:
    """persist_scrobble_event inserts ListeningHistory (deduplicated) and records app_feedback."""
    event = ScrobbleEvent(
        track_uri="spotify:track:aaa",
        spotify_track_id="aaa",
        track_name="Gold Guns Girls",
        artist_name="Metric",
        ms_played=180_000,
        duration_ms=245_000,
        signal="play",
        skipped=False,
        reason_end="trackdone",
        platform="Smartphone",
        played_at=datetime(2026, 12, 28, 10, 0, 0, tzinfo=UTC),
    )

    async def _run() -> None:
        db = AsyncMock()
        track_res = MagicMock()
        track_res.scalar_one_or_none.return_value = 42
        dup_res = MagicMock()
        dup_res.scalar_one_or_none.return_value = None
        artist_res = MagicMock()
        artist_res.scalar_one_or_none.return_value = 7
        db.execute = AsyncMock(side_effect=[track_res, dup_res, artist_res])
        db.add = MagicMock()
        db.flush = AsyncMock()
        db.commit = AsyncMock()

        wrote = await persist_scrobble_event(db, event)
        assert wrote is True
        # ListeningHistory + AppFeedback both added and committed
        assert db.add.call_count >= 2
        db.commit.assert_awaited()

    asyncio.run(_run())


def test_skip_at_15s_with_20s_poll_gap_is_not_misclassified_as_play() -> None:
    """Subtracting next track progress prevents a 20s poll gap from inflating a skip into a play."""
    tracker = PlaybackTransitionTracker()
    t0 = datetime(2026, 12, 28, 10, 0, 0, tzinfo=UTC)

    tracker.observe(
        _state("spotify:track:aaa", progress_ms=15_000, duration_ms=200_000),
        now=t0,
        monotonic_now=100.0,
    )
    # 20s later, track B is already 15s in => track A only played ~20s total -> skip
    events = tracker.observe(
        _state("spotify:track:bbb", progress_ms=15_000, duration_ms=200_000),
        now=t0,
        monotonic_now=120.0,
    )
    assert len(events) == 1
    assert events[0].signal == "skip"
    assert events[0].skipped is True
    assert events[0].ms_played == 20_000


def test_observe_and_dispatch_persists_route_observed_events_and_live_poller_wired() -> (
    None
):
    """Route-originated reads dispatch scrobble events via observe_and_dispatch, and build_live_poller wires callbacks."""
    live = build_live_poller()
    assert live._reader is not None
    assert live._on_event is not None

    dispatched: list[ScrobbleEvent] = []

    async def _on_event(ev: ScrobbleEvent) -> None:
        dispatched.append(ev)

    poller = AdaptivePlaybackPoller(on_event=_on_event)

    async def _run() -> None:
        await poller.observe_and_dispatch(
            _state("spotify:track:aaa", progress_ms=45_000, is_playing=True)
        )
        await poller.observe_and_dispatch(
            _state("spotify:track:bbb", progress_ms=2_000, is_playing=True)
        )
        assert len(dispatched) == 1
        assert dispatched[0].signal == "play"
        assert dispatched[0].spotify_track_id == "aaa"

    asyncio.run(_run())
