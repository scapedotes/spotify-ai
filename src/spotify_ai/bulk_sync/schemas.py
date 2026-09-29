"""The wire shapes D-7's preview and run render (roadmap D-7).

:mod:`spotify_ai.bulk_sync.ops` is the arithmetic — pure functions over rows;
these models are the *rendering* of one plan, and they carry the two properties
Phase D asks a preview for:

* **counts plus a sample** — ``count`` is over the whole set and ``items`` is the
  capped list, with ``items_truncated`` saying so, because a truncated list that
  looks complete is a wrong number;
* **the sentence stating what happens** — ``text`` and ``notes``, plus
  ``capability_state`` and ``capability_reason``, which is where A-11's
  "affordance hidden with a stated reason" becomes visible on the page.

``SyncRunView`` is the other half: what one execution (or one dry run) actually
did, batch by batch, so "nothing may claim success without a read-back" has a
shape to be read back into.
"""

from pydantic import BaseModel, ConfigDict, Field

#: The preview's two outcomes.  A playlist the library does not hold is not an
#: error: it is ``missing_playlist``, and the page answers 404 — the rule D-2's
#: and D-5's pages already follow ("it is not there" is not "we could not look").
STATUS_OK = "ok"
STATUS_MISSING_PLAYLIST = "missing_playlist"

#: A run's outcomes.  ``dry_run`` is the default and performs nothing;
#: ``refused`` is a write A-11's measurement forbids (or a plan that is not
#: exact); ``ok``/``partial``/``error`` are the real executions.
RUN_DRY_RUN = "dry_run"
RUN_OK = "ok"
RUN_PARTIAL = "partial"
RUN_ERROR = "error"
RUN_REFUSED = "refused"


class SyncItemView(BaseModel):
    """One item a preview lists — a track, an artist, or a playlist row."""

    model_config = ConfigDict(frozen=True)

    kind: str = Field(description="track | artist")
    key: str = Field(description="The Spotify id the request would carry")
    label: str = Field(description="What the row is called")
    detail: str = Field(default="", description="The artist, or the credit count")
    occurrences: int = Field(ge=1, description="Membership rows this item covers")
    positions: tuple[int, ...] = Field(
        default_factory=tuple, description="Playlist positions it occupies"
    )


class SkippedRowView(BaseModel):
    """A membership row the operation cannot touch, and the stated reason."""

    model_config = ConfigDict(frozen=True)

    playlist_track_id: int
    label: str
    reason: str


class SyncOpPreview(BaseModel):
    """One operation's preview: the exact count, a sample, and what hides it."""

    model_config = ConfigDict(frozen=True)

    op: str
    text: str = Field(description="The one sentence this operation states about itself")
    target: str = Field(description="library | playlist | follows")
    owner: str = Field(description="The roadmap item that owns this target's write")
    capability: str = Field(description="The A-11 capability the write needs")
    capability_state: str = Field(description="granted | hidden | not_measured")
    capability_measured: bool
    capability_reason: str | None = Field(
        default=None, description="Why the affordance is hidden, in A-11's words"
    )
    count: int = Field(ge=0, description="The exact number of items affected")
    rows_affected: int = Field(ge=0, description="Membership rows those items cover")
    already: int = Field(
        ge=0, description="Items (or rows) already in the desired state, left alone"
    )
    batch_size: int = Field(ge=1, description="Items per request (Spotify's ceiling)")
    batches: int = Field(ge=0, description="Requests the operation takes")
    exact: bool = Field(
        description="False when the read was truncated: count is a floor"
    )
    items: tuple[SyncItemView, ...] = Field(
        default_factory=tuple, description="The sample, never the count"
    )
    items_truncated: bool = Field(
        default=False, description="True when items is shorter than count"
    )
    skipped: tuple[SkippedRowView, ...] = Field(default_factory=tuple)
    notes: tuple[str, ...] = Field(default_factory=tuple)

    @property
    def executable(self) -> bool:
        """Whether a surface may offer the control — A-11's known-granted rule."""
        return self.capability_state == "granted"

    @property
    def sample_label(self) -> str:
        """The sentence that keeps a sample from reading as the whole list."""
        if not self.items_truncated:
            return f"all {self.count}"
        return f"the first {len(self.items)} of {self.count}"


class SyncPreview(BaseModel):
    """Every operation's preview for one playlist (D-7)."""

    model_config = ConfigDict(frozen=True)

    status: str
    playlist_id: int
    playlist_name: str | None = None
    playlist_spotify_id: str | None = None
    rows_read: int = Field(default=0, ge=0)
    rows_total: int = Field(default=0, ge=0)
    truncated: bool = False
    exact: bool = True
    ops: tuple[SyncOpPreview, ...] = Field(default_factory=tuple)
    notes: tuple[str, ...] = Field(default_factory=tuple)

    def op(self, name: str) -> SyncOpPreview | None:
        """The preview for operation *name*, or ``None`` when it is not here."""
        for entry in self.ops:
            if entry.op == name:
                return entry
        return None


class BatchView(BaseModel):
    """One request's outcome — and whether its audit row was written."""

    model_config = ConfigDict(frozen=True)

    index: int
    items: int = Field(ge=0)
    status: str = Field(description="ok | error")
    attempts: int = Field(ge=1)
    audited: bool = Field(description="True when the batch's audit row was written")
    error: str | None = None


class SyncRunView(BaseModel):
    """What one execution (or one dry run) did, batch by batch (D-7)."""

    model_config = ConfigDict(frozen=True)

    op: str
    text: str
    dry_run: bool
    status: str
    planned: int = Field(ge=0)
    applied: int = Field(ge=0)
    batches: tuple[BatchView, ...] = Field(default_factory=tuple)
    reason: str | None = None
    calls: tuple[str, ...] = Field(
        default_factory=tuple, description="The requests a dry run would send"
    )

    @property
    def audited_batches(self) -> int:
        """How many batches left an audit row behind."""
        return sum(1 for batch in self.batches if batch.audited)
