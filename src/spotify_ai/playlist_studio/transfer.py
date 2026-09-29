"""Making a copy — the name it gets, the preview it shows, the provenance it leaves (D-8).

Roadmap acceptance (verbatim): *"A copy in-app is a new row set with a provenance
link to its source; export produces a real file validated by parsing it back;
exports land in the bucket from v2's P0-5, not /tmp"*.

Two of those clauses are about a **copy**, and Phase D's standing rule is what
shapes them: *every mutation is preview-first*.  So the copy is two steps and this
module is the first one — a pure :func:`copy_preview` over rows somebody already
read, which states exactly what the copy would contain, under exactly the name it
would take, and **writes nothing**.  The second step is
:func:`spotify_ai.db.playlist_copies.create_copy`, reached only from an explicit
POST.

**A copy is a new row set, and it says where it came from.**  The rows are
*renumbered* ``1..n`` (a copy's positions are its own; the source's may be sparse
or shared) and the new playlist gets a provenance row in ``studio.playlist_copies``
pointing at the playlist it was copied from.  A copy with no provenance link is
exactly what the acceptance calls out, so the link is not a nice-to-have here: it
is the difference between "a playlist that looks like another one" and "a copy of
it", and the store writes both in one transaction.

**The Spotify half is D-9's, and this module says so instead of faking it.**
``ROADMAP.md`` gives the write-back to D-9, behind A-11's scope check; it is built
there, on its own screen, and this page keeps offering the export path that needs
no scope at all.  When the write scope is missing,
:func:`spotify_transfer_state` answers *unavailable* with A-11's own measured
reason rather than a claim about a capability nothing here has.  Nothing in this
module makes a mutating Spotify call.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from spotify_ai.playlist_studio.exports import ExportRow

#: The operation a plain duplicate records as its provenance.  It is also the
#: one value in ``studio.playlist_copies.op``'s vocabulary that is not one of
#: D-5's edit operations: those name a *saved result*, this names a copy.
COPY_OP = "copy"

#: How many rows a preview lists by name.  The count is always the whole copy;
#: the sample is bounded because a 400-track playlist does not belong in one
#: screenful, and a truncated list that looked complete would be a wrong number.
COPY_SAMPLE_LIMIT_DEFAULT = 50
COPY_SAMPLE_LIMIT_MAX = 500

#: Why this screen does not offer the Spotify half, in the words it renders.  The
#: write-back itself is D-9's, on the playlist's own ``/writeback`` screen; this
#: page says where it is rather than claiming it does not exist.
D9_WRITE_BACK_NOTE = (
    "Writing a copy to Spotify is D-9's write-back, behind A-11's scope check — "
    "it is on the playlist's write-back screen, where it is offered only while "
    "the token's playlist-modify scopes are granted. This screen offers the "
    "export below, which needs no scope at all."
)


def copy_name(source_name: str, existing_names: Iterable[str]) -> str:
    """The first free ``"<name> (copy)"``, then ``"<name> (copy) 2"``, and so on.

    ``user_playlists.name`` carries no unique constraint — the same name twice is
    legal and the library would show two identical cards — so the copy does not
    rely on the database to notice a clash.  The comparison is case- and
    whitespace-insensitive, because two names that differ only in case are two
    names a reader cannot tell apart.
    """
    taken = {name.strip().casefold() for name in existing_names}
    base = f"{source_name} (copy)"
    if base.strip().casefold() not in taken:
        return base
    suffix = 2
    while f"{base} {suffix}".strip().casefold() in taken:
        suffix += 1
    return f"{base} {suffix}"


@dataclass(frozen=True, slots=True)
class CopyPreview:
    """What a copy would be, before anything is written.

    ``rows`` is the whole copy's length and ``sample`` its first
    ``sample_limit`` rows; ``statements`` are the sentences the surface renders,
    so the page and the payload cannot disagree about what was asked for.
    """

    source_playlist_id: int
    source_name: str
    target_name: str
    rows: int
    sample: tuple[ExportRow, ...]
    sample_limit: int
    spotify_available: bool
    spotify_note: str
    statements: tuple[str, ...]

    @property
    def writes(self) -> bool:
        """``False``, always — a preview is not a write (Phase D's rule)."""
        return False

    @property
    def sample_truncated(self) -> bool:
        """Whether the named rows are fewer than the copy's rows."""
        return len(self.sample) < self.rows


def spotify_transfer_state(
    *, measured: bool, enabled: bool, reason: str = ""
) -> tuple[bool, str]:
    """Whether a transfer *to Spotify* is offered, and the sentence why not.

    Two answers, in this order:

    * the scope probe measured the token and the write scope is **absent** — the
      refusal is A-11's own reason, quoted;
    * otherwise this page simply does not offer the transfer, and
      :data:`D9_WRITE_BACK_NOTE` says where the write-back lives (D-9's own
      screen) and that the export is the path that needs no scope.

    Either way the answer is *not offered*: this item implements the in-app copy
    and the export, and a surface that offered a transfer would be offering a call
    this page does not make.
    """
    if measured and not enabled:
        note = (
            f"Writing to Spotify is refused — {reason or 'the write scope is not granted'}. "
            f"{D9_WRITE_BACK_NOTE}"
        )
        return False, note
    return False, D9_WRITE_BACK_NOTE


def copy_preview(
    *,
    source_playlist_id: int,
    source_name: str,
    rows: Sequence[ExportRow],
    existing_names: Iterable[str],
    sample_limit: int = COPY_SAMPLE_LIMIT_DEFAULT,
    spotify: tuple[bool, str] | None = None,
) -> CopyPreview:
    """The copy *rows* would produce, as a preview and nothing more.

    The sample is the **renumbered** rows — the copy's own order and positions —
    because that is what would be written; showing the source's positions would
    be showing a list the copy does not have.  ``spotify`` is the pair
    :func:`spotify_transfer_state` returns, so a caller reads the scope once and
    the preview renders that answer rather than guessing at it.
    """
    limit = max(1, min(int(sample_limit), COPY_SAMPLE_LIMIT_MAX))
    copied = tuple(rows)
    target = copy_name(source_name, existing_names)
    available, note = spotify if spotify is not None else (False, D9_WRITE_BACK_NOTE)
    statements = (
        f"Copy “{source_name}” (playlist {source_playlist_id}) into a new playlist "
        f"named “{target}”.",
        f"The copy holds {len(copied):,} row(s), in the same order, renumbered "
        f"from 1 to {len(copied):,}.",
        "The new playlist records the playlist it was copied from — a copy "
        "without that link would not be a copy, it would be a look-alike.",
        "Nothing is written until this preview is confirmed.",
    )
    return CopyPreview(
        source_playlist_id=int(source_playlist_id),
        source_name=source_name,
        target_name=target,
        rows=len(copied),
        sample=tuple(copied[:limit]),
        sample_limit=limit,
        spotify_available=available,
        spotify_note=note,
        statements=statements,
    )
