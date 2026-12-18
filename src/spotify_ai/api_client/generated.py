"""Typed client for the Spotify AI Analytics API — GENERATED FILE.

Regenerate from the app's own OpenAPI document with::

    env -u GIT_DIR uv run python scripts/generate_api_client.py

The document is read at runtime from ``spotify_ai.api.main:create_app()``,
never from a hand-written file.  ``scripts/generate_api_client.py --check``
and ``tests/test_api_client.py`` fail while this module has drifted from the
app: edit the generator (or regenerate), never this file.

OpenAPI 3.1.0 · app version 0.1.0 · 122 paths · 133 operations
"""

from dataclasses import dataclass
from typing import Any, Literal, NotRequired, Required, TypedDict, Union

import httpx

# ── request / response models (components.schemas) ────────────────────────


class AddPlaylistTracksRequest(TypedDict):
    """AddPlaylistTracksRequest"""

    artist: NotRequired[str]
    name: NotRequired[str]
    uri: NotRequired[str | None]
    uris: NotRequired[list[str]]


class AudioEnrichmentRequest(TypedDict):
    """Optional body for ``POST /api/enrichment/audio``."""

    limit: NotRequired[int]


class AudioEnrichmentResponse(TypedDict):
    """Structured response for audio feature enrichment."""

    audio_enriched: NotRequired[int]
    details: NotRequired[list[dict[str, Any]]]
    errors: NotRequired[int]
    status: NotRequired[str]
    tracks_processed: NotRequired[int]


class BlendRequest(TypedDict):
    """BlendRequest"""

    limit: NotRequired[int]
    user_a_name: NotRequired[str]
    user_b_name: NotRequired[str]


class BulkLikeRequest(TypedDict):
    """v4 · save or unsave up to 100 tracks in one request."""

    liked: NotRequired[bool]
    spotify_ids: Required[list[str]]


class ChatQueryRequest(TypedDict):
    """Request body for ``POST /api/chat/query``."""

    context: NotRequired[Union["SurfaceContext", None]]
    fallback_model: NotRequired[str]
    fallback_provider: NotRequired[str]
    max_tokens: NotRequired[int | None]
    model: NotRequired[str]
    persona: NotRequired[str]
    preferences: NotRequired[dict[str, Any] | None]
    progress: NotRequired[bool]
    provider: NotRequired[str]
    question: Required[str]
    reasoning_effort: NotRequired[str]
    session_id: NotRequired[str]
    show_sql: NotRequired[bool]
    temperature: NotRequired[float | None]


class ClearKeyRequest(TypedDict):
    """Body for ``POST /api/system/llm/key/clear``."""

    provider: Required[str]


class CommandRequest(TypedDict):
    """One transport action. Every field is optional except the action name."""

    action: Required[str]
    context_uri: NotRequired[str | None]
    device_id: NotRequired[str | None]
    position_ms: NotRequired[int | None]
    repeat: NotRequired[str | None]
    shuffle: NotRequired[bool | None]
    start_playing: NotRequired[bool]
    uri: NotRequired[str | None]
    volume_percent: NotRequired[int | None]


class CreatePlaylistRequest(TypedDict):
    """CreatePlaylistRequest"""

    description: NotRequired[str]
    name: Required[str]
    public: NotRequired[bool]
    uris: NotRequired[list[str]]


class DailyTrend(TypedDict):
    """A single day in the daily listening trend."""

    date: Required[str]
    hours: Required[float]
    plays: Required[int]
    skip_rate: NotRequired[float | None]


class DashboardSummary(TypedDict):
    """Combined payload returned by the ``/api/summary`` endpoint."""

    hourly_patterns: Required[list["HourlyPattern"]]
    platform_breakdown: Required[list["PlatformUsageItem"]]
    recent_trend: Required[list["DailyTrend"]]
    top_artists: Required[list["TopArtistResponse"]]
    top_tracks: Required[list["TopTrackResponse"]]
    total_stats: Required["TotalStats"]


class DismissRequest(TypedDict):
    """Body for POST /api/recommend/dismiss — "don't show me again"."""

    session_id: NotRequired[str]
    track_uri: Required[str]


class EnrichHistoryItem(TypedDict):
    """A single entry in the history list."""

    completed_at: NotRequired[str | None]
    error: NotRequired[str | None]
    job_id: Required[str]
    result: NotRequired[dict[str, Any] | None]
    started_at: NotRequired[str | None]
    status: Required[str]


class EnrichStartRequest(TypedDict):
    """Optional body for ``POST /api/enrich``."""

    limit: NotRequired[int]
    mode: NotRequired[str]


class EnrichStartResponse(TypedDict):
    """Response returned immediately when a job is kicked off."""

    job_id: Required[str]
    status: Required[str]


class EnrichStatusResponse(TypedDict):
    """Polling response for ``GET /api/enrich/status/{job_id}``."""

    completed_at: NotRequired[str | None]
    error: NotRequired[str | None]
    job_id: Required[str]
    result: NotRequired[dict[str, Any] | None]
    started_at: NotRequired[str | None]
    status: Required[str]


class ExportPlaylistRequest(TypedDict):
    """ExportPlaylistRequest"""

    description: NotRequired[str]
    is_public: NotRequired[bool]
    name: Required[str]
    tracks: Required[list[dict[str, Any]]]


class FeedbackRequest(TypedDict):
    """Body for POST /api/recommend/feedback."""

    rating: Required[int]
    seed_track_uri: NotRequired[str | None]
    session_id: NotRequired[str]
    track_uri: Required[str]


class FeedbackResponse(TypedDict):
    """FeedbackResponse"""

    message: Required[str]
    ok: Required[bool]


class GenreDistribution(TypedDict):
    """A single genre with its play count and share."""

    genre: Required[str]
    percentage: Required[float]
    plays: Required[int]


class HTTPValidationError(TypedDict):
    """HTTPValidationError"""

    detail: NotRequired[list["ValidationError"]]


class HourlyPattern(TypedDict):
    """Listening volume statistics for a single hour of the day."""

    avg_duration_seconds: NotRequired[float | None]
    hour: Required[int]
    plays: Required[int]


class LikeRequest(TypedDict):
    """LikeRequest"""

    artist: NotRequired[str]
    name: NotRequired[str]
    spotify_id: NotRequired[str | None]
    uri: NotRequired[str | None]


class ListeningStats(TypedDict):
    """Aggregated listening statistics for a date range."""

    period: Required["PeriodRange"]
    total_hours: Required[float]
    total_plays: Required[int]
    unique_artists: Required[int]
    unique_tracks: Required[int]


class MemoryCreate(TypedDict):
    """Body for POST /api/memory — a 1-click "Pin to Memory" from chat."""

    category: NotRequired[str]
    content: Required[str]
    session_id: NotRequired[str]


class MemoryItem(TypedDict):
    """A single RAG memory entry, with the provenance the browser shows."""

    category: NotRequired[str | None]
    confidence: NotRequired[float | None]
    content: Required[str]
    created_at: NotRequired[str | None]
    id: Required[int]
    last_recalled_at: NotRequired[str | None]
    mood_tag: NotRequired[str | None]
    pinned: NotRequired[bool]
    retired: NotRequired[bool]
    retired_at: NotRequired[str | None]
    sentiment_score: NotRequired[float | None]
    session_id: NotRequired[str | None]
    source_memory_ids: NotRequired[list[int]]
    topic: NotRequired[str | None]


class MemoryListResponse(TypedDict):
    """Paginated memory list response."""

    memories: Required[list["MemoryItem"]]
    retired: NotRequired[int]
    total: Required[int]


class MemoryMergeRequest(TypedDict):
    """Body for POST /api/memory/merge — merge 2+ memories into one consolidated entry."""

    memory_ids: Required[list[int]]
    merged_content: NotRequired[str | None]


class MemoryUpdate(TypedDict):
    """Body for PATCH /api/memory/{id} — every owner-editable field is optional. Only the fields the request actually sends are written (``exclude_unset``), so clearing the mood is the explicit act of sending ``null``, not the accident of leaving a control out."""

    category: NotRequired[str | None]
    content: NotRequired[str | None]
    mood_tag: NotRequired[str | None]
    sentiment_score: NotRequired[float | None]


class OembedResponse(TypedDict):
    """Response from the Spotify oEmbed proxy."""

    author_name: NotRequired[str | None]
    html: NotRequired[str | None]
    thumbnail_url: NotRequired[str | None]
    title: NotRequired[str | None]


class PeriodRange(TypedDict):
    """Inclusive date range for a listening-stats query."""

    from_date: Required[str]
    to_date: Required[str]


class PlatformDeviceItem(TypedDict):
    """One cleaned raw device row inside a platform family."""

    hours: Required[float]
    label: Required[str]
    plays: Required[int]


class PlatformFamilyItem(TypedDict):
    """A grouped platform family (e.g. iOS, Windows) with its raw devices."""

    devices: NotRequired[list["PlatformDeviceItem"]]
    family: Required[str]
    hours: Required[float]
    plays: Required[int]
    share: Required[float]


class PlatformUsageItem(TypedDict):
    """Aggregated usage metrics for a single platform."""

    hours: Required[float]
    platform: Required[str]
    plays: Required[int]


class PromptPlaylistRequest(TypedDict):
    """v5 · build a playlist from a natural-language prompt."""

    create: NotRequired[bool]
    previous_tracks: NotRequired[list[dict[str, Any]]]
    prompt: Required[str]


class QuizSubmitRequest(TypedDict):
    """QuizSubmitRequest"""

    choices: Required[list[int]]


class RecommendRequest(TypedDict):
    """Request body for ``POST /api/chat/recommend``."""

    top_n: NotRequired[int]
    track_uri: Required[str]


class RecommendResponse(TypedDict):
    """Single recommendation item."""

    artist_name: Required[str]
    reason: NotRequired[str]
    track_name: Required[str]


class RefinePlaylistRequest(TypedDict):
    """v5 · refine an existing prompted playlist with new instructions."""

    instruction: Required[str]
    previous_tracks: NotRequired[list[dict[str, Any]]]
    prompt: NotRequired[str]


class RenamePlaylistRequest(TypedDict):
    """RenamePlaylistRequest"""

    description: NotRequired[str | None]
    name: Required[str]


class SearchResult(TypedDict):
    """One hit from the catalogue search — a track, artist, album or playlist. E-9 widened the old track-only result: ``kind`` says which catalogue the row came from, ``subtitle`` carries the second line where the row has one (a track's artist), and ``spotify_id`` is the bare Spotify id when the row's ``spotify_uri`` holds a real one — a ``local:`` URI (KI-027) yields ``None`` and the surface falls back to Spotify's search URL."""

    artist_name: NotRequired[str]
    display: Required[str]
    duration_ms: NotRequired[int | None]
    id: Required[int]
    kind: NotRequired[Literal["artist", "track", "album", "playlist"]]
    name: Required[str]
    spotify_id: NotRequired[str | None]
    subtitle: NotRequired[str]


class SelectionRequest(TypedDict):
    """Body for ``POST /api/system/llm``."""

    api_key: NotRequired[str]
    base_url: NotRequired[str]
    model: Required[str]
    provider: Required[str]


class SimilarReasoningRequest(TypedDict):
    """Body for POST /api/recommend/similar-reasoning."""

    artist_name: NotRequired[str]
    limit: NotRequired[int]
    mood: NotRequired[str]
    spotify_id: NotRequired[str | None]
    spotify_uri: NotRequired[str | None]
    track_id: NotRequired[int | None]
    track_name: Required[str]


class StoredTurn(TypedDict):
    """One persisted chat turn, as stored in ``chat_messages``. The durable store returns richer rows than the legacy in-memory shape, so this model accepts both: ``role``/``content`` for stored turns and the legacy ``question``/``answer``/``turn`` trio."""

    answer: NotRequired[str | None]
    content: NotRequired[str | None]
    created_at: NotRequired[str | None]
    id: NotRequired[int | None]
    intent: NotRequired[str | None]
    latency_ms: NotRequired[int | None]
    model: NotRequired[str | None]
    provider: NotRequired[str | None]
    question: NotRequired[str | None]
    role: NotRequired[str | None]
    sources: NotRequired[list[Any]]
    tool_calls: NotRequired[list[Any]]
    turn: NotRequired[int | None]


class SurfaceContext(TypedDict):
    """The entity the page in front of the owner is about. ``label`` is the entity's own name -- what the chip shows and what a pinned question says -- and ``reference`` is the stable id behind it, so the chip can be acted on later without the label having to be unique."""

    kind: Required[Literal["playlist", "artist", "track", "period"]]
    label: Required[str]
    reference: NotRequired[str]


class SynthesizeRequest(TypedDict):
    """Body for POST /api/hindsight/synthesize."""

    background: NotRequired[bool]
    force: NotRequired[bool]
    include_rebuild: NotRequired[bool]
    min_cluster_size: NotRequired[int]
    session_id: NotRequired[str | None]


class SynthesizeResponse(TypedDict):
    """Response model for POST /api/hindsight/synthesize."""

    insights_created: NotRequired[int]
    job_id: NotRequired[str | None]
    status: NotRequired[str]
    synthesized_memories: NotRequired[list["SynthesizedMemoryItem"]]


class SynthesizedMemoryItem(TypedDict):
    """One higher-level synthesized behavioral insight."""

    content: Required[str]
    created_at: Required[str]
    insight_id: Required[int]
    source_memory_ids: NotRequired[list[int]]
    topic: Required[str]


class ThreadResponse(TypedDict):
    """The owner's current chat thread, as the shell's chat sheet needs it. ``thread_id`` is where the next turn is filed; ``owner_thread_id`` is the owner's stable id (F-1, ``services/chat_thread.py``) and is what a "new chat" is minted from. ``available`` is ``False`` when the store could not be read at all, so the sheet can say *why* it is empty instead of drawing an empty thread as a fact."""

    available: NotRequired[bool]
    messages: NotRequired[list["StoredTurn"]]
    owner_thread_id: Required[str]
    thread_id: Required[str]
    turn_count: NotRequired[int]


class TopArtistResponse(TypedDict):
    """A single artist entry in the top-artists leaderboard. ``artist_id`` is ``artists.id`` — the row's own page (C-6). It is optional only for backwards compatibility with a payload built by hand; the query always selects it, because without it a leaderboard row would have no destination."""

    artist_id: NotRequired[int | None]
    genre_hint: NotRequired[str | None]
    hours: Required[float]
    name: Required[str]
    plays: Required[int]


class TopTrackResponse(TypedDict):
    """A single track entry in the top-tracks leaderboard. ``spotify_id``/``spotify_uri`` are what the dual-action row needs to link the official ``open.spotify.com/track/<id>`` URL instead of Spotify's search page (KI-027). Both are optional and default to ``None``: imported history can identify a track only by a synthetic local URI, and a row with no real id must keep the documented search fallback rather than point at a page Spotify will 404. ``track_id`` is ``tracks.id`` — our own track page (C-5). The artist page's rows carry it so each one opens the same context page a history row does."""

    artist_name: Required[str]
    hours: Required[float]
    name: Required[str]
    plays: Required[int]
    spotify_id: NotRequired[str | None]
    spotify_uri: NotRequired[str | None]
    track_id: NotRequired[int | None]


class TotalStats(TypedDict):
    """Lifetime aggregate statistics across all listening history."""

    avg_daily_plays: Required[float]
    timespan_years: Required[float]
    total_hours: Required[float]
    total_plays: Required[int]
    unique_artists: Required[int]
    unique_tracks: Required[int]


class TrackFeedback(TypedDict):
    """Body for POST /api/feedback/track."""

    action: Required[Literal["like", "dislike", "skip"]]
    track_uri: Required[str]


class ValidationError(TypedDict):
    """ValidationError"""

    ctx: NotRequired[dict[str, Any]]
    input: NotRequired[Any]
    loc: Required[list[str | int]]
    msg: Required[str]
    type: Required[str]


# ── query parameter models ───────────────────────────────────────────────


class GetApiChatHistoryQuery(TypedDict):
    """Query parameters for ``GET /api/chat/history``."""

    limit: NotRequired[int]
    session_id: NotRequired[str]


class GetApiChatSessionsQuery(TypedDict):
    """Query parameters for ``GET /api/chat/sessions``."""

    include_archived: NotRequired[bool]
    limit: NotRequired[int]


class GetApiChatStreamQuery(TypedDict):
    """Query parameters for ``GET /api/chat/stream``."""

    question: Required[str]
    session_id: NotRequired[str]
    show_sql: NotRequired[bool]


class GetApiChatSuggestionsQuery(TypedDict):
    """Query parameters for ``GET /api/chat/suggestions``."""

    active_artist: NotRequired[str | None]
    active_device: NotRequired[str | None]
    active_track: NotRequired[str | None]
    context_kind: NotRequired[str | None]
    context_label: NotRequired[str | None]
    context_reference: NotRequired[str | None]
    exclude: NotRequired[str | None]
    limit: NotRequired[int]
    llm: NotRequired[bool]
    session_id: NotRequired[str | None]
    surface: NotRequired[str]


class GetApiChatThreadQuery(TypedDict):
    """Query parameters for ``GET /api/chat/thread``."""

    limit: NotRequired[int]


class GetApiChatThreadsQuery(TypedDict):
    """Query parameters for ``GET /api/chat/threads``."""

    include_archived: NotRequired[bool]
    limit: NotRequired[int]


class GetApiCulturalReferencesQuery(TypedDict):
    """Query parameters for ``GET /api/cultural/references``."""

    limit: NotRequired[int]
    source_type: NotRequired[str | None]


class PostApiCulturalScrapeNowQuery(TypedDict):
    """Query parameters for ``POST /api/cultural/scrape-now``."""

    limit: NotRequired[int]
    source_type: NotRequired[str | None]


class GetApiFeedbackRecentQuery(TypedDict):
    """Query parameters for ``GET /api/feedback/recent``."""

    limit: NotRequired[int]


class GetApiFeedbackSummaryQuery(TypedDict):
    """Query parameters for ``GET /api/feedback/summary``."""

    days: NotRequired[int]


class GetApiGenresQuery(TypedDict):
    """Query parameters for ``GET /api/genres``."""

    period: NotRequired[str]


class GetApiHindsightSynthesizeStatusQuery(TypedDict):
    """Query parameters for ``GET /api/hindsight/synthesize/status``."""

    job_id: NotRequired[str | None]


class GetApiInsightsDriftQuery(TypedDict):
    """Query parameters for ``GET /api/insights/drift``."""

    limit: NotRequired[int]


class GetApiInsightsMoodJourneyQuery(TypedDict):
    """Query parameters for ``GET /api/insights/mood-journey``."""

    months: NotRequired[int]


class GetApiInsightsSessionQuery(TypedDict):
    """Query parameters for ``GET /api/insights/session``."""

    days: NotRequired[int]
    gap_minutes: NotRequired[int]
    session: Required[str]


class GetApiInsightsSessionsQuery(TypedDict):
    """Query parameters for ``GET /api/insights/sessions``."""

    days: NotRequired[int]
    gap_minutes: NotRequired[int]


class GetApiInsightsTasteDriftQuery(TypedDict):
    """Query parameters for ``GET /api/insights/taste-drift``."""

    period_a: NotRequired[str]
    period_b: NotRequired[str]


class GetApiInsightsVibeSearchQuery(TypedDict):
    """Query parameters for ``GET /api/insights/vibe-search``."""

    limit: NotRequired[int]
    min_similarity: NotRequired[float]
    q: Required[str]


class GetApiMemoryQuery(TypedDict):
    """Query parameters for ``GET /api/memory``."""

    limit: NotRequired[int]
    memory_type: NotRequired[str | None]
    min_confidence: NotRequired[float | None]
    offset: NotRequired[int]
    period: NotRequired[str | None]
    search: NotRequired[str | None]


class GetApiModelsQuery(TypedDict):
    """Query parameters for ``GET /api/models``."""

    probe: NotRequired[bool]


class GetApiRecommendForYouQuery(TypedDict):
    """Query parameters for ``GET /api/recommend/for-you``."""

    diversity: NotRequired[float | None]
    exclude_recent_days: NotRequired[int]
    limit: NotRequired[int]
    narrate: NotRequired[bool]
    novelty: NotRequired[float | None]
    session_id: NotRequired[str]


class GetApiRecommendListeningSeedsQuery(TypedDict):
    """Query parameters for ``GET /api/recommend/listening-seeds``."""

    kind: NotRequired[str]
    limit: NotRequired[int]
    window: NotRequired[str]


class GetApiSearchQuery(TypedDict):
    """Query parameters for ``GET /api/search``."""

    limit: NotRequired[int]
    q: Required[str]


class GetApiSpotifyBrokerStatusQuery(TypedDict):
    """Query parameters for ``GET /api/spotify/broker-status``."""

    probe: NotRequired[bool]


class GetApiSpotifyCallbackQuery(TypedDict):
    """Query parameters for ``GET /api/spotify/callback``."""

    code: Required[str]
    error: NotRequired[str | None]
    state: Required[str]


class GetApiSpotifyConnectQuery(TypedDict):
    """Query parameters for ``GET /api/spotify/connect``."""

    next: NotRequired[str | None]


class GetApiSpotifyConnectionQuery(TypedDict):
    """Query parameters for ``GET /api/spotify/connection``."""

    verify: NotRequired[int]


class GetApiSpotifyLoginQuery(TypedDict):
    """Query parameters for ``GET /api/spotify/login``."""

    next: NotRequired[str | None]
    show_dialog: NotRequired[bool]


class GetApiSpotifyPlayerFeaturesQuery(TypedDict):
    """Query parameters for ``GET /api/spotify/player/features``."""

    spotify_id: Required[str]


class DeleteApiSpotifyPlayerLikeQuery(TypedDict):
    """Query parameters for ``DELETE /api/spotify/player/like``."""

    spotify_id: NotRequired[str | None]
    uri: NotRequired[str | None]


class GetApiSpotifyPlayerSavedQuery(TypedDict):
    """Query parameters for ``GET /api/spotify/player/saved``."""

    ids: Required[str]


class GetApiSpotifyPlaylistsMineQuery(TypedDict):
    """Query parameters for ``GET /api/spotify/playlists/mine``."""

    limit: NotRequired[int]


class PostApiSpotifyPlaylistsTriggerSyncQuery(TypedDict):
    """Query parameters for ``POST /api/spotify/playlists/trigger-sync``."""

    dry_run: NotRequired[bool]
    vibe_query: NotRequired[str]


class GetApiSpotifyScopeProbeQuery(TypedDict):
    """Query parameters for ``GET /api/spotify/scope-probe``."""

    refresh: NotRequired[bool]


class GetApiStatsQuery(TypedDict):
    """Query parameters for ``GET /api/stats``."""

    from_date: NotRequired[str | None]
    to_date: NotRequired[str | None]


class GetApiSystemCostQuery(TypedDict):
    """Query parameters for ``GET /api/system/cost``."""

    budget: NotRequired[float | None]


class GetApiSystemLlmQuery(TypedDict):
    """Query parameters for ``GET /api/system/llm``."""

    probe: NotRequired[bool]


class GetApiSystemTracesQuery(TypedDict):
    """Query parameters for ``GET /api/system/traces``."""

    limit: NotRequired[int]


class GetApiTasteCandidatesQuery(TypedDict):
    """Query parameters for ``GET /api/taste/candidates``."""

    exclude_recent_days: NotRequired[int]
    limit: NotRequired[int]
    pool: NotRequired[int]


class GetApiTasteProfileQuery(TypedDict):
    """Query parameters for ``GET /api/taste/profile``."""

    lookback_days: NotRequired[int]
    recompute: NotRequired[bool]


class PostApiTasteRecomputeQuery(TypedDict):
    """Query parameters for ``POST /api/taste/recompute``."""

    half_life_days: NotRequired[int]
    lookback_days: NotRequired[int]


class GetApiTasteRunsQuery(TypedDict):
    """Query parameters for ``GET /api/taste/runs``."""

    kind: NotRequired[str | None]
    limit: NotRequired[int]


class GetApiTasteSnapshotsQuery(TypedDict):
    """Query parameters for ``GET /api/taste/snapshots``."""

    limit: NotRequired[int]


class PostApiTasteSnapshotsBuildQuery(TypedDict):
    """Query parameters for ``POST /api/taste/snapshots/build``."""

    mode: NotRequired[str]


class GetApiTopArtistsQuery(TypedDict):
    """Query parameters for ``GET /api/top-artists``."""

    limit: NotRequired[int]
    period: NotRequired[str]


class GetApiTopTracksQuery(TypedDict):
    """Query parameters for ``GET /api/top-tracks``."""

    limit: NotRequired[int]
    period: NotRequired[str]


class GetApiTrendsDailyQuery(TypedDict):
    """Query parameters for ``GET /api/trends/daily``."""

    days: NotRequired[int]


class GetApiUiOembedQuery(TypedDict):
    """Query parameters for ``GET /api/ui/oembed``."""

    url: Required[str]


class GetApiUiRecommendTracksQuery(TypedDict):
    """Query parameters for ``GET /api/ui/recommend/tracks``."""

    limit: NotRequired[int]
    query: NotRequired[str]


class GetApiVisualizerSampleTracksQuery(TypedDict):
    """Query parameters for ``GET /api/visualizer/sample-tracks``."""

    artist: NotRequired[str | None]
    genre: NotRequired[str | None]
    limit: NotRequired[int]
    period_days: NotRequired[int | None]


class GetCallbackQuery(TypedDict):
    """Query parameters for ``GET /callback``."""

    code: Required[str]
    error: NotRequired[str | None]
    state: Required[str]


class GetLoginQuery(TypedDict):
    """Query parameters for ``GET /login``."""

    next: NotRequired[str | None]
    show_dialog: NotRequired[bool]


# ── documented operations ────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class ApiOperation:
    """One documented operation: what the app says it serves."""

    method: str
    path: str
    name: str
    tag: str
    summary: str
    operation_id: str


OPERATIONS: tuple[ApiOperation, ...] = (
    ApiOperation(
        "GET",
        "/api/chat/history",
        "get_api_chat_history",
        "chat",
        "Chat History",
        "chat_history_api_chat_history_get",
    ),
    ApiOperation(
        "POST",
        "/api/chat/query",
        "post_api_chat_query",
        "chat",
        "Chat Query",
        "chat_query_api_chat_query_post",
    ),
    ApiOperation(
        "POST",
        "/api/chat/recommend",
        "post_api_chat_recommend",
        "chat",
        "Chat Recommend",
        "chat_recommend_api_chat_recommend_post",
    ),
    ApiOperation(
        "GET",
        "/api/chat/sessions",
        "get_api_chat_sessions",
        "chat",
        "List durable chat sessions",
        "chat_sessions_api_chat_sessions_get",
    ),
    ApiOperation(
        "GET",
        "/api/chat/sessions/stats",
        "get_api_chat_sessions_stats",
        "chat",
        "Chat store statistics",
        "chat_session_stats_api_chat_sessions_stats_get",
    ),
    ApiOperation(
        "DELETE",
        "/api/chat/sessions/{session_id}",
        "delete_api_chat_sessions_session_id",
        "chat",
        "Delete a chat session",
        "delete_chat_session_api_chat_sessions__session_id__delete",
    ),
    ApiOperation(
        "DELETE",
        "/api/chat/settings",
        "delete_api_chat_settings",
        "chat",
        "Reset chatbox preferences to defaults",
        "delete_chat_settings_api_chat_settings_delete",
    ),
    ApiOperation(
        "GET",
        "/api/chat/settings",
        "get_api_chat_settings",
        "chat",
        "Read persisted chatbox preferences",
        "get_chat_settings_api_chat_settings_get",
    ),
    ApiOperation(
        "PUT",
        "/api/chat/settings",
        "put_api_chat_settings",
        "chat",
        "Update persisted chatbox preferences",
        "put_chat_settings_api_chat_settings_put",
    ),
    ApiOperation(
        "GET",
        "/api/chat/stream",
        "get_api_chat_stream",
        "chat",
        "Chat Stream Get",
        "chat_stream_get_api_chat_stream_get",
    ),
    ApiOperation(
        "POST",
        "/api/chat/stream",
        "post_api_chat_stream",
        "chat",
        "Chat Stream Post",
        "chat_stream_post_api_chat_stream_post",
    ),
    ApiOperation(
        "GET",
        "/api/chat/suggestions",
        "get_api_chat_suggestions",
        "chat",
        "Welcome chips built from real listening data",
        "chat_suggestions_api_chat_suggestions_get",
    ),
    ApiOperation(
        "GET",
        "/api/chat/thread",
        "get_api_chat_thread",
        "chat",
        "The owner's current chat thread and its messages",
        "chat_thread_api_chat_thread_get",
    ),
    ApiOperation(
        "POST",
        "/api/chat/thread/new",
        "post_api_chat_thread_new",
        "chat",
        "Mint a new thread in the owner's keyspace",
        "new_chat_thread_api_chat_thread_new_post",
    ),
    ApiOperation(
        "GET",
        "/api/chat/threads",
        "get_api_chat_threads",
        "chat",
        "List the owner's chat threads, newest first",
        "chat_threads_api_chat_threads_get",
    ),
    ApiOperation(
        "POST",
        "/api/compatibility/blend",
        "post_api_compatibility_blend",
        "compatibility",
        "Generate joint AI blend playlist",
        "generate_ai_blend_api_compatibility_blend_post",
    ),
    ApiOperation(
        "GET",
        "/api/compatibility/compare/{user_a_id}/{user_b_id}",
        "get_api_compatibility_compare_user_a_id_user_b_id",
        "compatibility",
        "Compare listening taste overlap",
        "compare_user_tastes_api_compatibility_compare__user_a_id___user_b_id__get",
    ),
    ApiOperation(
        "GET",
        "/api/compatibility/profiles",
        "get_api_compatibility_profiles",
        "compatibility",
        "List available user profiles",
        "get_profiles_api_compatibility_profiles_get",
    ),
    ApiOperation(
        "GET",
        "/api/cultural/references",
        "get_api_cultural_references",
        "cultural",
        "List stored cultural references",
        "get_cultural_references_api_cultural_references_get",
    ),
    ApiOperation(
        "GET",
        "/api/cultural/report",
        "get_api_cultural_report",
        "cultural",
        "Get AI Cultural Trend Overlap report",
        "get_cultural_trend_report_api_cultural_report_get",
    ),
    ApiOperation(
        "POST",
        "/api/cultural/scrape-now",
        "post_api_cultural_scrape_now",
        "cultural",
        "Trigger immediate multi-source scraper run",
        "trigger_scraper_run_api_cultural_scrape_now_post",
    ),
    ApiOperation(
        "POST",
        "/api/enrich",
        "post_api_enrich",
        "enrich",
        "Start Enrichment",
        "start_enrichment_api_enrich_post",
    ),
    ApiOperation(
        "GET",
        "/api/enrich/history",
        "get_api_enrich_history",
        "enrich",
        "Get Enrichment History",
        "get_enrichment_history_api_enrich_history_get",
    ),
    ApiOperation(
        "GET",
        "/api/enrich/status/{job_id}",
        "get_api_enrich_status_job_id",
        "enrich",
        "Get Enrichment Status",
        "get_enrichment_status_api_enrich_status__job_id__get",
    ),
    ApiOperation(
        "POST",
        "/api/enrichment/audio",
        "post_api_enrichment_audio",
        "enrich",
        "Enrich Audio",
        "enrich_audio_api_enrichment_audio_post",
    ),
    ApiOperation(
        "GET",
        "/api/feedback/recent",
        "get_api_feedback_recent",
        "ui",
        "Recent taste signals",
        "recent_feedback_api_feedback_recent_get",
    ),
    ApiOperation(
        "GET",
        "/api/feedback/summary",
        "get_api_feedback_summary",
        "ui",
        "Taste-signal summary",
        "feedback_summary_api_feedback_summary_get",
    ),
    ApiOperation(
        "POST",
        "/api/feedback/track",
        "post_api_feedback_track",
        "ui",
        "Track Feedback",
        "track_feedback_api_feedback_track_post",
    ),
    ApiOperation(
        "DELETE",
        "/api/gdpr/data",
        "delete_api_gdpr_data",
        "gdpr",
        "Delete Gdpr Data",
        "delete_gdpr_data_api_gdpr_data_delete",
    ),
    ApiOperation(
        "GET",
        "/api/gdpr/data",
        "get_api_gdpr_data",
        "gdpr",
        "Export Gdpr Data",
        "export_gdpr_data_api_gdpr_data_get",
    ),
    ApiOperation(
        "GET",
        "/api/genres",
        "get_api_genres",
        "analytics",
        "Genre distribution for a trailing period",
        "get_genres_api_genres_get",
    ),
    ApiOperation(
        "GET",
        "/api/hindsight/status",
        "get_api_hindsight_status",
        "ui",
        "Hindsight Status",
        "hindsight_status_api_hindsight_status_get",
    ),
    ApiOperation(
        "POST",
        "/api/hindsight/synthesize",
        "post_api_hindsight_synthesize",
        "ui",
        "Synthesize Hindsight",
        "synthesize_hindsight_api_hindsight_synthesize_post",
    ),
    ApiOperation(
        "GET",
        "/api/hindsight/synthesize/status",
        "get_api_hindsight_synthesize_status",
        "ui",
        "Synthesize Status",
        "synthesize_status_api_hindsight_synthesize_status_get",
    ),
    ApiOperation(
        "POST",
        "/api/ingest/sync-now",
        "post_api_ingest_sync_now",
        "ingest-health",
        "Api Ingest Sync Now",
        "api_ingest_sync_now_api_ingest_sync_now_post",
    ),
    ApiOperation(
        "GET",
        "/api/insights/drift",
        "get_api_insights_drift",
        "insights",
        "Taste drift series",
        "drift_api_insights_drift_get",
    ),
    ApiOperation(
        "GET",
        "/api/insights/mood-journey",
        "get_api_insights_mood_journey",
        "insights",
        "Month-by-month mood mix",
        "mood_journey_api_insights_mood_journey_get",
    ),
    ApiOperation(
        "GET",
        "/api/insights/session",
        "get_api_insights_session",
        "insights",
        "One session's plays, in order",
        "session_detail_api_insights_session_get",
    ),
    ApiOperation(
        "GET",
        "/api/insights/sessions",
        "get_api_insights_sessions",
        "insights",
        "Listening sessions and their openers",
        "sessions_api_insights_sessions_get",
    ),
    ApiOperation(
        "GET",
        "/api/insights/taste-drift",
        "get_api_insights_taste_drift",
        "ui",
        "Insights Taste Drift",
        "insights_taste_drift_api_insights_taste_drift_get",
    ),
    ApiOperation(
        "GET",
        "/api/insights/vibe-search",
        "get_api_insights_vibe_search",
        "insights",
        "Search the semantic vibe space",
        "vibe_search_api_insights_vibe_search_get",
    ),
    ApiOperation(
        "GET",
        "/api/memory",
        "get_api_memory",
        "ui",
        "List Memories",
        "list_memories_api_memory_get",
    ),
    ApiOperation(
        "POST",
        "/api/memory",
        "post_api_memory",
        "ui",
        "Create Memory",
        "create_memory_api_memory_post",
    ),
    ApiOperation(
        "POST",
        "/api/memory/merge",
        "post_api_memory_merge",
        "ui",
        "Merge Memories",
        "merge_memories_api_memory_merge_post",
    ),
    ApiOperation(
        "DELETE",
        "/api/memory/{memory_id}",
        "delete_api_memory_memory_id",
        "ui",
        "Delete Memory",
        "delete_memory_api_memory__memory_id__delete",
    ),
    ApiOperation(
        "GET",
        "/api/memory/{memory_id}",
        "get_api_memory_memory_id",
        "ui",
        "Get Memory",
        "get_memory_api_memory__memory_id__get",
    ),
    ApiOperation(
        "PATCH",
        "/api/memory/{memory_id}",
        "patch_api_memory_memory_id",
        "ui",
        "Update Memory",
        "update_memory_api_memory__memory_id__patch",
    ),
    ApiOperation(
        "POST",
        "/api/memory/{memory_id}/pin",
        "post_api_memory_memory_id_pin",
        "ui",
        "Pin Memory",
        "pin_memory_api_memory__memory_id__pin_post",
    ),
    ApiOperation(
        "POST",
        "/api/memory/{memory_id}/restore",
        "post_api_memory_memory_id_restore",
        "ui",
        "Restore Memory",
        "restore_memory_api_memory__memory_id__restore_post",
    ),
    ApiOperation(
        "POST",
        "/api/memory/{memory_id}/retire",
        "post_api_memory_memory_id_retire",
        "ui",
        "Retire Memory",
        "retire_memory_api_memory__memory_id__retire_post",
    ),
    ApiOperation(
        "POST",
        "/api/memory/{memory_id}/unpin",
        "post_api_memory_memory_id_unpin",
        "ui",
        "Unpin Memory",
        "unpin_memory_api_memory__memory_id__unpin_post",
    ),
    ApiOperation(
        "GET",
        "/api/models",
        "get_api_models",
        "models",
        "List available models across providers",
        "list_available_models_api_models_get",
    ),
    ApiOperation(
        "GET",
        "/api/patterns/hourly",
        "get_api_patterns_hourly",
        "analytics",
        "Hourly listening patterns",
        "get_hourly_patterns_api_patterns_hourly_get",
    ),
    ApiOperation(
        "GET",
        "/api/platforms",
        "get_api_platforms",
        "analytics",
        "Platform usage breakdown",
        "get_platform_breakdown_api_platforms_get",
    ),
    ApiOperation(
        "GET",
        "/api/platforms/families",
        "get_api_platforms_families",
        "analytics",
        "Platform usage grouped into device families",
        "get_platform_families_api_platforms_families_get",
    ),
    ApiOperation(
        "POST",
        "/api/quiz/export",
        "post_api_quiz_export",
        "quiz",
        "Export quiz recommendations to Spotify",
        "export_quiz_playlist_api_quiz_export_post",
    ),
    ApiOperation(
        "GET",
        "/api/quiz/questions",
        "get_api_quiz_questions",
        "quiz",
        "Get 5 interactive vibe quiz scenario questions",
        "get_quiz_questions_api_quiz_questions_get",
    ),
    ApiOperation(
        "POST",
        "/api/quiz/submit",
        "post_api_quiz_submit",
        "quiz",
        "Submit quiz choices & compute archetype",
        "submit_quiz_api_quiz_submit_post",
    ),
    ApiOperation(
        "GET",
        "/api/recommend/discover-stats",
        "get_api_recommend_discover_stats",
        "recommend",
        "Discover hub live listening and coverage stats",
        "discover_stats_api_recommend_discover_stats_get",
    ),
    ApiOperation(
        "POST",
        "/api/recommend/dismiss",
        "post_api_recommend_dismiss",
        "recommend",
        "Don't show me again",
        "dismiss_api_recommend_dismiss_post",
    ),
    ApiOperation(
        "POST",
        "/api/recommend/feedback",
        "post_api_recommend_feedback",
        "ui",
        "Recommend Feedback",
        "recommend_feedback_api_recommend_feedback_post",
    ),
    ApiOperation(
        "GET",
        "/api/recommend/for-you",
        "get_api_recommend_for_you",
        "recommend",
        "Taste-ranked picks with explanations",
        "for_you_api_recommend_for_you_get",
    ),
    ApiOperation(
        "GET",
        "/api/recommend/listening-seeds",
        "get_api_recommend_listening_seeds",
        "recommend",
        "Most-listened tracks or artists by time window",
        "listening_seeds_api_recommend_listening_seeds_get",
    ),
    ApiOperation(
        "GET",
        "/api/recommend/loop-state",
        "get_api_recommend_loop_state",
        "recommend",
        "How feedback currently bends the ranking",
        "loop_state_api_recommend_loop_state_get",
    ),
    ApiOperation(
        "POST",
        "/api/recommend/similar-reasoning",
        "post_api_recommend_similar_reasoning",
        "recommend",
        "Heavy-reasoning LLM + Hindsight memory similar songs",
        "similar_reasoning_api_recommend_similar_reasoning_post",
    ),
    ApiOperation(
        "GET",
        "/api/search",
        "get_api_search",
        "analytics",
        "Search tracks, artists, albums and playlists",
        "search_catalog_api_search_get",
    ),
    ApiOperation(
        "GET",
        "/api/spotify/broker-status",
        "get_api_spotify_broker_status",
        "spotify",
        "Report Appwrite Spotify broker status and A-11 scopes",
        "spotify_broker_status_api_spotify_broker_status_get",
    ),
    ApiOperation(
        "GET",
        "/api/spotify/callback",
        "get_api_spotify_callback",
        "spotify",
        "Handle Spotify OAuth callback",
        "spotify_callback_api_spotify_callback_get",
    ),
    ApiOperation(
        "GET",
        "/api/spotify/capabilities",
        "get_api_spotify_capabilities",
        "spotify",
        "Which affordances the measured scopes enable, and why not (A-11)",
        "spotify_capabilities_api_spotify_capabilities_get",
    ),
    ApiOperation(
        "GET",
        "/api/spotify/connect",
        "get_api_spotify_connect",
        "spotify",
        "Connect Spotify via the Appwrite broker or PKCE",
        "spotify_connect_api_spotify_connect_get",
    ),
    ApiOperation(
        "GET",
        "/api/spotify/connection",
        "get_api_spotify_connection",
        "spotify",
        "The Spotify connection's measured state",
        "spotify_connection_state_api_spotify_connection_get",
    ),
    ApiOperation(
        "POST",
        "/api/spotify/disconnect",
        "post_api_spotify_disconnect",
        "spotify",
        "Forget the active account's stored token",
        "spotify_disconnect_api_spotify_disconnect_post",
    ),
    ApiOperation(
        "POST",
        "/api/spotify/like/bulk",
        "post_api_spotify_like_bulk",
        "player",
        "Player Bulk Like Tracks",
        "player_bulk_like_tracks_api_spotify_like_bulk_post",
    ),
    ApiOperation(
        "GET",
        "/api/spotify/login",
        "get_api_spotify_login",
        "spotify",
        "Redirect to Spotify authorization URL",
        "spotify_login_api_spotify_login_get",
    ),
    ApiOperation(
        "GET",
        "/api/spotify/me",
        "get_api_spotify_me",
        "spotify",
        "Call Spotify /v1/me with the owner's token",
        "spotify_me_api_spotify_me_get",
    ),
    ApiOperation(
        "POST",
        "/api/spotify/player/command",
        "post_api_spotify_player_command",
        "player",
        "Player Command",
        "player_command_api_spotify_player_command_post",
    ),
    ApiOperation(
        "GET",
        "/api/spotify/player/devices",
        "get_api_spotify_player_devices",
        "player",
        "Player Devices",
        "player_devices_api_spotify_player_devices_get",
    ),
    ApiOperation(
        "GET",
        "/api/spotify/player/features",
        "get_api_spotify_player_features",
        "player",
        "Player Features",
        "player_features_api_spotify_player_features_get",
    ),
    ApiOperation(
        "DELETE",
        "/api/spotify/player/like",
        "delete_api_spotify_player_like",
        "player",
        "Player Unlike Track",
        "player_unlike_track_api_spotify_player_like_delete",
    ),
    ApiOperation(
        "PUT",
        "/api/spotify/player/like",
        "put_api_spotify_player_like",
        "player",
        "Player Like Track",
        "player_like_track_api_spotify_player_like_put",
    ),
    ApiOperation(
        "GET",
        "/api/spotify/player/saved",
        "get_api_spotify_player_saved",
        "player",
        "Player Saved Tracks",
        "player_saved_tracks_api_spotify_player_saved_get",
    ),
    ApiOperation(
        "GET",
        "/api/spotify/player/state",
        "get_api_spotify_player_state",
        "player",
        "Player State",
        "player_state_api_spotify_player_state_get",
    ),
    ApiOperation(
        "GET",
        "/api/spotify/player/token",
        "get_api_spotify_player_token",
        "player",
        "Player Token",
        "player_token_api_spotify_player_token_get",
    ),
    ApiOperation(
        "POST",
        "/api/spotify/playlists/create",
        "post_api_spotify_playlists_create",
        "player",
        "Create Owner Playlist",
        "create_owner_playlist_api_spotify_playlists_create_post",
    ),
    ApiOperation(
        "POST",
        "/api/spotify/playlists/export",
        "post_api_spotify_playlists_export",
        "spotify",
        "Export a curated playlist to Spotify account",
        "export_playlist_endpoint_api_spotify_playlists_export_post",
    ),
    ApiOperation(
        "GET",
        "/api/spotify/playlists/mine",
        "get_api_spotify_playlists_mine",
        "player",
        "List Owner Playlists",
        "list_owner_playlists_api_spotify_playlists_mine_get",
    ),
    ApiOperation(
        "POST",
        "/api/spotify/playlists/prompt",
        "post_api_spotify_playlists_prompt",
        "player",
        "Create Prompted Playlist",
        "create_prompted_playlist_api_spotify_playlists_prompt_post",
    ),
    ApiOperation(
        "GET",
        "/api/spotify/playlists/prompt/examples",
        "get_api_spotify_playlists_prompt_examples",
        "player",
        "Prompted Playlist Examples",
        "prompted_playlist_examples_api_spotify_playlists_prompt_examples_get",
    ),
    ApiOperation(
        "POST",
        "/api/spotify/playlists/sync-local/{playlist_id}",
        "post_api_spotify_playlists_sync_local_playlist_id",
        "spotify",
        "Push a locally saved curated playlist to Spotify",
        "sync_local_playlist_to_spotify_api_spotify_playlists_sync_local__playlist_id__post",
    ),
    ApiOperation(
        "GET",
        "/api/spotify/playlists/sync-status",
        "get_api_spotify_playlists_sync_status",
        "spotify",
        "Get scheduled auto-sync status",
        "get_playlist_sync_status_api_spotify_playlists_sync_status_get",
    ),
    ApiOperation(
        "POST",
        "/api/spotify/playlists/trigger-sync",
        "post_api_spotify_playlists_trigger_sync",
        "spotify",
        "Trigger immediate playlist auto-sync",
        "trigger_playlist_sync_api_spotify_playlists_trigger_sync_post",
    ),
    ApiOperation(
        "POST",
        "/api/spotify/playlists/{playlist_id}/refine",
        "post_api_spotify_playlists_playlist_id_refine",
        "player",
        "Refine Prompted Playlist",
        "refine_prompted_playlist_api_spotify_playlists__playlist_id__refine_post",
    ),
    ApiOperation(
        "POST",
        "/api/spotify/playlists/{playlist_id}/rename",
        "post_api_spotify_playlists_playlist_id_rename",
        "player",
        "Rename Owner Playlist",
        "rename_owner_playlist_api_spotify_playlists__playlist_id__rename_post",
    ),
    ApiOperation(
        "POST",
        "/api/spotify/playlists/{playlist_id}/tracks",
        "post_api_spotify_playlists_playlist_id_tracks",
        "player",
        "Add Tracks To Owner Playlist",
        "add_tracks_to_owner_playlist_api_spotify_playlists__playlist_id__tracks_post",
    ),
    ApiOperation(
        "GET",
        "/api/spotify/refresh",
        "get_api_spotify_refresh",
        "spotify",
        "Refresh the Spotify access token",
        "spotify_refresh_get",
    ),
    ApiOperation(
        "POST",
        "/api/spotify/refresh",
        "post_api_spotify_refresh",
        "spotify",
        "Refresh the Spotify access token",
        "spotify_refresh_post",
    ),
    ApiOperation(
        "GET",
        "/api/spotify/scope-probe",
        "get_api_spotify_scope_probe",
        "spotify",
        "Probe the owner's token: refresh, /v1/me, granted scopes (A-11)",
        "spotify_scope_probe_api_spotify_scope_probe_get",
    ),
    ApiOperation(
        "GET",
        "/api/spotify/sync-status",
        "get_api_spotify_sync_status",
        "spotify",
        "Get Spotify sync status",
        "get_playlist_sync_status_api_spotify_sync_status_get",
    ),
    ApiOperation(
        "GET",
        "/api/stats",
        "get_api_stats",
        "analytics",
        "Aggregated listening stats for a date range",
        "get_stats_api_stats_get",
    ),
    ApiOperation(
        "GET",
        "/api/summary",
        "get_api_summary",
        "analytics",
        "Dashboard summary — combined stats for the overview page",
        "get_dashboard_summary_api_summary_get",
    ),
    ApiOperation(
        "GET",
        "/api/system/build",
        "get_api_system_build",
        "system",
        "Build date, roadmap progress and critic gate",
        "get_build_info_api_system_build_get",
    ),
    ApiOperation(
        "POST",
        "/api/system/cache/flush",
        "post_api_system_cache_flush",
        "system",
        "Flush analytical query cache",
        "flush_query_cache_api_system_cache_flush_post",
    ),
    ApiOperation(
        "GET",
        "/api/system/cost",
        "get_api_system_cost",
        "system",
        "The month's cost, the budget alerts and the spend brake",
        "get_cost_report_api_system_cost_get",
    ),
    ApiOperation(
        "GET",
        "/api/system/learning",
        "get_api_system_learning",
        "system",
        "Get the continuous learning loop status",
        "get_learning_status_api_system_learning_get",
    ),
    ApiOperation(
        "POST",
        "/api/system/learning/run/{job}",
        "post_api_system_learning_run_job",
        "system",
        "Run one learning job now",
        "run_learning_job_api_system_learning_run__job__post",
    ),
    ApiOperation(
        "DELETE",
        "/api/system/llm",
        "delete_api_system_llm",
        "llm",
        "Clear the runtime selection",
        "clear_runtime_llm_api_system_llm_delete",
    ),
    ApiOperation(
        "GET",
        "/api/system/llm",
        "get_api_system_llm",
        "llm",
        "Get the LLM provider registry and current selection",
        "get_runtime_llm_api_system_llm_get",
    ),
    ApiOperation(
        "POST",
        "/api/system/llm",
        "post_api_system_llm",
        "llm",
        "Set the runtime LLM provider/model",
        "set_runtime_llm_api_system_llm_post",
    ),
    ApiOperation(
        "GET",
        "/api/system/llm/health",
        "get_api_system_llm_health",
        "llm",
        "Probe the three chat rails and report reachability",
        "rail_health_api_system_llm_health_get",
    ),
    ApiOperation(
        "POST",
        "/api/system/llm/key/clear",
        "post_api_system_llm_key_clear",
        "llm",
        "Forget a stored provider API key",
        "clear_runtime_llm_key_api_system_llm_key_clear_post",
    ),
    ApiOperation(
        "POST",
        "/api/system/llm/test",
        "post_api_system_llm_test",
        "llm",
        "Probe the selected LLM rail",
        "test_runtime_llm_api_system_llm_test_post",
    ),
    ApiOperation(
        "GET",
        "/api/system/scheduler",
        "get_api_system_scheduler",
        "system",
        "Get background scheduler status",
        "get_scheduler_status_api_system_scheduler_get",
    ),
    ApiOperation(
        "GET",
        "/api/system/status",
        "get_api_system_status",
        "system",
        "Get system telemetry & cache status",
        "get_system_status_api_system_status_get",
    ),
    ApiOperation(
        "GET",
        "/api/system/trace/{correlation_id}",
        "get_api_system_trace_correlation_id",
        "observability",
        "Every span recorded for one correlation id",
        "trace_api_system_trace__correlation_id__get",
    ),
    ApiOperation(
        "GET",
        "/api/system/traces",
        "get_api_system_traces",
        "observability",
        "Correlation ids of recent requests",
        "recent_traces_api_system_traces_get",
    ),
    ApiOperation(
        "GET",
        "/api/taste/candidates",
        "get_api_taste_candidates",
        "taste",
        "Tracks ranked against the taste profile",
        "taste_candidates_api_taste_candidates_get",
    ),
    ApiOperation(
        "POST",
        "/api/taste/ingest",
        "post_api_taste_ingest",
        "taste",
        "Run every ingest job that is due",
        "run_ingest_api_taste_ingest_post",
    ),
    ApiOperation(
        "GET",
        "/api/taste/profile",
        "get_api_taste_profile",
        "taste",
        "Current taste profile",
        "taste_profile_api_taste_profile_get",
    ),
    ApiOperation(
        "POST",
        "/api/taste/recompute",
        "post_api_taste_recompute",
        "taste",
        "Recompute the taste profile",
        "recompute_taste_api_taste_recompute_post",
    ),
    ApiOperation(
        "GET",
        "/api/taste/runs",
        "get_api_taste_runs",
        "taste",
        "Learning/ingest job audit trail",
        "learning_runs_api_taste_runs_get",
    ),
    ApiOperation(
        "GET",
        "/api/taste/snapshots",
        "get_api_taste_snapshots",
        "taste",
        "Per-period listening snapshots and drift",
        "taste_snapshots_api_taste_snapshots_get",
    ),
    ApiOperation(
        "POST",
        "/api/taste/snapshots/build",
        "post_api_taste_snapshots_build",
        "taste",
        "Backfill period snapshots",
        "build_snapshots_api_taste_snapshots_build_post",
    ),
    ApiOperation(
        "GET",
        "/api/taste/sync-state",
        "get_api_taste_sync_state",
        "taste",
        "Per-source ingest cursors",
        "sync_state_api_taste_sync_state_get",
    ),
    ApiOperation(
        "GET",
        "/api/top-artists",
        "get_api_top_artists",
        "analytics",
        "Top artists for a trailing period",
        "get_top_artists_api_top_artists_get",
    ),
    ApiOperation(
        "GET",
        "/api/top-tracks",
        "get_api_top_tracks",
        "analytics",
        "Top tracks for a trailing period",
        "get_top_tracks_api_top_tracks_get",
    ),
    ApiOperation(
        "GET",
        "/api/trends/daily",
        "get_api_trends_daily",
        "analytics",
        "Daily listening trend",
        "get_daily_trend_api_trends_daily_get",
    ),
    ApiOperation(
        "GET",
        "/api/ui/oembed",
        "get_api_ui_oembed",
        "ui",
        "Oembed Proxy",
        "oembed_proxy_api_ui_oembed_get",
    ),
    ApiOperation(
        "GET",
        "/api/ui/recommend/tracks",
        "get_api_ui_recommend_tracks",
        "ui",
        "Seed Tracks",
        "seed_tracks_api_ui_recommend_tracks_get",
    ),
    ApiOperation(
        "GET",
        "/api/visualizer/sample-tracks",
        "get_api_visualizer_sample_tracks",
        "visualizer",
        "Fetch sample tracks for audio visualizer",
        "get_sample_tracks_api_visualizer_sample_tracks_get",
    ),
    ApiOperation(
        "GET",
        "/api/visualizer/track-features/{track_id}",
        "get_api_visualizer_track_features_track_id",
        "visualizer",
        "Get audio features for visualizer",
        "get_track_visualizer_features_api_visualizer_track_features__track_id__get",
    ),
    ApiOperation(
        "GET",
        "/callback",
        "get_callback",
        "spotify",
        "Handle Spotify OAuth callback (root)",
        "root_spotify_callback_callback_get",
    ),
    ApiOperation(
        "GET",
        "/login",
        "get_login",
        "spotify",
        "Redirect to Spotify authorization (root)",
        "root_spotify_login_login_get",
    ),
    ApiOperation("GET", "/status", "get_status", "", "Status", "status_status_get"),
)

# Every documented path, mapped to the HTTP methods the app serves.
API_PATHS: dict[str, tuple[str, ...]] = {
    "/api/chat/history": ("get",),
    "/api/chat/query": ("post",),
    "/api/chat/recommend": ("post",),
    "/api/chat/sessions": ("get",),
    "/api/chat/sessions/stats": ("get",),
    "/api/chat/sessions/{session_id}": ("delete",),
    "/api/chat/settings": ("delete", "get", "put"),
    "/api/chat/stream": ("get", "post"),
    "/api/chat/suggestions": ("get",),
    "/api/chat/thread": ("get",),
    "/api/chat/thread/new": ("post",),
    "/api/chat/threads": ("get",),
    "/api/compatibility/blend": ("post",),
    "/api/compatibility/compare/{user_a_id}/{user_b_id}": ("get",),
    "/api/compatibility/profiles": ("get",),
    "/api/cultural/references": ("get",),
    "/api/cultural/report": ("get",),
    "/api/cultural/scrape-now": ("post",),
    "/api/enrich": ("post",),
    "/api/enrich/history": ("get",),
    "/api/enrich/status/{job_id}": ("get",),
    "/api/enrichment/audio": ("post",),
    "/api/feedback/recent": ("get",),
    "/api/feedback/summary": ("get",),
    "/api/feedback/track": ("post",),
    "/api/gdpr/data": ("delete", "get"),
    "/api/genres": ("get",),
    "/api/hindsight/status": ("get",),
    "/api/hindsight/synthesize": ("post",),
    "/api/hindsight/synthesize/status": ("get",),
    "/api/ingest/sync-now": ("post",),
    "/api/insights/drift": ("get",),
    "/api/insights/mood-journey": ("get",),
    "/api/insights/session": ("get",),
    "/api/insights/sessions": ("get",),
    "/api/insights/taste-drift": ("get",),
    "/api/insights/vibe-search": ("get",),
    "/api/memory": ("get", "post"),
    "/api/memory/merge": ("post",),
    "/api/memory/{memory_id}": ("delete", "get", "patch"),
    "/api/memory/{memory_id}/pin": ("post",),
    "/api/memory/{memory_id}/restore": ("post",),
    "/api/memory/{memory_id}/retire": ("post",),
    "/api/memory/{memory_id}/unpin": ("post",),
    "/api/models": ("get",),
    "/api/patterns/hourly": ("get",),
    "/api/platforms": ("get",),
    "/api/platforms/families": ("get",),
    "/api/quiz/export": ("post",),
    "/api/quiz/questions": ("get",),
    "/api/quiz/submit": ("post",),
    "/api/recommend/discover-stats": ("get",),
    "/api/recommend/dismiss": ("post",),
    "/api/recommend/feedback": ("post",),
    "/api/recommend/for-you": ("get",),
    "/api/recommend/listening-seeds": ("get",),
    "/api/recommend/loop-state": ("get",),
    "/api/recommend/similar-reasoning": ("post",),
    "/api/search": ("get",),
    "/api/spotify/broker-status": ("get",),
    "/api/spotify/callback": ("get",),
    "/api/spotify/capabilities": ("get",),
    "/api/spotify/connect": ("get",),
    "/api/spotify/connection": ("get",),
    "/api/spotify/disconnect": ("post",),
    "/api/spotify/like/bulk": ("post",),
    "/api/spotify/login": ("get",),
    "/api/spotify/me": ("get",),
    "/api/spotify/player/command": ("post",),
    "/api/spotify/player/devices": ("get",),
    "/api/spotify/player/features": ("get",),
    "/api/spotify/player/like": ("delete", "put"),
    "/api/spotify/player/saved": ("get",),
    "/api/spotify/player/state": ("get",),
    "/api/spotify/player/token": ("get",),
    "/api/spotify/playlists/create": ("post",),
    "/api/spotify/playlists/export": ("post",),
    "/api/spotify/playlists/mine": ("get",),
    "/api/spotify/playlists/prompt": ("post",),
    "/api/spotify/playlists/prompt/examples": ("get",),
    "/api/spotify/playlists/sync-local/{playlist_id}": ("post",),
    "/api/spotify/playlists/sync-status": ("get",),
    "/api/spotify/playlists/trigger-sync": ("post",),
    "/api/spotify/playlists/{playlist_id}/refine": ("post",),
    "/api/spotify/playlists/{playlist_id}/rename": ("post",),
    "/api/spotify/playlists/{playlist_id}/tracks": ("post",),
    "/api/spotify/refresh": ("get", "post"),
    "/api/spotify/scope-probe": ("get",),
    "/api/spotify/sync-status": ("get",),
    "/api/stats": ("get",),
    "/api/summary": ("get",),
    "/api/system/build": ("get",),
    "/api/system/cache/flush": ("post",),
    "/api/system/cost": ("get",),
    "/api/system/learning": ("get",),
    "/api/system/learning/run/{job}": ("post",),
    "/api/system/llm": ("delete", "get", "post"),
    "/api/system/llm/health": ("get",),
    "/api/system/llm/key/clear": ("post",),
    "/api/system/llm/test": ("post",),
    "/api/system/scheduler": ("get",),
    "/api/system/status": ("get",),
    "/api/system/trace/{correlation_id}": ("get",),
    "/api/system/traces": ("get",),
    "/api/taste/candidates": ("get",),
    "/api/taste/ingest": ("post",),
    "/api/taste/profile": ("get",),
    "/api/taste/recompute": ("post",),
    "/api/taste/runs": ("get",),
    "/api/taste/snapshots": ("get",),
    "/api/taste/snapshots/build": ("post",),
    "/api/taste/sync-state": ("get",),
    "/api/top-artists": ("get",),
    "/api/top-tracks": ("get",),
    "/api/trends/daily": ("get",),
    "/api/ui/oembed": ("get",),
    "/api/ui/recommend/tracks": ("get",),
    "/api/visualizer/sample-tracks": ("get",),
    "/api/visualizer/track-features/{track_id}": ("get",),
    "/callback": ("get",),
    "/login": ("get",),
    "/status": ("get",),
}

DEFAULT_BASE_URL = "http://localhost:8765"


class Client:
    """A client for exactly the paths in :data:`API_PATHS`.

    ``base_url`` is joined with the documented paths; ``http_client`` injects an
    existing ``httpx.Client`` whose transport is used as-is (a ``MockTransport``
    in tests, a ``TestClient`` in-process) — an injected client is the caller's
    to close.
    """

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        *,
        http_client: httpx.Client | None = None,
        headers: dict[str, str] | None = None,
        timeout: float = 30.0,
        follow_redirects: bool = True,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.headers = dict(headers or {})
        self._owns_http = http_client is None
        self.http = (
            http_client
            if http_client is not None
            else httpx.Client(
                headers=self.headers or None,
                timeout=timeout,
                follow_redirects=follow_redirects,
            )
        )

    def close(self) -> None:
        """Close the underlying client when this object created it."""
        if self._owns_http:
            self.http.close()

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def url(self, path: str, **path_params: object) -> str:
        """The absolute URL for a *documented* path (undocumented raises)."""
        if path not in API_PATHS:
            raise KeyError(
                f"{path!r} is not in the app's OpenAPI document; regenerate "
                "the client (scripts/generate_api_client.py) if the route is new"
            )
        return self.base_url + path.format(**path_params)

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: Any = None,
        path_params: dict[str, object] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> httpx.Response:
        """Send one request to a documented path (``None`` values are dropped)."""
        query = {
            key: value for key, value in (params or {}).items() if value is not None
        }
        merged = {**self.headers, **(headers or {})}
        return self.http.request(
            method.upper(),
            self.url(path, **(path_params or {})),
            params=query or None,
            json=body,
            headers=merged or None,
            timeout=timeout,
        )

    def get_api_chat_history(
        self, *, params: GetApiChatHistoryQuery | None = None
    ) -> httpx.Response:
        """``GET /api/chat/history`` — Chat History"""
        return self.request("GET", "/api/chat/history", params=params)

    def post_api_chat_query(self, *, body: "ChatQueryRequest") -> httpx.Response:
        """``POST /api/chat/query`` — Chat Query"""
        return self.request("POST", "/api/chat/query", body=body)

    def post_api_chat_recommend(self, *, body: "RecommendRequest") -> httpx.Response:
        """``POST /api/chat/recommend`` — Chat Recommend"""
        return self.request("POST", "/api/chat/recommend", body=body)

    def get_api_chat_sessions(
        self, *, params: GetApiChatSessionsQuery | None = None
    ) -> httpx.Response:
        """``GET /api/chat/sessions`` — List durable chat sessions"""
        return self.request("GET", "/api/chat/sessions", params=params)

    def get_api_chat_sessions_stats(self) -> httpx.Response:
        """``GET /api/chat/sessions/stats`` — Chat store statistics"""
        return self.request("GET", "/api/chat/sessions/stats")

    def delete_api_chat_sessions_session_id(self, session_id: str) -> httpx.Response:
        """``DELETE /api/chat/sessions/{session_id}`` — Delete a chat session"""
        return self.request(
            "DELETE",
            "/api/chat/sessions/{session_id}",
            path_params={"session_id": session_id},
        )

    def delete_api_chat_settings(self) -> httpx.Response:
        """``DELETE /api/chat/settings`` — Reset chatbox preferences to defaults"""
        return self.request("DELETE", "/api/chat/settings")

    def get_api_chat_settings(self) -> httpx.Response:
        """``GET /api/chat/settings`` — Read persisted chatbox preferences"""
        return self.request("GET", "/api/chat/settings")

    def put_api_chat_settings(self) -> httpx.Response:
        """``PUT /api/chat/settings`` — Update persisted chatbox preferences"""
        return self.request("PUT", "/api/chat/settings")

    def get_api_chat_stream(self, *, params: GetApiChatStreamQuery) -> httpx.Response:
        """``GET /api/chat/stream`` — Chat Stream Get"""
        return self.request("GET", "/api/chat/stream", params=params)

    def post_api_chat_stream(self, *, body: "ChatQueryRequest") -> httpx.Response:
        """``POST /api/chat/stream`` — Chat Stream Post"""
        return self.request("POST", "/api/chat/stream", body=body)

    def get_api_chat_suggestions(
        self, *, params: GetApiChatSuggestionsQuery | None = None
    ) -> httpx.Response:
        """``GET /api/chat/suggestions`` — Welcome chips built from real listening data"""
        return self.request("GET", "/api/chat/suggestions", params=params)

    def get_api_chat_thread(
        self, *, params: GetApiChatThreadQuery | None = None
    ) -> httpx.Response:
        """``GET /api/chat/thread`` — The owner's current chat thread and its messages"""
        return self.request("GET", "/api/chat/thread", params=params)

    def post_api_chat_thread_new(self) -> httpx.Response:
        """``POST /api/chat/thread/new`` — Mint a new thread in the owner's keyspace"""
        return self.request("POST", "/api/chat/thread/new")

    def get_api_chat_threads(
        self, *, params: GetApiChatThreadsQuery | None = None
    ) -> httpx.Response:
        """``GET /api/chat/threads`` — List the owner's chat threads, newest first"""
        return self.request("GET", "/api/chat/threads", params=params)

    def post_api_compatibility_blend(self, *, body: "BlendRequest") -> httpx.Response:
        """``POST /api/compatibility/blend`` — Generate joint AI blend playlist"""
        return self.request("POST", "/api/compatibility/blend", body=body)

    def get_api_compatibility_compare_user_a_id_user_b_id(
        self, user_a_id: int, user_b_id: int
    ) -> httpx.Response:
        """``GET /api/compatibility/compare/{user_a_id}/{user_b_id}`` — Compare listening taste overlap"""
        return self.request(
            "GET",
            "/api/compatibility/compare/{user_a_id}/{user_b_id}",
            path_params={"user_a_id": user_a_id, "user_b_id": user_b_id},
        )

    def get_api_compatibility_profiles(self) -> httpx.Response:
        """``GET /api/compatibility/profiles`` — List available user profiles"""
        return self.request("GET", "/api/compatibility/profiles")

    def get_api_cultural_references(
        self, *, params: GetApiCulturalReferencesQuery | None = None
    ) -> httpx.Response:
        """``GET /api/cultural/references`` — List stored cultural references"""
        return self.request("GET", "/api/cultural/references", params=params)

    def get_api_cultural_report(self) -> httpx.Response:
        """``GET /api/cultural/report`` — Get AI Cultural Trend Overlap report"""
        return self.request("GET", "/api/cultural/report")

    def post_api_cultural_scrape_now(
        self, *, params: PostApiCulturalScrapeNowQuery | None = None
    ) -> httpx.Response:
        """``POST /api/cultural/scrape-now`` — Trigger immediate multi-source scraper run"""
        return self.request("POST", "/api/cultural/scrape-now", params=params)

    def post_api_enrich(
        self, *, body: Union["EnrichStartRequest", None] | None = None
    ) -> httpx.Response:
        """``POST /api/enrich`` — Start Enrichment"""
        return self.request("POST", "/api/enrich", body=body)

    def get_api_enrich_history(self) -> httpx.Response:
        """``GET /api/enrich/history`` — Get Enrichment History"""
        return self.request("GET", "/api/enrich/history")

    def get_api_enrich_status_job_id(self, job_id: str) -> httpx.Response:
        """``GET /api/enrich/status/{job_id}`` — Get Enrichment Status"""
        return self.request(
            "GET", "/api/enrich/status/{job_id}", path_params={"job_id": job_id}
        )

    def post_api_enrichment_audio(
        self, *, body: Union["AudioEnrichmentRequest", None] | None = None
    ) -> httpx.Response:
        """``POST /api/enrichment/audio`` — Enrich Audio"""
        return self.request("POST", "/api/enrichment/audio", body=body)

    def get_api_feedback_recent(
        self, *, params: GetApiFeedbackRecentQuery | None = None
    ) -> httpx.Response:
        """``GET /api/feedback/recent`` — Recent taste signals"""
        return self.request("GET", "/api/feedback/recent", params=params)

    def get_api_feedback_summary(
        self, *, params: GetApiFeedbackSummaryQuery | None = None
    ) -> httpx.Response:
        """``GET /api/feedback/summary`` — Taste-signal summary"""
        return self.request("GET", "/api/feedback/summary", params=params)

    def post_api_feedback_track(self, *, body: "TrackFeedback") -> httpx.Response:
        """``POST /api/feedback/track`` — Track Feedback"""
        return self.request("POST", "/api/feedback/track", body=body)

    def delete_api_gdpr_data(self) -> httpx.Response:
        """``DELETE /api/gdpr/data`` — Delete Gdpr Data"""
        return self.request("DELETE", "/api/gdpr/data")

    def get_api_gdpr_data(self) -> httpx.Response:
        """``GET /api/gdpr/data`` — Export Gdpr Data"""
        return self.request("GET", "/api/gdpr/data")

    def get_api_genres(
        self, *, params: GetApiGenresQuery | None = None
    ) -> httpx.Response:
        """``GET /api/genres`` — Genre distribution for a trailing period"""
        return self.request("GET", "/api/genres", params=params)

    def get_api_hindsight_status(self) -> httpx.Response:
        """``GET /api/hindsight/status`` — Hindsight Status"""
        return self.request("GET", "/api/hindsight/status")

    def post_api_hindsight_synthesize(
        self, *, body: Union["SynthesizeRequest", None] | None = None
    ) -> httpx.Response:
        """``POST /api/hindsight/synthesize`` — Synthesize Hindsight"""
        return self.request("POST", "/api/hindsight/synthesize", body=body)

    def get_api_hindsight_synthesize_status(
        self, *, params: GetApiHindsightSynthesizeStatusQuery | None = None
    ) -> httpx.Response:
        """``GET /api/hindsight/synthesize/status`` — Synthesize Status"""
        return self.request("GET", "/api/hindsight/synthesize/status", params=params)

    def post_api_ingest_sync_now(self) -> httpx.Response:
        """``POST /api/ingest/sync-now`` — Api Ingest Sync Now"""
        return self.request("POST", "/api/ingest/sync-now")

    def get_api_insights_drift(
        self, *, params: GetApiInsightsDriftQuery | None = None
    ) -> httpx.Response:
        """``GET /api/insights/drift`` — Taste drift series"""
        return self.request("GET", "/api/insights/drift", params=params)

    def get_api_insights_mood_journey(
        self, *, params: GetApiInsightsMoodJourneyQuery | None = None
    ) -> httpx.Response:
        """``GET /api/insights/mood-journey`` — Month-by-month mood mix"""
        return self.request("GET", "/api/insights/mood-journey", params=params)

    def get_api_insights_session(
        self, *, params: GetApiInsightsSessionQuery
    ) -> httpx.Response:
        """``GET /api/insights/session`` — One session's plays, in order"""
        return self.request("GET", "/api/insights/session", params=params)

    def get_api_insights_sessions(
        self, *, params: GetApiInsightsSessionsQuery | None = None
    ) -> httpx.Response:
        """``GET /api/insights/sessions`` — Listening sessions and their openers"""
        return self.request("GET", "/api/insights/sessions", params=params)

    def get_api_insights_taste_drift(
        self, *, params: GetApiInsightsTasteDriftQuery | None = None
    ) -> httpx.Response:
        """``GET /api/insights/taste-drift`` — Insights Taste Drift"""
        return self.request("GET", "/api/insights/taste-drift", params=params)

    def get_api_insights_vibe_search(
        self, *, params: GetApiInsightsVibeSearchQuery
    ) -> httpx.Response:
        """``GET /api/insights/vibe-search`` — Search the semantic vibe space"""
        return self.request("GET", "/api/insights/vibe-search", params=params)

    def get_api_memory(
        self, *, params: GetApiMemoryQuery | None = None
    ) -> httpx.Response:
        """``GET /api/memory`` — List Memories"""
        return self.request("GET", "/api/memory", params=params)

    def post_api_memory(self, *, body: "MemoryCreate") -> httpx.Response:
        """``POST /api/memory`` — Create Memory"""
        return self.request("POST", "/api/memory", body=body)

    def post_api_memory_merge(self, *, body: "MemoryMergeRequest") -> httpx.Response:
        """``POST /api/memory/merge`` — Merge Memories"""
        return self.request("POST", "/api/memory/merge", body=body)

    def delete_api_memory_memory_id(self, memory_id: int) -> httpx.Response:
        """``DELETE /api/memory/{memory_id}`` — Delete Memory"""
        return self.request(
            "DELETE", "/api/memory/{memory_id}", path_params={"memory_id": memory_id}
        )

    def get_api_memory_memory_id(self, memory_id: int) -> httpx.Response:
        """``GET /api/memory/{memory_id}`` — Get Memory"""
        return self.request(
            "GET", "/api/memory/{memory_id}", path_params={"memory_id": memory_id}
        )

    def patch_api_memory_memory_id(
        self, memory_id: int, *, body: "MemoryUpdate"
    ) -> httpx.Response:
        """``PATCH /api/memory/{memory_id}`` — Update Memory"""
        return self.request(
            "PATCH",
            "/api/memory/{memory_id}",
            path_params={"memory_id": memory_id},
            body=body,
        )

    def post_api_memory_memory_id_pin(self, memory_id: int) -> httpx.Response:
        """``POST /api/memory/{memory_id}/pin`` — Pin Memory"""
        return self.request(
            "POST", "/api/memory/{memory_id}/pin", path_params={"memory_id": memory_id}
        )

    def post_api_memory_memory_id_restore(self, memory_id: int) -> httpx.Response:
        """``POST /api/memory/{memory_id}/restore`` — Restore Memory"""
        return self.request(
            "POST",
            "/api/memory/{memory_id}/restore",
            path_params={"memory_id": memory_id},
        )

    def post_api_memory_memory_id_retire(self, memory_id: int) -> httpx.Response:
        """``POST /api/memory/{memory_id}/retire`` — Retire Memory"""
        return self.request(
            "POST",
            "/api/memory/{memory_id}/retire",
            path_params={"memory_id": memory_id},
        )

    def post_api_memory_memory_id_unpin(self, memory_id: int) -> httpx.Response:
        """``POST /api/memory/{memory_id}/unpin`` — Unpin Memory"""
        return self.request(
            "POST",
            "/api/memory/{memory_id}/unpin",
            path_params={"memory_id": memory_id},
        )

    def get_api_models(
        self, *, params: GetApiModelsQuery | None = None
    ) -> httpx.Response:
        """``GET /api/models`` — List available models across providers"""
        return self.request("GET", "/api/models", params=params)

    def get_api_patterns_hourly(self) -> httpx.Response:
        """``GET /api/patterns/hourly`` — Hourly listening patterns"""
        return self.request("GET", "/api/patterns/hourly")

    def get_api_platforms(self) -> httpx.Response:
        """``GET /api/platforms`` — Platform usage breakdown"""
        return self.request("GET", "/api/platforms")

    def get_api_platforms_families(self) -> httpx.Response:
        """``GET /api/platforms/families`` — Platform usage grouped into device families"""
        return self.request("GET", "/api/platforms/families")

    def post_api_quiz_export(self, *, body: "QuizSubmitRequest") -> httpx.Response:
        """``POST /api/quiz/export`` — Export quiz recommendations to Spotify"""
        return self.request("POST", "/api/quiz/export", body=body)

    def get_api_quiz_questions(self) -> httpx.Response:
        """``GET /api/quiz/questions`` — Get 5 interactive vibe quiz scenario questions"""
        return self.request("GET", "/api/quiz/questions")

    def post_api_quiz_submit(self, *, body: "QuizSubmitRequest") -> httpx.Response:
        """``POST /api/quiz/submit`` — Submit quiz choices & compute archetype"""
        return self.request("POST", "/api/quiz/submit", body=body)

    def get_api_recommend_discover_stats(self) -> httpx.Response:
        """``GET /api/recommend/discover-stats`` — Discover hub live listening and coverage stats"""
        return self.request("GET", "/api/recommend/discover-stats")

    def post_api_recommend_dismiss(self, *, body: "DismissRequest") -> httpx.Response:
        """``POST /api/recommend/dismiss`` — Don't show me again"""
        return self.request("POST", "/api/recommend/dismiss", body=body)

    def post_api_recommend_feedback(self, *, body: "FeedbackRequest") -> httpx.Response:
        """``POST /api/recommend/feedback`` — Recommend Feedback"""
        return self.request("POST", "/api/recommend/feedback", body=body)

    def get_api_recommend_for_you(
        self, *, params: GetApiRecommendForYouQuery | None = None
    ) -> httpx.Response:
        """``GET /api/recommend/for-you`` — Taste-ranked picks with explanations"""
        return self.request("GET", "/api/recommend/for-you", params=params)

    def get_api_recommend_listening_seeds(
        self, *, params: GetApiRecommendListeningSeedsQuery | None = None
    ) -> httpx.Response:
        """``GET /api/recommend/listening-seeds`` — Most-listened tracks or artists by time window"""
        return self.request("GET", "/api/recommend/listening-seeds", params=params)

    def get_api_recommend_loop_state(self) -> httpx.Response:
        """``GET /api/recommend/loop-state`` — How feedback currently bends the ranking"""
        return self.request("GET", "/api/recommend/loop-state")

    def post_api_recommend_similar_reasoning(
        self, *, body: "SimilarReasoningRequest"
    ) -> httpx.Response:
        """``POST /api/recommend/similar-reasoning`` — Heavy-reasoning LLM + Hindsight memory similar songs"""
        return self.request("POST", "/api/recommend/similar-reasoning", body=body)

    def get_api_search(self, *, params: GetApiSearchQuery) -> httpx.Response:
        """``GET /api/search`` — Search tracks, artists, albums and playlists"""
        return self.request("GET", "/api/search", params=params)

    def get_api_spotify_broker_status(
        self, *, params: GetApiSpotifyBrokerStatusQuery | None = None
    ) -> httpx.Response:
        """``GET /api/spotify/broker-status`` — Report Appwrite Spotify broker status and A-11 scopes"""
        return self.request("GET", "/api/spotify/broker-status", params=params)

    def get_api_spotify_callback(
        self, *, params: GetApiSpotifyCallbackQuery
    ) -> httpx.Response:
        """``GET /api/spotify/callback`` — Handle Spotify OAuth callback"""
        return self.request("GET", "/api/spotify/callback", params=params)

    def get_api_spotify_capabilities(self) -> httpx.Response:
        """``GET /api/spotify/capabilities`` — Which affordances the measured scopes enable, and why not (A-11)"""
        return self.request("GET", "/api/spotify/capabilities")

    def get_api_spotify_connect(
        self, *, params: GetApiSpotifyConnectQuery | None = None
    ) -> httpx.Response:
        """``GET /api/spotify/connect`` — Connect Spotify via the Appwrite broker or PKCE"""
        return self.request("GET", "/api/spotify/connect", params=params)

    def get_api_spotify_connection(
        self, *, params: GetApiSpotifyConnectionQuery | None = None
    ) -> httpx.Response:
        """``GET /api/spotify/connection`` — The Spotify connection's measured state"""
        return self.request("GET", "/api/spotify/connection", params=params)

    def post_api_spotify_disconnect(self) -> httpx.Response:
        """``POST /api/spotify/disconnect`` — Forget the active account's stored token"""
        return self.request("POST", "/api/spotify/disconnect")

    def post_api_spotify_like_bulk(self, *, body: "BulkLikeRequest") -> httpx.Response:
        """``POST /api/spotify/like/bulk`` — Player Bulk Like Tracks"""
        return self.request("POST", "/api/spotify/like/bulk", body=body)

    def get_api_spotify_login(
        self, *, params: GetApiSpotifyLoginQuery | None = None
    ) -> httpx.Response:
        """``GET /api/spotify/login`` — Redirect to Spotify authorization URL"""
        return self.request("GET", "/api/spotify/login", params=params)

    def get_api_spotify_me(self) -> httpx.Response:
        """``GET /api/spotify/me`` — Call Spotify /v1/me with the owner's token"""
        return self.request("GET", "/api/spotify/me")

    def post_api_spotify_player_command(
        self, *, body: "CommandRequest"
    ) -> httpx.Response:
        """``POST /api/spotify/player/command`` — Player Command"""
        return self.request("POST", "/api/spotify/player/command", body=body)

    def get_api_spotify_player_devices(self) -> httpx.Response:
        """``GET /api/spotify/player/devices`` — Player Devices"""
        return self.request("GET", "/api/spotify/player/devices")

    def get_api_spotify_player_features(
        self, *, params: GetApiSpotifyPlayerFeaturesQuery
    ) -> httpx.Response:
        """``GET /api/spotify/player/features`` — Player Features"""
        return self.request("GET", "/api/spotify/player/features", params=params)

    def delete_api_spotify_player_like(
        self,
        *,
        body: Union["LikeRequest", None] | None = None,
        params: DeleteApiSpotifyPlayerLikeQuery | None = None,
    ) -> httpx.Response:
        """``DELETE /api/spotify/player/like`` — Player Unlike Track"""
        return self.request(
            "DELETE", "/api/spotify/player/like", body=body, params=params
        )

    def put_api_spotify_player_like(self, *, body: "LikeRequest") -> httpx.Response:
        """``PUT /api/spotify/player/like`` — Player Like Track"""
        return self.request("PUT", "/api/spotify/player/like", body=body)

    def get_api_spotify_player_saved(
        self, *, params: GetApiSpotifyPlayerSavedQuery
    ) -> httpx.Response:
        """``GET /api/spotify/player/saved`` — Player Saved Tracks"""
        return self.request("GET", "/api/spotify/player/saved", params=params)

    def get_api_spotify_player_state(self) -> httpx.Response:
        """``GET /api/spotify/player/state`` — Player State"""
        return self.request("GET", "/api/spotify/player/state")

    def get_api_spotify_player_token(self) -> httpx.Response:
        """``GET /api/spotify/player/token`` — Player Token"""
        return self.request("GET", "/api/spotify/player/token")

    def post_api_spotify_playlists_create(
        self, *, body: "CreatePlaylistRequest"
    ) -> httpx.Response:
        """``POST /api/spotify/playlists/create`` — Create Owner Playlist"""
        return self.request("POST", "/api/spotify/playlists/create", body=body)

    def post_api_spotify_playlists_export(
        self, *, body: "ExportPlaylistRequest"
    ) -> httpx.Response:
        """``POST /api/spotify/playlists/export`` — Export a curated playlist to Spotify account"""
        return self.request("POST", "/api/spotify/playlists/export", body=body)

    def get_api_spotify_playlists_mine(
        self, *, params: GetApiSpotifyPlaylistsMineQuery | None = None
    ) -> httpx.Response:
        """``GET /api/spotify/playlists/mine`` — List Owner Playlists"""
        return self.request("GET", "/api/spotify/playlists/mine", params=params)

    def post_api_spotify_playlists_prompt(
        self, *, body: "PromptPlaylistRequest"
    ) -> httpx.Response:
        """``POST /api/spotify/playlists/prompt`` — Create Prompted Playlist"""
        return self.request("POST", "/api/spotify/playlists/prompt", body=body)

    def get_api_spotify_playlists_prompt_examples(self) -> httpx.Response:
        """``GET /api/spotify/playlists/prompt/examples`` — Prompted Playlist Examples"""
        return self.request("GET", "/api/spotify/playlists/prompt/examples")

    def post_api_spotify_playlists_sync_local_playlist_id(
        self, playlist_id: str
    ) -> httpx.Response:
        """``POST /api/spotify/playlists/sync-local/{playlist_id}`` — Push a locally saved curated playlist to Spotify"""
        return self.request(
            "POST",
            "/api/spotify/playlists/sync-local/{playlist_id}",
            path_params={"playlist_id": playlist_id},
        )

    def get_api_spotify_playlists_sync_status(self) -> httpx.Response:
        """``GET /api/spotify/playlists/sync-status`` — Get scheduled auto-sync status"""
        return self.request("GET", "/api/spotify/playlists/sync-status")

    def post_api_spotify_playlists_trigger_sync(
        self, *, params: PostApiSpotifyPlaylistsTriggerSyncQuery | None = None
    ) -> httpx.Response:
        """``POST /api/spotify/playlists/trigger-sync`` — Trigger immediate playlist auto-sync"""
        return self.request(
            "POST", "/api/spotify/playlists/trigger-sync", params=params
        )

    def post_api_spotify_playlists_playlist_id_refine(
        self, playlist_id: str, *, body: "RefinePlaylistRequest"
    ) -> httpx.Response:
        """``POST /api/spotify/playlists/{playlist_id}/refine`` — Refine Prompted Playlist"""
        return self.request(
            "POST",
            "/api/spotify/playlists/{playlist_id}/refine",
            path_params={"playlist_id": playlist_id},
            body=body,
        )

    def post_api_spotify_playlists_playlist_id_rename(
        self, playlist_id: str, *, body: "RenamePlaylistRequest"
    ) -> httpx.Response:
        """``POST /api/spotify/playlists/{playlist_id}/rename`` — Rename Owner Playlist"""
        return self.request(
            "POST",
            "/api/spotify/playlists/{playlist_id}/rename",
            path_params={"playlist_id": playlist_id},
            body=body,
        )

    def post_api_spotify_playlists_playlist_id_tracks(
        self, playlist_id: str, *, body: "AddPlaylistTracksRequest"
    ) -> httpx.Response:
        """``POST /api/spotify/playlists/{playlist_id}/tracks`` — Add Tracks To Owner Playlist"""
        return self.request(
            "POST",
            "/api/spotify/playlists/{playlist_id}/tracks",
            path_params={"playlist_id": playlist_id},
            body=body,
        )

    def get_api_spotify_refresh(self) -> httpx.Response:
        """``GET /api/spotify/refresh`` — Refresh the Spotify access token"""
        return self.request("GET", "/api/spotify/refresh")

    def post_api_spotify_refresh(self) -> httpx.Response:
        """``POST /api/spotify/refresh`` — Refresh the Spotify access token"""
        return self.request("POST", "/api/spotify/refresh")

    def get_api_spotify_scope_probe(
        self, *, params: GetApiSpotifyScopeProbeQuery | None = None
    ) -> httpx.Response:
        """``GET /api/spotify/scope-probe`` — Probe the owner's token: refresh, /v1/me, granted scopes (A-11)"""
        return self.request("GET", "/api/spotify/scope-probe", params=params)

    def get_api_spotify_sync_status(self) -> httpx.Response:
        """``GET /api/spotify/sync-status`` — Get Spotify sync status"""
        return self.request("GET", "/api/spotify/sync-status")

    def get_api_stats(
        self, *, params: GetApiStatsQuery | None = None
    ) -> httpx.Response:
        """``GET /api/stats`` — Aggregated listening stats for a date range"""
        return self.request("GET", "/api/stats", params=params)

    def get_api_summary(self) -> httpx.Response:
        """``GET /api/summary`` — Dashboard summary — combined stats for the overview page"""
        return self.request("GET", "/api/summary")

    def get_api_system_build(self) -> httpx.Response:
        """``GET /api/system/build`` — Build date, roadmap progress and critic gate"""
        return self.request("GET", "/api/system/build")

    def post_api_system_cache_flush(self) -> httpx.Response:
        """``POST /api/system/cache/flush`` — Flush analytical query cache"""
        return self.request("POST", "/api/system/cache/flush")

    def get_api_system_cost(
        self, *, params: GetApiSystemCostQuery | None = None
    ) -> httpx.Response:
        """``GET /api/system/cost`` — The month's cost, the budget alerts and the spend brake"""
        return self.request("GET", "/api/system/cost", params=params)

    def get_api_system_learning(self) -> httpx.Response:
        """``GET /api/system/learning`` — Get the continuous learning loop status"""
        return self.request("GET", "/api/system/learning")

    def post_api_system_learning_run_job(self, job: str) -> httpx.Response:
        """``POST /api/system/learning/run/{job}`` — Run one learning job now"""
        return self.request(
            "POST", "/api/system/learning/run/{job}", path_params={"job": job}
        )

    def delete_api_system_llm(self) -> httpx.Response:
        """``DELETE /api/system/llm`` — Clear the runtime selection"""
        return self.request("DELETE", "/api/system/llm")

    def get_api_system_llm(
        self, *, params: GetApiSystemLlmQuery | None = None
    ) -> httpx.Response:
        """``GET /api/system/llm`` — Get the LLM provider registry and current selection"""
        return self.request("GET", "/api/system/llm", params=params)

    def post_api_system_llm(self, *, body: "SelectionRequest") -> httpx.Response:
        """``POST /api/system/llm`` — Set the runtime LLM provider/model"""
        return self.request("POST", "/api/system/llm", body=body)

    def get_api_system_llm_health(self) -> httpx.Response:
        """``GET /api/system/llm/health`` — Probe the three chat rails and report reachability"""
        return self.request("GET", "/api/system/llm/health")

    def post_api_system_llm_key_clear(
        self, *, body: "ClearKeyRequest"
    ) -> httpx.Response:
        """``POST /api/system/llm/key/clear`` — Forget a stored provider API key"""
        return self.request("POST", "/api/system/llm/key/clear", body=body)

    def post_api_system_llm_test(self) -> httpx.Response:
        """``POST /api/system/llm/test`` — Probe the selected LLM rail"""
        return self.request("POST", "/api/system/llm/test")

    def get_api_system_scheduler(self) -> httpx.Response:
        """``GET /api/system/scheduler`` — Get background scheduler status"""
        return self.request("GET", "/api/system/scheduler")

    def get_api_system_status(self) -> httpx.Response:
        """``GET /api/system/status`` — Get system telemetry & cache status"""
        return self.request("GET", "/api/system/status")

    def get_api_system_trace_correlation_id(
        self, correlation_id: str
    ) -> httpx.Response:
        """``GET /api/system/trace/{correlation_id}`` — Every span recorded for one correlation id"""
        return self.request(
            "GET",
            "/api/system/trace/{correlation_id}",
            path_params={"correlation_id": correlation_id},
        )

    def get_api_system_traces(
        self, *, params: GetApiSystemTracesQuery | None = None
    ) -> httpx.Response:
        """``GET /api/system/traces`` — Correlation ids of recent requests"""
        return self.request("GET", "/api/system/traces", params=params)

    def get_api_taste_candidates(
        self, *, params: GetApiTasteCandidatesQuery | None = None
    ) -> httpx.Response:
        """``GET /api/taste/candidates`` — Tracks ranked against the taste profile"""
        return self.request("GET", "/api/taste/candidates", params=params)

    def post_api_taste_ingest(self) -> httpx.Response:
        """``POST /api/taste/ingest`` — Run every ingest job that is due"""
        return self.request("POST", "/api/taste/ingest")

    def get_api_taste_profile(
        self, *, params: GetApiTasteProfileQuery | None = None
    ) -> httpx.Response:
        """``GET /api/taste/profile`` — Current taste profile"""
        return self.request("GET", "/api/taste/profile", params=params)

    def post_api_taste_recompute(
        self, *, params: PostApiTasteRecomputeQuery | None = None
    ) -> httpx.Response:
        """``POST /api/taste/recompute`` — Recompute the taste profile"""
        return self.request("POST", "/api/taste/recompute", params=params)

    def get_api_taste_runs(
        self, *, params: GetApiTasteRunsQuery | None = None
    ) -> httpx.Response:
        """``GET /api/taste/runs`` — Learning/ingest job audit trail"""
        return self.request("GET", "/api/taste/runs", params=params)

    def get_api_taste_snapshots(
        self, *, params: GetApiTasteSnapshotsQuery | None = None
    ) -> httpx.Response:
        """``GET /api/taste/snapshots`` — Per-period listening snapshots and drift"""
        return self.request("GET", "/api/taste/snapshots", params=params)

    def post_api_taste_snapshots_build(
        self, *, params: PostApiTasteSnapshotsBuildQuery | None = None
    ) -> httpx.Response:
        """``POST /api/taste/snapshots/build`` — Backfill period snapshots"""
        return self.request("POST", "/api/taste/snapshots/build", params=params)

    def get_api_taste_sync_state(self) -> httpx.Response:
        """``GET /api/taste/sync-state`` — Per-source ingest cursors"""
        return self.request("GET", "/api/taste/sync-state")

    def get_api_top_artists(
        self, *, params: GetApiTopArtistsQuery | None = None
    ) -> httpx.Response:
        """``GET /api/top-artists`` — Top artists for a trailing period"""
        return self.request("GET", "/api/top-artists", params=params)

    def get_api_top_tracks(
        self, *, params: GetApiTopTracksQuery | None = None
    ) -> httpx.Response:
        """``GET /api/top-tracks`` — Top tracks for a trailing period"""
        return self.request("GET", "/api/top-tracks", params=params)

    def get_api_trends_daily(
        self, *, params: GetApiTrendsDailyQuery | None = None
    ) -> httpx.Response:
        """``GET /api/trends/daily`` — Daily listening trend"""
        return self.request("GET", "/api/trends/daily", params=params)

    def get_api_ui_oembed(self, *, params: GetApiUiOembedQuery) -> httpx.Response:
        """``GET /api/ui/oembed`` — Oembed Proxy"""
        return self.request("GET", "/api/ui/oembed", params=params)

    def get_api_ui_recommend_tracks(
        self, *, params: GetApiUiRecommendTracksQuery | None = None
    ) -> httpx.Response:
        """``GET /api/ui/recommend/tracks`` — Seed Tracks"""
        return self.request("GET", "/api/ui/recommend/tracks", params=params)

    def get_api_visualizer_sample_tracks(
        self, *, params: GetApiVisualizerSampleTracksQuery | None = None
    ) -> httpx.Response:
        """``GET /api/visualizer/sample-tracks`` — Fetch sample tracks for audio visualizer"""
        return self.request("GET", "/api/visualizer/sample-tracks", params=params)

    def get_api_visualizer_track_features_track_id(
        self, track_id: int
    ) -> httpx.Response:
        """``GET /api/visualizer/track-features/{track_id}`` — Get audio features for visualizer"""
        return self.request(
            "GET",
            "/api/visualizer/track-features/{track_id}",
            path_params={"track_id": track_id},
        )

    def get_callback(self, *, params: GetCallbackQuery) -> httpx.Response:
        """``GET /callback`` — Handle Spotify OAuth callback (root)"""
        return self.request("GET", "/callback", params=params)

    def get_login(self, *, params: GetLoginQuery | None = None) -> httpx.Response:
        """``GET /login`` — Redirect to Spotify authorization (root)"""
        return self.request("GET", "/login", params=params)

    def get_status(self) -> httpx.Response:
        """``GET /status`` — Status"""
        return self.request("GET", "/status")


__all__ = [
    "API_PATHS",
    "DEFAULT_BASE_URL",
    "OPERATIONS",
    "ApiOperation",
    "Client",
    "AddPlaylistTracksRequest",
    "AudioEnrichmentRequest",
    "AudioEnrichmentResponse",
    "BlendRequest",
    "BulkLikeRequest",
    "ChatQueryRequest",
    "ClearKeyRequest",
    "CommandRequest",
    "CreatePlaylistRequest",
    "DailyTrend",
    "DashboardSummary",
    "DismissRequest",
    "EnrichHistoryItem",
    "EnrichStartRequest",
    "EnrichStartResponse",
    "EnrichStatusResponse",
    "ExportPlaylistRequest",
    "FeedbackRequest",
    "FeedbackResponse",
    "GenreDistribution",
    "HTTPValidationError",
    "HourlyPattern",
    "LikeRequest",
    "ListeningStats",
    "MemoryCreate",
    "MemoryItem",
    "MemoryListResponse",
    "MemoryMergeRequest",
    "MemoryUpdate",
    "OembedResponse",
    "PeriodRange",
    "PlatformDeviceItem",
    "PlatformFamilyItem",
    "PlatformUsageItem",
    "PromptPlaylistRequest",
    "QuizSubmitRequest",
    "RecommendRequest",
    "RecommendResponse",
    "RefinePlaylistRequest",
    "RenamePlaylistRequest",
    "SearchResult",
    "SelectionRequest",
    "SimilarReasoningRequest",
    "StoredTurn",
    "SurfaceContext",
    "SynthesizeRequest",
    "SynthesizeResponse",
    "SynthesizedMemoryItem",
    "ThreadResponse",
    "TopArtistResponse",
    "TopTrackResponse",
    "TotalStats",
    "TrackFeedback",
    "ValidationError",
    "GetApiChatHistoryQuery",
    "GetApiChatSessionsQuery",
    "GetApiChatStreamQuery",
    "GetApiChatSuggestionsQuery",
    "GetApiChatThreadQuery",
    "GetApiChatThreadsQuery",
    "GetApiCulturalReferencesQuery",
    "PostApiCulturalScrapeNowQuery",
    "GetApiFeedbackRecentQuery",
    "GetApiFeedbackSummaryQuery",
    "GetApiGenresQuery",
    "GetApiHindsightSynthesizeStatusQuery",
    "GetApiInsightsDriftQuery",
    "GetApiInsightsMoodJourneyQuery",
    "GetApiInsightsSessionQuery",
    "GetApiInsightsSessionsQuery",
    "GetApiInsightsTasteDriftQuery",
    "GetApiInsightsVibeSearchQuery",
    "GetApiMemoryQuery",
    "GetApiModelsQuery",
    "GetApiRecommendForYouQuery",
    "GetApiRecommendListeningSeedsQuery",
    "GetApiSearchQuery",
    "GetApiSpotifyBrokerStatusQuery",
    "GetApiSpotifyCallbackQuery",
    "GetApiSpotifyConnectQuery",
    "GetApiSpotifyConnectionQuery",
    "GetApiSpotifyLoginQuery",
    "GetApiSpotifyPlayerFeaturesQuery",
    "DeleteApiSpotifyPlayerLikeQuery",
    "GetApiSpotifyPlayerSavedQuery",
    "GetApiSpotifyPlaylistsMineQuery",
    "PostApiSpotifyPlaylistsTriggerSyncQuery",
    "GetApiSpotifyScopeProbeQuery",
    "GetApiStatsQuery",
    "GetApiSystemCostQuery",
    "GetApiSystemLlmQuery",
    "GetApiSystemTracesQuery",
    "GetApiTasteCandidatesQuery",
    "GetApiTasteProfileQuery",
    "PostApiTasteRecomputeQuery",
    "GetApiTasteRunsQuery",
    "GetApiTasteSnapshotsQuery",
    "PostApiTasteSnapshotsBuildQuery",
    "GetApiTopArtistsQuery",
    "GetApiTopTracksQuery",
    "GetApiTrendsDailyQuery",
    "GetApiUiOembedQuery",
    "GetApiUiRecommendTracksQuery",
    "GetApiVisualizerSampleTracksQuery",
    "GetCallbackQuery",
    "GetLoginQuery",
]
