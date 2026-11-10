"""A-11 · the eleven Spotify scopes later phases need, and what a missing one hides.

The roadmap row names the required set exactly, scope by scope, and pins each one
to the item that needs it:

    user-read-private + user-read-email                       A-11 (the owner's name)
    user-read-playback-state + user-read-currently-playing    F-3 (what is playing now)
    user-modify-playback-state                                F-3 (transport control)
    user-library-modify + user-follow-modify                  D-7 (saving / following)
    playlist-modify-public + playlist-modify-private          D-9 (write-back)
    playlist-read-private + playlist-read-collaborative       D-1 (private playlists)

This module is the one description of that set.  It exists because the failure it
guards against is silent: a token that is *valid* but carries the wrong scopes
still answers ``/v1/me``, so every later phase that reads the token believed it
could write.  A-11's contract is therefore:

* :data:`REQUIRED_SCOPES` — the eleven, in the roadmap's order, one place;
* :func:`build_report` — what the measured token actually grants, per scope and
  per *capability*, with the stated reason when an affordance is hidden;
* :func:`load_owner_token` — the read-only owner-token path (the Appwrite broker
  first, which is the token the deployed service uses, and the token document's
  ``scope`` string as the measurement);
* :func:`broker_scope_report` — that token's report, never raising: an
  unreachable broker is reported as *not measured*, never as *granted*.

Three distinctions this module refuses to blur:

1. **measured missing** vs **not measured**.  ``scope`` absent from the token
   document means nobody has looked; that is not the same fact as a token that
   demonstrably lacks a scope, and the report carries ``measured`` so a caller can
   tell them apart (the API surfaces both, the degrade reason differs).
2. **required** vs **extra**.  Spotify may return scopes beyond the eleven (the
   local PKCE flow asks for ``user-top-read`` and ``user-read-recently-played``);
   the table reports the eleven the roadmap names and ignores the rest.
3. **affordance hidden** vs **endpoint refused**.  A surface hides an affordance
   the moment the scope is not *known* to be granted (the safe default the B-6
   macro already ships).  A write endpoint only refuses when the measurement
   positively says the scope is missing — absence of measurement must not break a
   local PKCE setup that has no broker to read.

The one re-consent (roadmap A-11: the write/transport scopes in a single
authorization request) is an owner action.  Nothing here performs it: the module
records whether it is still pending and what stays hidden or blocked while it is.
See :func:`reconsent_status` and :meth:`ScopeReport.degrade`.
"""

import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

logger = logging.getLogger(__name__)

#: Where a measurement came from.  ``NONE`` means *not measured*.
BROKER_SOURCE = "broker"
DATABASE_SOURCE = "database"
NO_SOURCE = "none"

#: Seconds a broker read may take when a request (or a cold start) wants the scope
#: truth without waiting on a slow broker.  The broker client's own default is
#: longer; a surface that would only *hide* something on timeout uses this.
READ_TIMEOUT = 5.0


@dataclass(frozen=True)
class Capability:
    """One thing the app can do, and the scopes it needs to do it.

    ``hidden_reason`` is the sentence a surface prints when the capability is
    hidden with the scopes measurably missing (roadmap A-11: "missing scopes hide
    the affected affordance with a stated reason").  ``blocked`` names the roadmap
    items that are blocked **entirely** while this capability is hidden — the ones
    with no hidden-affordance fallback.  Items this capability merely gates (their
    write affordance or control disappears, the rest of the item stands) are named
    in ``roadmap`` and are reported as ``hidden``, which is why ``G-2`` — archive
    automations that have nothing to offer instead — is the blocked one and
    ``D-9``, which hides its writes and offers the export path, is hidden.
    """

    key: str
    label: str
    scopes: tuple[str, ...]
    roadmap: tuple[str, ...]
    hidden_reason: str
    blocked: tuple[str, ...] = ()


#: The eleven scopes, grouped by the capability they unlock, in the roadmap's
#: order.  ``REQUIRED_SCOPES`` below is derived from this, so the two can never
#: disagree.
CAPABILITIES: tuple[Capability, ...] = (
    Capability(
        key="profile",
        label="Owner profile (display name, country, product)",
        scopes=("user-read-private", "user-read-email"),
        roadmap=("A-11",),
        hidden_reason=(
            "the token does not carry user-read-private / user-read-email, so the "
            "owner's display name cannot be read back"
        ),
    ),
    Capability(
        key="now_playing",
        label="What is playing now (playback state, current track)",
        scopes=("user-read-playback-state", "user-read-currently-playing"),
        roadmap=("F-3",),
        hidden_reason=(
            "the token does not carry user-read-playback-state / "
            "user-read-currently-playing, so the now-playing strip cannot poll"
        ),
    ),
    Capability(
        key="transport",
        label="Transport control (play, pause, skip, queue)",
        scopes=("user-modify-playback-state",),
        roadmap=("B-6", "F-3"),
        hidden_reason=(
            "the token does not carry user-modify-playback-state, so the primary track "
            "action stays OPEN ON SPOTIFY instead of add-to-queue (B-6)"
        ),
    ),
    Capability(
        key="library_write",
        label="Save albums and tracks to the library",
        scopes=("user-library-modify",),
        roadmap=("D-7",),
        hidden_reason=(
            "the token does not carry user-library-modify, so nothing can be saved "
            "to the Spotify library (D-7)"
        ),
    ),
    Capability(
        key="follow_write",
        label="Follow and unfollow artists",
        scopes=("user-follow-modify",),
        roadmap=("D-7",),
        hidden_reason=(
            "the token does not carry user-follow-modify, so artists cannot be "
            "followed or unfollowed on Spotify (D-7)"
        ),
    ),
    Capability(
        key="playlist_write",
        label="Playlist write-back (create, edit, reorder, delete)",
        scopes=("playlist-modify-public", "playlist-modify-private"),
        roadmap=("D-9",),
        hidden_reason=(
            "the token does not carry playlist-modify-public / playlist-modify-private, "
            "so the studio's write affordances are hidden and the local export "
            "path is offered instead (D-9)"
        ),
        blocked=("G-2",),
    ),
    Capability(
        key="playlist_read",
        label="Private and collaborative playlist read",
        scopes=("playlist-read-private", "playlist-read-collaborative"),
        roadmap=("D-1",),
        hidden_reason=(
            "the token does not carry playlist-read-private / playlist-read-collaborative, "
            "so the owner's own playlists are invisible"
        ),
    ),
)

CAPABILITY_BY_KEY: dict[str, Capability] = {cap.key: cap for cap in CAPABILITIES}

#: The required set, in the roadmap's order — derived, never retyped.
REQUIRED_SCOPES: tuple[str, ...] = tuple(
    scope for cap in CAPABILITIES for scope in cap.scopes
)

#: Which capability each required scope belongs to.
SCOPE_CAPABILITY: dict[str, str] = {
    scope: cap.key for cap in CAPABILITIES for scope in cap.scopes
}

#: The scopes one re-consent must add to the owner's token: everything a write or
#: a transport command needs and a plain read does not.  Spotify grants this set
#: in a single authorization request, which is why A-11 calls it *the one
#: re-consent*.  Executing it is an owner action (this campaign must not perform
#: or request it); the module only reports whether it is still pending.
RECONSENT_SCOPES: tuple[str, ...] = (
    "user-modify-playback-state",
    "user-library-modify",
    "user-follow-modify",
    "playlist-modify-public",
    "playlist-modify-private",
)

#: The Web Playback SDK's own scope.  It is deliberately *not* one of the eleven
#: required scopes: it grants nothing this app can use server-side (a browser
#: page is the only thing that can spend it), and adding it to
#: :data:`CAPABILITIES` would move the count every scope test pins.  It is read
#: through :meth:`ScopeReport.grants_raw` instead.
STREAMING_SCOPE = "streaming"

#: What the SDK needs before a page may call ``getOAuthToken`` at all — the
#: transport and read scopes plus ``streaming``.  Used to answer "may this page
#: stream?" honestly, and to name what is missing when it may not.
SDK_SCOPES: tuple[str, ...] = (
    "user-read-playback-state",
    "user-modify-playback-state",
    "user-read-private",
    STREAMING_SCOPE,
)

#: Reason printed when the capability is hidden because nobody has measured the
#: token — never dressed up as "the token lacks it".
UNMEASURED_REASON = (
    "not measured — no scope string has been read from the owner's token; run the "
    "A-11 check (/api/spotify/broker-status plus /api/spotify/scope-probe) after "
    "the one re-consent"
)

_SCOPE_SPLIT = re.compile(r"[\s,]+")


def parse_scopes(value: Any) -> frozenset[str] | None:
    """The granted scopes in *value*, or ``None`` when nothing was measured.

    ``None`` (or a non-string) is the absence of a measurement; every other value
    *is* a measurement, and an empty one is the measurement "nothing is granted".
    The two must not be conflated: "we never looked" can hide an affordance, but
    it must never be reported as a token that demonstrably lacks a scope.
    """
    if value is None:
        return None
    if isinstance(value, (list, tuple, set, frozenset)):
        return frozenset(str(item).strip() for item in value if str(item).strip())
    if not isinstance(value, str):
        return None
    return frozenset(token for token in _SCOPE_SPLIT.split(value.strip()) if token)


@dataclass(frozen=True)
class ProbeSummary:
    """What a live probe of the owner's token observed (metadata only).

    Never carries a token value: ``ok`` says whether ``/v1/me`` answered, and
    ``refreshed``/``refresh_persisted`` say whether the path went through a token
    refresh and whether the broker actually stored the new token.
    """

    ok: bool
    source: str
    refreshed: bool = False
    refresh_persisted: bool | None = None
    status_code: int | None = None
    display_name: str | None = None
    product: str | None = None
    scopes_seen: str | None = None
    error: str | None = None
    probed_at: datetime | None = None

    def as_dict(self) -> dict[str, Any]:
        """JSON-safe view (the shape ``/api/spotify/scope-probe`` returns)."""
        return {
            "ok": self.ok,
            "source": self.source,
            "refreshed": self.refreshed,
            "refresh_persisted": self.refresh_persisted,
            "status_code": self.status_code,
            "display_name": self.display_name,
            "product": self.product,
            "scopes_seen": self.scopes_seen,
            "error": self.error,
            "probed_at": self.probed_at.isoformat() if self.probed_at else None,
        }


@dataclass(frozen=True)
class CapabilityState:
    """One capability's verdict, with the reason when it is hidden."""

    key: str
    label: str
    enabled: bool
    measured: bool
    scopes: tuple[str, ...]
    missing: tuple[str, ...]
    reason: str | None
    roadmap: tuple[str, ...]
    blocked: tuple[str, ...]

    @property
    def state(self) -> str:
        """``granted`` / ``hidden`` / ``not_measured`` — one word for a surface."""
        if self.enabled:
            return "granted"
        return "hidden" if self.measured else "not_measured"

    def as_dict(self) -> dict[str, Any]:
        """JSON-safe view, including the reason a hidden affordance states."""
        return {
            "key": self.key,
            "label": self.label,
            "state": self.state,
            "enabled": self.enabled,
            "measured": self.measured,
            "scopes": list(self.scopes),
            "missing": list(self.missing),
            "reason": self.reason,
            "roadmap": list(self.roadmap),
            "blocked": list(self.blocked),
        }


@dataclass(frozen=True)
class ScopeReport:
    """The granted/missing truth for the eleven scopes, plus what it hides."""

    granted: frozenset[str]
    missing: tuple[str, ...]
    measured: bool
    source: str
    checked_at: datetime
    probe: ProbeSummary | None = None
    #: Every scope the token actually carries, *including* the ones this module
    #: does not require (``streaming`` above all): the Web Playback SDK is
    #: granted by a scope that is not one of the eleven, so a report that only
    #: kept the required ones could never answer "may this page stream?".
    raw: frozenset[str] = frozenset()

    # ── the per-scope table ─────────────────────────────────────────────

    def scope_rows(self) -> list[dict[str, Any]]:
        """One row per required scope, in roadmap order."""
        return [
            {
                "scope": scope,
                "capability": SCOPE_CAPABILITY[scope],
                "capability_label": CAPABILITY_BY_KEY[SCOPE_CAPABILITY[scope]].label,
                "roadmap": list(CAPABILITY_BY_KEY[SCOPE_CAPABILITY[scope]].roadmap),
                "granted": scope in self.granted,
                "state": (
                    "granted"
                    if scope in self.granted
                    else "missing"
                    if self.measured
                    else "not measured"
                ),
            }
            for scope in REQUIRED_SCOPES
        ]

    # ── the per-capability verdicts ─────────────────────────────────────

    def capability(self, key: str) -> CapabilityState:
        """The verdict for one capability (``KeyError`` for an unknown key)."""
        cap = CAPABILITY_BY_KEY[key]
        missing = tuple(scope for scope in cap.scopes if scope not in self.granted)
        enabled = self.measured and not missing
        reason = None
        if not enabled:
            reason = cap.hidden_reason if self.measured else UNMEASURED_REASON
        return CapabilityState(
            key=cap.key,
            label=cap.label,
            enabled=enabled,
            measured=self.measured,
            scopes=cap.scopes,
            missing=missing,
            reason=reason,
            roadmap=cap.roadmap,
            blocked=cap.blocked,
        )

    def capabilities(self) -> tuple[CapabilityState, ...]:
        """Every capability's verdict, in the roadmap's order."""
        return tuple(self.capability(cap.key) for cap in CAPABILITIES)

    def grants(self, key: str) -> bool:
        """True only when the capability's scopes were *measured* and are present."""
        return self.capability(key).enabled

    def grants_raw(self, scope: str) -> bool:
        """True when the token carries *scope* — required scope or not.

        Measured-only, like :meth:`grants`: an unmeasured report grants nothing,
        so a missing token can never be read as "streaming is allowed".
        """
        return self.measured and scope in self.raw

    # ── the explicit plan degrade ───────────────────────────────────────

    def degrade(self) -> dict[str, Any]:
        """Which roadmap items are hidden or blocked while the report stands.

        A-11's acceptance: "the one re-consent is executed, and if refused or
        skipped the plan degrades explicitly — D-9 hides its write affordances and
        G-2 is marked blocked".  Each entry carries the state and the reason, so
        the degrade is a fact recorded by the machine check, not a decision
        somebody has to remember.
        """
        items: dict[str, dict[str, Any]] = {}
        for state in self.capabilities():
            for item in state.blocked:
                items[item] = {
                    "state": "blocked" if not state.enabled else "available",
                    "capability": state.key,
                    "reason": None if state.enabled else state.reason,
                }
        for state in self.capabilities():
            for item in state.roadmap:
                items.setdefault(
                    item,
                    {
                        "state": "available" if state.enabled else "hidden",
                        "capability": state.key,
                        "reason": None if state.enabled else state.reason,
                    },
                )
        return {
            "d9_write_affordances": (
                "visible" if self.grants("playlist_write") else "hidden"
            ),
            "g2_archive_automations": (
                "available" if self.grants("playlist_write") else "blocked"
            ),
            "items": items,
            "reconsent": reconsent_status(self),
        }

    # ── serialisation ───────────────────────────────────────────────────

    def as_dict(self) -> dict[str, Any]:
        """The machine-readable report (what the endpoints and the script read)."""
        return {
            "measured": self.measured,
            "source": self.source,
            "checked_at": self.checked_at.isoformat(),
            "required_scopes": list(REQUIRED_SCOPES),
            "granted_scopes": sorted(self.granted),
            "granted_raw_scopes": sorted(self.raw),
            "missing_scopes": list(self.missing),
            "scope_rows": self.scope_rows(),
            "capabilities": {s.key: s.as_dict() for s in self.capabilities()},
            "degrade": self.degrade(),
            "probe": self.probe.as_dict() if self.probe else None,
        }


def build_report(
    scope_value: Any,
    *,
    source: str = NO_SOURCE,
    checked_at: datetime | None = None,
    probe: ProbeSummary | None = None,
) -> ScopeReport:
    """Build the report for a measured scope string (``None`` = not measured)."""
    raw = parse_scopes(scope_value)
    measured = raw is not None
    raw = raw or frozenset()
    return ScopeReport(
        granted=frozenset(scope for scope in raw if scope in REQUIRED_SCOPES),
        missing=tuple(scope for scope in REQUIRED_SCOPES if scope not in raw),
        measured=measured,
        source=source,
        checked_at=checked_at or datetime.now(UTC),
        probe=probe,
        raw=frozenset(raw),
    )


def reconsent_status(report: ScopeReport) -> dict[str, Any]:
    """Whether the one re-consent is still pending, and what it would unblock."""
    missing = tuple(scope for scope in RECONSENT_SCOPES if scope not in report.granted)
    return {
        "scopes": list(RECONSENT_SCOPES),
        "missing": list(missing),
        "state": "granted"
        if not missing
        else ("pending" if report.measured else "unmeasured"),
        "action": (
            "owner action, once: open /api/spotify/connect and approve the write and "
            "transport scopes in the single consent screen"
        ),
        "unblocks": ["B-6", "D-7", "D-9", "F-3"],
        "blocks_until_granted": ["D-9", "G-2"],
    }


# ── the owner token (read-only) and its report ──────────────────────────────


@dataclass(frozen=True)
class OwnerToken:
    """The owner's access token as the service should use it, plus its provenance.

    ``token`` is ``None`` when no path could produce one.  ``refreshed`` says a
    refresh was attempted on this call; ``refresh_persisted`` is ``None`` when no
    refresh was attempted, ``False`` when the broker answered 200 but the stored
    document did not move (its persist step failed), ``True`` when it did.
    """

    token: str | None
    scope: str | None
    source: str
    refreshed: bool = False
    refresh_persisted: bool | None = None
    expires_at: str | None = None
    error: str | None = None


def load_owner_token(
    settings: Any = None,
    *,
    force_refresh: bool = False,
    timeout: float = 15.0,
) -> OwnerToken:
    """Read the owner's token from the Appwrite broker.  Never raises.

    Read-only: one document GET, plus the broker's ``/refresh`` call when the
    stored token is expired or *force_refresh* asks for one.  The refresh is the
    broker's job (it holds the Spotify refresh token and client secret), which is
    also why this is the path the deployed service takes.

    The token document's ``scope`` string is returned verbatim so the caller can
    measure it — a broker read is the only place the granted scopes are recorded
    (the Postgres token row has no scope column).

    Deliberately mirrors :meth:`AppwriteSpotifyBroker.get_valid_access_token` —
    the same expiry rule, the same single refresh — because this path also needs
    the document's ``scope`` string and whether a refresh actually moved the
    stored token, neither of which that method returns.
    """
    try:
        from spotify_ai.services.appwrite_broker import AppwriteSpotifyBroker
    except Exception as exc:  # noqa: BLE001 — an import fault must not break /me
        logger.warning("Broker client unavailable (%s).", exc)
        return OwnerToken(token=None, scope=None, source=NO_SOURCE, error=str(exc))

    broker = AppwriteSpotifyBroker(settings, timeout=timeout)
    try:
        if not broker.configured:
            return OwnerToken(token=None, scope=None, source=NO_SOURCE)
        document = broker.fetch_token_document()
        if document is None:
            return OwnerToken(
                token=None,
                scope=None,
                source=BROKER_SOURCE,
                error="the broker has no readable token document",
            )

        refreshed = False
        persisted: bool | None = None
        scope_before = document.get("scope")
        if force_refresh or broker.is_expiring(document):
            stale = document.get("access_token")
            refreshed = broker.refresh()
            if refreshed:
                reread = broker.fetch_token_document()
                if reread is not None:
                    document = reread
                persisted = document.get("access_token") != stale
        # Spotify's refresh response omits ``scope`` when the grant is unchanged,
        # so a refresh whose document dropped the field must not downgrade a
        # measured grant to an unmeasured one.
        scope = document.get("scope")
        if scope is None and refreshed:
            scope = scope_before
        token = document.get("access_token")
        if not isinstance(token, str) or not token:
            return OwnerToken(
                token=None,
                scope=scope,
                source=BROKER_SOURCE,
                refreshed=refreshed,
                refresh_persisted=persisted,
                error="the broker's stored token document carries no access token",
            )
        return OwnerToken(
            token=token,
            scope=scope,
            source=BROKER_SOURCE,
            refreshed=refreshed,
            refresh_persisted=persisted,
            expires_at=document.get("expires_at"),
        )
    except Exception as exc:  # noqa: BLE001 — a probe must answer, not raise
        logger.warning("Owner token read failed (%s).", exc)
        return OwnerToken(token=None, scope=None, source=BROKER_SOURCE, error=str(exc))
    finally:
        broker.close()


def token_report(
    owner: OwnerToken,
    *,
    probe: ProbeSummary | None = None,
    checked_at: datetime | None = None,
) -> ScopeReport:
    """The scope report for an :class:`OwnerToken` read."""
    return build_report(
        owner.scope, source=owner.source, checked_at=checked_at, probe=probe
    )


def broker_scope_report(
    settings: Any = None,
    *,
    force_refresh: bool = False,
    timeout: float = 15.0,
) -> ScopeReport:
    """The broker's token report — the machine check's read side.  Never raises."""
    return token_report(
        load_owner_token(settings, force_refresh=force_refresh, timeout=timeout)
    )
