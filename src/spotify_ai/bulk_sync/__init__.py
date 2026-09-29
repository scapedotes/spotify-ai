"""D-7's rules: the six sync operations, as pure functions over playlist rows.

The roadmap row is *"Bulk like / follow sync (IMG-7): like or unlike all songs in
a playlist, remove liked-but-unliked, follow or unfollow all artists — each with a
preview and an explicit count"*, and it is marked **High** because it is the item
with the largest blast radius.  That is why the acceptance criteria are a triad,
and this package is built around them:

* the **preview** states the exact number of items affected *before* anything
  happens — :func:`plan` returns the affected items themselves, so the count is
  ``len(items)`` and never a separately-computed guess;
* the **dry run** performs no writes and is the default
  (:func:`spotify_ai.bulk_sync.engine.execute` with ``dry_run=True``), so the
  tests never touch the owner's real Spotify account;
* every **batch** writes an audit row
  (:class:`spotify_ai.bulk_sync.engine.BatchAudit`, persisted by the caller's
  sink), and the batches are chunked to Spotify's documented request ceilings with
  exponential backoff.

Nothing in :mod:`~spotify_ai.bulk_sync.ops` calls Spotify and nothing in it
writes: it is arithmetic over the rows a playlist read hands it.
"""

from spotify_ai.bulk_sync import client, engine, ops, preview, schemas, scope

__all__ = ["client", "engine", "ops", "preview", "schemas", "scope"]
