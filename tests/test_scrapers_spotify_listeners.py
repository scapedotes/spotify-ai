"""Tests for the Spotify monthly-listener chart scraper (roadmap F-12).

The chart fixture is a recorded sample of the real page (kworb.net's rendering of
Spotify's monthly-listener ranking), so the parser is exercised against the shape
the source really publishes rather than a shape invented here.
"""

from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from spotify_ai.enrichment.scrapers.spotify_listeners import (
    SpotifyListenersScraper,
    parse_listener_chart,
)

#: Three real rows of the chart page, verbatim.
SAMPLE_CHART = """
<table>
<tr><th>#</th><th class="text">Artist</th><th>Listeners</th></tr>
<tr><td>1</td><td class="text"><div><a href="artist/0du5cEVh5yTK9QJze8zA0C_songs.html">Bruno Mars</a></div></td><td>131,952,016</td><td>-133,628</td><td>1</td></tr>
<tr><td>2</td><td class="text"><div><a href="artist/5pKCCKE2ajJHZ9KAiaK11H_songs.html">Rihanna</a></div></td><td>116,722,525</td><td>-129,438</td><td>2</td></tr>
<tr><td>3</td><td class="text"><div><a href="artist/1uNFoZAHBGtllmzznpCI3s_songs.html">Justin Bieber</a></div></td><td>114,947,238</td><td>-129,504</td><td>1</td></tr>
</table>
"""


class _Result:
    """The slice of ``sqlalchemy.Result`` the scrapers use."""

    def __init__(self, rows: list[tuple]) -> None:
        self._rows = rows

    def fetchall(self) -> list[tuple]:
        return self._rows

    def fetchone(self) -> tuple | None:
        return self._rows[0] if self._rows else None


class _Session:
    """A stand-in session recording every statement it was asked to run."""

    def __init__(
        self,
        catalogue: list[str],
        *,
        existing_ids: list[tuple] | None = None,
    ) -> None:
        self.catalogue = catalogue
        self.existing_ids = existing_ids or []
        self.statements: list[tuple[str, dict | None]] = []
        self.commits = 0

    async def execute(self, stmt: object, params: dict | None = None) -> _Result:
        sql = str(stmt)
        self.statements.append((sql, params))
        if "SELECT DISTINCT COALESCE(a.name" in sql:
            return _Result([(name,) for name in self.catalogue])
        if "SELECT id FROM cultural_references" in sql:
            return _Result(self.existing_ids)
        return _Result([])

    async def commit(self) -> None:
        self.commits += 1

    @property
    def inserts(self) -> list[dict | None]:
        return [
            params
            for sql, params in self.statements
            if "INSERT INTO cultural_references" in sql
        ]


def _stub_client(body: str, status_code: int = 200) -> AsyncMock:
    """An HTTP client whose single GET answers *body*."""
    response = MagicMock()
    response.status_code = status_code
    response.text = body
    response.raise_for_status = MagicMock()
    client = AsyncMock()
    client.get = AsyncMock(return_value=response)
    return client


def _scraper(
    client: AsyncMock, url: str = "https://chart.test/listeners"
) -> SpotifyListenersScraper:
    scraper = SpotifyListenersScraper(chart_url=url)
    scraper._client = AsyncMock(return_value=client)
    return scraper


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def test_parses_rows_in_rank_order() -> None:
    """Ranks, names, per-artist page URLs and listener counts come off the page."""
    entries = parse_listener_chart(SAMPLE_CHART, limit=10)

    assert [e.rank for e in entries] == [1, 2, 3]
    assert [e.artist_name for e in entries] == [
        "Bruno Mars",
        "Rihanna",
        "Justin Bieber",
    ]
    assert entries[0].artist_url == (
        "https://kworb.net/spotify/artist/0du5cEVh5yTK9QJze8zA0C_songs.html"
    )
    assert entries[0].listeners == 131952016
    assert entries[2].listeners == 114947238


def test_limit_caps_the_rows_read() -> None:
    """The limit is the window into the chart, applied in rank order."""
    entries = parse_listener_chart(SAMPLE_CHART, limit=2)

    assert [e.rank for e in entries] == [1, 2]


def test_header_row_is_not_an_entry() -> None:
    """The table header carries no row markup, so it yields nothing."""
    assert len(parse_listener_chart("<table><tr><th>#</th></tr></table>", 10)) == 0


# ---------------------------------------------------------------------------
# Storing
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stores_catalogue_artists_with_real_provenance() -> None:
    """Only artists the library holds are stored, each with its own page URL."""
    session = _Session(["Bruno Mars"])
    scraper = _scraper(_stub_client(SAMPLE_CHART))

    result = await scraper.run(session=session, limit=10)

    assert result.artists_checked == 3
    assert result.references_found == 1
    assert result.references_stored == 1
    assert result.errors == 0
    assert session.commits == 1

    assert len(session.inserts) == 1
    insert = session.inserts[0]
    assert insert is not None
    assert insert["artist_name"] == "Bruno Mars"
    assert insert["source_type"] == "spotify_listeners"
    assert insert["source_url"] == (
        "https://kworb.net/spotify/artist/0du5cEVh5yTK9QJze8zA0C_songs.html"
    )
    assert insert["reference_text"] == (
        "Spotify monthly listeners rank #1: 131,952,016 monthly listeners"
    )


@pytest.mark.asyncio
async def test_details_carry_the_stored_provenance() -> None:
    """A stored row is reported with the URL and text it was stored with."""
    session = _Session(["Rihanna"])
    scraper = _scraper(_stub_client(SAMPLE_CHART))

    result = await scraper.run(session=session, limit=10)

    assert result.details == [
        {
            "artist_name": "Rihanna",
            "source_type": "spotify_listeners",
            "source_url": (
                "https://kworb.net/spotify/artist/5pKCCKE2ajJHZ9KAiaK11H_songs.html"
            ),
            "reference_text": (
                "Spotify monthly listeners rank #2: 116,722,525 monthly listeners"
            ),
        }
    ]


@pytest.mark.asyncio
async def test_limit_bounds_what_one_pass_stores() -> None:
    """The pass stops at its limit instead of walking the whole chart."""
    session = _Session(["Bruno Mars", "Rihanna", "Justin Bieber"])
    scraper = _scraper(_stub_client(SAMPLE_CHART))

    result = await scraper.run(session=session, limit=1)

    assert result.references_stored == 1
    assert len(session.inserts) == 1


@pytest.mark.asyncio
async def test_existing_reference_is_not_stored_twice() -> None:
    """A row already in the table counts as found, never as stored again."""
    session = _Session(["Bruno Mars"], existing_ids=[(5,)])
    scraper = _scraper(_stub_client(SAMPLE_CHART))

    result = await scraper.run(session=session, limit=10)

    assert result.references_found == 1
    assert result.references_stored == 0
    assert session.inserts == []


# ---------------------------------------------------------------------------
# Outages — the pass reports them and writes nothing
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_unreachable_source_stores_nothing() -> None:
    """A dead source is an error count, never a fabricated row."""
    session = _Session(["Bruno Mars"])
    client = AsyncMock()
    client.get = AsyncMock(side_effect=httpx.ConnectError("no route to host"))
    scraper = _scraper(client)

    result = await scraper.run(session=session, limit=10)

    assert result.references_stored == 0
    assert result.errors == 1
    assert session.inserts == []
    assert session.commits == 0


@pytest.mark.asyncio
async def test_unparseable_page_stores_nothing() -> None:
    """A page with no rows is reported as an error, not treated as empty data."""
    session = _Session(["Bruno Mars"])
    scraper = _scraper(_stub_client("<html><body>no chart here</body></html>"))

    result = await scraper.run(session=session, limit=10)

    assert result.references_stored == 0
    assert result.errors == 1
    assert session.inserts == []


@pytest.mark.asyncio
async def test_empty_catalogue_stores_nothing() -> None:
    """With nothing to match against, the pass says so instead of guessing."""
    session = _Session([])
    scraper = _scraper(_stub_client(SAMPLE_CHART))

    result = await scraper.run(session=session, limit=10)

    assert result.references_stored == 0
    assert result.errors == 1
    assert session.inserts == []
