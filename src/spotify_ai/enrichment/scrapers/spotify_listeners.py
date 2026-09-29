"""Spotify monthly-listener chart scraper — the source that actually fills.

Roadmap **F-12** (known issue **KI-010**): the cultural layer held one row, because
the sources the other scrapers point at cannot match this library.  Their feeds are
*news* feeds (Billboard's article list, Pitchfork's news list), their artist
"extraction" is a string split on the headline, and the Spotify chart page is a
JavaScript app whose HTML carries no rows at all — measured 2026-09-29, a live pass
of every other source matches ~0 catalogue artists.

This scraper reads a real chart that is published as plain HTML with one row per
artist: Spotify's monthly-listener ranking as mirrored by ``kworb.net``.  Measured
the same day, its top 2500 rows name 1,172 artists that are in this library.

Provenance is per row and checkable, never invented:

* ``source_type`` — ``spotify_listeners``, one source, one meaning;
* ``source_url`` — the artist's *own* page on that mirror (``artist/<id>_songs.html``),
  not the list page, so a stored row can be re-read later;
* ``reference_text`` — the rank and the listener count as they appear on the page.

Nothing is stored for an artist this library does not have, and nothing is stored
when the page cannot be fetched or parsed: a source outage is reported as an error
and writes no rows, because a fabricated chart entry is indistinguishable from a
scraped one once it is in the table.
"""

import logging
import re
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.enrichment.scrapers.base import BaseScraper, ScraperResult

logger = logging.getLogger(__name__)

#: One chart row: rank, the artist's own page, the artist name, monthly listeners.
_ROW_RE = re.compile(
    r"<tr><td>(\d+)</td>"
    r'<td class="text"><div><a href="(artist/[^"]+)">([^<]+)</a></div></td>'
    r"<td>([\d,]+)</td>"
)

#: Absolute URL prefix for the per-artist pages the chart links to.
_ARTIST_PAGE_PREFIX = "https://kworb.net/spotify/"

#: How many catalogue names to load for matching.  The library names ~18,300
#: artists; a smaller window would match only the alphabetically first slice of
#: the catalogue and under-report what the source really yields.
_CATALOGUE_LIMIT = 50000

_USER_AGENT = "Mozilla/5.0 (compatible; SpotifyAI/1.0; cultural reference scraper)"


@dataclass(frozen=True)
class ListenerChartEntry:
    """One row of the monthly-listener chart."""

    rank: int
    artist_name: str
    artist_url: str
    listeners: int


def parse_listener_chart(raw_html: str, limit: int) -> list[ListenerChartEntry]:
    """Parse the chart page into entries, in rank order.

    Args:
        raw_html: The page body.
        limit: Maximum number of rows to return.

    Returns:
        The first *limit* rows, or fewer when the page carries fewer.
    """
    entries: list[ListenerChartEntry] = []
    for rank, href, name, listeners in _ROW_RE.findall(raw_html):
        entries.append(
            ListenerChartEntry(
                rank=int(rank),
                artist_name=name.strip(),
                artist_url=_ARTIST_PAGE_PREFIX + href,
                listeners=int(listeners.replace(",", "")),
            )
        )
        if len(entries) >= limit:
            break
    return entries


class SpotifyListenersScraper(BaseScraper):
    """Store cultural references from Spotify's monthly-listener artist chart."""

    source_type = "spotify_listeners"

    def __init__(
        self,
        settings: Any = None,
        http_client: httpx.AsyncClient | None = None,
        chart_url: str | None = None,
    ) -> None:
        super().__init__(settings=settings, http_client=http_client)
        self.source_type = "spotify_listeners"
        self.chart_url = chart_url or self.settings.scraper_spotify_listeners_url

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def run(
        self,
        session: AsyncSession,
        limit: int = 100,
    ) -> ScraperResult:
        """Fetch the chart and store a reference for every artist we have.

        Args:
            session: Active async SQLAlchemy session.
            limit: Maximum number of chart rows to read, and of references to
                store — the two are the same number: the chart is walked in rank
                order and the pass stops once *limit* rows have been stored.

        Returns:
            A ``ScraperResult``: ``artists_checked`` counts chart rows read,
            ``references_found`` the rows naming a catalogue artist, and
            ``references_stored`` the rows that were new.  A second pass over a
            chart that has not moved stores nothing, because a reference is
            deduplicated on (artist, source, artist page).
        """
        result = ScraperResult()

        try:
            entries = await self._fetch_chart(limit)
        except Exception as exc:  # noqa: BLE001 — an outage is a measurement, not a crash
            logger.warning(
                "Spotify listeners chart unavailable at %s (%s) — nothing stored.",
                self.chart_url,
                exc,
            )
            result.errors += 1
            return result

        if not entries:
            logger.warning(
                "Spotify listeners chart at %s carried no parseable rows — "
                "nothing stored.",
                self.chart_url,
            )
            result.errors += 1
            return result

        try:
            catalogue = await self._catalogue(session)
        except Exception:  # noqa: BLE001 — an unreadable catalogue is an outage
            logger.exception("Could not read the catalogue's artist names.")
            result.errors += 1
            return result

        if not catalogue:
            logger.warning(
                "No catalogue artist names to match against — nothing stored."
            )
            result.errors += 1
            return result

        seen: set[str] = set()
        for entry in entries:
            result.artists_checked += 1
            canonical = catalogue.get(entry.artist_name.casefold())
            if canonical is None or canonical.casefold() in seen:
                continue

            seen.add(canonical.casefold())
            result.references_found += 1

            reference_text = (
                f"Spotify monthly listeners rank #{entry.rank}: "
                f"{entry.listeners:,} monthly listeners"
            )
            try:
                stored = await self.store_reference(
                    session,
                    artist_name=canonical,
                    source_url=entry.artist_url,
                    reference_text=reference_text,
                )
            except Exception:  # noqa: BLE001 — one bad row must not end the pass
                logger.exception("Could not store listener reference for %s", canonical)
                result.errors += 1
                continue

            if stored:
                result.references_stored += 1
                result.details.append(
                    {
                        "artist_name": canonical,
                        "source_type": self.source_type,
                        "source_url": entry.artist_url,
                        "reference_text": reference_text,
                    }
                )
                if result.references_stored >= limit:
                    break

        await session.commit()
        return result

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    async def _fetch_chart(self, limit: int) -> list[ListenerChartEntry]:
        """Fetch and parse the chart page.  Raises when the source is unreachable."""
        client = await self._client()
        resp = await client.get(
            self.chart_url,
            headers={"User-Agent": _USER_AGENT},
            follow_redirects=True,
        )
        resp.raise_for_status()
        return parse_listener_chart(resp.text, limit)

    async def _catalogue(self, session: AsyncSession) -> dict[str, str]:
        """Return ``{casefolded name: catalogue name}`` for the whole library.

        The key is the page's spelling folded for comparison; the value stored is
        the library's own spelling, so a row's ``artist_name`` is always a name
        this catalogue really carries.
        """
        names = await self.get_artist_names(session, limit=_CATALOGUE_LIMIT)
        return {name.casefold(): name for name in names}
