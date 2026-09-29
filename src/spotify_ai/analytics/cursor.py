"""Opaque paging cursors for the playback history (C-5).

The roadmap's acceptance is *"paging is stable under new plays (cursor, not
offset)"*.  A cursor is stable where an offset is not: ``OFFSET 25`` names the
26th row *of the current result set*, so a play that arrives between two requests
pushes every later row down by one and the reader sees a row twice (or, in the
other direction, skips one).  A keyset cursor names the **last row already
delivered** — its ``observed_at`` and its id — and the next page asks for rows
strictly older than that, which no new play can move: a new play is newer than
the boundary, so it sorts above it and the pages that follow are untouched.  The
new play is not lost either: it is what a *reload* of the first page shows.

The token is the ``(observed_at, id)`` pair, base64url-encoded, so a client
treats it as opaque instead of assembling one by hand from a timestamp — and so
the format can change without a redirect.  The id is part of it because
``observed_at`` is not unique: two plays of the same track in the same second
share a timestamp, and an id-less cursor would loop on them forever.  It is a
*secondary* key in the ordering, not a correctness fudge: the query orders by
``(ts, id)`` both descending, and the cursor breaks the tie the same way.

The playlist detail (D-2) pages the same way over a different key, so it has
its own prefix and its own pair — see :func:`encode_playlist_cursor`.  The two
share :class:`InvalidCursor` and the base64url envelope, and the prefix is what
keeps a history token from being half-parsed as a playlist boundary.

The listening session's **address** (C-10) is the third member of the family and
the simplest: a session *is* its start instant, so the token carries one instant
and nothing else, and it is addressed rather than paged.  It is a token and not a
raw ISO string for one concrete reason: an ISO offset contains ``+``, and ``+``
in a query string is a space — ``?start=…T22:30:01+00:00`` arrives as
``…T22:30:01 00:00`` and parses as nothing.  A token is URL-safe by
construction, so a copied link keeps working.
"""

import base64
import binascii
from datetime import UTC, datetime

__all__ = [
    "CURSOR_PREFIX",
    "PLAYLIST_CURSOR_PREFIX",
    "SESSION_ADDRESS_PREFIX",
    "InvalidCursor",
    "decode_cursor",
    "decode_playlist_cursor",
    "decode_session_address",
    "encode_cursor",
    "encode_playlist_cursor",
    "encode_session_address",
]

#: Names the cursor format, so a token minted by an older deploy is rejected
#: loudly instead of being half-parsed as a timestamp.
CURSOR_PREFIX = "h1"

#: The playlist detail's own prefix (D-2).  Distinct from :data:`CURSOR_PREFIX`
#: so the two pages cannot accept each other's tokens.
PLAYLIST_CURSOR_PREFIX = "p1"

#: The listening session's own prefix (C-10), for the same reason again.
SESSION_ADDRESS_PREFIX = "s1"

_SEPARATOR = "|"


class InvalidCursor(ValueError):
    """A cursor that was not minted by :func:`encode_cursor`."""


def encode_cursor(observed_at: datetime, play_id: int) -> str:
    """The opaque cursor for the last row of a page.

    ``observed_at`` is written in UTC with an explicit offset, so a token does
    not depend on the timezone of the process that minted it.
    """
    moment = (
        observed_at
        if observed_at.tzinfo is not None
        else observed_at.replace(tzinfo=UTC)
    )
    payload = _SEPARATOR.join(
        (CURSOR_PREFIX, moment.astimezone(UTC).isoformat(), str(int(play_id)))
    )
    return base64.urlsafe_b64encode(payload.encode("ascii")).decode("ascii").rstrip("=")


def decode_cursor(token: str | None) -> tuple[datetime, int] | None:
    """The ``(observed_at, play_id)`` a cursor names, or ``None`` for no cursor.

    An empty or whitespace-only token means "no cursor" — the first page — rather
    than an error, because that is what a form or an ``hx-get`` sends for
    "nothing yet".

    Anything else is parsed strictly and raises :class:`InvalidCursor` when it is
    not a token this module minted: a truncated or corrupted cursor must not
    silently become page one (the reader would page back to the top and never
    notice) nor a 500.  The caller decides which of those it wants; the history
    page renders the first page and says so.
    """
    if token is None or not token.strip():
        return None
    padded = token.strip() + "=" * (-len(token.strip()) % 4)
    try:
        payload = base64.urlsafe_b64decode(padded.encode("ascii")).decode("ascii")
    except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
        raise InvalidCursor("cursor is not base64url text") from exc

    parts = payload.split(_SEPARATOR)
    if len(parts) != 3 or parts[0] != CURSOR_PREFIX:
        raise InvalidCursor(f"cursor is not a {CURSOR_PREFIX} cursor")
    try:
        observed_at = datetime.fromisoformat(parts[1])
        play_id = int(parts[2])
    except ValueError as exc:
        raise InvalidCursor("cursor does not carry a timestamp and a play id") from exc
    if observed_at.tzinfo is None:
        observed_at = observed_at.replace(tzinfo=UTC)
    return observed_at, play_id


def encode_playlist_cursor(position: int, playlist_track_id: int) -> str:
    """The opaque cursor for the last track row of a playlist page (D-2).

    The pair is ``(playlist_tracks.position, playlist_tracks.id)`` — what the
    track list is ordered and keyset-paged by.  ``position`` is the playlist's
    own order and is unique within a playlist today (measured 2026-09-28: 0 of
    1,739 playlists carry a duplicate position), but the row id rides along as
    the tie-breaker: a re-import that ever wrote two rows at one position must
    still page without looping, and the query's ``ORDER BY (position, id)``
    breaks the tie the same way.
    """
    payload = _SEPARATOR.join(
        (PLAYLIST_CURSOR_PREFIX, str(int(position)), str(int(playlist_track_id)))
    )
    return base64.urlsafe_b64encode(payload.encode("ascii")).decode("ascii").rstrip("=")


def decode_playlist_cursor(token: str | None) -> tuple[int, int] | None:
    """The ``(position, playlist_track_id)`` a playlist cursor names, or ``None``.

    An empty or whitespace-only token means "no cursor" — the first page — the
    same as :func:`decode_cursor`.  Anything else is parsed strictly and raises
    :class:`InvalidCursor` when it is not a token this module minted; the page
    then renders the first page and says so rather than 500-ing.
    """
    if token is None or not token.strip():
        return None
    stripped = token.strip()
    padded = stripped + "=" * (-len(stripped) % 4)
    try:
        payload = base64.urlsafe_b64decode(padded.encode("ascii")).decode("ascii")
    except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
        raise InvalidCursor("cursor is not base64url text") from exc

    parts = payload.split(_SEPARATOR)
    if len(parts) != 3 or parts[0] != PLAYLIST_CURSOR_PREFIX:
        raise InvalidCursor(f"cursor is not a {PLAYLIST_CURSOR_PREFIX} cursor")
    try:
        return int(parts[1]), int(parts[2])
    except ValueError as exc:
        raise InvalidCursor("cursor does not carry a position and a row id") from exc


def encode_session_address(started_at: datetime) -> str:
    """The address of one listening session: its start instant, as a token (C-10).

    A session is named by the instant its first play happened — the value the
    summary hands out and the detail page is asked for — and that instant *is*
    the address: re-deriving the islands over the same window and threshold
    yields the same session, so no other identifier is needed (or could be
    staler).  The instant is written in UTC with an explicit offset, like every
    other cursor here, so the token does not depend on the timezone of the
    process that minted it.
    """
    moment = (
        started_at if started_at.tzinfo is not None else started_at.replace(tzinfo=UTC)
    )
    payload = _SEPARATOR.join(
        (SESSION_ADDRESS_PREFIX, moment.astimezone(UTC).isoformat())
    )
    return base64.urlsafe_b64encode(payload.encode("ascii")).decode("ascii").rstrip("=")


def decode_session_address(token: str | None) -> datetime | None:
    """The start instant a session address names, or ``None`` for no address.

    An empty or whitespace-only token means "no address at all" — the same
    convention, and the same :class:`InvalidCursor` on anything this module did
    not mint, as the two paging cursors above.  The *caller* decides what a bad
    address means: the API answers 422 (the caller sent a token that is not
    ours) and the page renders "no such session" (nothing to show), and neither
    may quietly fall back to some other session.
    """
    if token is None or not token.strip():
        return None
    stripped = token.strip()
    padded = stripped + "=" * (-len(stripped) % 4)
    try:
        payload = base64.urlsafe_b64decode(padded.encode("ascii")).decode("ascii")
    except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
        raise InvalidCursor("address is not base64url text") from exc

    parts = payload.split(_SEPARATOR)
    if len(parts) != 2 or parts[0] != SESSION_ADDRESS_PREFIX:
        raise InvalidCursor(f"address is not a {SESSION_ADDRESS_PREFIX} address")
    try:
        started_at = datetime.fromisoformat(parts[1])
    except ValueError as exc:
        raise InvalidCursor("address does not carry a timestamp") from exc
    if started_at.tzinfo is None:
        started_at = started_at.replace(tzinfo=UTC)
    return started_at
