"""Connection-pool sizing *derived* from Cloud Run's maxScale and Cloud SQL's cap.

Roadmap item **I-6** (v2's ``E-5``).  The pool numbers are derived, not chosen:
a pool that is too small serialises every request behind a handful of
connections, and a pool that is too large exhausts the database the moment
Cloud Run scales out — and Cloud Run scales out on its own, per instance, so the
app's pool size is multiplied by an instance count it does not control.  Both
mistakes are outages, and neither is visible in a single-instance dev run.

So the arithmetic is written down once, here, and everything that needs a
connection budget reads it:

===========================  =======  ==========================================================
input / result               default  where it comes from
===========================  =======  ==========================================================
``max_instances``                  3  ``--max-instances`` in ``deploy/gcp/cloudbuild.yaml`` (Cloud Run maxScale)
``max_connections``              100  ``--database-flags=max_connections=…`` on the Cloud SQL instance
``reserve``                       10  migrations, ``psql``, the Cloud Scheduler jobs — never the app's
``usable``                        90  ``max_connections - reserve``
``per_instance``                  30  ``usable // max_instances``
``pool_size``                     20  ``ceil(per_instance * 2/3)`` — steady-state connections
``max_overflow``                  10  ``per_instance - pool_size`` — burst on top of the pool
worst case                       100  ``max_instances * per_instance + reserve <= max_connections``
===========================  =======  ==========================================================

The invariant is structural, not a coincidence: ``per_instance`` is a floor of
``usable`` divided by the instance count, so ``max_instances * per_instance``
can never exceed ``usable`` — the fleet cannot ask for more connections than the
instance has, whatever the inputs are.  :func:`derive_pool_sizing` still refuses
the inputs that would leave an instance without a single connection, naming the
numbers it was given, because that is a configuration mistake rather than an
arithmetic one.

The two capacity numbers live in ``deploy/gcp/scale.env`` next to the deploy
config they mirror; ``tests/test_pool_sizing.py`` fails if that file, that deploy
config and the ``Settings`` defaults ever disagree.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["PoolSizing", "derive_pool_sizing", "DEFAULT_RESERVE"]

#: Connection budget per instance: the pool holds this share of it and overflow
#: takes the rest, so a burst can never grow past the instance's own budget.
POOL_SHARE_NUMERATOR = 2
POOL_SHARE_DENOMINATOR = 3

#: Connections held back from the app entirely: migrations, ``psql``, the Cloud
#: Scheduler jobs and the occasional manual query all connect too, and a fleet
#: that consumes every connection starves them.
DEFAULT_RESERVE = 10


@dataclass(frozen=True)
class PoolSizing:
    """One connection-pool plan: the inputs, the results, and their arithmetic."""

    max_instances: int
    max_connections: int
    reserve: int
    pool_size: int
    max_overflow: int

    @property
    def usable(self) -> int:
        """Connections the app's fleet may use at once (the instance's cap less the reserve)."""
        return self.max_connections - self.reserve

    @property
    def per_instance(self) -> int:
        """Connections one Cloud Run instance may open (steady state plus burst)."""
        return self.pool_size + self.max_overflow

    @property
    def worst_case(self) -> int:
        """Connections used if every instance holds its pool *and* its whole overflow."""
        return self.per_instance * self.max_instances + self.reserve

    @property
    def fits(self) -> bool:
        """Whether :attr:`worst_case` stays inside the database's connection cap."""
        return self.worst_case <= self.max_connections

    def describe(self) -> str:
        """The derivation as the lines an operator (or a log) can read and check."""
        return "\n".join(
            [
                f"Cloud Run maxScale / --max-instances : {self.max_instances}",
                f"Cloud SQL max_connections            : {self.max_connections}",
                f"reserved (migrations, admin, jobs)   : {self.reserve}",
                f"usable for the app's fleet           : {self.usable}"
                f"  ({self.max_connections} - {self.reserve})",
                f"per instance (pool + overflow)       : {self.per_instance}"
                f"  ({self.usable} // {self.max_instances})",
                f"  steady-state pool  DB_POOL_SIZE    : {self.pool_size}"
                f"  (ceil({self.per_instance} * {POOL_SHARE_NUMERATOR}/"
                f"{POOL_SHARE_DENOMINATOR}))",
                f"  burst  DB_MAX_OVERFLOW             : {self.max_overflow}"
                f"  ({self.per_instance} - {self.pool_size})",
                f"worst case, every instance saturated : {self.worst_case}"
                f"  ({self.max_instances} * {self.per_instance} + {self.reserve})"
                f" <= {self.max_connections}"
                f"  {'OK' if self.fits else 'OVER BUDGET'}",
            ]
        )


def derive_pool_sizing(
    *,
    max_instances: int,
    max_connections: int,
    reserve: int = DEFAULT_RESERVE,
) -> PoolSizing:
    """Derive a :class:`PoolSizing` from the fleet size and the database's cap.

    Args:
        max_instances: Cloud Run's ``maxScale`` (``--max-instances``) — how many
            copies of the app the database has to serve at peak.
        max_connections: The database's ``max_connections``.
        reserve: Connections withheld from the app's fleet for everything else
            that connects (migrations, ``psql``, the scheduled jobs).

    Raises:
        ValueError: When ``max_instances`` is below 1, or when the cap cannot
            give every instance a single connection once the reserve is taken.
            Both are configuration mistakes, and the message names the numbers
            rather than silently deriving a pool that cannot serve a request.
    """
    if max_instances < 1:
        raise ValueError(
            f"max_instances must be at least 1, got {max_instances}: Cloud Run "
            "always runs at least one instance of the app that needs a connection"
        )
    if reserve < 0:
        raise ValueError(f"reserve must not be negative, got {reserve}")
    usable = max_connections - reserve
    if usable < max_instances:
        raise ValueError(
            f"max_connections={max_connections} minus reserve={reserve} leaves "
            f"{usable} connections for {max_instances} instance(s): raise "
            "max_connections, lower reserve, or lower max_instances — a pool "
            "smaller than one connection per instance cannot serve a request"
        )

    per_instance = usable // max_instances
    pool_size = max(
        1, -(-per_instance * POOL_SHARE_NUMERATOR // POOL_SHARE_DENOMINATOR)
    )
    return PoolSizing(
        max_instances=max_instances,
        max_connections=max_connections,
        reserve=reserve,
        pool_size=pool_size,
        max_overflow=per_instance - pool_size,
    )
