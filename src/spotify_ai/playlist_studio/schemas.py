"""The wire shapes of the playlist editing block (roadmap D-5).

The planning itself lives in :mod:`spotify_ai.playlist_studio.edits` as plain
frozen dataclasses, so the rules can be unit-tested without an HTTP client; these
models are the *rendering* of one plan, and they carry the two properties Phase D
asks a preview for: **counts plus a sample**, and the sentence stating what was
done.  Every count here is exact even when the list beside it is truncated —
``result_count`` is the length of the whole result and ``result`` is the first
``sample`` rows of it, ``removed_count`` is every removal and ``removed`` is the
first ``sample`` of them — because a truncated list that looks complete is a
wrong number, which is the failure class this campaign exists to remove.
"""

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field

from spotify_ai.playlist_studio import edits


class StudioTrack(BaseModel):
    """One membership row as the preview renders it."""

    model_config = ConfigDict(from_attributes=True)

    playlist_track_id: int = Field(description="playlist_tracks.id — the row")
    playlist_id: int = Field(description="The playlist the row belongs to")
    position: int = Field(description="The row's position in that playlist")
    track_id: int | None = Field(default=None, description="tracks.id, or null")
    title: str = Field(description="Track name, or '(unknown)'")
    artist: str = Field(description="Artist name, or '(unknown)'")
    duration_ms: int | None = Field(default=None, description="Track duration")
    added_at: datetime | None = Field(
        default=None, description="When it was added to the playlist"
    )
    tempo: float | None = Field(default=None, description="BPM, when measured")
    energy: float | None = Field(default=None, description="0–1, when measured")
    valence: float | None = Field(default=None, description="0–1, when measured")
    loudness: float | None = Field(
        default=None, description="dB (negative), when measured — D-11 reads this"
    )
    release_date: date | None = Field(
        default=None, description="Always null today — see the module docstring"
    )
    mood: str | None = Field(
        default=None, description="Quadrant, or null when the pair is not measured"
    )
    source: str = Field(
        default="", description="The playlist (by name) this row was read from"
    )

    @classmethod
    def of(cls, row: edits.EditTrack) -> "StudioTrack":
        """The rendered form of a planner row."""
        return cls(
            playlist_track_id=row.playlist_track_id,
            playlist_id=row.playlist_id,
            position=row.position,
            track_id=row.track_id,
            title=row.title,
            artist=row.artist,
            duration_ms=row.duration_ms,
            added_at=row.added_at,
            tempo=row.tempo,
            energy=row.energy,
            valence=row.valence,
            release_date=row.release_date,
            mood=row.mood,
            source=row.source,
        )


class RowRefView(BaseModel):
    """A row named by address: which playlist row, where, and what it was."""

    model_config = ConfigDict(from_attributes=True)

    playlist_id: int
    playlist_track_id: int
    position: int
    label: str


class RemovedDuplicate(BaseModel):
    """One duplicate removed, the key that matched it, and what survived."""

    model_config = ConfigDict(from_attributes=True)

    key: str = Field(description="The dedupe key that matched these two rows")
    key_value: str = Field(description="The value the key held for them")
    kind: str = Field(description="'exact' (same track) or 'near' (same name)")
    removed_playlist_id: int
    removed_playlist_track_id: int
    removed_position: int
    removed_label: str
    removed_source: str = Field(description="The source playlist it came from")
    kept_playlist_id: int = Field(description="The surviving row's playlist")
    kept_playlist_track_id: int
    kept_position: int
    kept_label: str


class DedupeView(BaseModel):
    """A dedupe report: exact counts, the removals, and what could not be decided."""

    key: str
    key_description: str
    kind: str
    input_rows: int = Field(description="Rows considered before dedupe")
    kept_rows: int = Field(description="Rows that survived")
    removed_count: int = Field(description="Every removal, exactly")
    groups: int = Field(description="Distinct key values that held more than one row")
    removed: list[RemovedDuplicate] = Field(
        default_factory=list, description="The first 'sample' removals"
    )
    sample_truncated: bool = Field(
        default=False,
        description="True when 'removed' is shorter than 'removed_count'",
    )
    removed_by_source: dict[str, int] = Field(
        default_factory=dict, description="Removals per source playlist"
    )
    unidentified_count: int = Field(
        default=0, description="Rows with no identity under this key — never removed"
    )
    unidentified: list[RowRefView] = Field(default_factory=list)


class SplitPartView(BaseModel):
    """One part of a split: its label, its exact count, and a sample of its rows."""

    label: str
    count: int
    sample: list[StudioTrack] = Field(default_factory=list)
    sample_truncated: bool = False


class SplitView(BaseModel):
    """A split: the axis, the sentence stating it, and the parts in order."""

    mode: str
    mode_text: str
    size: int | None = None
    total_rows: int = Field(description="Rows split — the parts' counts sum to this")
    counts: dict[str, int] = Field(default_factory=dict)
    parts: list[SplitPartView] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class SourceView(BaseModel):
    """One playlist a preview read, and whether the read was complete."""

    playlist_id: int
    name: str
    rows_read: int
    rows_total: int
    truncated: bool


class OrderView(BaseModel):
    """The rule that was applied, its keys, and the sentence stating it."""

    name: str
    keys: list[str]
    text: str


class ShuffleView(BaseModel):
    """The permutation that was applied, and the seed that reproduces it."""

    algorithm: str
    seed: int
    text: str


class SkippedParamView(BaseModel):
    """A URL parameter that was not applied, and the reason it was not."""

    name: str
    value: str
    reason: str


class NormalizeGainView(BaseModel):
    """One row's measured level and the gain that would reach the target (D-11)."""

    playlist_track_id: int = Field(description="The row this gain belongs to")
    title: str = Field(description="Track name, for a person reading the sample")
    loudness: float = Field(description="The row's measured level, in dB")
    gain_db: float = Field(description="Target minus measured, in dB")


class NormalizeView(BaseModel):
    """What a normalize plan aims at, and the two jumps it is judged by (D-11).

    ``max_step_before`` and ``max_step_after`` are the claim: the largest
    difference between consecutive tracks in the playlist's own order, and in the
    order this plan would produce.  The operation is only worth offering when the
    second is smaller, and the preview states both rather than the conclusion.
    """

    target_lufs: float = Field(description="The level the sequence is aimed at")
    text: str = Field(description="What the operation does, in one sentence")
    measured_count: int = Field(description="Rows carrying a usable measurement")
    unmeasured_count: int = Field(
        description="Rows with no usable measurement, kept at the end in their own order"
    )
    max_step_before: float | None = Field(
        default=None, description="Largest consecutive jump in the playlist's own order"
    )
    max_step_after: float | None = Field(
        default=None, description="Largest consecutive jump in the planned order"
    )
    gains: list[NormalizeGainView] = Field(
        default_factory=list, description="The first 'sample' rows' levels and gains"
    )


class StudioPreview(BaseModel):
    """One editing operation's preview: what it did, and what it would remove.

    Nothing in this payload has been written anywhere.  ``result`` is the track
    list the operation *would* produce, ``result_count`` is its whole length, and
    every ``removed_*``/``kept_*`` pair in ``duplicates`` names a row by its own
    address, so a caller (or a person) can check the claim rather than trust it.
    """

    status: str = "ok"
    op: str
    op_text: str
    statements: list[str] = Field(
        default_factory=list, description="What was asked for, in words"
    )
    sources: list[SourceView] = Field(default_factory=list)
    read_rows: int = Field(description="Membership rows read, across all sources")
    read_truncated: bool = Field(
        default=False, description="True when a source was read short of its length"
    )
    result_count: int = Field(description="The result's whole length")
    result: list[StudioTrack] = Field(
        default_factory=list, description="The first 'sample' rows of the result"
    )
    result_truncated: bool = False
    order: OrderView
    shuffle: ShuffleView | None = None
    duplicates: DedupeView | None = None
    split: SplitView | None = None
    normalize: NormalizeView | None = None
    skipped: list[SkippedParamView] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
