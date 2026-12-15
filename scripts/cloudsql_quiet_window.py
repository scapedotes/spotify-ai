#!/usr/bin/env python3
"""The H-5 guard: does a proposed Cloud SQL stop window collide with the jobs that need it?

Roadmap item **H-5** wants the live instance cheaper *in place* — a smaller tier
and/or an activation-policy schedule that stops it overnight.  The schedule half
has a hard invariant the roadmap states in the item's own *Why* column:

    four Cloud Scheduler triggers already run at 30-minute cadence and ``A-9``
    alerts on ``learning_runs.status='error'``, so an overnight stop would
    otherwise wake the owner with failures every night

``deploy/gcp/jobs.sh`` is the source of truth for "*what runs when*".  This
module answers, from the crons alone, the one question the schedule half turns
on: **is there a window with no scheduled work in it?**  It is pure arithmetic —
no database, no network — so it can be tested and so the decision can be
re-derived from the crons at any time instead of resting on a measurement taken
once.

What it computes
----------------

* :func:`fire_minutes` — the minutes-of-day (0..1439) a five-field cron fires.
* :func:`longest_quiet_gap` — the longest run of minutes across a 24-hour cycle
  with no job firing, i.e. the largest window a stop schedule could use without
  skipping a job.
* :func:`window_collisions` — the jobs (and firing minutes) a proposed window
  ``HH:MM-HH:MM`` would step on.  Windows that cross midnight are supported.

Conservative by construction
---------------------------

Day-of-month, month and day-of-week fields are collapsed to *every day*: a job
that fires weekly is treated as if it fired daily.  That can only ever report a
**false collision**, never miss a real one, which is the direction a guard has to
err — the cost of a missed collision is an errored ``learning_runs`` row and an
``A-9`` alert at 03:00.

Usage
-----

    # what does the current job set leave free?
    uv run python scripts/cloudsql_quiet_window.py \\
        --job ingest='*/30 * * * *' --job enrich='0 * * * *' \\
        --job taste='0 4 * * *' --job snapshots='30 4 * * *'

    # is 23:00-06:00 safe?
    uv run python scripts/cloudsql_quiet_window.py \\
        --job ingest='*/30 * * * *' --window 23:00-06:00

Exit codes: 0 = the window (if any) is clear, 1 = usage error, 2 = the window
collides with at least one scheduled job.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

MINUTES_PER_DAY = 1440

__all__ = [
    "Collision",
    "MINUTES_PER_DAY",
    "fire_minutes",
    "longest_quiet_gap",
    "parse_window",
    "window_collisions",
]


@dataclass(frozen=True)
class Collision:
    """One job a proposed window would step on."""

    job: str
    cron: str
    minutes: tuple[int, ...]

    def as_dict(self) -> dict[str, object]:
        return {
            "job": self.job,
            "cron": self.cron,
            "minutes": [f"{m // 60:02d}:{m % 60:02d}" for m in self.minutes],
        }


def _expand_field(spec: str, lo: int, hi: int) -> set[int]:
    """Expand one cron field to the set of integers it matches.

    Supports ``*``/``?`` (the whole range), ``*/n`` and ``a-b/n`` steps, ``a-b``
    ranges, comma lists and literals.  Anything else raises :class:`ValueError`,
    because a field this cannot read is a field the guard must not guess at.
    """
    values: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        step = 1
        if "/" in part:
            part, _, raw_step = part.partition("/")
            step = int(raw_step)
            if step <= 0:
                raise ValueError(f"cron step must be positive: {spec!r}")
        if part in ("*", "?"):
            start, end = lo, hi
        elif "-" in part:
            raw_start, _, raw_end = part.partition("-")
            start, end = int(raw_start), int(raw_end)
        else:
            start = end = int(part)
        if start < lo or end > hi or start > end:
            raise ValueError(f"cron field {spec!r} is out of range {lo}..{hi}")
        values.update(range(start, end + 1, step))
    if not values:
        raise ValueError(f"cron field {spec!r} matched nothing")
    return values


def fire_minutes(cron: str) -> tuple[int, ...]:
    """The minutes-of-day a five-field cron fires, sorted and de-duplicated.

    Day-of-month, month and day-of-week are collapsed to every day (see the
    module docstring): the result is a superset of the days the job really fires.
    """
    fields = cron.split()
    if len(fields) != 5:
        raise ValueError(f"expected 5 cron fields, got {len(fields)}: {cron!r}")
    minute_field, hour_field, _dom, _month, _dow = fields
    minutes = _expand_field(minute_field, 0, 59)
    hours = _expand_field(hour_field, 0, 23)
    return tuple(sorted({hour * 60 + minute for hour in hours for minute in minutes}))


def longest_quiet_gap(minutes: Iterable[int]) -> int:
    """The longest run of minutes in a 24-hour cycle with no firing minute.

    Returns ``MINUTES_PER_DAY`` when nothing fires at all.  A single firing
    minute at ``m`` leaves a gap of ``MINUTES_PER_DAY - 1`` (the minutes after it
    up to but not including the next fire).
    """
    unique = sorted(set(minutes))
    if not unique:
        return MINUTES_PER_DAY
    if len(unique) == 1:
        return MINUTES_PER_DAY - 1
    gaps = [unique[index + 1] - unique[index] - 1 for index in range(len(unique) - 1)]
    # The wrap-around gap: from the last fire, through midnight, to the first.
    gaps.append(unique[0] + MINUTES_PER_DAY - unique[-1] - 1)
    return max(gaps)


def parse_window(window: str) -> tuple[int, int]:
    """``"HH:MM-HH:MM"`` → ``(start_minute, end_minute)`` minutes-of-day.

    ``start == end`` is rejected (an empty window is a mistake, not a schedule).
    An ``end`` earlier than ``start`` means the window crosses midnight.
    """

    def to_minutes(text: str) -> int:
        hour, _, minute = text.partition(":")
        value = int(hour) * 60 + int(minute)
        if not 0 <= value < MINUTES_PER_DAY:
            raise ValueError(f"time out of range: {text!r}")
        return value

    raw_start, sep, raw_end = window.partition("-")
    if not sep:
        raise ValueError(f"window must look like HH:MM-HH:MM: {window!r}")
    start, end = to_minutes(raw_start.strip()), to_minutes(raw_end.strip())
    if start == end:
        raise ValueError(f"window is empty: {window!r}")
    return start, end


def _in_window(minute: int, start: int, end: int) -> bool:
    if start < end:
        return start <= minute < end
    return minute >= start or minute < end  # crosses midnight


def window_collisions(jobs: Sequence[tuple[str, str]], window: str) -> list[Collision]:
    """Every ``(name, cron)`` job whose fires fall inside ``window``.

    The returned collisions carry the firing minutes that overlap, so a refusal
    can name *when* the schedule would have failed, not only *that* it would.
    """
    start, end = parse_window(window)
    collisions: list[Collision] = []
    for name, cron in jobs:
        hit = tuple(m for m in fire_minutes(cron) if _in_window(m, start, end))
        if hit:
            collisions.append(Collision(job=name, cron=cron, minutes=hit))
    return collisions


def _parse_job(text: str) -> tuple[str, str]:
    name, sep, cron = text.partition("=")
    if not sep or not name.strip() or not cron.strip():
        raise argparse.ArgumentTypeError(f"expected NAME=CRON, got {text!r}")
    return name.strip(), cron.strip()


def _main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="cloudsql_quiet_window.py",
        description=(
            "Decide whether a Cloud SQL stop window would collide with the "
            "scheduled jobs that need the database (roadmap H-5)."
        ),
    )
    parser.add_argument(
        "--job",
        action="append",
        default=[],
        type=_parse_job,
        metavar="NAME=CRON",
        help="a scheduled job's name and cron; repeatable",
    )
    parser.add_argument(
        "--window",
        default=None,
        metavar="HH:MM-HH:MM",
        help="a proposed stop window; without it only the quiet gap is reported",
    )
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)

    if not args.job:
        parser.error("at least one --job NAME=CRON is required")

    jobs: list[tuple[str, str]] = list(args.job)
    all_minutes: list[int] = []
    for _name, cron in jobs:
        all_minutes.extend(fire_minutes(cron))
    gap = longest_quiet_gap(all_minutes)
    collisions = window_collisions(jobs, args.window) if args.window else []

    if args.json:
        print(
            json.dumps(
                {
                    "jobs": [{"job": n, "cron": c} for n, c in jobs],
                    "longest_quiet_gap_minutes": gap,
                    "window": args.window,
                    "collisions": [c.as_dict() for c in collisions],
                    "clear": not collisions,
                },
                sort_keys=True,
            )
        )
    else:
        print(f"longest quiet gap: {gap} minutes")
        if args.window:
            if collisions:
                for collision in collisions:
                    when = ", ".join(
                        f"{m // 60:02d}:{m % 60:02d}" for m in collision.minutes
                    )
                    print(
                        f"COLLISION  {collision.job} ({collision.cron}) "
                        f"fires inside {args.window}: {when}"
                    )
                print(
                    f"refusing {args.window}: the stop window would skip "
                    f"{len(collisions)} scheduled job(s)"
                )
            else:
                print(f"{args.window} is clear of every scheduled job")

    return 2 if collisions else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(_main())
