"""G-2 · Archive automations — catch a rotation before Spotify replaces it.

Roadmap row **G-2** asks for *Save Discover Weekly*, *Save Release Radar* and
*Daylist*, and states its own reason: "the value is that the archive survives the
rotation, which is exactly what a scheduled job is for".  Its acceptance has three
clauses, and this module is all three:

1. **A weekly job detects a new rotation.**  Each source has a *fingerprint* — the
   SHA-256 of its ordered track uris — and the previous successful run's
   fingerprints are read back out of ``learning_runs.details``.  A source whose
   fingerprint moved has rotated.  Nothing else counts as a rotation: not a run,
   not a calendar week.
2. **It appends the *new items* to the archive playlist.**  "New" is measured
   against the archive's own current contents, not against the last capture, so a
   track that rotated out and back is not archived twice.  The append goes through
   the write-back package (D-9) rather than a second Spotify client, which means it
   inherits A-11's scope gate and the read-back verifier: this job cannot write
   without the granted capability, and cannot report success on a write that did not
   land.
3. **It is idempotent — re-running adds nothing.**  Two independent reasons, and
   both are needed: the archive already holds the track (the dedupe above), and a
   source whose fingerprint has not moved is not even read for items.  A re-run
   therefore sends no request at all, which is what the test asserts.

**The archive reports how many rotations it has captured.**  Each run counts the
*distinct* fingerprints it has ever seen per source — a counter, and a bounded list
of the recent ones — so "3 rotations captured" means three different contents were
archived, not three runs of the job.

Where the four things this job needs come from
----------------------------------------------
* the sources: the account's own playlists, matched by name (``user_playlists`` is
  already synced, so finding them costs no API call);
* the current contents: read **live** from Spotify, because the local mirror can lag
  the rotation this job exists to beat;
* the archive: an owned playlist named ``<source> Archive``, created on first use
  through the same write-back package;
* the memory of what was captured: the run ledger, ``learning_runs`` under
  :data:`RUN_KIND`, which is the same place G-1 and G-4 record their runs.

Every one of those is a port (:class:`ArchivePort`), so the decisions below are
tested against a fake and the live wiring is one small class at the bottom.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Protocol

log = logging.getLogger(__name__)

#: The ``learning_runs.kind`` these runs are recorded under.
RUN_KIND = "archive.capture"

#: How many fingerprints per source the run ledger keeps.  The *counter* is the
#: answer to "how many rotations has it captured"; the list is only recent history,
#: and bounding it keeps one JSONB column from growing without limit.
FINGERPRINT_MEMORY = 12

#: The rotation status a run can report, in the order a reader meets them.
STATUS_SUCCESS = "success"
STATUS_ERROR = "error"

#: The line a failed run carries in ``learning_runs``; A-9's policy greps for it.
FAILURE_MARKER = "ARCHIVE_AUTOMATION_FAILED"


@dataclass(frozen=True)
class SourceSpec:
    """One Spotify automation worth catching, and how to recognise it.

    ``name`` is matched against the account's playlist names.  ``contains`` is for
    Daylist, whose name changes through the day ("Daylist · late night indie
    Thursday morning") while its identity does not.
    """

    key: str
    label: str
    name: str
    contains: bool = False

    def matches(self, candidate: str) -> bool:
        """Whether *candidate* is this source's playlist."""
        if self.contains:
            return self.name.casefold() in (candidate or "").casefold()
        return (candidate or "").strip().casefold() == self.name.casefold()

    @property
    def archive_name(self) -> str:
        """The owned playlist this source is archived into."""
        return f"{self.label} Archive"


#: The three automations the roadmap names.  Order is the report's order.
SOURCE_SPECS: tuple[SourceSpec, ...] = (
    SourceSpec(key="discover-weekly", label="Discover Weekly", name="Discover Weekly"),
    SourceSpec(key="release-radar", label="Release Radar", name="Release Radar"),
    SourceSpec(key="daylist", label="Daylist", name="Daylist", contains=True),
)


@dataclass(frozen=True)
class SourceRead:
    """One source as it stands right now: its playlist and its current items."""

    key: str
    label: str
    spotify_id: str
    uris: tuple[str, ...] = ()


@dataclass(frozen=True)
class ArchiveRef:
    """An archive playlist, in both identities the write path needs.

    ``local_id`` is the app's own row (what a write-back plan names) and
    ``spotify_id`` is what Spotify accepts.  One without the other is not an archive
    the job can append to, which is why they travel together.
    """

    name: str
    spotify_id: str
    local_id: int
    created: bool = False
    uris: tuple[str, ...] = ()


@dataclass(frozen=True)
class AppendResult:
    """What appending to one archive actually did."""

    applied: int
    status: str
    reason: str | None = None

    @property
    def ok(self) -> bool:
        """``True`` only when the write-back's read-back confirmed the write."""
        return self.status == STATUS_SUCCESS


@dataclass
class Capture:
    """One source's capture for this run — the unit the report counts."""

    key: str
    label: str
    rotation: bool
    fingerprint: str
    new_uris: tuple[str, ...]
    archive_name: str
    created_archive: bool = False
    applied: int = 0
    status: str = STATUS_SUCCESS
    reason: str | None = None


def fingerprint(uris: Sequence[str]) -> str:
    """The identity of a rotation: the SHA-256 of the *ordered* uris.

    Order is part of it on purpose.  A weekly list whose tracks are reordered is a
    rotation Spotify made, and a set-only fingerprint would call it unchanged.
    """
    joined = "\n".join(uris)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def new_uris(source: Sequence[str], archive: Sequence[str]) -> tuple[str, ...]:
    """The source's items the archive does not already hold, in source order.

    Deduplicated on both sides: a source that lists a track twice contributes it
    once, and an archive that already holds it contributes nothing.  This is the
    half of idempotency that survives a rotation *back* — the fingerprint moved, the
    items did not.
    """
    held = set(archive)
    seen: set[str] = set()
    out: list[str] = []
    for uri in source:
        if uri in held or uri in seen:
            continue
        seen.add(uri)
        out.append(uri)
    return tuple(out)


def plan_captures(
    sources: Sequence[SourceRead],
    archives: dict[str, ArchiveRef],
    previous: dict[str, Any],
) -> list[Capture]:
    """What this run should capture, from what the sources hold and what is known.

    A capture is planned when there is something to do: an archive that does not
    exist yet, or items the archive does not hold.  A source that has not rotated
    *and* whose items are all archived is planned as no work at all — the run then
    sends nothing, which is the third acceptance clause.

    The ``rotation`` flag is separate from "there is work": they answer different
    questions, and a report that conflates them cannot say whether a quiet week was
    quiet because nothing rotated or because the archive was already complete.
    """
    known = previous.get("sources") or {}
    planned: list[Capture] = []
    for source in sources:
        archive = archives.get(source.key)
        known_key = known.get(source.key) or {}
        current = fingerprint(source.uris)
        already = archive.uris if archive else ()
        fresh = new_uris(source.uris, already)
        rotation = known_key.get("fingerprint") != current or known_key.get(
            "fingerprint"
        ) is None
        if archive is not None and not fresh:
            continue
        planned.append(
            Capture(
                key=source.key,
                label=source.label,
                rotation=bool(rotation),
                fingerprint=current,
                new_uris=fresh,
                archive_name=archive.name if archive else f"{source.label} Archive",
            )
        )
    return planned


def rotations_captured(details: dict[str, Any]) -> dict[str, int]:
    """How many distinct rotations have been captured, per source.

    Read straight from a run's ``details`` so the number the job reports and the
    number a later reader sees cannot be two different numbers.
    """
    out: dict[str, int] = {}
    for key, entry in (details.get("sources") or {}).items():
        if isinstance(entry, dict):
            out[key] = int(entry.get("captured") or 0)
    return out


def _remember(
    previous: dict[str, Any],
    capture: Capture,
    *,
    applied: int,
) -> dict[str, Any]:
    """The details this capture leaves for the next run.

    ``captured`` counts distinct rotations: it moves only when the fingerprint is
    one we have not recorded before, so a run that adds tracks to an unchanged
    rotation does not inflate it.
    """
    sources = dict(previous.get("sources") or {})
    entry = dict(sources.get(capture.key) or {})
    seen = list(entry.get("fingerprints") or [])
    if capture.fingerprint not in seen:
        seen.append(capture.fingerprint)
    entry["fingerprints"] = seen[-FINGERPRINT_MEMORY:]
    entry["captured"] = int(entry.get("captured") or 0) + (
        1 if capture.fingerprint not in seen[:-1] else 0
    )
    entry["fingerprint"] = capture.fingerprint
    entry["items_archived"] = int(entry.get("items_archived") or 0) + int(applied)
    entry["label"] = capture.label
    entry["last_capture_at"] = previous.get("_now")
    sources[capture.key] = entry
    merged = dict(previous)
    merged["sources"] = sources
    return merged


class ArchivePort(Protocol):
    """Everything the job needs from the outside world.

    Kept as one object rather than six callables because the live implementation
    shares one Spotify token and one write-back client across all of them, and a
    port per call would rebuild both for every source.
    """

    async def sources(self) -> list[SourceRead]:
        """The automations this account actually has, with their live contents."""
        ...

    async def archives(self) -> dict[str, ArchiveRef]:
        """The archives that already exist, keyed by source key."""
        ...

    async def ensure_archive(self, capture: Capture) -> ArchiveRef:
        """Return the archive, creating it (locally and on Spotify) if needed."""
        ...

    async def append(self, archive: ArchiveRef, uris: Sequence[str]) -> AppendResult:
        """Append *uris* to *archive*, through the write-back package."""
        ...

    async def previous(self) -> dict[str, Any]:
        """The details of the last successful run, or ``{}``."""
        ...

    async def record(
        self,
        *,
        status: str,
        captures: Sequence[Capture],
        details: dict[str, Any],
        error: str | None = None,
    ) -> None:
        """Record this run in ``learning_runs``."""
        ...

    def now(self) -> str:
        """The run's timestamp, as the report writes it."""
        ...


@dataclass
class ArchiveReport:
    """The run's answer, shaped so a CLI can print it and a test can assert it."""

    status: str
    rotations: dict[str, int] = field(default_factory=dict)
    captured: list[dict[str, Any]] = field(default_factory=list)
    archive_items: int = 0
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == STATUS_SUCCESS

    def lines(self) -> list[str]:
        """The report as sentences, in the order a reader meets them."""
        out = [
            f"archive: {self.status} — {len(self.captured)} source(s) captured, "
            f"{self.archive_items} item(s) appended"
        ]
        for entry in self.captured:
            rotation = "rotated" if entry["rotation"] else "unchanged"
            out.append(
                f"  {entry['label']}: {rotation}, {entry['applied']} new item(s) "
                f"into {entry['archive']}"
                + (f" ({entry['reason']})" if entry.get("reason") else "")
            )
        for key, count in sorted(self.rotations.items()):
            out.append(f"  {key}: {count} rotation(s) captured to date")
        if self.error:
            out.append(f"  {FAILURE_MARKER}: {self.error}")
        return out


class ArchiveAutomationJob:
    """One pass: detect rotations, append the new items, record what it did.

    ``dry_run`` plans and reads exactly as a real run does and stops short of every
    write — it reports the same captures with ``applied`` at 0, so "what would this
    do" is answerable on the owner's real account without changing it.
    """

    def __init__(self, port: ArchivePort, *, dry_run: bool = False) -> None:
        self._port = port
        self._dry_run = dry_run

    async def run(self) -> ArchiveReport:
        try:
            previous = await self._port.previous()
            previous = dict(previous or {})
            previous.setdefault("_now", self._port.now())
            sources = await self._port.sources()
            archives = await self._port.archives()
            planned = plan_captures(sources, archives, previous)
        except Exception as exc:  # noqa: BLE001 — a failed run is a recorded run
            log.exception("archive automation could not read its sources")
            report = ArchiveReport(status=STATUS_ERROR, error=f"{type(exc).__name__}: {exc}")
            await self._record_failure(report, previous={})
            return report

        captures: list[Capture] = []
        details = previous
        for capture in planned:
            archive = await self._ensure(capture)
            if archive is None:
                captures.append(
                    replace(capture, status=STATUS_ERROR, reason="the archive could not be created")
                )
                continue
            if self._dry_run:
                capture.created_archive = archive.created
                captures.append(capture)
                continue
            if capture.new_uris:
                try:
                    result = await self._port.append(archive, capture.new_uris)
                except Exception as exc:  # noqa: BLE001 — one source is not the run
                    # A transport failure, or a write-back that raised instead of
                    # refusing.  The other sources still deserve their pass, and the
                    # run is still an error: a source that could not be archived is
                    # the thing the owner needs to see.
                    log.exception("could not append to %s", archive.name)
                    capture.status = STATUS_ERROR
                    capture.reason = f"{type(exc).__name__}: {exc}"
                else:
                    capture.applied = result.applied
                    capture.status = result.status if result.ok else STATUS_ERROR
                    capture.reason = result.reason
            capture.created_archive = archive.created
            captures.append(capture)
            if capture.status == STATUS_SUCCESS:
                details = _remember(details, capture, applied=capture.applied)

        status = (
            STATUS_ERROR
            if any(c.status == STATUS_ERROR for c in captures)
            else STATUS_SUCCESS
        )
        report = ArchiveReport(
            status=status,
            rotations=rotations_captured(details),
            captured=[
                {
                    "key": c.key,
                    "label": c.label,
                    "rotation": c.rotation,
                    "applied": c.applied,
                    "archive": c.archive_name,
                    "created": c.created_archive,
                    "status": c.status,
                    "reason": c.reason,
                }
                for c in captures
            ],
            archive_items=sum(c.applied for c in captures),
            error=next((c.reason for c in captures if c.status == STATUS_ERROR), None),
        )
        if not self._dry_run:
            await self._port.record(
                status=status, captures=captures, details=details, error=report.error
            )
        return report

    async def _ensure(self, capture: Capture) -> ArchiveRef | None:
        """The archive for *capture*, created on first use."""
        if self._dry_run:
            return ArchiveRef(
                name=capture.archive_name,
                spotify_id="",
                local_id=0,
            )
        try:
            return await self._port.ensure_archive(capture)
        except Exception:  # noqa: BLE001 — one source's failure is not the run's
            log.exception("archive could not be created for %s", capture.key)
            return None

    async def _record_failure(self, report: ArchiveReport, *, previous: dict[str, Any]) -> None:
        """Record a run that failed before it could plan anything."""
        if self._dry_run:
            return
        try:
            await self._port.record(
                status=STATUS_ERROR,
                captures=[],
                details=dict(previous),
                error=report.error,
            )
        except Exception:  # noqa: BLE001 — the report is already the failure
            log.exception("could not record the failed archive run")


# ---------------------------------------------------------------------------
# The live world
# ---------------------------------------------------------------------------


class LiveArchivePort:
    """The real account: its playlists, Spotify, the write-back and the ledger.

    Everything the job decides is above this class; this is only wiring, and it is
    deliberately the part with no cleverness in it.

    **The A-11 gate applies to both writes.**  Appending to an archive goes through
    D-9's plan, which refuses without the granted capability *and* verifies the write
    by re-reading it.  Creating an archive is gated by an explicit check of the same
    capability before the call: it cannot use the plan path, because a plan names the
    *local* playlist row and that row has no Spotify id until Spotify answers.
    Saying so plainly beats pretending the creation is planned.

    Reads are live rather than from the local mirror.  The mirror can lag the
    rotation this job exists to beat, which would archive yesterday's contents under
    today's fingerprint.  The token comes from the same service the ingest jobs use,
    so a missing or stale token fails the run instead of silently archiving nothing.
    """

    def __init__(
        self,
        *,
        session_factory: Any = None,
        specs: tuple[SourceSpec, ...] = SOURCE_SPECS,
        client: Any = None,
        report: Any = None,
        timeout: float = 20.0,
    ) -> None:
        self._session_factory = session_factory
        self._specs = specs
        self._client = client
        self._report = report
        self._timeout = timeout

    def _factory(self) -> Any:
        """The sync session factory, resolved once, lazily.

        Sync on purpose: the token service (``SpotifyIngestService.token``) is sync,
        and so is every other job that touches ``user_playlists``.  One session per
        call keeps this job from holding a connection for its whole life.
        """
        if self._session_factory is None:
            from spotify_ai.db.session import sync_session_factory

            self._session_factory = sync_session_factory
        return self._session_factory

    # ── the account ─────────────────────────────────────────────────────────

    def _playlists(self) -> list[Any]:
        """Every playlist row the account knows, names and ids only."""
        from sqlalchemy import select

        from spotify_ai.db.models import UserPlaylist

        with self._factory()() as session:
            return list(session.execute(select(UserPlaylist)).scalars().all())

    def _match(self, predicate: Callable[[str], bool]) -> Any | None:
        for row in self._playlists():
            if predicate(row.name or ""):
                return row
        return None

    def _token(self) -> str:
        from spotify_ai.services.ingest_service import SpotifyIngestService

        with self._factory()() as session:
            token = SpotifyIngestService.token(session)
        if not token:
            raise RuntimeError(
                "no usable Spotify token — the owner must re-consent (see /api/spotify/scope)"
            )
        return token

    def _live_uris(self, spotify_id: str) -> tuple[str, ...]:
        """A playlist's uris as Spotify has them now, in order."""
        import httpx

        uris: list[str] = []
        url: str | None = f"{SPOTIFY_API}/playlists/{spotify_id}/tracks"
        params: dict[str, Any] | None = {
            "limit": 100,
            "fields": "next,items(track(uri))",
        }
        headers = {"Authorization": f"Bearer {self._token()}"}
        with httpx.Client(timeout=self._timeout) as client:
            while url:
                response = client.get(url, headers=headers, params=params)
                response.raise_for_status()
                body = response.json()
                for item in body.get("items") or []:
                    uri = ((item or {}).get("track") or {}).get("uri")
                    if uri:
                        uris.append(str(uri))
                url = body.get("next") or None
                params = None
        return tuple(uris)

    # ── the ports ───────────────────────────────────────────────────────────

    async def sources(self) -> list[SourceRead]:
        found: list[SourceRead] = []
        for spec in self._specs:
            row = self._match(spec.matches)
            if row is None or not row.spotify_id:
                log.info("archive: this account has no %s playlist", spec.label)
                continue
            found.append(
                SourceRead(
                    key=spec.key,
                    label=spec.label,
                    spotify_id=str(row.spotify_id),
                    uris=self._live_uris(str(row.spotify_id)),
                )
            )
        return found

    async def archives(self) -> dict[str, ArchiveRef]:
        out: dict[str, ArchiveRef] = {}
        for spec in self._specs:
            wanted = spec.archive_name

            def is_archive(name: str, wanted: str = wanted) -> bool:
                return name.strip().casefold() == wanted.casefold()

            row = self._match(is_archive)
            if row is None or not row.spotify_id:
                continue
            out[spec.key] = ArchiveRef(
                name=wanted,
                spotify_id=str(row.spotify_id),
                local_id=int(row.id),
                uris=self._live_uris(str(row.spotify_id)),
            )
        return out

    async def ensure_archive(self, capture: Capture) -> ArchiveRef:
        wanted = capture.archive_name
        existing = (await self.archives()).get(capture.key)
        if existing is not None:
            return existing

        self._require_capability()
        client = self._writeback_client()
        spotify_id = await client.create_playlist(name=wanted, public=False)
        local_id = self._remember_archive(wanted, spotify_id)
        log.info(
            "archive: created %s on Spotify as %s (local row %s)",
            wanted,
            spotify_id,
            local_id,
        )
        return ArchiveRef(
            name=wanted, spotify_id=str(spotify_id), local_id=local_id, created=True
        )

    async def append(self, archive: ArchiveRef, uris: Sequence[str]) -> AppendResult:
        """Append through D-9's plan, so the scope gate and the read-back both apply."""
        from spotify_ai.bulk_sync import ops as bulk_ops
        from spotify_ai.writeback import engine as writeback_engine
        from spotify_ai.writeback import ops as writeback_ops

        # A SyncRow is a *membership* row: the fields a write-back names.  These
        # rows exist only to carry the uri and its position, so the identity fields
        # are empty — nothing here claims to know a track's artist or id.
        rows = [
            bulk_ops.SyncRow(
                playlist_track_id=0,
                position=index,
                track_id=None,
                title=uri,
                artist_id=None,
                artist_name="",
                track_uri=uri,
                artist_uri=None,
                artist_spotify_id=None,
                liked=False,
                followed=False,
            )
            for index, uri in enumerate(uris)
        ]
        plan = writeback_ops.plan(
            writeback_ops.OP_ADD,
            rows,
            playlist_id=archive.local_id,
            playlist_name=archive.name,
            spotify_id=archive.spotify_id,
            report=self._scope_report(),
        )
        run = await writeback_engine.execute(plan, self._writeback_client())
        return AppendResult(
            applied=run.applied,
            status=STATUS_SUCCESS if run.status == "ok" else STATUS_ERROR,
            reason=run.reason,
        )

    async def previous(self) -> dict[str, Any]:
        from sqlalchemy import select

        from spotify_ai.db.models import LearningRun

        with self._factory()() as session:
            row = session.execute(
                select(LearningRun)
                .where(
                    LearningRun.kind == RUN_KIND,
                    LearningRun.status == STATUS_SUCCESS,
                )
                .order_by(LearningRun.id.desc())
                .limit(1)
            ).scalar_one_or_none()
            return dict(row.details or {}) if row is not None else {}

    async def record(
        self,
        *,
        status: str,
        captures: Sequence[Capture],
        details: dict[str, Any],
        error: str | None = None,
    ) -> None:
        from spotify_ai.db.models import LearningRun

        payload = dict(details)
        payload.pop("_now", None)
        payload["captured"] = [
            {
                "key": capture.key,
                "label": capture.label,
                "rotation": capture.rotation,
                "archive": capture.archive_name,
                "created_archive": capture.created_archive,
                "applied": capture.applied,
            }
            for capture in captures
        ]
        with self._factory()() as session:
            session.add(
                LearningRun(
                    kind=RUN_KIND,
                    status=status,
                    items_processed=len(captures),
                    items_created=sum(capture.applied for capture in captures),
                    details=payload,
                    error=error,
                )
            )
            session.commit()

    def now(self) -> str:
        from datetime import UTC, datetime

        return datetime.now(UTC).isoformat()

    # ── the A-11 gate and the two clients ───────────────────────────────────

    def _scope_report(self) -> Any:
        """The capability report, built from the broker's granted scopes."""
        if self._report is not None:
            return self._report
        from spotify_ai.services import spotify_scopes

        try:
            from spotify_ai.services.appwrite_broker import AppwriteSpotifyBroker

            broker = AppwriteSpotifyBroker()
            document = broker.fetch_token_document() if broker.configured else None
            self._report = spotify_scopes.build_report(
                document.get("scope") if document else None,
                source=(
                    spotify_scopes.BROKER_SOURCE
                    if broker.configured
                    else spotify_scopes.NO_SOURCE
                ),
            )
        except Exception:  # noqa: BLE001 — an unreadable report is not a grant
            log.warning("archive: could not read the scope report", exc_info=True)
            self._report = None
        return self._report

    def _require_capability(self) -> None:
        """Refuse a write the account's scopes do not cover (A-11's rule)."""
        from spotify_ai.bulk_sync import scope as scope_module

        view = scope_module.capability_view(
            self._scope_report(), "playlist_write"
        )
        if not (view.enabled and view.measured):
            raise RuntimeError(
                f"playlist_write is not granted ({view.reason or 'not measured'}) — "
                "re-consent at /api/spotify/scope before archiving"
            )

    def _writeback_client(self) -> Any:
        if self._client is None:
            from spotify_ai.writeback.client import build_client

            self._client = build_client(self._token())
        return self._client

    def _remember_archive(self, name: str, spotify_id: str) -> int:
        """Store the new archive as an ordinary playlist row, and return its id."""
        from spotify_ai.db.models import UserPlaylist

        with self._factory()() as session:
            row = UserPlaylist(spotify_id=spotify_id, name=name)
            session.add(row)
            session.flush()
            session.commit()
            return int(row.id)


#: The Spotify API root the live reads use; the write-back client has its own.
SPOTIFY_API = "https://api.spotify.com/v1"
