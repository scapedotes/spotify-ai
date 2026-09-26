"""SQLAlchemy ORM models mirroring the existing Spotify analytics schema.

All models use the ``sa`` (SQLAlchemy 2.0 style) declarative base with proper
type annotations.  Tables and materialized views are defined below; the views
are read-only (no INSERT/UPDATE/DELETE) and reflect the underlying aggregations.
"""

from datetime import date, datetime
from enum import StrEnum
from typing import Any, ClassVar

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

# ---------------------------------------------------------------------------
# Base
# ---------------------------------------------------------------------------


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class Platform(StrEnum):
    """Supported listening platforms (from listening_history.platform)."""

    SPOTIFY = "spotify"
    APPLE_MUSIC = "apple_music"
    YOUTUBE_MUSIC = "youtube_music"
    TIDAL = "tidal"
    DEEZER = "deezer"
    UNKNOWN = "unknown"


# ---------------------------------------------------------------------------
# Artists
# ---------------------------------------------------------------------------


class Artist(Base):
    """An artist / creator."""

    __tablename__ = "artists"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    spotify_uri: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)

    tracks: Mapped[list[Track]] = relationship("Track", back_populates="artist")

    def __repr__(self) -> str:
        return f"<Artist id={self.id} name={self.name!r}>"


# ---------------------------------------------------------------------------
# Albums
# ---------------------------------------------------------------------------


class Album(Base):
    """A music album or EP."""

    __tablename__ = "albums"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    spotify_uri: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)

    tracks: Mapped[list[Track]] = relationship("Track", back_populates="album")

    def __repr__(self) -> str:
        return f"<Album id={self.id} name={self.name!r}>"


# ---------------------------------------------------------------------------
# Tracks
# ---------------------------------------------------------------------------


class Track(Base):
    """A playable track or episode."""

    __tablename__ = "tracks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    spotify_uri: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    artist_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("artists.id", ondelete="SET NULL")
    )
    album_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("albums.id", ondelete="SET NULL")
    )
    duration_ms: Mapped[int | None] = mapped_column(Integer)

    # ── Schema enrichment columns (added by Phase 1 migration) ─────────
    lyrical_sentiment_score: Mapped[float | None] = mapped_column(
        Float, nullable=True, doc="NLP-derived lyrical sentiment (-1.0 to 1.0)"
    )
    cultural_relevance_tags: Mapped[dict | None] = mapped_column(
        JSON,
        nullable=True,
        doc='Dynamic array e.g. ["pitchfork_bnm", "trap_radio_top40"]',
    )
    album_completion_rate: Mapped[float | None] = mapped_column(
        Float, nullable=True, doc="Tracks played >30s / total album tracks"
    )
    historical_skip_ratio: Mapped[float | None] = mapped_column(
        Float, nullable=True, doc="COUNT(reason_end='fwdbtn') / COUNT(total_plays)"
    )
    last_external_sync: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, doc="Last external API sync timestamp"
    )

    artist: Mapped[Artist | None] = relationship("Artist", back_populates="tracks")
    album: Mapped[Album | None] = relationship("Album", back_populates="tracks")
    track_features: Mapped[TrackFeatures | None] = relationship(
        "TrackFeatures", back_populates="track"
    )
    semantic_vibe_vectors: Mapped[SemanticVibeVectors | None] = relationship(
        "SemanticVibeVectors", back_populates="track"
    )

    def __repr__(self) -> str:
        return f"<Track id={self.id} name={self.name!r}>"


# ---------------------------------------------------------------------------
# Listening History (partitioned by ``ts``)
# ---------------------------------------------------------------------------


class ListeningHistory(Base):
    """Raw listening events, one row per track play.

    Partitioned by RANGE (ts) — partitions: listening_history_2009..2026.
    """

    __tablename__ = "listening_history"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    platform: Mapped[str | None] = mapped_column(String(255))
    ms_played: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    conn_country: Mapped[str | None] = mapped_column(String(2))
    track_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("tracks.id", ondelete="SET NULL"), index=True
    )
    reason_start: Mapped[str | None] = mapped_column(String(64))
    reason_end: Mapped[str | None] = mapped_column(String(64))
    shuffle: Mapped[bool | None] = mapped_column(Boolean)
    skipped: Mapped[bool | None] = mapped_column(Boolean)
    offline: Mapped[bool | None] = mapped_column(Boolean)
    incognito_mode: Mapped[bool | None] = mapped_column(Boolean)
    data_source: Mapped[str | None] = mapped_column(String(64))

    track: Mapped[Track | None] = relationship("Track")

    __table_args__: ClassVar[dict[str, Any]] = {}

    def __repr__(self) -> str:
        return (
            f"<ListeningHistory id={self.id} ts={self.ts!r} track_id={self.track_id}>"
        )


# ---------------------------------------------------------------------------
# Track Features (audio analysis)
# ---------------------------------------------------------------------------


class TrackFeatures(Base):
    """Audio features computed by Spotify or inferred locally.

    Primary key is ``track_id`` (not a separate ``id`` column).
    Contains a ``feature_vector`` of type ``vector(12)`` for pgvector.
    """

    __tablename__ = "track_features"

    track_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("tracks.id", ondelete="CASCADE"),
        primary_key=True,
    )
    danceability: Mapped[float] = mapped_column(Float, nullable=False)
    energy: Mapped[float] = mapped_column(Float, nullable=False)
    loudness: Mapped[float] = mapped_column(Float, nullable=False)
    speechiness: Mapped[float] = mapped_column(Float, nullable=False)
    acousticness: Mapped[float] = mapped_column(Float, nullable=False)
    instrumentalness: Mapped[float] = mapped_column(Float, nullable=False)
    liveness: Mapped[float] = mapped_column(Float, nullable=False)
    valence: Mapped[float] = mapped_column(Float, nullable=False)
    tempo: Mapped[float] = mapped_column(Float, nullable=False)
    key: Mapped[str | None] = mapped_column(String(16))
    mode: Mapped[str | None] = mapped_column(String(16))
    time_signature: Mapped[str | None] = mapped_column(String(16))
    # pgvector feature_vector column (12-dim); managed by alembic
    feature_vector: Mapped[Vector | None] = mapped_column(
        Vector(12), nullable=True, doc="12-dim pgvector embedding of 12 audio features"
    )

    track: Mapped[Track] = relationship("Track", back_populates="track_features")

    def __repr__(self) -> str:
        return f"<TrackFeatures track_id={self.track_id}>"


# ---------------------------------------------------------------------------
# Semantic Vibe Vectors (LLM-generated embeddings)
# ---------------------------------------------------------------------------


class SemanticVibeVectors(Base):
    """LLM-generated semantic embedding of lyric + title + cultural context.

    Each track can have at most one active vibe vector. The vector is a
    128-dimensional embedding used for semantic similarity search.
    """

    __tablename__ = "semantic_vibe_vectors"

    track_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("tracks.id", ondelete="CASCADE"),
        primary_key=True,
    )
    semantic_vibe_vector: Mapped[Vector | None] = mapped_column(
        Vector(128),
        nullable=True,
        doc="128-dim LLM embedding of lyric + title + context",
    )
    vibe_generated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    track: Mapped[Track] = relationship("Track", back_populates="semantic_vibe_vectors")

    def __repr__(self) -> str:
        return f"<SemanticVibeVectors track_id={self.track_id}>"


# ---------------------------------------------------------------------------
# Conversation Memory (semantic recall)
# ---------------------------------------------------------------------------


class ConversationMemory(Base):
    """Persistent memory store for user interactions.

    Stores preferences, observations, and behavioral patterns extracted
    from chat conversations. Supports semantic recall via VECTOR(768).
    """

    __tablename__ = "conversation_memory"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(
        String(128), nullable=False, index=True, doc="Session identifier"
    )
    memory_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        doc="Type: preference | observation | behavioral_pattern",
    )
    memory_text: Mapped[str] = mapped_column(
        Text, nullable=False, doc="The content of the memory"
    )
    memory_vector: Mapped[Vector | None] = mapped_column(
        Vector(768), nullable=True, doc="768-dim embedding for semantic recall"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    last_recalled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        doc="Last time this memory was injected into context",
    )
    sentiment_score: Mapped[float | None] = mapped_column(
        Float,
        nullable=True,
        doc="Sentiment score 0.0 (negative) to 1.0 (positive); 0.5 = neutral",
    )
    mood_tag: Mapped[str | None] = mapped_column(
        String(32),
        nullable=True,
        doc="Mood label: happy, sad, excited, frustrated, neutral, etc.",
    )

    def __repr__(self) -> str:
        return f"<ConversationMemory id={self.id} type={self.memory_type!r} session={self.session_id!r}>"


# ---------------------------------------------------------------------------
# Cultural References (external context)
# ---------------------------------------------------------------------------


class CulturalReference(Base):
    """External cultural context references for artists.

    Stores fetched references from Pitchfork, podcast RSS feeds,
    Trap radio playlists, and news articles. Supports soft-delete
    via the ``active`` flag for stale references.
    """

    __tablename__ = "cultural_references"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    artist_name: Mapped[str] = mapped_column(
        String(512), nullable=False, doc="The artist referenced"
    )
    source_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        doc="Source: pitchfork | podcast | trap_radio | news_article",
    )
    source_url: Mapped[str | None] = mapped_column(
        Text, nullable=True, doc="Link to the source"
    )
    reference_text: Mapped[str | None] = mapped_column(
        Text, nullable=True, doc="Excerpt or summary"
    )
    extracted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    active: Mapped[bool] = mapped_column(
        Boolean, default=True, nullable=False, doc="Soft-delete for stale references"
    )

    def __repr__(self) -> str:
        return f"<CulturalReference id={self.id} artist={self.artist_name!r} type={self.source_type!r}>"


# ---------------------------------------------------------------------------
# Enrichment Jobs (persistent job tracking)
# ---------------------------------------------------------------------------


class EnrichmentJob(Base):
    """Persistent enrichment pipeline job tracking.

    Stores status, mode, results, and error info for enrichment pipeline runs.
    Backed by the ``enrichment_jobs`` table created in migration 005.
    """

    __tablename__ = "enrichment_jobs"

    job_id: Mapped[str] = mapped_column(String(36), primary_key=True, doc="UUID string")
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="pending",
        doc="pending | running | completed | failed",
    )
    mode: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="all",
        doc="enrichment mode: all | lyrics | cultural | vibe | stats",
    )
    limit_tracks: Mapped[int] = mapped_column(
        Integer, nullable=False, default=100, doc="max tracks to process"
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    result: Mapped[dict | None] = mapped_column(
        JSON, nullable=True, doc="serialised EnrichmentResult"
    )
    error: Mapped[str | None] = mapped_column(
        Text, nullable=True, doc="error message if failed"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        return f"<EnrichmentJob id={self.job_id} status={self.status!r}>"


# ---------------------------------------------------------------------------
# PKCE State (persistent, survives server restarts)
# ---------------------------------------------------------------------------


class PkceState(Base):
    """Persistent PKCE state for Spotify OAuth flow.

    Stores the state->code_verifier mapping with expiration to survive
    server restarts during the OAuth handshake. Expired rows should be
    cleaned up periodically.
    """

    __tablename__ = "pkce_states"

    state: Mapped[str] = mapped_column(
        String(128), primary_key=True, doc="OAuth state parameter"
    )
    code_verifier: Mapped[str] = mapped_column(
        Text, nullable=False, doc="PKCE code verifier"
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        doc="UTC timestamp when this state entry expires",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        return f"<PkceState state={self.state!r} expires_at={self.expires_at!r}>"


# ---------------------------------------------------------------------------
# Spotify OAuth Token
# ---------------------------------------------------------------------------


class SpotifyToken(Base):
    """Persistent Spotify OAuth 2.0 access/refresh token storage.

    Stores the most recently obtained token pair. The table holds one row per
    auth session; the refresh endpoint picks the latest row via PK order.
    """

    __tablename__ = "spotify_tokens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    access_token: Mapped[str] = mapped_column(
        Text, nullable=False, doc="Current bearer token"
    )
    refresh_token: Mapped[str] = mapped_column(
        Text, nullable=False, doc="Token used to obtain a new access_token"
    )
    token_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default="Bearer", doc="e.g. Bearer"
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        doc="UTC timestamp when the token expires",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    def __repr__(self) -> str:
        return f"<SpotifyToken id={self.id} expires_at={self.expires_at!r}>"


# ---------------------------------------------------------------------------
# User Playlists (manually curated / exported from Skiley)
# ---------------------------------------------------------------------------


class UserPlaylist(Base):
    """A curated playlist owned by the user, imported from Skiley exports.

    Each playlist groups a set of tracks with a position and optional
    add-timestamp.  Duplicate detection uses ``(name, track_count)``.
    """

    __tablename__ = "user_playlists"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    spotify_id: Mapped[str | None] = mapped_column(
        Text,
        unique=True,
        nullable=True,
        doc="Spotify playlist URI (may be null for local)",
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_modified: Mapped[date | None] = mapped_column(
        Date, nullable=True, doc="Last Spotify-side modification date"
    )
    track_count: Mapped[int] = mapped_column(
        Integer, default=0, doc="Number of tracks at last sync"
    )
    total_duration_ms: Mapped[int | None] = mapped_column(
        BigInteger, default=0, doc="Cumulative duration of all playlist tracks"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False
    )

    tracks: Mapped[list["PlaylistTrack"]] = relationship(
        "PlaylistTrack", back_populates="playlist", cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:
        return (
            f"<UserPlaylist id={self.id} name={self.name!r} tracks={self.track_count}>"
        )


class PlaylistTrack(Base):
    """Membership of a track in a user playlist."""

    __tablename__ = "playlist_tracks"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    playlist_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("user_playlists.id", ondelete="CASCADE"),
        nullable=False,
    )
    track_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("tracks.id", ondelete="SET NULL")
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    added_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        doc="When this track was added to the playlist",
    )
    added_by: Mapped[str | None] = mapped_column(
        Text, nullable=True, doc="Who added the track (e.g. Spotify user ID)"
    )

    playlist: Mapped[UserPlaylist] = relationship(
        "UserPlaylist", back_populates="tracks"
    )
    track: Mapped[Track | None] = relationship("Track")

    def __repr__(self) -> str:
        return f"<PlaylistTrack id={self.id} playlist={self.playlist_id} track={self.track_id} pos={self.position}>"


# ---------------------------------------------------------------------------
# Saved / Liked Items
# ---------------------------------------------------------------------------


class SavedTrack(Base):
    """A track the user saved (liked).  1:1 with ``tracks``."""

    __tablename__ = "saved_tracks"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    track_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("tracks.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
    )
    added_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    position: Mapped[int | None] = mapped_column(Integer, nullable=True)

    track: Mapped[Track] = relationship("Track")

    def __repr__(self) -> str:
        return f"<SavedTrack id={self.id} track={self.track_id}>"


class SavedAlbum(Base):
    """An album the user saved (liked).  1:1 with ``albums``."""

    __tablename__ = "saved_albums"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    album_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("albums.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
    )
    added_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    album: Mapped[Album] = relationship("Album")

    def __repr__(self) -> str:
        return f"<SavedAlbum id={self.id} album={self.album_id}>"


# ---------------------------------------------------------------------------
# Followed Entities
# ---------------------------------------------------------------------------


class FollowedArtist(Base):
    """An artist the user follows on Spotify."""

    __tablename__ = "followed_artists"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    artist_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("artists.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
    )
    added_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    artist: Mapped[Artist] = relationship("Artist")

    def __repr__(self) -> str:
        return f"<FollowedArtist id={self.id} artist={self.artist_id}>"


class FollowedUser(Base):
    """A Spotify user the account follows."""

    __tablename__ = "followed_users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str | None] = mapped_column(Text, unique=True, nullable=True)

    def __repr__(self) -> str:
        return f"<FollowedUser id={self.id} username={self.username!r}>"


# ===========================================================================
# Materialised Views  (read-only models mapped to pre-computed aggregations)
# ===========================================================================


class DailyListening(Base):
    """Daily listen metrics aggregated by date.

    **Materialised view** — columns: day, plays, hours_listened, unique_tracks, skip_rate
    """

    __tablename__ = "daily_listening"
    __table_args__: ClassVar[dict[str, Any]] = {"info": {"is_view": True}}

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    plays: Mapped[int] = mapped_column(Integer, nullable=False)
    hours_listened: Mapped[float] = mapped_column(Float, nullable=False)
    unique_tracks: Mapped[int] = mapped_column(Integer, nullable=False)
    skip_rate: Mapped[float | None] = mapped_column(Float)

    def __repr__(self) -> str:
        return f"<DailyListening day={self.day} plays={self.plays}>"


class ArtistAffinity(Base):
    """Rolling artist affinity scores.

    **Materialised view** — columns: id, name, plays, total_ms, skip_rate, days_listened
    """

    __tablename__ = "artist_affinity"
    __table_args__: ClassVar[dict[str, Any]] = {"info": {"is_view": True}}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    plays: Mapped[int] = mapped_column(Integer, nullable=False)
    total_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    skip_rate: Mapped[float | None] = mapped_column(Float)
    days_listened: Mapped[int] = mapped_column(Integer, nullable=False)

    def __repr__(self) -> str:
        return f"<ArtistAffinity id={self.id} name={self.name!r}>"


class HourlyPatterns(Base):
    """Average listen stats per hour-of-day.

    **Materialised view** — columns: hour, plays, avg_play_ms, skip_rate
    """

    __tablename__ = "hourly_patterns"
    __table_args__: ClassVar[dict[str, Any]] = {"info": {"is_view": True}}

    hour: Mapped[int] = mapped_column(Integer, primary_key=True)
    plays: Mapped[int] = mapped_column(Integer, nullable=False)
    avg_play_ms: Mapped[float | None] = mapped_column(Float)
    skip_rate: Mapped[float | None] = mapped_column(Float)

    def __repr__(self) -> str:
        return f"<HourlyPatterns hour={self.hour} plays={self.plays}>"


class PlatformUsage(Base):
    """Aggregate usage stats per platform.

    **Materialised view** — columns: platform, plays, hours, active_days
    """

    __tablename__ = "platform_usage"
    __table_args__: ClassVar[dict[str, Any]] = {"info": {"is_view": True}}

    platform: Mapped[str] = mapped_column(Text, primary_key=True)
    plays: Mapped[int] = mapped_column(Integer, nullable=False)
    hours: Mapped[float] = mapped_column(Float, nullable=False)
    active_days: Mapped[int] = mapped_column(Integer, nullable=False)

    def __repr__(self) -> str:
        return f"<PlatformUsage platform={self.platform} plays={self.plays}>"


class UserProfile(Base):
    """User profile for multi-user compatibility analysis and joint AI blend playlists."""

    __tablename__ = "user_profiles"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(256), nullable=False)
    avatar_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        return f"<UserProfile id={self.id} username={self.username!r}>"
