"""E-10 · the deep-link round trip — one pair of Spotify link shapes, everywhere.

A track has two addresses, and each has one job:

``spotify:track:<id>``
    the URI scheme.  On a phone this is the whole point of a companion: it
    opens the Spotify app on the track instead of a browser tab.  A desktop
    with the app installed does the same.  A device with **no handler** for the
    scheme does nothing with it at all.
``https://open.spotify.com/track/<id>``
    the web page.  Every browser can follow it, which is what makes it the
    *documented fallback* rather than a lesser choice.

:func:`track_link` builds both from one id, and :meth:`SpotifyLink.href` is the
single place the routing rule lives: **the URI when the device has a handler,
the web URL when it does not**.  The row in ``templates/_macros.html`` renders
the pair onto one anchor — ``href`` is always the web URL, so a page with no
script and a device with no handler still land somewhere real, and the URI
rides along as ``data-spotify-uri``.  ``static/js/deep-link.js`` upgrades the
click to the URI and follows the ``href`` when the handoff was not taken.  The
module is the only place a shape is written down: ``web/pages.py`` hands
:data:`TEMPLATE_GLOBALS` to the Jinja environment (so a template never rebuilds
one by hand), and ``tests/test_deep_links.py`` executes the browser script
under node and asserts it agrees with :meth:`SpotifyLink.href` and with the
constants below, so the two halves cannot drift.

A track with no genuine Spotify id has neither an app nor a page to open:
imported history identifies some rows with synthetic ``local:``/UUID ids
(KI-027), so the pair collapses to Spotify's search URL and there is **no URI
at all** — a deep link to nothing is worse than a search.

Two boundaries, stated rather than implied.  The pair is about **actions the
app renders** (a track the owner can open): the playlist export's
``window.open`` of a playlist Spotify has just created carries Spotify's own
``external_urls.spotify`` result, which is not ours to re-shape, and the
``local:`` identities above are not actions at all — they have no target.
"""

import re
from dataclasses import dataclass
from typing import TypeGuard
from urllib.parse import quote

from spotify_ai.analytics.service import spotify_track_id

#: The scheme Spotify's own apps register for the operating system to route.
SPOTIFY_URI_SCHEME = "spotify:"

#: The web origin.  The only host this app ever sends an external action to.
SPOTIFY_WEB_ORIGIN = "https://open.spotify.com"

#: The catalogue kind a track link is built for, in both shapes.
TRACK_KIND = "track"

#: What a link that collapsed to Spotify's search URL calls itself.
SEARCH_KIND = "search"

#: Every genuine Spotify id is 22 base62 characters; anything else (an import-era
#: UUID, a ``local:`` id, an empty string) belongs to no app and no page.
SPOTIFY_ID_PATTERN = re.compile(r"^[A-Za-z0-9]{22}$")

#: The web path Spotify puts a query behind.
SEARCH_PATH = "/search/"


def is_spotify_id(value: str | None) -> TypeGuard[str]:
    """Whether *value* is a genuine Spotify id rather than a synthetic one."""
    if not value:
        return False
    return SPOTIFY_ID_PATTERN.match(value.strip()) is not None


def track_uri(track_id: str | None) -> str | None:
    """``spotify:track:<id>`` for a genuine id, ``None`` for anything else."""
    if not is_spotify_id(track_id):
        return None
    return f"{SPOTIFY_URI_SCHEME}{TRACK_KIND}:{track_id.strip()}"


def track_web_url(track_id: str | None) -> str | None:
    """``https://open.spotify.com/track/<id>`` for a genuine id, else ``None``."""
    if not is_spotify_id(track_id):
        return None
    return f"{SPOTIFY_WEB_ORIGIN}/{TRACK_KIND}/{track_id.strip()}"


def search_web_url(name: str | None, artist: str | None = None) -> str:
    """Spotify's search URL for ``"<name> <artist>"`` — the documented last resort.

    Used when a track has no genuine id: the owner still gets one tap to
    Spotify, and the query is the same ``"<name> <artist>"`` the row has always
    disclosed (``templates/_macros.html``), spelled the same way the browser
    script spells it (``encodeURIComponent`` in ``static/js/search.js``).
    """
    query = " ".join(
        part.strip() for part in (name or "", artist or "") if part and part.strip()
    )
    return f"{SPOTIFY_WEB_ORIGIN}{SEARCH_PATH}{quote(query)}"


@dataclass(frozen=True)
class SpotifyLink:
    """One external Spotify action, as both of its addresses.

    ``kind`` is :data:`TRACK_KIND` when the pair is a real track deep link, and
    :data:`SEARCH_KIND` when it collapsed to Spotify's search URL (no genuine
    id, so ``uri`` and ``track_id`` are ``None``).
    """

    kind: str
    uri: str | None
    web_url: str
    track_id: str | None = None

    @property
    def has_uri(self) -> bool:
        """Whether this action has a URI-scheme half at all."""
        return self.uri is not None

    def href(self, *, uri_handler: bool) -> str:
        """The address a client should use: the URI when a handler exists, else the web URL.

        ``uri_handler`` is the client's own report about the device — in the
        browser that is ``deep-link.js``'s handoff probe.  The same rule is
        driven from both directions in ``tests/test_deep_links.py``, so the
        fallback is asserted rather than assumed.
        """
        if uri_handler and self.uri is not None:
            return self.uri
        return self.web_url


def track_link(
    track_id: str | None = None,
    *,
    spotify_uri: str | None = None,
    name: str | None = None,
    artist: str | None = None,
) -> SpotifyLink:
    """The documented pair for a track: its URI and its web URL, or the search fallback.

    Either identity may be handed in — the bare id a response model carries
    (``TopTrackResponse.spotify_id``) or a whole ``spotify:track:`` URI /
    ``open.spotify.com`` URL, which :func:`spotify_ai.analytics.service.spotify_track_id`
    already knows how to read.  *name* and *artist* are used only for the search
    fallback's query.
    """
    resolved = spotify_track_id(track_id) or spotify_track_id(spotify_uri)
    web_url = track_web_url(resolved)
    if web_url is None:
        return SpotifyLink(
            kind=SEARCH_KIND, uri=None, web_url=search_web_url(name, artist)
        )
    return SpotifyLink(
        kind=TRACK_KIND,
        uri=track_uri(resolved),
        web_url=web_url,
        track_id=resolved,
    )


#: What the Jinja environment is given (``web/pages.py`` registers it), so the
#: row renders the shapes rather than rebuilding them.  ``tests/test_action_row.py``
#: registers the same dict on the bare ``Environment`` it renders through, which
#: is why both render paths are pinned to the same markup.
TEMPLATE_GLOBALS = {"spotify_link": track_link}
