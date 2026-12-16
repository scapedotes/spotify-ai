"""The library grid's cover images (roadmap item **D-1**).

**Why these are generated, and what the honest version of "with images" is.**
D-1's acceptance line reads "grid renders all 796 with images", because
``IMG-2``/``IMG-8`` render each playlist's Spotify artwork.  This database holds
no artwork: ``user_playlists`` is ``id · spotify_id · name · description ·
last_modified · track_count · total_duration_ms · created_at``, ``albums`` is
``id · spotify_uri · name``, and no table carries an image column (checked
2026-09-28 against ``information_schema``).  Real art is roadmap **D-10**'s item
("pick from existing album art, or upload"), and the Spotify read that would
fetch it is a network call a page render cannot make 1,739 times.

So this module generates one *deterministic* cover per playlist — a two-stop
gradient from the design tokens' own palette with the playlist's monogram on it —
and serves it from the app.  Every card therefore carries an image, none of them
is a broken link, and the markup does not change the day D-10 starts storing real
artwork: ``cover_path`` becomes a row lookup and ``library.html`` stays as it is.

**Policy it does keep.**  The palette is *read from the token stylesheet* rather
than restated here, so a cover cannot drift from the theme (a test holds the two
together), and the SVG is escaped at every interpolation because a playlist name
is user data.
"""

import hashlib
import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit
from xml.sax.saxutils import escape

__all__ = [
    "COVER_TOKENS",
    "FALLBACK_INK",
    "FALLBACK_MONOGRAM",
    "FALLBACK_PALETTE",
    "INK_TOKEN",
    "album_cover_svg",
    "cover_etag",
    "cover_etag_for",
    "cover_ink",
    "cover_monogram",
    "cover_palette",
    "cover_path",
    "cover_seed",
    "cover_source",
    "cover_stops",
    "cover_svg",
    "gradient_stops",
    "gradient_svg",
    "spotify_artwork_url",
    "token_value",
]

#: The single home of the palette on the web side (B-1).  Parsed rather than
#: imported: a stylesheet is not a Python module, and duplicating four hex values
#: here is exactly the drift the tokens exist to remove.
_STYLESHEET = Path(__file__).resolve().parent / "static" / "css" / "design-tokens.css"

#: The tokens a gradient's two stops are drawn from, in the order they are tried.
#: All five are plain hex in the dark palette, and :func:`_hex_tokens` keeps only
#: the ones that still are.
COVER_TOKENS: tuple[str, ...] = (
    "--color-accent",
    "--color-purple",
    "--color-info",
    "--color-warning",
    "--color-danger",
)

#: The monogram's ink.  ``--color-text-inverse`` measures dark against every stop
#: above, which is why the covers are legible in both themes.
INK_TOKEN = "--color-text-inverse"

#: Used only when the stylesheet cannot be read — a broken install, not a normal
#: path.  The values are the tokens' own, so a cover is still an image (and still
#: legible) rather than a 500 or an empty ``src``.
FALLBACK_PALETTE: tuple[str, ...] = ("#1db954", "#a78bfa", "#5b9dd9", "#f39c12")
FALLBACK_INK = "#121212"

#: The monogram a playlist whose name holds no letter or digit gets.  A playlist
#: can legitimately be named "..." or "🎧"; the card is still a card.
FALLBACK_MONOGRAM = "♪"

_HEX = re.compile(r"#[0-9a-fA-F]{3,8}\b")
_DECLARATION = re.compile(r"(--[a-z0-9-]+)\s*:\s*([^;{}]+);")

#: The SVG canvas.  The grid renders it square and scaled with CSS, so the only
#: number that matters is the viewBox's aspect.
_VIEWBOX = 300


@lru_cache(maxsize=1)
def _tokens() -> dict[str, str]:
    """Every ``--token: value`` declaration in the token stylesheet, first wins.

    The dark palette is declared first (``:root`` and ``[data-theme="dark"]``
    share one block); the light override follows and is what this would pick up
    if it were read last, which is why the first value of each name is the one
    kept.  Any failure to read the file yields ``{}`` and the fallback palette
    takes over — a missing stylesheet must not turn every cover into a 404 body.
    """
    try:
        source = _STYLESHEET.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return {}
    values: dict[str, str] = {}
    for name, value in _DECLARATION.findall(source):
        values.setdefault(name, value.strip())
    return values


def _hex_tokens(names: tuple[str, ...], fallback: tuple[str, ...]) -> tuple[str, ...]:
    """The hex values of *names* from the stylesheet, else *fallback*.

    A token that is not a plain hex — ``--color-accent-dim`` is ``rgba(...)`` —
    is skipped: an SVG gradient stop cannot take an alpha function, and a cover
    that renders as a parse error is worse than one in the fallback palette.
    """
    tokens = _tokens()
    found = tuple(
        tokens[name] for name in names if _HEX.fullmatch(tokens.get(name, ""))
    )
    return found or fallback


def cover_palette() -> tuple[str, ...]:
    """The gradient stops a cover may use, in token order."""
    return _hex_tokens(COVER_TOKENS, FALLBACK_PALETTE)


def cover_ink() -> str:
    """The colour the monogram is drawn in."""
    ink = _tokens().get(INK_TOKEN, "")
    return ink if _HEX.fullmatch(ink) else FALLBACK_INK


def token_value(name: str, fallback: str) -> str:
    """One design token's value from the stylesheet, or *fallback*.

    The public reader behind :func:`cover_ink`, for the other generated images
    this app serves (C-12's year-in-review poster).  One parser, two consumers:
    a second module with its own regex over ``design-tokens.css`` would be two
    answers to "what is ``--color-text``", which is the drift the token file
    exists to prevent.  A token that is not a plain hex — ``--color-accent-dim``
    is ``rgba(...)`` — is not rejected here: the caller decides whether it can
    use it, and a missing file yields *fallback* rather than an exception.
    """
    return _tokens().get(name) or fallback


def cover_monogram(name: str) -> str:
    """Up to two letters a cover shows for *name*.

    The first character of the first two words that begin with a letter or a
    digit, uppercased: ``"[Skiley] Liked Songs - Pt. 19"`` → ``"SL"``,
    ``"🤖 AI Generated Bangers"`` → ``"AI"``.  Words that begin with punctuation
    or an emoji are skipped rather than rendered as a stray glyph, and a name
    with nothing usable gets :data:`FALLBACK_MONOGRAM`.
    """
    letters: list[str] = []
    for word in name.split():
        stripped = word.lstrip("([{\"'“‘-–—·•*_|/#<")
        if stripped and stripped[0].isalnum():
            letters.append(stripped[0].upper())
        if len(letters) == 2:
            break
    return "".join(letters) or FALLBACK_MONOGRAM


def cover_seed(key: str) -> int:
    """A stable integer for any cover key, across processes and machines.

    ``hash()`` is salted per interpreter (``PYTHONHASHSEED``), so two workers
    would paint the same subject two different colours and a cached cover would
    flip between them.  ``sha256`` does not.

    One function for every cover this app draws, so a playlist's cover and an
    album's candidate artwork are seeded by the same rule — the caller puts its
    own namespace in *key* (``"7:Name"``, ``"album:7:Name"``) and two subjects
    that merely share an id cannot collide.
    """
    digest = hashlib.sha256(key.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big")


def _seed(playlist_id: int, name: str) -> int:
    """A stable integer for a playlist — :func:`cover_seed` under its key."""
    return cover_seed(f"{playlist_id}:{name}")


def gradient_stops(seed: int) -> tuple[str, str]:
    """The two gradient colours a seed picks, deterministically.

    Two *different* stops: with five colours in the palette the second index is
    shifted by one whenever a seed would repeat the first, so no cover is a flat
    rectangle.
    """
    palette = cover_palette()
    first = seed % len(palette)
    second = (seed // len(palette) + 1) % len(palette)
    if second == first:
        second = (first + 1) % len(palette)
    return palette[first], palette[second]


def cover_stops(playlist_id: int, name: str) -> tuple[str, str]:
    """The two gradient colours for a playlist, deterministically."""
    return gradient_stops(_seed(playlist_id, name))


def cover_path(playlist_id: int) -> str:
    """The URL a card's ``<img>`` points at.

    No file extension: the response says ``image/svg+xml``, and a route that
    also has to strip an extension is one more thing to get wrong.  The route is
    ``library_cover`` in :mod:`spotify_ai.web.pages`.
    """
    return f"/library/cover/{playlist_id}"


def spotify_artwork_url(image_url: str | None) -> str | None:
    """Return a safe Spotify CDN artwork URL, or ``None`` when absent/invalid.

    Only HTTPS URLs on Spotify's image hosts are accepted; anything else
    (missing, blank, ``javascript:``, a foreign host) is treated as missing
    artwork so the template falls back to the deterministic monogram cover.
    """
    if not isinstance(image_url, str):
        return None
    cleaned = image_url.strip()
    if not cleaned or len(cleaned) > 2048 or any(ch.isspace() for ch in cleaned):
        return None
    try:
        parsed = urlsplit(cleaned)
    except ValueError:
        return None
    if parsed.scheme != "https":
        return None
    host = (parsed.hostname or "").lower()
    if host == "i.scdn.co" or host.endswith(".scdn.co"):
        return cleaned
    if host == "spotifycdn.com" or host.endswith(".spotifycdn.com"):
        return cleaned
    return None


def cover_source(image_url: str | None, playlist_id: int) -> str:
    """Prefer available Spotify artwork, else the monogram cover route."""
    return spotify_artwork_url(image_url) or cover_path(playlist_id)


def cover_etag_for(*parts: object) -> str:
    """A short validator derived from *parts*, so a phone re-uses an image.

    The generic half of :func:`cover_etag`: every cover this app serves changes
    for a reason that can be named (a renamed playlist, a different album, an
    image replaced by an upload), and the tag is exactly those reasons.  A
    caller that has to describe the image to draw it has already listed them.
    """
    digest = hashlib.sha256(
        ":".join(str(part) for part in parts).encode("utf-8")
    ).hexdigest()
    return f'"{digest[:16]}"'


def cover_etag(playlist_id: int, name: str) -> str:
    """A short validator for a playlist's generated cover.

    Derived from the same inputs the drawing is, so a renamed playlist gets a new
    tag and a cached cover can never outlive the name it spells.
    """
    return cover_etag_for(playlist_id, name)


def gradient_svg(seed: int, name: str) -> str:
    """The drawing itself: a gradient keyed by *seed*, with *name*'s monogram.

    Separate from :func:`cover_svg` so anything with a stable seed can be drawn
    the same way — D-10's album candidates are exactly that, seeded by
    :func:`album_cover_svg` rather than by a playlist.

    Every interpolation is XML-escaped — the name is user data and the response
    is an image the browser renders as a document of its own.
    """
    start, end = gradient_stops(seed)
    monogram = escape(cover_monogram(name))
    title = escape(name or "Playlist")
    ink = cover_ink()
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {_VIEWBOX} {_VIEWBOX}"'
        f' width="{_VIEWBOX}" height="{_VIEWBOX}" role="img"'
        f' aria-label="{title}">\n'
        f"  <title>{title}</title>\n"
        "  <defs>\n"
        '    <linearGradient id="cover" x1="0" y1="0" x2="1" y2="1">\n'
        f'      <stop offset="0" stop-color="{start}"/>\n'
        f'      <stop offset="1" stop-color="{end}"/>\n'
        "    </linearGradient>\n"
        "  </defs>\n"
        f'  <rect width="{_VIEWBOX}" height="{_VIEWBOX}" fill="url(#cover)"/>\n'
        f'  <text x="{_VIEWBOX // 2}" y="{_VIEWBOX // 2}" fill="{ink}"'
        ' font-family="inherit" font-size="120" font-weight="600"'
        ' text-anchor="middle" dominant-baseline="central">'
        f"{monogram}</text>\n"
        "</svg>\n"
    )


def cover_svg(playlist_id: int, name: str) -> str:
    """The cover itself: a token-coloured gradient with the playlist's monogram.

    Every interpolation is XML-escaped — the name is user data and the response
    is an image the browser renders as a document of its own.
    """
    return gradient_svg(_seed(playlist_id, name), name)


def album_cover_svg(album_id: int, album_name: str) -> str:
    """One album's candidate artwork, drawn the way a playlist cover is (D-10).

    **Why this is drawn rather than fetched.**  D-10 offers a cover "from
    existing album art", and this database holds no artwork URL or image bytes
    for any album (see :mod:`spotify_ai.db.playlist_covers`, which records the
    measurement).  So a candidate is the album *row* the playlist already
    contains, and the image is its deterministic drawing — the same discipline
    D-1's playlist covers follow, seeded by ``album:<id>:<name>`` so an album and
    a playlist that happen to share an id cannot draw the same picture.  When a
    real artwork URL is available it becomes a third source in
    ``covers.playlist_covers`` and this function stops being the album branch's
    renderer; nothing else about the choice changes.
    """
    return gradient_svg(cover_seed(f"album:{album_id}:{album_name}"), album_name)
