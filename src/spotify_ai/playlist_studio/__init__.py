"""The playlist studio: the editing block's rules and its payloads (roadmap D-5).

Three modules, one layer each — the split exists so each half can be tested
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

Nothing in this package writes anything anywhere.  D-9 is the item that writes
to Spotify, behind A-11's scope check; the preview *is* the product of D-5.
"""
