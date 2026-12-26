"""E-6 · Releases — new albums and singles from the artists this account follows.

Roadmap acceptance (verbatim): *"New releases for followed artists appear with a
match score against the taste profile; the list is deduplicated against
``tracks``; a stale-ingest banner shows when the last successful ingest is older
than its interval"*.

Three clauses, three homes, one module:

* **fresh data** — this is the only discovery surface (E-1's hub) whose rows come
  from a live call rather than from history we already hold, so it is the one
  that exercises the ingest rail.  :data:`SOURCE` is a seventh category on that
  rail: every run asks Spotify's *artist albums* endpoint once per followed
  artist and records the result in the same ``sync_state`` row shape the other
  six use, which is what makes the staleness half (§3) fall out of the rail
  instead of being invented here.  Interval
  :data:`SOURCE_INTERVAL_SECONDS` — daily, because one run makes one
  artist-albums call per followed artist (~85) and Spotify's personal-app quota
  is shared across the whole developer account.
* **the match score** — one arithmetic, stated once
  (:func:`match_score`), mirrored by the SQL in
  :func:`spotify_ai.db.queries.new_releases_for_followed_artists` and pinned to
  it by a live test.  The terms are the taste profile's own:
  :data:`ARTIST_WEIGHT` of the artist's affinity signal plus :data:`GENRE_WEIGHT`
  of the artist's best-matching genre signal, each normalised by the strongest
  entry in its own affinity list, so the score is a 0–100 reading of "how close
  to the top of your profile is this release".  A term that does not apply
  contributes 0 and the row says so (:func:`explain`) — three separate states
  (no profile at all, artist not in the profile, artist's genres not in the
  genre mix) rather than one silent zero.
* **deduplicated against ``tracks``** — a release whose album we already hold
  tracks from is not news, so it is withheld from the list and *counted*, with
  the count stated on the surface.  The join is
  ``albums.spotify_uri = 'spotify:album:' || <release album id>`` then
  ``tracks.album_id``; both live in the statement, and the statement returns the
  withheld rows too (marked) so nothing is hidden from a caller that wants them.

Why this module holds the ingest *and* the surface's words: E-2's and E-3's
precedent — one item, one module, so the score the SQL computes, the sentence the
row renders and the sentence the tests assert have exactly one source.

What this item does **not** need: a new Spotify scope, a schema change, or a
migration.  *Artist albums* is a public endpoint (no user scope), the followed
artists come from our own ``followed_artists`` table rather than ``/me/following``
(the rail's ``followed_artists`` source already keeps that current), and the
release metadata is stored in the ``sync_state.details`` JSONB column — the same
place the rail's ``top_items`` source already stores a fetched list.  That is
deliberate: adding a ``releases`` table would need an owner-applied migration
(:mod:`migrations`), which this item may not create.

The one hard dependency is the rail's token: with no usable Spotify token the
source records ``no_token`` and the surface states that the rail has not run this
category yet, rather than rendering releases it does not have.
"""

import logging
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, fields
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from spotify_ai.db.models import Artist, FollowedArtist
from spotify_ai.db.queries import (
    NEW_RELEASES_ARTIST_WEIGHT,
    NEW_RELEASES_GENRE_WEIGHT,
    NEW_RELEASES_LIMIT_DEFAULT,
    NEW_RELEASES_LIMIT_MAX,
    NEW_RELEASE_WINDOW_DAYS,
    NEW_RELEASES_WINDOW_MAX_DAYS,
    new_releases_order_words,
)
from spotify_ai.services.spotify_rate_limit import SpotifyQuotaExceeded

logger = logging.getLogger(__name__)
_RETRY_AFTER_RE = re.compile(r"retry[-_ ]after\D{0,3}(\d+)", re.IGNORECASE)

#: The ingest category this item adds to the rail (``sync_state.source``), and
#: one of the two halves of the stale-ingest criterion.
SOURCE = "new_releases"

#: How often the rail asks for new releases: once a day. New releases change
#: slowly, and a run costs one /artists/{id}/albums call per followed artist
#: (~85), so a 6-hour cadence alone spent ~340 quota units/day per deployment.
SOURCE_INTERVAL_SECONDS = 86400

#: The hub slug this item fills (``E-1``'s *Releases* card) and the surface's id
#: in ``web/surfaces.py`` (the name the offline shell lists it under).
SURFACE_SLUG = "releases"
SURFACE_NAME = "releases"

#: Spotify's per-artist albums endpoint.  Public — **no user scope**: the call
#: needs a bearer token but asks nothing about the user, which is why this item
#: needs no re-consent and no new scope.
ARTIST_ALBUMS_URL = "https://api.spotify.com/v1/artists/{artist_id}/albums"

#: Albums and singles, but not compilations or "appears on" entries: the roadmap
#: row says *"new albums and singles"*.
INCLUDE_GROUPS = "album,single"

#: How many of each artist's newest releases one run stores, and how many artists
#: one run asks about.  Both are bounds rather than expectations: the account
#: follows 143 artists, 85 of them carrying a Spotify id (measured 2026-09-28),
#: so a full run is 85 read-only calls and ~850 candidate records, truncated to
#: :data:`MAX_STORED_RELEASES` by recency.
RELEASES_PER_ARTIST = 10
MAX_ARTISTS_PER_RUN = 200
MAX_STORED_RELEASES = 500

#: The two weights the score is made of, re-exported from the statement's own
#: constants (``db.queries`` owns the numbers, exactly as
#: ``SIMILAR_VIBE_WEIGHT`` is owned there and re-exported by ``similar_songs``),
#: so the sentence, the SQL and the tests cannot disagree about the arithmetic.
ARTIST_WEIGHT = NEW_RELEASES_ARTIST_WEIGHT
GENRE_WEIGHT = NEW_RELEASES_GENRE_WEIGHT

#: Default and maximum window for "new", in days, and the windows the surface
#: offers.  Re-exported for the route and the tests.
WINDOW_DAYS = NEW_RELEASE_WINDOW_DAYS
WINDOW_MAX_DAYS = NEW_RELEASES_WINDOW_MAX_DAYS
WINDOW_CHOICES: tuple[int, ...] = (30, 90, 180, 365)
DEFAULT_LIMIT = NEW_RELEASES_LIMIT_DEFAULT
MAX_LIMIT = NEW_RELEASES_LIMIT_MAX

#: The keys of one stored release record — the field names the ingest writes and
#: ``db.queries.new_releases_for_followed_artists`` reads.  One list, so a
#: renamed field cannot silently become a NULL column on the surface.
RECORD_KEYS: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Release:
    """One release as Spotify described it, with the artist we asked about.

    ``artist_id`` is *our* ``artists.id``, not Spotify's: the run iterates the
    followed artists we hold, so the release is already keyed to the row the
    taste profile keys on (``artist_affinity[].artist_id`` is the same id — 30 of
    30 entries resolve, measured 2026-09-28).
    """

    album_id: str
    uri: str
    name: str
    album_type: str
    release_date: str
    release_date_precision: str
    released_on: str | None
    total_tracks: int
    artist_id: int
    artist_name: str

    def as_record(self) -> dict[str, Any]:
        """This release as the JSON object that is stored and read back.

        Field names *are* the storage contract: the statement reads
        ``r ->> '<name>'`` for each of :data:`RECORD_KEYS`.
        """
        return {f.name: getattr(self, f.name) for f in fields(self)}

    @classmethod
    def from_item(
        cls, item: dict[str, Any], *, artist_id: int, artist_name: str
    ) -> Release | None:
        """One Spotify album object, or ``None`` when it is not a release.

        An item with no id or no ``release_date`` is dropped rather than stored
        with blanks: a release whose date Spotify does not state cannot be
        ordered, filtered or called *new* by anything downstream.
        """
        album_id = item.get("id")
        release_date = str(item.get("release_date") or "").strip()
        if not album_id or not release_date:
            return None
        return cls(
            album_id=str(album_id),
            uri=str(item.get("uri") or f"spotify:album:{album_id}"),
            name=str(item.get("name") or ""),
            album_type=str(item.get("album_type") or "album"),
            release_date=release_date,
            release_date_precision=str(item.get("release_date_precision") or ""),
            released_on=normalize_release_date(release_date),
            total_tracks=int(item.get("total_tracks") or 0),
            artist_id=int(artist_id),
            artist_name=artist_name,
        )


#: See :data:`RECORD_KEYS`.
RECORD_KEYS = frozenset(f.name for f in fields(Release))


# ---------------------------------------------------------------------------
# Parsing Spotify's answer
# ---------------------------------------------------------------------------


def normalize_release_date(value: str | None) -> str | None:
    """The date a release is filtered and ordered by, from the date Spotify gave.

    Spotify's ``release_date`` is only as precise as ``release_date_precision``
    says: ``"2026-09-19"``/``day``, ``"2026-09"``/``month``, ``"2026"``/``year``.
    The raw string is what the row *renders*; this is the padded ISO date the
    *window* is measured against, padded to the first day of its period — the one
    reading that invents nothing.  A month-precision ``"2026-09"`` therefore takes
    part in a window that starts inside September, and the page never prints a day
    Spotify did not state.

    An unparseable or absent value answers ``None``: the release is then outside
    every window (a date nobody knows is not a recent date).
    """
    text = str(value or "").strip()
    if not text:
        return None
    parts = text.split("-")
    try:
        year = int(parts[0])
        month = int(parts[1]) if len(parts) > 1 else 1
        day = int(parts[2]) if len(parts) > 2 else 1
        return date(year, month, day).isoformat()
    except ValueError, IndexError:
        return None


def release_records(
    payload: dict[str, Any],
    *,
    artist_id: int,
    artist_name: str,
    per_artist: int = RELEASES_PER_ARTIST,
) -> list[Release]:
    """The releases in one ``/artists/{id}/albums`` payload, newest page first.

    ``payload`` is Spotify's own response shape, so this is the function a test
    drives with a recorded body — nothing here touches the network or the
    database, which is what makes the parsing half provable without a token.
    """
    items = payload.get("items") or []
    records: list[Release] = []
    for item in items[: max(0, int(per_artist))]:
        if not isinstance(item, dict):
            continue
        release = Release.from_item(item, artist_id=artist_id, artist_name=artist_name)
        if release is not None:
            records.append(release)
    return records


def stored_releases(
    records: Iterable[Release], limit: int = MAX_STORED_RELEASES
) -> list[dict[str, Any]]:
    """The records one run stores: one per album, newest first, capped.

    Deduplicated by Spotify album id because the same release is credited to
    every artist on it: a collaboration between two followed artists arrives
    twice and is one release.  Sorted by the padded date descending (undated
    last), then by album id, so the stored order is a total order and two runs
    over the same answers store the same bytes.
    """
    by_album: dict[str, Release] = {}
    for release in records:
        by_album.setdefault(release.album_id, release)
    ordered = sorted(
        by_album.values(),
        key=lambda r: (r.released_on is not None, r.released_on or "", r.album_id),
        reverse=True,
    )
    return [release.as_record() for release in ordered[: max(0, int(limit))]]


# ---------------------------------------------------------------------------
# The match score against the taste profile
# ---------------------------------------------------------------------------


def artist_signal(score: float | None, max_score: float | None) -> float:
    """The artist term of the score: this artist's affinity, normalised.

    ``artist_affinity`` is an ordered list of ``{artist, score, plays}`` entries
    with the strongest first, so dividing by its own maximum answers "how close
    to the artist you like most" as a 0–1 signal.  An artist absent from the list
    answers 0 — the term does not apply, and :func:`explain` says which of the two
    reasons it is.
    """
    if not score or not max_score:
        return 0.0
    return min(1.0, max(0.0, float(score) / float(max_score)))


def genre_signal(score: float | None, max_score: float | None) -> float:
    """The genre term: the artist's best-matching genre, normalised the same way.

    The *best* match and not the mean: an artist is not penalised for the four
    other genre tags Spotify hangs on them, and the row names the one genre the
    term came from.
    """
    return artist_signal(score, max_score)


def match_score(artist_term: float | None, genre_term: float | None) -> float:
    """``100 × (ARTIST_WEIGHT × artist + GENRE_WEIGHT × genre)``, one decimal.

    The Python half of the arithmetic the SQL performs; a live test asserts the
    two agree on the rows the statement returns.  The rounding is
    ``ROUND_HALF_UP`` on the shortest round-trip decimal of the float, which is
    what ``::numeric`` + ``ROUND(…, 1)`` does in PostgreSQL.
    """
    raw = 100.0 * (
        ARTIST_WEIGHT * float(artist_term or 0.0)
        + GENRE_WEIGHT * float(genre_term or 0.0)
    )
    return float(Decimal(repr(raw)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def explain(
    *,
    has_profile: bool,
    artist_name: str,
    artist_rank: int | None,
    artist_plays: int | None,
    artist_signal_value: float,
    matched_genre: str | None,
    genre_signal_value: float,
) -> str:
    """Why this release scored what it scored — the row's own evidence.

    The three absences are named as three different facts, because they lead to
    different next steps: no taste profile exists at all (nothing can be matched
    until one is computed), the artist is not in the affinity list (their music
    is followed but not played enough), or none of the artist's genres is in the
    genre mix (played, but not in the genres you gravitate to).
    """
    if not has_profile:
        return (
            "No taste profile has been computed yet, so there is nothing to match "
            "this release against and it is ordered by release date alone."
        )
    clauses: list[str] = []
    if artist_rank is not None:
        clauses.append(
            f"{artist_name} is #{artist_rank} in your artist affinity"
            f" ({artist_plays if artist_plays is not None else 0} plays), "
            f"signal {artist_signal_value:.2f}"
        )
    else:
        clauses.append(
            f"{artist_name} is not in your artist affinity list, so the artist "
            "term does not apply"
        )
    if matched_genre:
        clauses.append(
            f"'{matched_genre}' is their best-matching genre, signal "
            f"{genre_signal_value:.2f}"
        )
    else:
        clauses.append("none of their genres is in your genre mix")
    terms = (
        f"{ARTIST_WEIGHT:.2f} × {artist_signal_value:.2f} + "
        f"{GENRE_WEIGHT:.2f} × {genre_signal_value:.2f}"
    )
    return "; ".join(clauses) + f". Score = 100 × ({terms})."


# ---------------------------------------------------------------------------
# The surface's words (one home for them, like similar_songs' copy)
# ---------------------------------------------------------------------------

#: The scope sentence: what the list is, and the one thing it cannot show.
SCOPE_STATEMENT = (
    "Fetched from Spotify for the artists this account follows; freshness is "
    "stated above so you can see how recent this list is."
)

#: Why a release is withheld from the list (the ``tracks`` dedup, in words).
DEDUP_STATEMENT = (
    "Deduplicated against our own catalogue: a release we already hold tracks "
    "from is not news, so it is counted below and left out of the list."
)

#: The sentence when the rail has never recorded a run of this category.
NEVER_INGESTED_REASON = (
    "The ingest rail has never recorded a run of its Releases category, so there "
    "are no releases to show yet. The category is scheduled; the first run stores "
    "each followed artist's newest albums and singles, and this page fills in."
)

#: The sentence when a run happened and stored nothing at all.
NOTHING_STORED_REASON = (
    "The last run of the Releases category stored no album for the followed "
    "artists — either Spotify answered with nothing or the run failed. The "
    "category's own status above says which."
)


#: The sentence when a run stored releases but none is inside the window.
def nothing_in_window_reason(window_days: int, stored: int) -> str:
    """Why the list is empty although the rail holds releases."""
    return (
        f"None of the {stored} release{'s' if stored != 1 else ''} the rail holds "
        f"was released in the last {window_days} days, so there is nothing new in "
        "this window — widen it above to look further back."
    )


#: The sentence when everything inside the window is already ours.
def all_held_reason(held: int, window_days: int) -> str:
    """The dedup stated as the *reason* the list is empty."""
    return (
        f"Every release in the last {window_days} days is already in our "
        f"catalogue ({held} of them), so the deduplicated list is empty — which "
        "is what this surface is for: it shows what you do not have yet."
    )


#: The sentence when the taste profile is missing, so no score is a reading of
#: anything.  The list is still shown, ordered by release date.
NO_PROFILE_REASON = (
    "No taste profile has been computed yet, so none of these releases can carry "
    "a match score. They are ordered by release date until one exists."
)


def window_sentence(window_days: int) -> str:
    """What "new" means on this render, in the surface's own words."""
    return (
        f"New means released in the last {window_days} days, by Spotify's own "
        "release date."
    )


def dedup_sentence(held: int, shown: int) -> str:
    """The dedup count, stated rather than hidden."""
    if not held:
        return f"No release in this window is already in our catalogue ({shown} shown)."
    return (
        f"{held} release{'s' if held != 1 else ''} in this window "
        f"{'are' if held != 1 else 'is'} already in our catalogue and "
        f"{'are' if held != 1 else 'is'} left out of the list below."
    )


def order_description() -> str:
    """The ordering the SQL applies, in words — read from the statement's keys."""
    return (
        f"Ordered by {new_releases_order_words()}; the tie-break is total, so the "
        "same window renders the same list twice."
    )


def truncation_sentence(shown: int, total: int, limit: int) -> str:
    """Why the list is shorter than the window holds: the cap, stated.

    A short page that does not say it was cut is a page that reads as the whole
    answer, and the count it was cut from (`new_count`) is already on the row —
    this is that number in words.
    """
    hidden = max(0, int(total) - int(shown))
    return (
        f"The list is capped at {int(limit)} rows and this window holds "
        f"{int(total)}, so {hidden} release{'s' if hidden != 1 else ''} "
        f"{'are' if hidden != 1 else 'is'} not shown — narrow the window to see them."
    )


def ingest_sentence(
    *,
    label: str,
    interval_label: str,
    last_success_label: str,
    overdue_label: str,
    stale: bool,
    ever_run: bool,
) -> str:
    """The category's freshness, as the one sentence the surface prints.

    Read from the recorded run, not from an assumption: ``never synced``, a
    failed last run and a stale success are three different states and the owner
    acts differently on each (the rule G-7's banner follows, applied to this
    surface's own category).
    """
    if not ever_run:
        return (
            f"The {label} ingest has never run, so this list has never been filled "
            f"— the category is scheduled {interval_label} and the first run stores "
            "each followed artist's newest albums and singles."
        )
    if stale:
        if last_success_label == "never":
            return (
                f"The {label} sync has not completed successfully yet and runs "
                f"{interval_label}. {overdue_label.capitalize()}, so releases since "
                "then may be missing from this list."
            )
        return (
            f"The {label} sync last succeeded {last_success_label} and runs "
            f"{interval_label}, so it is {overdue_label} — releases since then may "
            "be missing from this list."
        )
    return (
        f"The {label} ingest last succeeded {last_success_label} "
        f"({interval_label}), so this list is current as of that run."
    )


# ---------------------------------------------------------------------------
# The ingest half: the seventh category on the rail
# ---------------------------------------------------------------------------

#: The injectable HTTP call: ``(url, params) -> payload``.  The rail hands in its
#: own ``_get`` (so the rate-limit and error handling are one implementation),
#: and a test hands in a recorded payload — which is how the run is exercised
#: without a Spotify token.
FetchAlbums = Callable[[str, dict[str, Any]], dict[str, Any]]


def followed_artists(
    db: Session, *, limit: int = MAX_ARTISTS_PER_RUN
) -> list[tuple[int, str, str]]:
    """The followed artists Spotify can be asked about: ``(id, name, spotify_id)``.

    Read from our own ``followed_artists`` table rather than ``/me/following``:
    the rail's ``followed_artists`` category already keeps that list current, so
    this source needs no scope of its own and cannot disagree with the list the
    rest of the app shows.

    Name-ordered, and capped, so two runs over an unchanged account ask the same
    questions in the same order.
    """
    rows = db.execute(
        select(Artist.id, Artist.name, Artist.spotify_id)
        .join(FollowedArtist, FollowedArtist.artist_id == Artist.id)
        .where(Artist.spotify_id.is_not(None))
        .order_by(Artist.name.asc(), Artist.id.asc())
        .limit(max(1, int(limit)))
    ).all()
    return [
        (int(artist_id), name or "", str(spotify_id))
        for artist_id, name, spotify_id in rows
    ]


def sync(
    db: Session,
    token: str,
    fetch: FetchAlbums,
    *,
    max_artists: int = MAX_ARTISTS_PER_RUN,
    per_artist: int = RELEASES_PER_ARTIST,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Ask Spotify for each followed artist's newest albums and singles.

    Returns the run's summary; the caller owns the ``sync_state`` write (the
    rail records every category's outcome in one place), and the summary's
    ``details`` is what belongs in that row: the stored release records plus the
    run's own numbers.

    A per-artist failure is collected rather than raised — 85 artists mean 85
    chances to hit a rate limit, and one 429 must not discard the other 84
    answers.  The status is ``error`` only when *nothing* could be stored.
    """
    collected: list[Release] = []
    errors: list[dict[str, str]] = []
    retry_after_seconds: int | None = None
    artists = followed_artists(db, limit=max_artists)
    for artist_id, artist_name, spotify_id in artists:
        url = ARTIST_ALBUMS_URL.format(artist_id=spotify_id)
        try:
            payload = fetch(
                url, {"include_groups": INCLUDE_GROUPS, "limit": max(1, per_artist)}
            )
        except Exception as exc:  # noqa: BLE001 — one artist must not stop the rest
            err_text = str(exc)
            logger.warning("Releases: %s failed (%s)", artist_name or artist_id, exc)
            errors.append({"artist": artist_name, "error": err_text[:200]})
            retry_match = _RETRY_AFTER_RE.search(err_text)
            if (
                isinstance(exc, SpotifyQuotaExceeded)
                or "quota_exceeded" in err_text.lower()
            ):
                retry_after_seconds = int(retry_match.group(1)) if retry_match else 3600
                break
            if retry_match is not None:
                retry_after_seconds = int(retry_match.group(1))
                break
            continue
        collected.extend(
            release_records(
                payload,
                artist_id=artist_id,
                artist_name=artist_name,
                per_artist=per_artist,
            )
        )

    stored = stored_releases(collected)
    if stored:
        status = "partial" if errors else "success"
    else:
        status = "error" if errors else "success"
    details: dict[str, Any] = {
        "releases": stored,
        "artists": len(artists),
        "fetched": len(collected),
        "stored": len(stored),
        "truncated": len(collected) > len(stored),
        "errors": errors[:3],
        "fetched_at": (now or datetime.now(UTC)).isoformat(),
    }
    summary: dict[str, Any] = {
        "status": status,
        "artists": len(artists),
        "fetched": len(collected),
        "stored": len(stored),
        "errors": errors[:3],
        "details": details,
    }
    if retry_after_seconds is not None:
        summary["retry_after_seconds"] = retry_after_seconds
    return summary


def records_from_details(details: Any) -> Sequence[dict[str, Any]]:
    """The stored release records in a ``sync_state.details`` value.

    Defensive on purpose: this reads a JSONB column that a future version of the
    ingest could store differently, and a surface must render "nothing" rather
    than raise when it does.
    """
    if not isinstance(details, dict):
        return []
    records = details.get("releases")
    if not isinstance(records, list):
        return []
    return [record for record in records if isinstance(record, dict)]
