"""Relative times ("a day ago"), rendered on the server (C-5).

``IMG-13``'s *Recently played* rows read ``a day ago``, not ``2026-09-26 14:03``.
The label is computed here, in Python, from the play's ``observed_at`` — never in
JavaScript — because:

* the label is in the first byte of HTML, so it is visible before any script
  runs, survives a script that never loads, and is what the test suite can read
  back from the response;
* one function decides every bucket, so two surfaces cannot disagree about when
  "a day ago" becomes "2 days ago".

The cuts are the standard ones (the same ones the widely used ``humanize`` and
``timeago`` implementations use) and the phrase is the roadmap's own: ``a day
ago`` for the singular day, never ``1 days``.

A timestamp *ahead* of the clock — a row observed at the very edge of a sync, or
a clock that drifted — is reported as ``just now`` rather than as a negative
duration: the label's job is to say how old a play is, and "not yet" is not
something a play can be.
"""

from datetime import UTC, datetime

__all__ = ["relative_time"]

#: Named so the buckets below read as durations a human recognises.
_MINUTE = 60.0
_HOUR = 3600.0
_DAY = 86400.0


def relative_time(observed_at: datetime, now: datetime | None = None) -> str:
    """How long ago *observed_at* was, in words.

    Parameters:
        observed_at: when the play was observed.  A naive value is read as UTC —
            the column it comes from (``listening_history.ts``) is
            ``TIMESTAMPTZ``, so a naive value can only be a caller that dropped
            the zone, and reading it as local time would silently shift the
            label by hours.
        now: the reference instant; defaults to the current UTC time.  Tests
            pass it explicitly so the labels are pinned rather than flaky.

    Returns one of ``just now``, ``a minute ago``, ``N minutes ago``,
    ``an hour ago``, ``N hours ago``, ``a day ago``, ``N days ago``,
    ``a month ago``, ``N months ago``, ``a year ago`` or ``N years ago``.
    """
    reference = now if now is not None else datetime.now(UTC)
    observed = observed_at
    if observed.tzinfo is None:
        observed = observed.replace(tzinfo=UTC)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=UTC)

    elapsed = (reference - observed).total_seconds()
    if elapsed < 45:
        return "just now"
    if elapsed < 90:
        return "a minute ago"
    if elapsed < 45 * _MINUTE:
        return f"{round(elapsed / _MINUTE)} minutes ago"
    if elapsed < 90 * _MINUTE:
        return "an hour ago"
    if elapsed < 22 * _HOUR:
        return f"{round(elapsed / _HOUR)} hours ago"
    if elapsed < 36 * _HOUR:
        return "a day ago"
    if elapsed < 26 * _DAY:
        return f"{round(elapsed / _DAY)} days ago"
    if elapsed < 45 * _DAY:
        return "a month ago"
    if elapsed < 320 * _DAY:
        return f"{round(elapsed / (30 * _DAY))} months ago"
    if elapsed < 548 * _DAY:
        return "a year ago"
    return f"{round(elapsed / (365 * _DAY))} years ago"
