"""The playlist studio: the editing block's rules, its payloads and its files (D-5, D-8).

Five modules, one layer each — the split exists so each half can be tested
without the others:

``edits``
    The rules, as pure functions over rows: merge, split, order, seeded shuffle
    and dedupe, plus the URL → :class:`~edits.EditRequest` resolver that is the
    only place a query string becomes an edit.
``schemas``
    The wire shapes a preview renders: exact counts **and** a sample, because a
    truncated list that looks complete is a wrong number.
``preview``
    The front door: an :class:`~edits.EditRequest` and the rows it names, in,
    and the :class:`~schemas.StudioPreview` the surface renders, out.
``exports``
    A playlist's rows as CSV, M3U or JSON — each format's renderer *and* its
    reader, because D-8's acceptance is that a file is "validated by parsing it
    back", and a parser written against the writer is not a validation.
``transfer``
    A copy's own rules: the free name it takes, and the preview Phase D's
    preview-first rule requires before anything is written.

Nothing in this package writes anything anywhere.  D-9 is the item that writes
to Spotify, behind A-11's scope check; the preview *is* the product of D-5.  D-8's
in-app copy is written by :mod:`spotify_ai.db.playlist_copies` and its exports are
stored by :mod:`spotify_ai.services.playlist_export`, both outside this package
and both reached only from a route — the renderers here stay pure functions of the
rows.
"""
