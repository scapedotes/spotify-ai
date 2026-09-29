"""D-9 · write-back to Spotify: six operations, planned before they are sent.

``ROADMAP.md``'s row is the contract: *with the scope present, a created playlist
is visible in the owner's Spotify account (verified by re-reading it through the
API); with it absent, every write affordance is hidden with a stated reason and
the export path is offered instead; nothing claims success without a read-back*.

Three of those clauses are this module's, and the whole package is the item:

``ops``
    The six operations as **pure plans** over rows somebody already read —
    create, rename, reorder, delete a playlist, add and remove tracks.  A plan
    states the exact number it would change, the sentences it would carry out and
    the reason it is not offered, and it writes nothing.
``verify``
    The read-back: a re-read of the playlist through the API, turned into a
    yes/no verdict.  This is the half that makes the item's last clause true —
    nothing here, and nothing downstream, calls a write a success without it.
``client``
    The HTTP: one request per planned call against ``api.spotify.com``.
``engine``
    The executor: the plan in, the calls out (a dry run), or the calls, the
    read-back and the verdict (a real run).

**The scope gate is not reinvented here.**  A-11 measures the owner's token once
at startup and leaves the report on ``app.state.spotify_scope_report``;
:func:`spotify_ai.bulk_sync.scope.capability_view` — D-7's own reader of that
report, and the precedent this item follows — turns it into the two answers a
surface needs: *hide* the affordance the moment the capability is not known
granted, and *refuse* the write only when the measurement positively says the
scope is absent.  This module consumes that view; it does not add a second one.

The one capability every operation here needs is ``playlist_write``, whose scopes
are ``playlist-modify-public`` + ``playlist-modify-private`` (A-11's own table).
"""

from . import engine, ops, verify
from .client import SpotifyWriteBackClient, build_client

__all__ = [
    "SpotifyWriteBackClient",
    "build_client",
    "engine",
    "ops",
    "verify",
]
