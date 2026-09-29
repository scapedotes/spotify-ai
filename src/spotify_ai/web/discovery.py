"""E-1 · the discovery hub, and the five entry points it names.

IMG-3 and IMG-4 are one screen: *Similar songs · Artist discography · Explore
genres · Discover unknown · Releases*, each a card that says in one sentence
what it opens.  This module is that screen's single source of truth — the hub
template, the entry screens behind it and the tests all read the same five rows
instead of restating them, so a card and the door it points at cannot disagree.

Two properties of the hub live here by construction rather than by convention:

* every entry point is one card with one ``href``, so each surface is a single
  tap from the hub (there is no card that opens a menu first);
* the page needs no prior selection — no seed track, artist, genre or period,
  and nothing to read: ``ENTRY_POINTS`` is a constant, which is what makes
  "the hub renders without any prior selection" a fact about the object rather
  than a hope about the request.  (The request still passes through the shell's
  one theme lookup, added router-wide by B-7; it degrades to "no stored theme"
  when the database is unreachable, and the hub renders regardless.)

E-1 owns the door: the route, the name, and the one-sentence explanation.  The
results behind it belong to the item named in ``DiscoveryEntryPoint.item``
(``E-2``…``E-6``), which is why each surface's entry screen says so instead of
inventing a result list.
"""

from dataclasses import dataclass

#: The hub's own route.  The Discover tab lands here.
HUB_PATH = "/discover"

#: The hub's heading, and IMG-3's own sentence about what the screen is for.
HUB_TITLE = "Discover"
HUB_SUBTITLE = "Find new music based on artists and songs you love."


@dataclass(frozen=True)
class DiscoveryEntryPoint:
    """One named surface on the hub.

    ``slug`` is what the route and the URL carry; ``summary`` is the card's
    one-sentence explanation, which is also the entry screen's subtitle, so the
    card and the screen behind it state the same thing; ``icon`` is SVG path
    data drawn with ``stroke="currentColor"`` and no colour of its own; and
    ``item`` is the roadmap item that fills the surface's results.
    """

    slug: str
    label: str
    summary: str
    icon: str
    item: str

    @property
    def href(self) -> str:
        """The canonical route for this surface — the card's one link."""
        return f"{HUB_PATH}/{self.slug}"


#: The five entry points, in the order the images list them.  Order is part of
#: the screen (it is the IA the roadmap is settling), so it is fixed here and
#: the hub renders the tuple as given.
ENTRY_POINTS: tuple[DiscoveryEntryPoint, ...] = (
    DiscoveryEntryPoint(
        slug="similar",
        label="Similar songs",
        summary="Pick a song you love and get tracks that sound like it.",
        icon=(
            "M20.84 4.61a5.5 5.5 0 0 0-7.78 0L12 5.67l-1.06-1.06a5.5 5.5 0 0 0-7.78 "
            "7.78l1.06 1.06L12 21.23l7.78-7.78 1.06-1.06a5.5 5.5 0 0 0 0-7.78z"
        ),
        item="E-2",
    ),
    DiscoveryEntryPoint(
        slug="discography",
        label="Artist discography",
        summary=(
            "An artist's full catalogue in release order, with what you already "
            "own marked."
        ),
        icon="M12 2 2 7l10 5 10-5-10-5zM2 17l10 5 10-5M2 12l10 5 10-5",
        item="E-3",
    ),
    DiscoveryEntryPoint(
        slug="genres",
        label="Explore genres",
        summary=(
            "Pick a genre and get a playlist weighted to the artists you play "
            "most in it."
        ),
        icon="M20.59 13.41l-7.17 7.17a2 2 0 0 1-2.83 0L2 12V2h10l8.59 8.59a2 2 0 0 1 0 2.82zM7 7h.01",
        item="E-4",
    ),
    DiscoveryEntryPoint(
        slug="unknown",
        label="Discover unknown",
        summary=(
            "Tracks in an artist's catalogue that you have never played, ranked "
            "by what you like."
        ),
        icon="M12 2a10 10 0 1 0 0 20 10 10 0 1 0 0-20M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3M12 17h.01",
        item="E-5",
    ),
    DiscoveryEntryPoint(
        slug="releases",
        label="Releases",
        summary="New albums and singles from artists matching your taste.",
        icon="M3 4h18v18H3zM16 2v4M8 2v4M3 10h18",
        item="E-6",
    ),
)

#: ``slug`` → entry point, for the surface route and the tests.
BY_SLUG: dict[str, DiscoveryEntryPoint] = {entry.slug: entry for entry in ENTRY_POINTS}


def entry_point(slug: str) -> DiscoveryEntryPoint | None:
    """The entry point *slug* names, or ``None`` when nothing does.

    The route answers ``None`` with a 404 rather than rendering a blank screen:
    ``/discover/anything`` is not a surface, and a 200 would make it look like
    one.
    """
    return BY_SLUG.get(slug)
