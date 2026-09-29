"""F-2 · the surface the chat sheet is on, and what a turn does with it.

F-1 put the sheet on every page, which makes one more question unavoidable:
*which* page?  A companion that answers *"make this playlist tighter"* without
knowing what "this playlist" is is not a companion, it is a text box.  So the
page declares the entity it is about, the sheet renders that as a chip the
owner can see and clear, and the turn carries it to the router, which pins the
question's deictic references before the question is classified.

Two properties are load-bearing, and ``tests/test_surface_context.py`` asserts
both:

* **The chip names the entity, and clearing it changes the answer.**  A cleared
  chip sends no context, so :func:`resolve_question` hands the router exactly
  what the owner typed -- a different question, and so a different answer.
* **The context is never inferred from a page the owner has left.**  It is
  rendered with the document and read back out of that document; there is no
  cookie, no ``localStorage`` and no module-level cache behind it.  A page that
  names no entity declares no context at all, so the only entity the sheet can
  ever name is the one on the page in front of the owner.
"""

import re
from functools import lru_cache
from typing import Literal

from pydantic import BaseModel, Field

#: The four surfaces the roadmap names.  A fifth would need both a noun to be
#: pinned to and a place to be rendered from, so the two tables below are the
#: whole vocabulary rather than a sample of it.
SurfaceKind = Literal["playlist", "artist", "track", "period"]

#: How each kind is referred to once it is pinned.  The article is part of the
#: phrase because a pinned reference has to read as a sentence: *"make this
#: playlist tighter"* becomes *'make the playlist "Road Trip" tighter'*, not
#: *'make playlist Road Trip tighter'*.
_KIND_NOUN: dict[str, str] = {
    "playlist": "the playlist",
    "artist": "the artist",
    "track": "the track",
    "period": "the period",
}

#: The words that *point at* the surface instead of naming it.  They are
#: compiled into one alternation per kind and matched in a single pass, so the
#: pin a replacement produces can never be re-matched by a later term.
_DEICTIC: dict[str, tuple[str, ...]] = {
    "playlist": ("this playlist", "the playlist"),
    "artist": ("this artist", "the artist"),
    "track": ("this track", "this song", "the track", "the song"),
    "period": ("this period", "this window", "this range", "the period"),
}


class SurfaceContext(BaseModel):
    """The entity the page in front of the owner is about.

    ``label`` is the entity's own name -- what the chip shows and what a pinned
    question says -- and ``reference`` is the stable id behind it, so the chip
    can be acted on later without the label having to be unique.
    """

    kind: SurfaceKind = Field(description="Which of the four surfaces this is")
    label: str = Field(
        min_length=1, description="The entity's own name, as the chip shows it"
    )
    reference: str = Field(
        default="", description="A stable id for the entity, when the page has one"
    )

    def noun(self) -> str:
        """How a pinned question refers to this kind (*"the playlist"*)."""
        return _KIND_NOUN[self.kind]

    def pinned_phrase(self) -> str:
        """The phrase a deictic reference is replaced with."""
        return f'{self.noun()} "{self.label}"'

    def chip_name(self) -> str:
        """The chip's own words: the kind, then the entity it names."""
        return f"{self.kind.capitalize()}: {self.label}"


def playlist_surface(playlist_id: int | str, name: str) -> SurfaceContext:
    """The context a playlist page declares (*"this playlist"*)."""
    return SurfaceContext(kind="playlist", label=name, reference=str(playlist_id))


def artist_surface(artist_id: int | str, name: str) -> SurfaceContext:
    """The context an artist page declares (*"this artist"*)."""
    return SurfaceContext(kind="artist", label=name, reference=str(artist_id))


def track_surface(track_id: int | str, name: str) -> SurfaceContext:
    """The context a track page declares (*"this track"*)."""
    return SurfaceContext(kind="track", label=name, reference=str(track_id))


def period_surface(days: int | str, label: str) -> SurfaceContext:
    """The context a window-shaped page declares (*"this period"*)."""
    return SurfaceContext(kind="period", label=label, reference=str(days))


@lru_cache(maxsize=None)
def _deictic_pattern(kind: str) -> re.Pattern[str]:
    """One whole-word alternation per kind, longest term first.

    Cached because this runs on every turn and the vocabulary is fixed; the
    longest-first order is what keeps *"this track"* from being eaten by a
    shorter term if one is ever added.
    """
    terms = sorted(_DEICTIC.get(kind, ()), key=len, reverse=True)
    return re.compile(
        r"\b(?:" + "|".join(re.escape(term) for term in terms) + r")\b",
        re.IGNORECASE,
    )


def resolve_question(question: str, context: SurfaceContext | None) -> str:
    """Pin *question*'s deictic references to the entity *context* names.

    *question* comes back unchanged when there is nothing to pin: no context
    (the chip was cleared, or the page named no entity), no label, no question,
    or a question that already names the entity -- a context adds a name, it
    never repeats one.

    The replacement is one ``re.sub`` pass on purpose.  The phrase a match is
    replaced with contains the kind's noun, so a second pass would find its own
    output and pin it twice; a single pass with a callable replacement cannot.
    """
    if context is None or not context.label or not question:
        return question
    if context.label in question:
        return question
    return _deictic_pattern(context.kind).sub(
        lambda _match: context.pinned_phrase(), question
    )
