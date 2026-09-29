"""E-3 · the artist discography: the list, the order it is in, and the gaps.

This module is the surface's single source of truth for everything E-3 *says*.
The statements in :mod:`spotify_ai.db.queries` decide the numbers and the order;
the templates render them; and the sentences here — the order's own words, the
mark vocabulary, the coverage-gap statements — are read by the templates **and**
the tests, so a page cannot describe an order, a mark or a gap that the query
and the tests do not agree with.

Two properties live here by construction:

* the order sentence is built from
  :func:`spotify_ai.db.queries.discography_order_keys` — the same tuple the
  ``ORDER BY`` is joined from — so the page's sentence and the SQL cannot
  drift apart, and adding a key to the ordering adds it to the sentence;
* every gap the surface has is a named sentence rather than a silent omission:
  a capped list, an album we hold no track from, a track no Spotify playlist
  could take, and the missing release dates this catalogue has no column for.

The last one is the item's real blocker and is stated in the product, not only
in a report: E-3's criterion is *"ordering is by ``release_date`` with a
documented tie-break"*, and this database has no ``release_date`` anywhere.  The
ordering is implemented and switches on by flag
(:data:`spotify_ai.db.queries.ALBUM_RELEASE_DATE_AVAILABLE`); until it does, the
page says which key is in use and why, instead of ordering by something and
calling it a release date.
"""

from spotify_ai.db.queries import (
    ALBUM_RELEASE_DATE_AVAILABLE,
    discography_order_keys,
)

#: The heading the album-less group renders under.  Those tracks are real plays
#: the import never matched to an album (567 of the 84,205 tracks, measured
#: 2026-09-28); they are listed under their own heading rather than attached to
#: an album that is not theirs.
ALBUM_LESS_HEADING = "No album in our catalogue"

#: What each ``ORDER BY`` key means, in words a reader can check the list
#: against.  Keyed by the SQL fragment itself: :func:`order_description` walks
#: the keys the statement actually used, so a key with no words here is a bug
#: the tests catch rather than a silently shorter sentence.
_ORDER_KEY_WORDS: dict[str, str] = {
    "al.release_date ASC NULLS LAST": "release date, oldest first, undated albums last",
    "al.name ASC": "album name",
    "t.id ASC": "the order the album's tracks were ingested in",
}

#: The three marks, in the order the page shows them: ``(key, label, definition)``.
#: Each is a different table's fact, and the label alone would let a reader
#: assume the wrong one — "owned" in particular means a playlist of the
#: account's own (D-1's classification), not a saved track.
MARKS: tuple[tuple[str, str, str], ...] = (
    ("owned", "Owned", "in one of your own playlists"),
    ("liked", "Liked", "in your Liked Songs"),
    ("played", "Played", "listened to here at least once"),
)

#: The same vocabulary, keyed — what a template puts in a badge's ``title`` so
#: the bare word on the row is explained where it is read.
MARK_LABELS: dict[str, str] = {key: label for key, label, _ in MARKS}
MARK_DEFINITIONS: dict[str, str] = {key: definition for key, _, definition in MARKS}

#: The list's order, as a sentence, built from the keys the statement used.
ORDER_FALLBACK_REASON = (
    "Our database holds no release dates to sort by — no table in it has a "
    "release_date column — so the album-name key leads instead. The "
    "release-date ordering is implemented and takes over the moment that column "
    "exists with data in it."
)


def order_description(has_release_date: bool = ALBUM_RELEASE_DATE_AVAILABLE) -> str:
    """The order this discography is in, naming every key that decided it.

    Built from :func:`discography_order_keys`, so the sentence is a reading of
    the ``ORDER BY`` rather than a parallel description of it.  A key the
    statement uses that has no words in :data:`_ORDER_KEY_WORDS` raises rather
    than being dropped: an order sentence that quietly omits a key would
    describe an order the page is not showing.
    """
    words = []
    for key in discography_order_keys(has_release_date):
        if key not in _ORDER_KEY_WORDS:
            msg = f"no words for the discography ordering key {key!r}"
            raise KeyError(msg)
        words.append(_ORDER_KEY_WORDS[key])
    return ", then ".join(words)


#: Where the list comes from — the picker's own scope statement, and the first
#: half of E-3's first criterion in the product's words.
COVERAGE_SCOPE = (
    "Every list here is built from our own catalogue — the tracks and albums "
    "tables the import filled — and this surface calls no Spotify endpoint: not "
    "one request per album, and not one per artist."
)


def catalogue_gap(tracks: int, albums: int) -> str:
    """The first gap: this list is our catalogue, not the artist's real output.

    Stated with the artist's own numbers, because "we hold 22 of their albums"
    is a fact a reader can act on and "we may be missing some" is not.
    """
    if tracks == 0:
        return (
            "Our catalogue holds no track by this artist, so there is no "
            "discography to order — the artist exists here, the material does "
            "not. We do not ask Spotify for it: this surface reads our own "
            "tracks and albums tables and makes no API calls."
        )
    return (
        f"This list is what our own catalogue holds: {albums} "
        f"{'album' if albums == 1 else 'albums'} we have at least one of this "
        f"artist's {tracks} {'track' if tracks == 1 else 'tracks'} from. An "
        "album we hold no track from cannot appear here, and we do not ask "
        "Spotify for the rest — the list comes from our own tables, not from a "
        "call per album."
    )


def truncated_gap(listed: int, tracks: int) -> str:
    """The second gap: a capped list says it is capped.

    Only rendered when :attr:`DiscographyCoverage.truncated` is set; the default
    limit is 500 rows against a widest discography of 357 (measured
    2026-09-28), so this is the path a future ingest takes, not today's.
    """
    return (
        f"Showing the first {listed} of {tracks} tracks we hold for this "
        "artist — the order above is the whole list's order, but the tail is "
        "not on this page."
    )


def spotify_id_gap(listed: int, with_spotify_id: int) -> str:
    """The third gap: tracks a Spotify playlist could not take.

    ``KI-027``: the import synthesised ``local:track:`` identities for rows it
    could not resolve, and those track ids no Spotify endpoint accepts.
    """
    missing = listed - with_spotify_id
    if missing == 0:
        return f"All {listed} tracks listed carry a real Spotify id."
    return (
        f"{missing} of the {listed} tracks listed carry no real Spotify id — "
        "the import matched no Spotify track for them (KI-027) — so a playlist "
        "built from this list would hold "
        f"{with_spotify_id} of {listed}."
    )


def features_gap(listed: int, with_features: int) -> str:
    """The fourth gap: how much of the list carries measured audio features."""
    if listed == 0:
        return "No tracks listed, so no audio features to count."
    return (
        f"{with_features} of the {listed} tracks listed have audio features; "
        "the rest are listed with their marks and durations and no feature row."
    )


#: What happens to the ordered list — the phase's preview-first rule, stated.
#: E-3 builds the list; writing a playlist is **D-3** (in-app, preview-first, and
#: blocked on ``B-10``) and **D-9** (Spotify, behind ``A-11``'s scope check).
#: Neither is this item, so the surface describes the payload and writes nothing.
PLAYLIST_GATE = (
    "This is the list a playlist would be built from, in this order, with these "
    "counts — nothing has been created. Creating it in-app is roadmap item D-3 "
    "and writing it to Spotify is D-9 (preview-first, and D-9 needs the write "
    "scope from A-11)."
)

#: The name those items would give the playlist.
PLAYLIST_NAME_TEMPLATE = "{artist} — discography"


def playlist_name(artist_name: str) -> str:
    """The suggested playlist name for one artist's discography."""
    return PLAYLIST_NAME_TEMPLATE.format(artist=artist_name)
