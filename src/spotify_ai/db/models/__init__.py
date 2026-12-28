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
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    LargeBinary,
    String,
    Text,
    event,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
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
    genres: Mapped[list] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default="[]",
        doc="Spotify artist genres, refreshed by the genre-sync job",
    )
    genre_synced_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        doc="When genres were last fetched from Spotify",
    )
    popularity: Mapped[int | None] = mapped_column(
        Integer, nullable=True, doc="Spotify popularity score (0-100)"
    )
    spotify_id: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        doc="Real Spotify artist ID; resolved by name when spotify_uri is a synthetic local: URI",
    )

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
    cultural_relevance_tags: Mapped[list[str] | None] = mapped_column(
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
    pinned_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        index=True,
        doc="When the owner pinned this memory (Roadmap v6 P3.1)",
    )
    retired_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        index=True,
        doc="When the owner retired this memory (soft, reversible)",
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

    One row per *Spotify account* (not per auth attempt).  ``spotify_user_id``
    and the identity columns beside it are what make a row belong to somebody:
    the app issues one row per Spotify user, and the active account — the one a
    request is served for — is named by the app session (``api/session.py``),
    falling back to the newest row when the session names nobody.  That fallback
    is deliberate: the single-owner deployment has no session→account claim on
    the password-triggered cookies and every existing reader picks the latest
    row, so a nullable identity must never break them.

    ``scope`` is the granted-scope string Spotify returned with the token — the
    measurement ``services/spotify_scopes.py`` compares against its eleven
    required scopes.  It is nullable because rows written by the Appwrite broker
    mirror (``services/spotify_token_bridge.py``) carry no scope string, and "not
    measured" must stay distinguishable from "measured and empty".
    """

    __tablename__ = "spotify_tokens"
    __table_args__ = (
        # At most one row per Spotify account.  Partial, because rows mirrored
        # from the broker (and every pre-023 row) have no identity yet and must
        # not collide with each other.
        Index(
            "spotify_tokens_spotify_user_id_key",
            "spotify_user_id",
            unique=True,
            postgresql_where=text("spotify_user_id IS NOT NULL"),
        ),
    )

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
    # ── identity of the account this row belongs to (migration 023) ──
    #: Spotify's own user id (``/v1/me``'s ``id``).  Nullable: rows mirrored from
    #: the Appwrite broker, and every row written before 023, have no identity.
    spotify_user_id: Mapped[str | None] = mapped_column(
        Text, nullable=True, doc="Spotify account id ('the user this token is for')"
    )
    #: The granted-scope string exactly as Spotify returned it (space or comma
    #: separated).  ``None`` means *not measured*, which is not "nothing granted".
    scope: Mapped[str | None] = mapped_column(
        Text, nullable=True, doc="Granted OAuth scopes, verbatim from Spotify"
    )
    display_name: Mapped[str | None] = mapped_column(
        Text, nullable=True, doc="Spotify display name at the last verification"
    )
    avatar_url: Mapped[str | None] = mapped_column(
        Text, nullable=True, doc="URL of the first image on the account's /v1/me"
    )
    product: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        doc="Spotify subscription product ('premium' is required for playback)",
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


# ---------------------------------------------------------------------------
# Personalization: taste signals, chat persistence, taste model, job audit
# ---------------------------------------------------------------------------


class AppFeedback(Base):
    """A single taste signal — explicit (like/dislike) or implicit (skip/repeat).

    Every signal the UI, the chat or an ingest job observes lands here so the
    learning engine can recompute a taste model from evidence rather than from a
    single mutable counter on ``tracks``.

    Since roadmap **F-9** this table also carries the *provenance* of every
    memory the write-back stores: one row per memory, ``signal='remember'``,
    ``source`` the activity it came from (``chat`` / ``ingest`` / ``enrichment``
    / ``feedback``), ``weight`` its confidence, ``created_at`` the moment it was
    observed, and ``context`` the rule that fired and the memory id.  Those
    columns already *are* the provenance triple ``(source, observed_at,
    confidence)``, which is why the write-back needed no migration; they are
    inert in learning, because such a row carries no ``track_id`` and its signal
    is not in ``FeedbackService.SIGNAL_WEIGHTS``.  See
    ``spotify_ai.ai.memory.provenance``.
    """

    __tablename__ = "app_feedback"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="default", server_default="default"
    )
    signal: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        doc=(
            "like | dislike | skip | play | repeat | save | unsave | queue_add | "
            'remove | dont_show (E-8 "don\'t show me again") | mood | '
            "remember (an F-9 memory write-back record)"
        ),
    )
    track_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("tracks.id", ondelete="SET NULL"), nullable=True
    )
    artist_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("artists.id", ondelete="SET NULL"), nullable=True
    )
    playlist_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    weight: Mapped[float] = mapped_column(
        Float, nullable=False, default=1.0, doc="Signal strength used when learning"
    )
    source: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="ui",
        doc="ui | chat | spotify_sync | quiz | digest | ingest | enrichment | feedback",
    )
    context: Mapped[dict] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default="{}",
        doc="Hour, weekday, platform, session id, originating query",
    )
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        return (
            f"<AppFeedback id={self.id} signal={self.signal!r} "
            f"track_id={self.track_id} weight={self.weight}>"
        )


class ChatSession(Base):
    """A durable chat session; the in-memory manager is a cache in front of it."""

    __tablename__ = "chat_sessions"

    session_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    turn_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_intent: Mapped[str | None] = mapped_column(String(48), nullable=True)
    archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    metadata_: Mapped[dict] = mapped_column(
        "metadata", JSONB, nullable=False, default=dict, server_default="{}"
    )

    messages: Mapped[list["ChatMessage"]] = relationship(
        "ChatMessage", back_populates="session", cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:
        return f"<ChatSession id={self.session_id!r} turns={self.turn_count}>"


class ChatMessage(Base):
    """One persisted chat turn with the routing and model metadata that produced it."""

    __tablename__ = "chat_messages"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(
        String(128),
        ForeignKey("chat_sessions.session_id", ondelete="CASCADE"),
        nullable=False,
    )
    role: Mapped[str] = mapped_column(
        String(16), nullable=False, doc="user | assistant | system"
    )
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    intent: Mapped[str | None] = mapped_column(String(48), nullable=True)
    provider: Mapped[str | None] = mapped_column(
        String(32),
        nullable=True,
        doc="Rail that answered: google_genai | openai_compatible | …",
    )
    model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tool_calls: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    sources: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    session: Mapped[ChatSession] = relationship(
        "ChatSession", back_populates="messages"
    )

    def __repr__(self) -> str:
        return (
            f"<ChatMessage id={self.id} session={self.session_id!r} role={self.role!r}>"
        )


class TasteProfile(Base):
    """A versioned taste model snapshot — appended, never updated in place.

    ``feature_prefs`` holds per-audio-feature means and learned weights,
    ``artist_affinity``/``genre_affinity`` hold ranked lists, ``mood_mix`` the
    valence/energy distribution, and ``context_patterns`` the time-of-day and
    weekday behaviour used to contextualise recommendations.
    """

    __tablename__ = "taste_profiles"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="default", server_default="default"
    )
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    profile_class: Mapped[str] = mapped_column(
        "class", String(24), nullable=False, default="rolling"
    )
    lookback_days: Mapped[int] = mapped_column(Integer, nullable=False, default=365)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    sample_plays: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    feature_prefs: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default="{}"
    )
    artist_affinity: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    genre_affinity: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    mood_mix: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default="{}"
    )
    context_patterns: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default="{}"
    )
    novelty_preference: Mapped[float | None] = mapped_column(Float, nullable=True)
    energy_preference: Mapped[float | None] = mapped_column(Float, nullable=True)
    valence_preference: Mapped[float | None] = mapped_column(Float, nullable=True)
    diversity_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    narrative: Mapped[str | None] = mapped_column(Text, nullable=True)
    metrics: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default="{}"
    )

    def __repr__(self) -> str:
        return (
            f"<TasteProfile id={self.id} user={self.user_id!r} "
            f"plays={self.sample_plays} confidence={self.confidence:.2f}>"
        )


class TasteSnapshot(Base):
    """Per-period listening snapshot used for drift, eras and Wrapped-style reports."""

    __tablename__ = "taste_snapshots"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="default", server_default="default"
    )
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    plays: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    hours: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    distinct_artists: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    top_artists: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    top_tracks: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    top_genres: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    feature_means: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default="{}"
    )
    drift_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    narrative: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        return (
            f"<TasteSnapshot {self.period_start}..{self.period_end} "
            f"plays={self.plays} drift={self.drift_score}>"
        )


class LearningRun(Base):
    """Audit row for one ingest / enrichment / learning / digest execution."""

    __tablename__ = "learning_runs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(
        String(48),
        nullable=False,
        doc="ingest.recent | taste.recompute | enrich.vibe | digest.weekly",
    )
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="running",
        doc="running | success | partial | error",
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    items_processed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    items_created: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    details: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default="{}"
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    def __repr__(self) -> str:
        return f"<LearningRun id={self.id} kind={self.kind!r} status={self.status!r}>"


class SyncState(Base):
    """Per-source ingest cursor and last-run bookkeeping."""

    __tablename__ = "sync_state"

    source: Mapped[str] = mapped_column(String(48), primary_key=True)
    cursor: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_run_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    items_total: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    details: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default="{}"
    )

    def __repr__(self) -> str:
        return f"<SyncState source={self.source!r} status={self.last_status!r}>"


# ---------------------------------------------------------------------------
# Genre provenance and the second genre source's cache (roadmap F-13)
# ---------------------------------------------------------------------------
#
# Both tables live in their own ``genre`` schema rather than in ``public``, for
# the same reason the migration ledger does: ``scripts/env_check.py`` and the
# drift guard hash ``public`` only, so enrichment bookkeeping that lives
# elsewhere can never itself look like schema drift between live and a
# from-scratch rebuild (``Base.metadata.create_all`` plus every migration).
# The schema is created by the ``before_create`` hook below, so a fresh
# database built from the ORM comes out exactly like a migrated one.

GENRE_SCHEMA = "genre"


class ArtistGenreSource(Base):
    """One row per (artist, genre): *where that genre came from*.

    The genre strings themselves stay in ``artists.genres`` so every existing
    query keeps working; this table is the provenance column, one row per genre
    rather than one per artist, because an artist's genres can come from more
    than one source (``spotify`` for what it returned, a second source for the
    gap it left).
    """

    __tablename__ = "artist_genre_source"
    __table_args__ = {"schema": GENRE_SCHEMA}

    artist_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("artists.id", ondelete="CASCADE"),
        primary_key=True,
        doc="The artist whose genres these are",
    )
    genre: Mapped[str] = mapped_column(
        Text, primary_key=True, doc="The genre string, as written in artists.genres"
    )
    source: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        doc="spotify | musicbrainz | lastfm | discogs",
    )
    confidence: Mapped[float | None] = mapped_column(
        Float, nullable=True, doc="Source-specific confidence (optional)"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        return f"<ArtistGenreSource artist={self.artist_id} genre={self.genre!r} source={self.source!r}>"


class GenreSourceCache(Base):
    """One external genre lookup, cached — the rate-limit-aware resume cursor.

    A row exists exactly when the source has been asked about that artist, and
    ``expires_at`` decides whether the answer is still trusted.  That is what
    makes a run *resumable*: an artist already answered is not asked again, so
    an interrupted run continues where it stopped, and *rate-limit aware*: the
    caller spends one request per uncached artist and obeys ``Retry-After``.
    """

    __tablename__ = "genre_source_cache"
    __table_args__ = {"schema": GENRE_SCHEMA}

    source: Mapped[str] = mapped_column(
        String(32), primary_key=True, doc="musicbrainz | lastfm | discogs"
    )
    artist_key: Mapped[str] = mapped_column(
        String(512), primary_key=True, doc="Normalised (case-folded) artist name"
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, doc="found | empty | error"
    )
    genres: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        doc="When this answer stops being trusted (NULL = never expires)",
    )

    def __repr__(self) -> str:
        return (
            f"<GenreSourceCache source={self.source!r} artist={self.artist_key!r} "
            f"status={self.status!r}>"
        )


@event.listens_for(Base.metadata, "before_create")
def _create_genre_schema(target: Any, connection: Any, **kwargs: Any) -> None:
    """Create the ``genre`` schema before ``create_all`` targets its tables.

    Without this a from-scratch rebuild (``Base.metadata.create_all``) fails on
    the first ``genre.*`` table, which would make the drift guard's rebuild half
    the only path that cannot be built.
    """
    connection.execute(text(f"CREATE SCHEMA IF NOT EXISTS {GENRE_SCHEMA}"))


# ---------------------------------------------------------------------------
# A playlist's chosen cover (roadmap D-10)
# ---------------------------------------------------------------------------
#
# One row per playlist that has had a cover chosen: either the artwork of an
# album the playlist already holds (``source='album'``, ``album_id``), or an
# image the owner uploaded (``source='upload'``, ``image_data``).  A playlist
# with no row keeps D-1's generated cover, which is why the reset is a DELETE
# and there is no 'generated' value in ``source``.
#
# The table lives in its own ``covers`` schema, for the same reason 014's live
# in ``genre``: the drift guard and ``env_check`` hash ``public`` only, so an
# item landing beside three others on one database stays invisible to them.  The
# migration (``015_playlist_covers.sql``) creates the same schema, table and
# check constraint, and the ``before_create`` hook below creates the schema, so
# ``Base.metadata.create_all`` and a migrated database agree.

COVERS_SCHEMA = "covers"

#: The two shapes a stored choice can have.  ``album`` names a candidate row
#: already in the catalogue; ``upload`` carries the owner's own bytes.
COVER_SOURCE_ALBUM = "album"
COVER_SOURCE_UPLOAD = "upload"

#: The check constraint's name and shape, shared verbatim with the migration.
COVER_SOURCE_SHAPE = (
    "(source = 'album' AND album_id IS NOT NULL AND image_data IS NULL"
    " AND image_mime IS NULL)"
    " OR (source = 'upload' AND image_data IS NOT NULL"
    " AND image_mime IS NOT NULL AND image_bytes IS NOT NULL)"
)


class PlaylistCover(Base):
    """The cover chosen for one playlist, or no row at all (roadmap **D-10**).

    ``covers.playlist_covers``: ``playlist_id`` is the primary key, so a choice
    is one row that a second choice overwrites rather than a history to
    reconcile.  ``album_id`` is the *candidate* the choice points at (a row this
    database already had); ``image_data``/``image_mime``/``image_bytes`` are an
    uploaded image and what the bytes say it is.  The check constraint keeps
    those two shapes from blurring into a row that is half of each.
    """

    __tablename__ = "playlist_covers"
    __table_args__ = (
        CheckConstraint(COVER_SOURCE_SHAPE, name="ck_playlist_covers_source_shape"),
        {"schema": COVERS_SCHEMA},
    )

    playlist_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("user_playlists.id", ondelete="CASCADE"),
        primary_key=True,
        doc="The playlist the cover belongs to",
    )
    source: Mapped[str] = mapped_column(
        String(16), nullable=False, doc="album | upload"
    )
    album_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("albums.id", ondelete="SET NULL"),
        nullable=True,
        doc="The candidate album supplying the cover; NULLed if it leaves the catalogue",
    )
    image_data: Mapped[bytes | None] = mapped_column(
        LargeBinary, nullable=True, doc="An uploaded image, as bytes"
    )
    image_mime: Mapped[str | None] = mapped_column(
        String(64), nullable=True, doc="What the bytes are, sniffed from them"
    )
    image_bytes: Mapped[int | None] = mapped_column(
        Integer, nullable=True, doc="len(image_data), without loading the bytes"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        return (
            f"<PlaylistCover playlist={self.playlist_id} source={self.source!r} "
            f"album={self.album_id}>"
        )


@event.listens_for(Base.metadata, "before_create")
def _create_covers_schema(target: Any, connection: Any, **kwargs: Any) -> None:
    """Create the ``covers`` schema before ``create_all`` targets its tables.

    The same reason as the genre hook above: a from-scratch rebuild (the drift
    guard's rebuild half, and ``scripts/bootstrap_schema.py``) must be able to
    build this table, not fail on a schema it was never told to create.
    """
    connection.execute(text(f"CREATE SCHEMA IF NOT EXISTS {COVERS_SCHEMA}"))


# ---------------------------------------------------------------------------
# The provenance of an in-app copy (roadmap D-8)
# ---------------------------------------------------------------------------
#
# One row per playlist this app *created by copying*: ``copy_playlist_id`` is the
# new playlist, ``source_playlist_id`` the playlist it was copied from, and ``op``
# which operation produced it (a plain duplicate, or the saved result of one of
# D-5's edits).  D-8's acceptance names this row set exactly — *"a copy in-app is
# a new row set with a provenance link to its source"* — so the link is the
# feature: without it the new playlist is a look-alike, and nothing could tell
# the two apart.
#
# The table lives in its own ``studio`` schema, for the reason 014's and 015's
# live in ``genre`` and ``covers``: ``scripts/env_check.py``'s schema hash and the
# drift guard cover ``public`` only, so an item landing beside three others on one
# database cannot look like schema drift to them.  The migration
# (``016_playlist_copies.sql``) creates the same schema, table and check
# constraint, and the ``before_create`` hook below creates the schema, so
# ``Base.metadata.create_all`` — the bootstrap and the drift guard's rebuild half
# — and a migrated database still agree.

STUDIO_SCHEMA = "studio"

#: The operations that may have produced a copy.  ``copy`` is this item's; the
#: rest are D-5's edit operations, because the *saved result* of a merge or a
#: dedupe is the same kind of thing — a new row set with a provenance link.
#: ``tests/test_playlist_transfer.py`` asserts this stays in step with
#: :data:`spotify_ai.playlist_studio.edits.EDIT_OPS`.
COPY_OPS: tuple[str, ...] = ("copy", "merge", "split", "order", "shuffle", "dedupe")

#: The check constraint's name and shape, shared verbatim with the migration.
COPY_OP_SHAPE = "op IN (" + ", ".join(f"'{op}'" for op in COPY_OPS) + ")"


class PlaylistCopy(Base):
    """The provenance of one in-app copy (roadmap **D-8**).

    ``studio.playlist_copies``: ``copy_playlist_id`` is the primary key, so one
    playlist carries one provenance row — the playlist it was copied from is a
    fact about how it came to exist, not a history.  ``source_playlist_id`` is
    ``ON DELETE SET NULL``: deleting the original must not delete the copy, and
    the copy's rows are its own either way.  ``copied_rows`` is how many
    membership rows the copy was written with, kept so a copy can be checked
    against the row set it was made from without counting it again.
    """

    __tablename__ = "playlist_copies"
    __table_args__ = (
        CheckConstraint(COPY_OP_SHAPE, name="ck_playlist_copies_op"),
        {"schema": STUDIO_SCHEMA},
    )

    copy_playlist_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("user_playlists.id", ondelete="CASCADE"),
        primary_key=True,
        doc="The playlist that was created by copying",
    )
    source_playlist_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("user_playlists.id", ondelete="SET NULL"),
        nullable=True,
        doc="The playlist it was copied from; NULLed if the original is deleted",
    )
    op: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        doc="copy | merge | split | order | shuffle | dedupe",
    )
    copied_rows: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        doc="How many membership rows the copy was written with",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        return (
            f"<PlaylistCopy copy={self.copy_playlist_id} "
            f"source={self.source_playlist_id} op={self.op!r}>"
        )


@event.listens_for(Base.metadata, "before_create")
def _create_studio_schema(target: Any, connection: Any, **kwargs: Any) -> None:
    """Create the ``studio`` schema before ``create_all`` targets its tables.

    The same reason as the genre and covers hooks above: a from-scratch rebuild
    (the drift guard's rebuild half, and ``scripts/bootstrap_schema.py``) must be
    able to build this table, not fail on a schema it was never told to create.
    """
    connection.execute(text(f"CREATE SCHEMA IF NOT EXISTS {STUDIO_SCHEMA}"))


# ---------------------------------------------------------------------------
# The lyrics cache (roadmap F-4)
# ---------------------------------------------------------------------------
#
# One row per track we have asked the key-less provider (LRCLIB) about, and one
# row per (track, language) we have translated a lyric into.  F-4's acceptance
# names the two columns this table exists for — *"the cache records ``provider``
# and ``fetched_at``"* — so both are ``NOT NULL``: a lyric whose origin and time
# are unknown is not a cache entry, it is an unattributed string.
#
# ``fetch_status`` is why a *negative* answer is stored: "LRCLIB has no lyric for
# this track" is the provider's answer and belongs in the cache beside the
# positive ones, kept apart from ``rate_limited``/``error`` (we were not allowed
# to ask, or the call failed) — the pane states each of those in its own words.
#
# The table lives in its own ``lyrics`` schema for the reason 014's, 015's and
# 016's live in ``genre``, ``covers`` and ``studio``: ``scripts/env_check.py``'s
# schema hash and the drift guard cover ``public`` only, so an item landing
# beside four others on one database cannot look like schema drift to them.  The
# migration (``017_lyrics_cache.sql``) creates the same schema, tables and check
# constraints, and the ``before_create`` hook below creates the schema, so
# ``Base.metadata.create_all`` — the bootstrap and the drift guard's rebuild
# half — and a migrated database still agree.

LYRICS_SCHEMA = "lyrics"

#: The four answers a lookup can be cached under.  ``found``/``not_found`` are
#: the provider answering; ``rate_limited``/``error`` are it refusing.
#: ``tests/test_lyrics_lrclib.py`` asserts this stays in step with
#: :data:`spotify_ai.lyrics.lrclib.STATUSES`.
LYRICS_STATUSES: tuple[str, ...] = ("found", "not_found", "rate_limited", "error")

#: How the record was found: the exact signature (``/api/get``) or the name
#: search (``/api/search``).
LYRICS_MATCH_KINDS: tuple[str, ...] = ("exact", "search")

#: The check constraints' shapes, shared verbatim with the migration.
LYRICS_STATUS_SHAPE = (
    "fetch_status IN (" + ", ".join(f"'{s}'" for s in LYRICS_STATUSES) + ")"
)
LYRICS_MATCH_KIND_SHAPE = (
    "match_kind IN (" + ", ".join(f"'{m}'" for m in LYRICS_MATCH_KINDS) + ")"
)


class TrackLyrics(Base):
    """The cached lyric of one track, with the provider and time it came from.

    ``track_id`` is the primary key: "what are this track's lyrics" is one fact,
    and a re-fetch replaces it (moving ``fetched_at`` forward) rather than
    appending a revision.  ``ON DELETE CASCADE``: a lyric for a track the
    catalogue no longer has is not a fact about anything.
    """

    __tablename__ = "track_lyrics"
    __table_args__ = (
        CheckConstraint(LYRICS_STATUS_SHAPE, name="ck_track_lyrics_fetch_status"),
        CheckConstraint(LYRICS_MATCH_KIND_SHAPE, name="ck_track_lyrics_match_kind"),
        {"schema": LYRICS_SCHEMA},
    )

    track_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("tracks.id", ondelete="CASCADE"),
        primary_key=True,
        doc="``tracks.id`` — one cached lyric per track",
    )
    provider: Mapped[str] = mapped_column(
        String(32), nullable=False, doc="Who answered: ``lrclib``"
    )
    provider_id: Mapped[str | None] = mapped_column(
        String(64), nullable=True, doc="The provider's own id for the record"
    )
    match_kind: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="exact",
        server_default="exact",
        doc="exact | search — which endpoint found it",
    )
    instrumental: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
        doc="The provider marks this track as having no words",
    )
    has_synced: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
        doc="A timed lyric is stored — the sync mode's precondition",
    )
    plain_lyrics: Mapped[str | None] = mapped_column(
        Text, nullable=True, doc="Untimed lyric text"
    )
    synced_lyrics: Mapped[str | None] = mapped_column(
        Text, nullable=True, doc="LRC (``[mm:ss.xx]``) timed lyric text"
    )
    fetch_status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        doc="found | not_found | rate_limited | error",
    )
    retry_after_seconds: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        doc="What a 429 asked us to wait, honoured before the next request",
    )
    detail: Mapped[str | None] = mapped_column(
        Text, nullable=True, doc="The provider's (or the network's) own words"
    )
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
        doc="When this row was written — every fetch, including a re-fetch",
    )

    def __repr__(self) -> str:
        return (
            f"<TrackLyrics track={self.track_id} provider={self.provider!r} "
            f"status={self.fetch_status!r}>"
        )


class TrackLyricsTranslation(Base):
    """One lyric translated into one language, line for line.

    A child of :class:`TrackLyrics` (``ON DELETE CASCADE``): a translation of a
    lyric we no longer have is not a fact about anything.  ``lines`` is a JSON
    array with one entry per lyric line — the alignment *is* the contract, and a
    translation with a different line count is refused when it is read back
    (:func:`spotify_ai.lyrics.pane.build_pane`), not shown misaligned.
    """

    __tablename__ = "track_lyrics_translations"
    __table_args__ = ({"schema": LYRICS_SCHEMA},)

    track_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey(f"{LYRICS_SCHEMA}.track_lyrics.track_id", ondelete="CASCADE"),
        primary_key=True,
        doc="The cached lyric this translates",
    )
    lang: Mapped[str] = mapped_column(
        String(16), primary_key=True, doc="A language tag: ``de``, ``pt-BR``"
    )
    lines: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, doc="One entry per lyric line, in order"
    )
    provider: Mapped[str] = mapped_column(
        String(64), nullable=False, doc="Who translated it: ``llm:<model>``"
    )
    mode: Mapped[str] = mapped_column(
        String(8),
        nullable=False,
        default="synced",
        server_default="synced",
        doc="Which line set was translated: synced | plain",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
        doc="When this translation was written",
    )

    def __repr__(self) -> str:
        return (
            f"<TrackLyricsTranslation track={self.track_id} lang={self.lang!r} "
            f"lines={len(self.lines or [])}>"
        )


@event.listens_for(Base.metadata, "before_create")
def _create_lyrics_schema(target: Any, connection: Any, **kwargs: Any) -> None:
    """Create the ``lyrics`` schema before ``create_all`` targets its tables.

    The same reason as the genre, covers and studio hooks above: a from-scratch
    rebuild must be able to build these tables, not fail on a schema it was
    never told to create.
    """
    connection.execute(text(f"CREATE SCHEMA IF NOT EXISTS {LYRICS_SCHEMA}"))


# ---------------------------------------------------------------------------
# The erasure audit log (roadmap H-9)
# ---------------------------------------------------------------------------
#
# An erasure request must leave a row that *proves* the deletion happened.  The
# audit row is written before any ``DELETE`` runs and must survive it, so this
# table is deliberately absent from every list of tables the erasure empties.
#
# It lives in its own ``lifecycle`` schema for the reason 014's, 015's, 016's and
# 017's live in ``genre``, ``covers``, ``studio`` and ``lyrics``: the schema hash
# and the drift guard cover ``public`` only, so a new audit table cannot look
# like schema drift to them.  The migration (``021_data_lifecycle.sql``) creates
# the same schema, table and check constraint, and the ``before_create`` hook
# below creates the schema, so ``Base.metadata.create_all`` — the bootstrap and
# the drift guard's rebuild half — and a migrated database still agree.

LIFECYCLE_SCHEMA = "lifecycle"

#: The three states an erasure audit row can hold.  ``started`` is written first
#: and committed before any deletion; ``completed``/``failed`` are the outcome.
#: ``tests/test_data_lifecycle.py`` asserts this stays in step with
#: :data:`spotify_ai.services.data_lifecycle`'s use of the same words.
ERASURE_AUDIT_STATUSES: tuple[str, ...] = ("started", "completed", "failed")

#: The named states, so no caller retypes the vocabulary as a literal.
ERASURE_STARTED = "started"
ERASURE_COMPLETED = "completed"
ERASURE_FAILED = "failed"

#: The check constraint's shape, shared verbatim with the migration.
ERASURE_AUDIT_STATUS_SHAPE = (
    "status IN (" + ", ".join(f"'{s}'" for s in ERASURE_AUDIT_STATUSES) + ")"
)


class DataErasureLog(Base):
    """One erasure request: written before the deletion, kept after it.

    ``requested_at`` is the moment the audit row was written (before any
    ``DELETE``); ``finished_at`` is when the deletion ended.  ``rows_deleted``
    and ``detail`` record what was removed, per table, which is what makes the
    row a *proof* rather than a note that something was asked for.  Nothing the
    erasure touches may ever list this table.
    """

    __tablename__ = "data_erasure_log"
    __table_args__ = (
        CheckConstraint(ERASURE_AUDIT_STATUS_SHAPE, name="ck_data_erasure_status"),
        {"schema": LIFECYCLE_SCHEMA},
    )

    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True, doc="Audit row id"
    )
    scope: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="all",
        server_default="all",
        doc="What the request covered: 'all' for the GDPR delete-all path",
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=ERASURE_STARTED,
        server_default=ERASURE_STARTED,
        doc="started | completed | failed",
    )
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
        doc="When the audit row was written — before any deletion ran",
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        doc="When the deletion ended (null while it is still the only write)",
    )
    tables_cleared: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
        doc="How many tables the erasure actually emptied",
    )
    rows_deleted: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        default=0,
        server_default=text("0"),
        doc="How many rows the erasure removed, summed across tables",
    )
    detail: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
        doc="Per-table row counts, keyed by table name",
    )
    error: Mapped[str | None] = mapped_column(
        Text, nullable=True, doc="The failure, when status is 'failed'"
    )

    def __repr__(self) -> str:
        return (
            f"<DataErasureLog id={self.id} scope={self.scope!r} "
            f"status={self.status!r} rows={self.rows_deleted}>"
        )


class MemoryLifecycleEntry(Base):
    """One life per stored memory: identity, importance, restatements (F-10).

    Mirrors ``migrations/022_memory_lifecycle.sql``, in the same ``lifecycle``
    schema as :class:`DataErasureLog` and for the same reason — the schema hash and
    the drift guard cover ``public`` only, so this ledger cannot look like schema
    drift to them.

    It is *not* a copy of ``conversation_memory``: the words, the session, the
    sentiment and the vector stay in the public table, and this holds only what
    F-10 decides about them.  The row is created lazily, the first time a memory is
    restated or scored, so a memory written by an older path has no entry until
    something asks.

    Retirement is deliberately absent: it already has one home (F-11's flag,
    read and written only through ``spotify_ai/ai/memory/lifecycle.py``), and a
    second ``retired_at`` here would be a second truth.
    """

    __tablename__ = "memory_entry"
    __table_args__ = (
        CheckConstraint(
            "importance >= 0 AND importance <= 1", name="ck_memory_entry_importance"
        ),
        {"schema": LIFECYCLE_SCHEMA},
    )

    memory_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("conversation_memory.id", ondelete="CASCADE"),
        primary_key=True,
        doc="The memory this ledger describes — one row per memory, never two",
    )
    dedupe_key: Mapped[str | None] = mapped_column(
        String(128),
        nullable=True,
        doc="The identity of the statement; NULL for rows written before F-10",
    )
    importance: Mapped[float] = mapped_column(
        Float,
        nullable=False,
        default=0.5,
        server_default=text("0.5"),
        doc="How much the memory is worth, 0..1; decayed by age to decide retirement",
    )
    merge_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
        doc="How many times this fact was restated and merged instead of duplicated",
    )
    superseded_by: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("conversation_memory.id", ondelete="SET NULL"),
        nullable=True,
        doc="The newer memory that replaced this one; never a merge target",
    )
    last_evidence_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        doc="When this memory was last recalled or restated — the clock decay reads",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
        doc="When the ledger row was written",
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
        doc="When importance or merge_count last moved",
    )

    def __repr__(self) -> str:
        return (
            f"<MemoryLifecycleEntry memory_id={self.memory_id} "
            f"importance={self.importance} merges={self.merge_count}>"
        )


class PromptFeedback(Base):
    """Persistent suggested-prompt tap/dismiss feedback (P3.1/P3.2)."""

    __tablename__ = "prompt_feedback"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    session_key: Mapped[str] = mapped_column(String(160), nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    label: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    query: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    kind: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class LearningDirective(Base):
    """Natural-language instruction that steers active Hindsight learning (P3.4)."""

    __tablename__ = "learning_directive"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    directive: Mapped[str] = mapped_column(String(500), nullable=False)
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class PlaylistUndoSnapshot(Base):
    """Pre-edit playlist URI snapshot for 24h DB-backed Undo (P2.4)."""

    __tablename__ = "playlist_undo_snapshot"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    playlist_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    playlist_name: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    previous_uris: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    new_uris: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    reason: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    undone_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class McpServer(Base):
    """Persisted runtime HTTP MCP server config (P5.2)."""

    __tablename__ = "mcp_server"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    url: Mapped[str] = mapped_column(String(512), nullable=False)
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    bearer_token: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    description: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


@event.listens_for(Base.metadata, "before_create")
def _create_lifecycle_schema(target: Any, connection: Any, **kwargs: Any) -> None:
    """Create the ``lifecycle`` schema before ``create_all`` targets its table.

    Without this a from-scratch rebuild (``Base.metadata.create_all``) fails on
    the first ``lifecycle.*`` table, which would make the drift guard's rebuild
    half the only path that cannot be built.
    """
    connection.execute(text(f"CREATE SCHEMA IF NOT EXISTS {LIFECYCLE_SCHEMA}"))
