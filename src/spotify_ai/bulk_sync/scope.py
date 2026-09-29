"""D-7 reads A-11's scope report — and never invents a grant it did not measure.

A-11 measures the owner's token once at startup and leaves the report on
``app.state.spotify_scope_report`` (``spotify_scopes.ScopeReport.as_dict()``).
This module is the one place D-7 turns that dictionary into the two answers a
surface needs, and it keeps A-11's two rules apart:

* an **affordance is hidden** the moment the capability is not *known* granted —
  which is why :attr:`CapabilityView.hidden` is ``True`` for an absent or
  malformed report rather than raising;
* a **write is refused** only when the measurement positively says the scope is
  missing — absence of measurement must not break a write that would otherwise
  work (:attr:`CapabilityView.refuses`).

The distinction is A-11's, stated in ``services/spotify_scopes.py``; it is
re-stated here because D-7 is the item that both hides a control and refuses a
write, and conflating the two is the failure mode the module exists to prevent.
"""

from dataclasses import dataclass
from typing import Any

#: ``state`` values this module returns.  ``not_measured`` is not a grant and not
#: a refusal — it is the absence of a measurement, and it must never be reported
#: as "the token lacks the scope".
STATE_GRANTED = "granted"
STATE_HIDDEN = "hidden"
STATE_NOT_MEASURED = "not_measured"


@dataclass(frozen=True, slots=True)
class CapabilityView:
    """One A-11 capability as D-7 needs it: is the affordance usable, and why not."""

    key: str
    state: str
    measured: bool
    enabled: bool
    reason: str | None

    @property
    def granted(self) -> bool:
        """Known granted — the only state in which a surface offers the control."""
        return self.enabled

    @property
    def hidden(self) -> bool:
        """Hide the affordance: not granted *or* not measured (A-11's safe default)."""
        return not self.enabled

    @property
    def refuses(self) -> bool:
        """Refuse the write: the measurement *positively* says the scope is absent."""
        return self.measured and not self.enabled

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "state": self.state,
            "measured": self.measured,
            "enabled": self.enabled,
            "reason": self.reason,
        }


def _field(source: Any, name: str, default: Any = None) -> Any:
    """Read *name* off a mapping or an object, without caring which it is."""
    if isinstance(source, dict):
        return source.get(name, default)
    return getattr(source, name, default)


def capability_view(report: Any, key: str) -> CapabilityView:
    """The view of capability *key* inside an A-11 report (or an absent one).

    *report* is the ``as_dict()`` shape (a mapping with a ``capabilities`` map),
    a live ``ScopeReport`` (which has ``.capability(key)``), or ``None`` when the
    startup probe never ran.  Anything unreadable is reported as *not measured* —
    which hides the affordance, the safe default, without claiming the token
    lacks the scope.
    """
    capability: Any = None
    if report is not None:
        lookup = getattr(report, "capability", None)
        if callable(lookup):
            try:
                capability = lookup(key)
            except Exception:  # noqa: BLE001 — an unreadable report is not a grant
                capability = None
        elif isinstance(report, dict):
            capabilities = report.get("capabilities")
            if isinstance(capabilities, dict):
                capability = capabilities.get(key)
    if capability is None:
        return CapabilityView(
            key=key,
            state=STATE_NOT_MEASURED,
            measured=False,
            enabled=False,
            reason=None,
        )

    enabled = bool(_field(capability, "enabled", False))
    measured = bool(_field(capability, "measured", False))
    reason = _field(capability, "reason")
    if enabled:
        state = STATE_GRANTED
    elif measured:
        state = STATE_HIDDEN
    else:
        state = STATE_NOT_MEASURED
    return CapabilityView(
        key=key,
        state=state,
        measured=measured,
        enabled=enabled,
        reason=reason if isinstance(reason, str) and reason.strip() else None,
    )
