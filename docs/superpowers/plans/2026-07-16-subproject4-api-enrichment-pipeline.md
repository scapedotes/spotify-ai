# Sub-Project 4: API Enrichment Pipeline — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Build a background enrichment pipeline that fetches lyrics, runs sentiment analysis, and gathers cultural references for tracks — storing results back in the enriched schema columns.

**Architecture:** Async batch processing using existing httpx + SQLAlchemy async session. Lyrics via Genius API → Claude LLM sentiment. Cultural refs via NewsAPI/Discogs/podcast RSS. CLI command for manual trigger, daily cron for scheduled runs.

**Tech Stack:** Python 3.14, httpx (existing), SQLAlchemy async (existing), LLMClient (existing), Genius API, NewsAPI, Discogs API, asyncio

## Global Constraints

- All HTTP calls use httpx (already a dependency)
- API keys are configured via environment variables added to Settings
- Sentiment analysis uses existing Claude LLM proxy (not VADER — avoids adding nltk dependency)
- Batch size of 10 tracks per batch with 1s delay between batches to respect rate limits
- CLI entry: `spotify-ai enrich` command
- Sync session for CLI mode, async session for scheduler/API
- All new modules under `src/spotify_ai/enrichment/`
- Tests use `httpx.MockTransport` for HTTP mocking — no real API calls
- ruff format + ruff check + mypy must pass on all new code
- 100% test coverage on all enrichment modules (mocked HTTP)

---
## File Structure

```
src/spotify_ai/
├── config/
│   └── settings.py                          # MODIFY: add genius_api_key, newsapi_api_key, enrichment_batch_size, enrichment_batch_delay
├── enrichment/
│   ├── __init__.py                          # CREATE: EnrichmentPipeline re-export
│   ├── lyrics_service.py                    # CREATE: Genius API client + Claude sentiment
│   ├── cultural_service.py                  # CREATE: NewsAPI/Discogs enrichment
│   ├── pipeline.py                          # CREATE: EnrichmentPipeline orchestrator
│   └── cli.py                               # CREATE: `spotify-ai enrich` subcommand
├── cli/
│   └── main.py                              # MODIFY: register enrich subcommand
└── db/
    ├── queries.py                           # MODIFY: add get_tracks_needing_enrichment()
    └── models/__init__.py                   # (already complete — no changes needed)
migrations/
└── 003_enrichment_ensure_columns.sql        # CREATE: ensure enrichment columns exist
tests/
├── test_enrichment_lyrics.py                # CREATE: lyrics service tests (MockTransport)
├── test_enrichment_cultural.py              # CREATE: cultural service tests
├── test_enrichment_pipeline.py              # CREATE: pipeline orchestrator tests
└── test_enrichment_cli.py                   # CREATE: CLI subcommand tests
```

---

### Task 1: Add enrichment Settings fields

**Files:**
- Modify: `src/spotify_ai/config/settings.py`
- Tests: implicit — settings are tested through downstream usage

**Interfaces:**
- Produces: `Settings` gains `genius_api_key: str`, `newsapi_api_key: str`, `enrichment_batch_size: int`, `enrichment_batch_delay: float`

- [ ] **Step 1: Add environment fields to Settings**

```python
# Add after `bedrock_region: str = "us-east-1"` (~line 51)

    # ── Enrichment: External API Keys ──────────────────────────────────────────
    genius_api_key: str = ""
    newsapi_api_key: str = ""

    # ── Enrichment: Pipeline Settings ──────────────────────────────────────────
    enrichment_batch_size: int = 10
    enrichment_batch_delay: float = 1.0
```

- [ ] **Step 2: Verify the change**

Run: `uv run python -c "from spotify_ai.config.settings import Settings; s=Settings(); assert s.genius_api_key == ''; assert s.newsapi_api_key == ''; assert s.enrichment_batch_size == 10; assert s.enrichment_batch_delay == 1.0; print('OK')"`
Expected: prints `OK`

- [ ] **Step 3: Commit**

```bash
git add src/spotify_ai/config/settings.py
git commit -m "feat: add enrichment API key and pipeline settings to Settings"
```

---

### Task 2: Create get_tracks_needing_enrichment() query

**Files:**
- Modify: `src/spotify_ai/db/queries.py`
- Test: `tests/test_queries.py` (if exists) or inline verify via `ty`

**Interfaces:**
- Consumes: `text()` from sqlalchemy
- Produces: `get_tracks_needing_enrichment() -> TextClause` — returns tracks lacking lyrics sentiment, or with stale `last_external_sync`, or without cultural_relevance_tags

- [ ] **Step 1: Add the query function**

Add to `src/spotify_ai/db/queries.py` (after the last function):

```python

# ---------------------------------------------------------------------------
# Enrichment: tracks needing processing
# ---------------------------------------------------------------------------


def get_tracks_needing_enrichment(limit: int = 100, mode: str = "all") -> TextClause:
    """Return tracks that need enrichment processing.

    Parameters:
        limit: Max rows to return.
        mode: ``lyrics`` — only tracks without lyrical_sentiment_score
              ``cultural`` — only tracks without cultural_relevance_tags
              ``all`` — both conditions (default).

    Returns a query selecting ``tracks.id``, ``tracks.name``,
    ``artists.name AS artist_name``, ``tracks.lyrical_sentiment_score``,
    ``tracks.cultural_relevance_tags``, ``tracks.last_external_sync``.
    """
    lyrics_filter = "t.lyrical_sentiment_score IS NULL"
    cultural_filter = "t.cultural_relevance_tags IS NULL"

    if mode == "lyrics":
        where_clause = lyrics_filter
    elif mode == "cultural":
        where_clause = cultural_filter
    else:
        where_clause = f"({lyrics_filter} OR {cultural_filter})"

    return text(f"""
        SELECT
            t.id,
            t.name                                          AS track_name,
            COALESCE(a.name, '(unknown)')                   AS artist_name,
            t.lyrical_sentiment_score,
            t.cultural_relevance_tags,
            t.last_external_sync
        FROM tracks t
        LEFT JOIN artists a ON a.id = t.artist_id
        WHERE {where_clause}
           OR t.last_external_sync IS NULL
           OR t.last_external_sync < NOW() - INTERVAL '7 days'
        ORDER BY t.last_external_sync ASC NULLS FIRST
        LIMIT :limit
    """).bindparams(limit=limit)
```

- [ ] **Step 2: Verify it compiles**

Run: `uv run python -c "from spotify_ai.db.queries import get_tracks_needing_enrichment; q = get_tracks_needing_enrichment(limit=10, mode='all'); print(str(q))"`
Expected: prints the SQL with `:limit` parameter

- [ ] **Step 3: Commit**

```bash
git add src/spotify_ai/db/queries.py
git commit -m "feat: add get_tracks_needing_enrichment query"
```

---

### Task 3: Create lyrics sentiment service (Genius + Claude)

**Files:**
- Create: `src/spotify_ai/enrichment/__init__.py`
- Create: `src/spotify_ai/enrichment/lyrics_service.py`
- Test: `tests/test_enrichment_lyrics.py`

**Interfaces:**
- Consumes: `Settings.genius_api_key`, `LLMClient.invoke()`, `httpx.AsyncClient`
- Produces: `class LyricsService` with `async def enrich_track(track_id, track_name, artist_name) -> tuple[float | None, str | None]`
  - Returns `(sentiment_score, lyrics_text)` or `(None, None)` if no lyrics found

- [ ] **Step 1: Write the failing test**

Create `tests/test_enrichment_lyrics.py`:

```python
"""Tests for the lyrics enrichment service using httpx.MockTransport."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from spotify_ai.enrichment.lyrics_service import LyricsService


@pytest.fixture
def mock_genius_search() -> httpx.MockTransport:
    """Return a MockTransport that responds to Genius search API."""

    def handler(request: httpx.Request) -> httpx.Response:
        if "genius.com/api/search" in str(request.url) and "song" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "response": {
                        "hits": [
                            {
                                "result": {
                                    "id": 12345,
                                    "full_title": "Bohemian Rhapsody by Queen",
                                    "url": "https://genius.com/Queen-bohemian-rhapsody-lyrics",
                                    "title": "Bohemian Rhapsody",
                                    "primary_artist": {"name": "Queen"},
                                }
                            }
                        ]
                    }
                },
            )
        if "genius.com/api/songs" in str(request.url) and "/12345" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "response": {
                        "song": {
                            "lyrics_state": "complete",
                            "embed_content": '<a href="https://genius.com/Queen-bohemian-rhapsody-lyrics">lyrics</a>',
                            "url": "https://genius.com/Queen-bohemian-rhapsody-lyrics",
                        }
                    }
                },
            )
        if "genius.com/Queen-bohemian-rhapsody-lyrics" in str(request.url):
            return httpx.Response(
                200,
                text="""<html>
<body>
  <div data-lyrics-container="true" class="lyrics">
    Is this the real life?<br>
    Is this just fantasy?<br>
    Caught in a landslide<br>
    No escape from reality
  </div>
</body>
</html>""",
            )
        msg = f"Unexpected request: {request.url}"
        raise httpx.TimeoutException(msg)

    return httpx.MockTransport(handler)


@pytest.fixture
def mock_genius_search_no_results() -> httpx.MockTransport:
    """Return a MockTransport that finds no Genius results."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"response": {"hits": []}},
        )

    return httpx.MockTransport(handler)


@pytest.fixture
def mock_genius_rate_limited() -> httpx.MockTransport:
    """Return a MockTransport simulating Genius 429 rate limiting."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, text="Too Many Requests")

    return httpx.MockTransport(handler)


@pytest.fixture
def mock_llm_sentiment() -> MagicMock:
    """Return a MagicMock that simulates LLMClient.invoke returning a score."""
    mock = AsyncMock()
    mock.invoke = AsyncMock(return_value="-0.42")
    return mock


@pytest.fixture
def mock_llm_sentiment_no_score() -> MagicMock:
    """Return a MagicMock that simulates LLM returning unparseable sentiment."""
    mock = AsyncMock()
    mock.invoke = AsyncMock(return_value="")
    return mock


class TestLyricsService:
    """Verify LyricsService searches Genius, scrapes lyrics, and classifies sentiment."""

    async def test_enrich_track_found_and_sentiment(
        self,
        mock_genius_search: httpx.MockTransport,
        mock_llm_sentiment: MagicMock,
    ) -> None:
        """Full flow: search → scrape → classify."""
        async with httpx.AsyncClient(transport=mock_genius_search) as client:
            service = LyricsService(
                settings=MagicMock(genius_api_key="test_key"),
                http_client=client,
                llm=mock_llm_sentiment,
            )
            score, lyrics = await service.enrich_track(
                track_id=1, track_name="Bohemian Rhapsody", artist_name="Queen"
            )

        assert score == -0.42
        assert lyrics is not None
        assert "Is this the real life" in lyrics
        mock_llm_sentiment.invoke.assert_awaited_once()

    async def test_enrich_track_no_results(
        self,
        mock_genius_search_no_results: httpx.MockTransport,
        mock_llm_sentiment: MagicMock,
    ) -> None:
        """No genius results → return (None, None)."""
        async with httpx.AsyncClient(transport=mock_genius_search_no_results) as client:
            service = LyricsService(
                settings=MagicMock(genius_api_key="test_key"),
                http_client=client,
                llm=mock_llm_sentiment,
            )
            score, lyrics = await service.enrich_track(
                track_id=2, track_name="Unknown Track", artist_name="Unknown"
            )

        assert score is None
        assert lyrics is None
        mock_llm_sentiment.invoke.assert_not_called()

    async def test_enrich_track_genius_rate_limited(
        self,
        mock_genius_rate_limited: httpx.MockTransport,
        mock_llm_sentiment: MagicMock,
    ) -> None:
        """Genius 429 → return (None, None) gracefully."""
        async with httpx.AsyncClient(transport=mock_genius_rate_limited) as client:
            service = LyricsService(
                settings=MagicMock(genius_api_key="test_key"),
                http_client=client,
                llm=mock_llm_sentiment,
            )
            score, lyrics = await service.enrich_track(
                track_id=3, track_name="Any", artist_name="Any"
            )

        assert score is None
        assert lyrics is None

    async def test_enrich_track_sentiment_unparseable(
        self,
        mock_genius_search: httpx.MockTransport,
        mock_llm_sentiment_no_score: MagicMock,
    ) -> None:
        """LLM returns unparseable text → score is None, lyrics still returned."""
        async with httpx.AsyncClient(transport=mock_genius_search) as client:
            service = LyricsService(
                settings=MagicMock(genius_api_key="test_key"),
                http_client=client,
                llm=mock_llm_sentiment_no_score,
            )
            score, lyrics = await service.enrich_track(
                track_id=4, track_name="Bohemian Rhapsody", artist_name="Queen"
            )

        assert score is None
        assert lyrics is not None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_enrichment_lyrics.py -v --tb=short`
Expected: FAIL — `ModuleNotFoundError: No module named 'spotify_ai.enrichment'`

- [ ] **Step 3: Create the package and lyrics_service.py**

Create `src/spotify_ai/enrichment/__init__.py`:
```python
"""Background API enrichment pipeline."""
```

Create `src/spotify_ai/enrichment/lyrics_service.py`:

```python
"""Lyrics enrichment via Genius API with Claude LLM sentiment analysis.

Flow per track:
  1. Search Genius API for the track
  2. Scrape lyrics from the Genius lyrics page
  3. Classify sentiment via LLMClient.invoke()
  4. Return (sentiment_score, lyrics_text)
"""

from __future__ import annotations

import logging
import re
from typing import Any

import httpx

from spotify_ai.ai.client import LLMClient
from spotify_ai.config.settings import Settings

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_GENIUS_API_BASE = "https://api.genius.com"
_GENIUS_SEARCH_URL = f"{_GENIUS_API_BASE}/search"
_GENIUS_SONG_URL = f"{_GENIUS_API_BASE}/songs"
_GENIUS_WEB_BASE = "https://genius.com"

_SENTIMENT_SYSTEM_PROMPT = (
    "You are a lyric sentiment classifier. "
    "Analyze the following song lyrics and respond with ONLY a single float "
    "between -1.0 (very negative/angry/sad) and 1.0 (very positive/joyful/uplifting). "
    "Do not include any other text, explanation, or formatting."
)


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


class LyricsService:
    """Fetch lyrics via Genius and classify sentiment via LLM."""

    def __init__(
        self,
        settings: Settings | None = None,
        http_client: httpx.AsyncClient | None = None,
        llm: LLMClient | None = None,
    ) -> None:
        """Initialize the lyrics service.

        Args:
            settings: App settings (defaults to ``Settings()``).
            http_client: Optional shared httpx client.
            llm: Optional LLM client (defaults to ``LLMClient()``).
        """
        self.settings = settings or Settings()
        self._http_client = http_client
        self._llm = llm or LLMClient()

    # ── Internal: HTTP client ─────────────────────────────────────────────

    async def _client(self) -> httpx.AsyncClient:
        """Return a reusable ``httpx.AsyncClient``."""
        if self._http_client is None or self._http_client.is_closed:
            self._http_client = httpx.AsyncClient(timeout=httpx.Timeout(30.0))
        return self._http_client

    # ── Public API ────────────────────────────────────────────────────────

    async def enrich_track(
        self,
        track_id: int,
        track_name: str,
        artist_name: str,
    ) -> tuple[float | None, str | None]:
        """Search Genius for *track_name* by *artist_name* and classify sentiment.

        Returns:
            ``(sentiment_score, lyrics_text)`` or ``(None, None)`` if no
            lyrics were found.
        """
        song_id, lyrics_url = await self._search(track_name, artist_name)
        if song_id is None:
            logger.info("No Genius result for %s - %s", artist_name, track_name)
            return None, None

        lyrics = await self._scrape_lyrics(lyrics_url)
        if not lyrics:
            logger.info("Could not scrape lyrics for %s - %s", artist_name, track_name)
            return None, None

        score = await self._classify_sentiment(lyrics)
        return score, lyrics

    # ── Genius Search ────────────────────────────────────────────────────

    async def _search(self, track_name: str, artist_name: str) -> tuple[int | None, str | None]:
        """Search Genius for the track and return ``(song_id, lyrics_page_url)``."""
        client = await self._client()
        headers = {"Authorization": f"Bearer {self.settings.genius_api_key}"}

        try:
            resp = await client.get(
                _GENIUS_SEARCH_URL,
                params={"q": f"{track_name} {artist_name}"},
                headers=headers,
            )
            resp.raise_for_status()
        except httpx.HTTPError:
            logger.exception("Genius search failed for %s - %s", artist_name, track_name)
            return None, None

        data: dict[str, Any] = resp.json()
        hits = data.get("response", {}).get("hits", [])
        if not hits:
            return None, None

        result = hits[0].get("result", {})
        song_id: int | None = result.get("id")
        url: str | None = result.get("url")
        return song_id, url

    # ── Scraping ──────────────────────────────────────────────────────────

    async def _scrape_lyrics(self, url: str) -> str | None:
        """Fetch the Genius lyrics page and extract lyrics text."""
        if not url:
            return None

        client = await self._client()
        try:
            resp = await client.get(url, follow_redirects=True)
            resp.raise_for_status()
        except httpx.HTTPError:
            logger.exception("Failed to scrape lyrics page: %s", url)
            return None

        lyrics = _extract_lyrics_from_html(resp.text)
        return lyrics.strip() if lyrics else None

    # ── Sentiment Classification ─────────────────────────────────────────

    async def _classify_sentiment(self, lyrics: str) -> float | None:
        """Send lyrics to Claude and parse the returned sentiment score."""
        truncated = lyrics[:4000]  # keep prompt short

        try:
            text = await self._llm.invoke(
                system_prompt=_SENTIMENT_SYSTEM_PROMPT,
                messages=[
                    {"role": "user", "content": f"Lyrics:\n{truncated}"},
                ],
                max_tokens=64,
                temperature=0.0,
            )
        except Exception:
            logger.exception("LLM sentiment classification failed")
            return None

        return _parse_float(text)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_LYRICS_CONTAINER_RE = re.compile(
    r'<div[^>]*data-lyrics-container[^>]*true[^>]*>(.*?)</div>',
    re.DOTALL | re.IGNORECASE,
)

_BR_TAG_RE = re.compile(r"<br\s*/?>", re.DOTALL | re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _extract_lyrics_from_html(html: str) -> str:
    """Extract lyrics text from a Genius lyrics page HTML dump."""
    containers = _LYRICS_CONTAINER_RE.findall(html)
    if not containers:
        return ""

    parts: list[str] = []
    for container in containers:
        text = _BR_TAG_RE.sub("\n", container)
        text = _HTML_TAG_RE.sub("", text)
        text = text.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
        text = text.replace("&quot;", '"').replace("&#x27;", "'")
        parts.append(text.strip())

    return "\n\n".join(parts)


def _parse_float(text: str) -> float | None:
    """Extract the first float from *text*, or return None."""
    text = text.strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        # Try to find a float pattern in the text
        match = re.search(r"-?\d+\.?\d*", text)
        if match:
            try:
                val = float(match.group())
                if -1.0 <= val <= 1.0:
                    return val
            except ValueError:
                pass
        return None
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_enrichment_lyrics.py -v --tb=short`
Expected: All 4 tests PASS

- [ ] **Step 5: Commit**

```bash
git add src/spotify_ai/enrichment/__init__.py src/spotify_ai/enrichment/lyrics_service.py tests/test_enrichment_lyrics.py
git commit -m "feat: add lyrics enrichment service (Genius + Claude sentiment)"
```

---

### Task 4: Create cultural enrichment service (NewsAPI + Discogs)

**Files:**
- Create: `src/spotify_ai/enrichment/cultural_service.py`
- Test: `tests/test_enrichment_cultural.py`

**Interfaces:**
- Consumes: `Settings.newsapi_api_key`, `httpx.AsyncClient`
- Produces: `class CulturalService` with `async def enrich_artist(artist_name: str) -> list[str]`
  - Returns list of tag strings like `["news_highlight", "discogs_featured"]` or empty list

- [ ] **Step 1: Write the failing test**

Create `tests/test_enrichment_cultural.py`:

```python
"""Tests for the cultural enrichment service."""

from __future__ import annotations

from unittest.mock import MagicMock

import httpx
import pytest

from spotify_ai.enrichment.cultural_service import CulturalService


@pytest.fixture
def mock_newsapi_hits() -> httpx.MockTransport:
    """Mock transport: NewsAPI returns articles for Queen."""

    def handler(request: httpx.Request) -> httpx.Response:
        if "newsapi.org/v2/everything" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "totalResults": 2,
                    "articles": [
                        {
                            "title": "Queen musical We Will Rock You returns",
                            "source": {"name": "BBC News"},
                            "url": "https://bbc.com/entertainment/queen",
                        },
                        {
                            "title": "Queen biopic wins award",
                            "source": {"name": "Variety"},
                            "url": "https://variety.com/queen",
                        },
                    ],
                },
            )
        msg = f"Unexpected request: {request.url}"
        raise httpx.TimeoutException(msg)

    return httpx.MockTransport(handler)


@pytest.fixture
def mock_newsapi_no_results() -> httpx.MockTransport:
    """Mock transport: NewsAPI returns zero articles."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"status": "ok", "totalResults": 0, "articles": []},
        )

    return httpx.MockTransport(handler)


@pytest.fixture
def mock_newsapi_error() -> httpx.MockTransport:
    """Mock transport: NewsAPI returns error status."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"status": "error", "code": "apiKeyInvalid", "message": "Invalid API key"},
        )

    return httpx.MockTransport(handler)


class TestCulturalService:
    """Verify CulturalService queries NewsAPI and returns tags."""

    async def test_enrich_artist_with_results(self, mock_newsapi_hits: httpx.MockTransport) -> None:
        """Artist with news articles → returns tag list."""
        async with httpx.AsyncClient(transport=mock_newsapi_hits) as client:
            service = CulturalService(
                settings=MagicMock(newsapi_api_key="test_key"),
                http_client=client,
            )
            tags = await service.enrich_artist("Queen")

        assert isinstance(tags, list)
        assert any("news" in t.lower() for t in tags)

    async def test_enrich_artist_no_results(self, mock_newsapi_no_results: httpx.MockTransport) -> None:
        """Artist with no news → returns empty list."""
        async with httpx.AsyncClient(transport=mock_newsapi_no_results) as client:
            service = CulturalService(
                settings=MagicMock(newsapi_api_key="test_key"),
                http_client=client,
            )
            tags = await service.enrich_artist("Vaporwave Unknown 3000")

        assert tags == []

    async def test_enrich_artist_api_error(self, mock_newsapi_error: httpx.MockTransport) -> None:
        """NewsAPI returns error → returns empty list gracefully."""
        async with httpx.AsyncClient(transport=mock_newsapi_error) as client:
            service = CulturalService(
                settings=MagicMock(newsapi_api_key="test_key"),
                http_client=client,
            )
            tags = await service.enrich_artist("Queen")

        assert tags == []

    async def test_enrich_artist_http_error(self) -> None:
        """HTTP 500 → returns empty list gracefully."""

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, text="Internal Server Error")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            service = CulturalService(
                settings=MagicMock(newsapi_api_key="test_key"),
                http_client=client,
            )
            tags = await service.enrich_artist("Queen")

        assert tags == []
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_enrichment_cultural.py -v --tb=short`
Expected: FAIL — `ModuleNotFoundError: No module named 'spotify_ai.enrichment.cultural_service'`

- [ ] **Step 3: Create cultural_service.py**

```python
"""Cultural enrichment via NewsAPI, Discogs, and podcast RSS.

Fetches external cultural references for artists and returns tag strings
like ``["news_highlight", "discogs_masterpiece"]`` that can be stored in
``tracks.cultural_relevance_tags``.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from spotify_ai.config.settings import Settings

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_NEWSAPI_BASE = "https://newsapi.org/v2"
_NEWSAPI_EVERYTHING = f"{_NEWSAPI_BASE}/everything"

_DISCOGS_SEARCH_URL = "https://api.discogs.com/database/search"

# Tag prefixes
_TAG_NEWS = "news_highlight"
_TAG_DISCOGS = "discogs_featured"


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


class CulturalService:
    """Query external APIs for cultural references about an artist."""

    def __init__(
        self,
        settings: Settings | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        """Initialize.

        Args:
            settings: App settings (defaults to ``Settings()``).
            http_client: Optional shared httpx client.
        """
        self.settings = settings or Settings()
        self._http_client = http_client

    async def _client(self) -> httpx.AsyncClient:
        """Return a reusable client."""
        if self._http_client is None or self._http_client.is_closed:
            self._http_client = httpx.AsyncClient(timeout=httpx.Timeout(30.0))
        return self._http_client

    # ── Public API ────────────────────────────────────────────────────────

    async def enrich_artist(self, artist_name: str) -> list[str]:
        """Query external sources for cultural refs and return tag strings.

        Args:
            artist_name: The artist name to look up.

        Returns:
            A list of tag strings (e.g. ``["news_highlight"]``). Empty if
            nothing was found.
        """
        tags: list[str] = []

        news_tags = await self._query_newsapi(artist_name)
        tags.extend(news_tags)

        discogs_tags = await self._query_discogs(artist_name)
        tags.extend(discogs_tags)

        return tags

    # ── NewsAPI ───────────────────────────────────────────────────────────

    async def _query_newsapi(self, artist_name: str) -> list[str]:
        """Search NewsAPI for recent articles referencing the artist."""
        if not self.settings.newsapi_api_key:
            return []

        client = await self._client()
        try:
            resp = await client.get(
                _NEWSAPI_EVERYTHING,
                params={
                    "q": artist_name,
                    "language": "en",
                    "pageSize": 3,
                    "sortBy": "relevancy",
                },
                headers={"X-Api-Key": self.settings.newsapi_api_key},
            )
            resp.raise_for_status()
        except httpx.HTTPError:
            logger.exception("NewsAPI query failed for %s", artist_name)
            return []

        data: dict[str, Any] = resp.json()
        if data.get("status") != "ok":
            logger.warning("NewsAPI error for %s: %s", artist_name, data.get("message", "unknown"))
            return []

        articles = data.get("articles", [])
        if articles:
            return [_TAG_NEWS]
        return []

    # ── Discogs ───────────────────────────────────────────────────────────

    async def _query_discogs(self, artist_name: str) -> list[str]:
        """Search Discogs for the artist to gauge cultural prominence."""
        client = await self._client()
        try:
            resp = await client.get(
                _DISCOGS_SEARCH_URL,
                params={"q": artist_name, "type": "artist", "per_page": 3},
                headers={
                    "User-Agent": "SpotifyAI/1.0",
                },
            )
            resp.raise_for_status()
        except httpx.HTTPError:
            logger.exception("Discogs query failed for %s", artist_name)
            return []

        data: dict[str, Any] = resp.json()
        results = data.get("results", [])
        if results:
            return [_TAG_DISCOGS]
        return []
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_enrichment_cultural.py -v --tb=short`
Expected: All 4 tests PASS

- [ ] **Step 5: Commit**

```bash
git add src/spotify_ai/enrichment/cultural_service.py tests/test_enrichment_cultural.py
git commit -m "feat: add cultural enrichment service (NewsAPI + Discogs)"
```

---

### Task 5: Create EnrichmentPipeline orchestrator

**Files:**
- Create: `src/spotify_ai/enrichment/pipeline.py`
- Test: `tests/test_enrichment_pipeline.py`

**Interfaces:**
- Consumes: `LyricsService`, `CulturalService`, `AsyncSession` (or sync session for CLI), `get_tracks_needing_enrichment()` query, `Settings`
- Produces: `class EnrichmentPipeline` with:
  - `async def run_all(mode: str = "all", limit: int = 100) -> EnrichmentResult`
  - `EnrichmentResult` dataclass with `tracks_processed: int`, `lyrics_enriched: int`, `cultural_enriched: int`, `errors: int`

- [ ] **Step 1: Write the failing test**

Create `tests/test_enrichment_pipeline.py`:

```python
"""Tests for the EnrichmentPipeline orchestrator."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from sqlalchemy import TextClause, text

from spotify_ai.enrichment.pipeline import EnrichmentPipeline, EnrichmentResult


class TestEnrichmentPipeline:
    """Verify orchestrator processes tracks through enrichment services."""

    @pytest.fixture
    def mock_session(self) -> MagicMock:
        """Return a mock async SQLAlchemy session."""
        session = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=None)
        return session

    @pytest.fixture
    def mock_lyrics_service(self) -> MagicMock:
        """Mock LyricsService that always returns a score."""
        svc = MagicMock()
        svc.enrich_track = AsyncMock(return_value=(0.5, "some lyrics"))
        return svc

    @pytest.fixture
    def mock_cultural_service(self) -> MagicMock:
        """Mock CulturalService that always returns tags."""
        svc = MagicMock()
        svc.enrich_artist = AsyncMock(return_value=["news_highlight"])
        return svc

    async def test_run_all_no_tracks(self, mock_session: MagicMock) -> None:
        """No tracks needing enrichment → zero counts."""
        result_mock = MagicMock()
        result_mock.fetchall.return_value = []
        mock_session.execute = AsyncMock(return_value=result_mock)

        pipeline = EnrichmentPipeline(
            lyrics_service=MagicMock(),
            cultural_service=MagicMock(),
        )
        result = await pipeline.run_all(
            session=mock_session,
            mode="all",
            limit=100,
        )

        assert isinstance(result, EnrichmentResult)
        assert result.tracks_processed == 0
        assert result.lyrics_enriched == 0
        assert result.cultural_enriched == 0
        assert result.errors == 0

    async def test_run_all_with_tracks(
        self,
        mock_session: MagicMock,
        mock_lyrics_service: MagicMock,
        mock_cultural_service: MagicMock,
    ) -> None:
        """Tracks found → both services called, DB updated."""
        # Fetchall returns two tracks
        result_mock = MagicMock()
        result_mock.fetchall.return_value = [
            {"id": 1, "track_name": "Song A", "artist_name": "Artist A",
             "lyrical_sentiment_score": None, "cultural_relevance_tags": None,
             "last_external_sync": None},
            {"id": 2, "track_name": "Song B", "artist_name": "Artist B",
             "lyrical_sentiment_score": None, "cultural_relevance_tags": None,
             "last_external_sync": None},
        ]
        mock_session.execute = AsyncMock(return_value=result_mock)
        mock_session.commit = AsyncMock()

        pipeline = EnrichmentPipeline(
            lyrics_service=mock_lyrics_service,
            cultural_service=mock_cultural_service,
        )
        result = await pipeline.run_all(
            session=mock_session,
            mode="all",
            limit=100,
        )

        assert result.tracks_processed == 2
        assert result.lyrics_enriched == 2
        assert result.cultural_enriched == 2
        assert result.errors == 0
        assert mock_session.execute.call_count >= 3  # SELECT + 2 UPDATEs
        mock_session.commit.assert_awaited()

    async def test_run_all_with_errors(
        self,
        mock_session: MagicMock,
        mock_cultural_service: MagicMock,
    ) -> None:
        """Service error for one track, success for another → partial result."""
        lyrics_with_error = MagicMock()
        lyrics_with_error.enrich_track = AsyncMock()
        lyrics_with_error.enrich_track.side_effect = [
            (0.5, "lyrics"),  # track 1 succeeds
            Exception("API error"),  # track 2 fails
        ]

        result_mock = MagicMock()
        result_mock.fetchall.return_value = [
            {"id": 1, "track_name": "Song A", "artist_name": "Artist A",
             "lyrical_sentiment_score": None, "cultural_relevance_tags": None,
             "last_external_sync": None},
            {"id": 2, "track_name": "Song B", "artist_name": "Artist B",
             "lyrical_sentiment_score": None, "cultural_relevance_tags": None,
             "last_external_sync": None},
        ]
        mock_session.execute = AsyncMock(return_value=result_mock)
        mock_session.commit = AsyncMock()

        pipeline = EnrichmentPipeline(
            lyrics_service=lyrics_with_error,
            cultural_service=mock_cultural_service,
        )
        result = await pipeline.run_all(
            session=mock_session,
            mode="all",
            limit=100,
        )

        assert result.tracks_processed == 2
        assert result.lyrics_enriched == 1
        assert result.cultural_enriched == 2
        assert result.errors == 1  # one error from track 2 lyrics
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_enrichment_pipeline.py -v --tb=short`
Expected: FAIL — `ModuleNotFoundError: No module named 'spotify_ai.enrichment.pipeline'`

- [ ] **Step 3: Create pipeline.py**

```python
"""EnrichmentPipeline orchestrator — coordinates lyrics + cultural enrichment.

Usage::

    pipeline = EnrichmentPipeline()
    result = await pipeline.run_all(session=async_session, mode="all", limit=100)
    print(f"Processed {result.tracks_processed} tracks")
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.config.settings import Settings
from spotify_ai.enrichment.cultural_service import CulturalService
from spotify_ai.enrichment.lyrics_service import LyricsService
from spotify_ai.db.queries import get_tracks_needing_enrichment

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Result type
# ---------------------------------------------------------------------------


@dataclass
class EnrichmentResult:
    """Summary of an enrichment pipeline run."""

    tracks_processed: int = 0
    lyrics_enriched: int = 0
    cultural_enriched: int = 0
    errors: int = 0
    details: list[dict[str, Any]] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------


class EnrichmentPipeline:
    """Orchestrate lyrics and cultural enrichment across tracks.

    Processes tracks in configurable batches with a delay between batches
    to respect external API rate limits.
    """

    def __init__(
        self,
        settings: Settings | None = None,
        lyrics_service: LyricsService | None = None,
        cultural_service: CulturalService | None = None,
    ) -> None:
        """Initialize the pipeline.

        Args:
            settings: App settings.
            lyrics_service: Lyrics enrichment service.
            cultural_service: Cultural enrichment service.
        """
        self.settings = settings or Settings()
        self.lyrics_service = lyrics_service or LyricsService(settings=self.settings)
        self.cultural_service = cultural_service or CulturalService(settings=self.settings)
        self._batch_size = self.settings.enrichment_batch_size
        self._batch_delay = self.settings.enrichment_batch_delay

    async def run_all(
        self,
        session: AsyncSession,
        mode: str = "all",
        limit: int = 100,
    ) -> EnrichmentResult:
        """Run the enrichment pipeline for tracks needing it.

        Args:
            session: An async SQLAlchemy session (already acquired).
            mode: ``"all"`` | ``"lyrics"`` | ``"cultural"``
            limit: Max tracks to process.

        Returns:
            An ``EnrichmentResult`` with counts.
        """
        result = EnrichmentResult()

        # 1. Fetch tracks needing enrichment
        tracks = await self._fetch_pending_tracks(session, mode=mode, limit=limit)
        if not tracks:
            logger.info("No tracks need enrichment")
            return result

        logger.info("Found %d tracks needing enrichment", len(tracks))

        # 2. Process in batches
        for batch_start in range(0, len(tracks), self._batch_size):
            batch = tracks[batch_start : batch_start + self._batch_size]
            await self._process_batch(session, batch, mode, result)

            # Rate-limit delay between batches
            if batch_start + self._batch_size < len(tracks):
                await asyncio.sleep(self._batch_delay)

        return result

    # ── Internal ──────────────────────────────────────────────────────────

    async def _fetch_pending_tracks(
        self,
        session: AsyncSession,
        mode: str = "all",
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Query for tracks that need enrichment."""
        query = get_tracks_needing_enrichment(limit=limit, mode=mode)
        result = await session.execute(query)
        rows = result.fetchall()
        return [row._asdict() for row in rows]

    async def _process_batch(
        self,
        session: AsyncSession,
        batch: list[dict[str, Any]],
        mode: str,
        result: EnrichmentResult,
    ) -> None:
        """Process a batch of tracks through enrichment services."""
        for track in batch:
            track_id = track["id"]
            track_name = track["track_name"]
            artist_name = track["artist_name"]

            try:
                await self._process_track(
                    session, track_id, track_name, artist_name, mode, result,
                )
            except Exception:
                logger.exception("Error enriching track %d", track_id)
                result.errors += 1

    async def _process_track(
        self,
        session: AsyncSession,
        track_id: int,
        track_name: str,
        artist_name: str,
        mode: str,
        result: EnrichmentResult,
    ) -> None:
        """Enrich a single track via lyrics and/or cultural services."""
        updates: list[str] = []
        params: dict[str, Any] = {"track_id": track_id}

        # ── Lyrics ──────────────────────────────────────────────────────
        do_lyrics = mode in ("all", "lyrics")
        if do_lyrics:
            score, lyrics = await self.lyrics_service.enrich_track(
                track_id, track_name, artist_name,
            )
            if score is not None:
                updates.append("lyrical_sentiment_score = :score")
                params["score"] = score
                result.lyrics_enriched += 1

        # ── Cultural ────────────────────────────────────────────────────
        do_cultural = mode in ("all", "cultural")
        if do_cultural:
            tags = await self.cultural_service.enrich_artist(artist_name)
            if tags:
                updates.append("cultural_relevance_tags = :tags")
                params["tags"] = tags
                result.cultural_enriched += 1

        # ── Sync timestamp ──────────────────────────────────────────────
        if updates:
            updates.append("last_external_sync = :now")
            params["now"] = datetime.now(timezone.utc)

            sql = f"""
                UPDATE tracks
                SET {', '.join(updates)}
                WHERE id = :track_id
            """
            await session.execute(text(sql), params)
            result.tracks_processed += 1
            result.details.append({
                "track_id": track_id,
                "track_name": track_name,
                "artist_name": artist_name,
                "updates": [u.split("=")[0].strip() for u in updates if "=" in u],
            })

        await session.commit()
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_enrichment_pipeline.py -v --tb=short`
Expected: All 3 tests PASS

- [ ] **Step 5: Commit**

```bash
git add src/spotify_ai/enrichment/pipeline.py tests/test_enrichment_pipeline.py
git commit -m "feat: add EnrichmentPipeline orchestrator with batch processing"
```

---

### Task 6: Create CLI enrich command

**Files:**
- Create: `src/spotify_ai/enrichment/cli.py`
- Modify: `src/spotify_ai/cli/main.py`
- Test: `tests/test_enrichment_cli.py`

**Interfaces:**
- Consumes: `EnrichmentPipeline`, `async_session_factory`
- Produces: CLI subcommand `spotify-ai enrich` with flags `--mode`, `--limit`, `--dry-run`

- [ ] **Step 1: Write the failing test**

Create `tests/test_enrichment_cli.py`:

```python
"""Tests for the enrich CLI subcommand."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from spotify_ai.enrichment.cli import handle_enrich, build_enrich_parser


class TestEnrichCLI:
    """Verify CLI subcommand handles arg parsing and delegate to pipeline."""

    def test_build_enrich_parser(self) -> None:
        """Parser has expected arguments."""
        parser = build_enrich_parser()
        args = parser.parse_args(["--mode", "lyrics", "--limit", "20"])
        assert args.mode == "lyrics"
        assert args.limit == 20
        assert args.dry_run is False

    def test_build_enrich_parser_defaults(self) -> None:
        """Parser uses defaults when no flags provided."""
        parser = build_enrich_parser()
        args = parser.parse_args([])
        assert args.mode == "all"
        assert args.limit == 100
        assert args.dry_run is False

    def test_build_enrich_parser_dry_run(self) -> None:
        """Parser accepts --dry-run flag."""
        parser = build_enrich_parser()
        args = parser.parse_args(["--dry-run"])
        assert args.dry_run is True

    @patch("spotify_ai.enrichment.cli.EnrichmentPipeline")
    async def test_handle_enrich_delegates(self, MockPipeline: MagicMock) -> None:
        """handle_enrich creates pipeline and calls run_all."""
        mock_pipeline = MagicMock()
        mock_pipeline.run_all = AsyncMock(return_value=MagicMock(
            tracks_processed=5,
            lyrics_enriched=3,
            cultural_enriched=4,
            errors=0,
        ))
        MockPipeline.return_value = mock_pipeline

        parser = build_enrich_parser()
        args = parser.parse_args(["--mode", "all", "--limit", "10"])

        # handle_enrich is sync; we need to run it in our event loop
        with patch("spotify_ai.enrichment.cli.async_session_factory") as mock_sf:
            mock_session = AsyncMock()
            mock_session.__aenter__ = AsyncMock(return_value=mock_session)
            mock_session.__aexit__ = AsyncMock(return_value=None)
            mock_sf.return_value = mock_session

            handle_enrich(args)

        mock_pipeline.run_all.assert_awaited_once_with(
            session=mock_session,
            mode="all",
            limit=10,
        )
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_enrichment_cli.py -v --tb=short`
Expected: FAIL — `ModuleNotFoundError: No module named 'spotify_ai.enrichment.cli'`

- [ ] **Step 3: Create cli.py and update main.py**

Create `src/spotify_ai/enrichment/cli.py`:

```python
"""CLI subcommand for the enrichment pipeline.

Usage::

    spotify-ai enrich --mode all --limit 100
    spotify-ai enrich --mode lyrics --limit 10
    spotify-ai enrich --dry-run --mode cultural --limit 50
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import time
from typing import Any

from spotify_ai.db.session import async_session_factory
from spotify_ai.enrichment.pipeline import EnrichmentPipeline, EnrichmentResult

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


def build_enrich_parser() -> argparse.ArgumentParser:
    """Build the ``enrich`` subcommand parser."""
    parser = argparse.ArgumentParser(
        prog="spotify-ai enrich",
        description="Run the API enrichment pipeline",
    )
    parser.add_argument(
        "--mode",
        choices=["all", "lyrics", "cultural"],
        default="all",
        help="Which enrichment to run (default: all)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=100,
        help="Max tracks to process (default: 100)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print pending tracks without processing",
    )
    return parser


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------


def handle_enrich(args: argparse.Namespace) -> None:
    """Run the enrichment pipeline synchronously in an event loop."""
    asyncio.run(_handle_enrich_async(args))


async def _handle_enrich_async(args: argparse.Namespace) -> None:
    """Async implementation of handle_enrich."""
    pipeline = EnrichmentPipeline()

    async with async_session_factory() as session:
        if args.dry_run:
            await _show_pending(session, args.mode, args.limit)
            return

        t0 = time.time()
        result = await pipeline.run_all(
            session=session,
            mode=args.mode,
            limit=args.limit,
        )
        elapsed = time.time() - t0

        _print_result(result, elapsed)


async def _show_pending(session: Any, mode: str, limit: int) -> None:
    """Print pending tracks without enriching them."""
    from spotify_ai.db.queries import get_tracks_needing_enrichment

    query = get_tracks_needing_enrichment(limit=limit, mode=mode)
    rows_result = await session.execute(query)
    rows = rows_result.fetchall()

    if not rows:
        print("No tracks need enrichment.")
        return

    print(f"Tracks needing enrichment ({mode} mode, limit={limit}):")
    print(f"  {'ID':>5}  {'Track':<40}  {'Artist':<30}  {'Needs Lyrics':<15}  {'Needs Cultural':<15}")
    print(f"  {'-'*5}  {'-'*40}  {'-'*30}  {'-'*15}  {'-'*15}")
    for row in rows:
        r = row._asdict()
        needs_lyrics = "yes" if r["lyrical_sentiment_score"] is None else ""
        needs_cultural = "yes" if r["cultural_relevance_tags"] is None else ""
        print(f"  {r['id']:>5}  {r['track_name']:<40}  {r['artist_name']:<30}  {needs_lyrics:<15}  {needs_cultural:<15}")
    print(f"\nTotal: {len(rows)} tracks")


def _print_result(result: EnrichmentResult, elapsed: float) -> None:
    """Print a summary of the enrichment run."""
    print(f"\nEnrichment complete ({elapsed:.1f}s)")
    print(f"  Tracks processed:     {result.tracks_processed}")
    print(f"  Lyrics enriched:      {result.lyrics_enriched}")
    print(f"  Cultural enriched:    {result.cultural_enriched}")
    print(f"  Errors:               {result.errors}")

    if result.details:
        print("\n  Details:")
        for d in result.details:
            updates = ", ".join(d.get("updates", []))
            print(f"    {d['track_name']} by {d['artist_name']}: {updates}")
```

Now modify `src/spotify_ai/cli/main.py`:

**Add import at top** (after the existing docstring, before `import argparse`):
```python
# ── Enrichment (lazy imports handled inside handler) ───────────────────────
```

**Add the enrich subcommand parser** in `build_parser()`, after the recommend block (~line 90):
```python
    # -- enrich --
    e = sub.add_parser("enrich", help="Run API enrichment pipeline")
    _add_enrich_args(e)
```

**Add import for `_add_enrich_args`** — actually, let's keep it simpler. We'll import the enrich parser builder at the top of main.py and use it.

**Better approach:** Add the enrich command registration inline in `build_parser()`:

After the `recommend` block (~line 90), add:
```python
    # -- enrich --
    sub.add_parser("enrich", parents=[build_enrich_parser()], add_help=False, help="API enrichment pipeline")
```

**Add import at top of main.py:**
```python
from spotify_ai.enrichment.cli import build_enrich_parser, handle_enrich
```

**Add dispatch in main()** (~line 225, before `else`):
```python
    elif args.command == "enrich":
        handle_enrich(args)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_enrichment_cli.py -v --tb=short`
Expected: All 3 tests PASS

Also run the full test suite to catch any regressions:
Run: `uv run pytest -v --tb=short`
Expected: All tests pass (existing + new)

- [ ] **Step 5: Commit**

```bash
git add src/spotify_ai/enrichment/cli.py src/spotify_ai/cli/main.py tests/test_enrichment_cli.py
git commit -m "feat: add enrich CLI subcommand with --mode, --limit, --dry-run"
```

---

### Task 7: Write migration SQL and update __init__.py exports

**Files:**
- Create: `migrations/003_enrichment_ensure_columns.sql`
- Modify: `src/spotify_ai/enrichment/__init__.py` (add pipeline re-export)

- [ ] **Step 1: Write the migration SQL**

```sql
-- 003: Ensure enrichment columns exist on tracks
-- Created: 2026-07-16

-- lyrical_sentiment_score: NLP-derived lyrical sentiment (-1.0 to 1.0)
ALTER TABLE tracks
    ADD COLUMN IF NOT EXISTS lyrical_sentiment_score DOUBLE PRECISION;

-- cultural_relevance_tags: Dynamic JSONB array of enrichment tags
ALTER TABLE tracks
    ADD COLUMN IF NOT EXISTS cultural_relevance_tags JSONB;

-- album_completion_rate: tracks played >30s / total album tracks
ALTER TABLE tracks
    ADD COLUMN IF NOT EXISTS album_completion_rate DOUBLE PRECISION;

-- historical_skip_ratio: fwdbtn / total plays
ALTER TABLE tracks
    ADD COLUMN IF NOT EXISTS historical_skip_ratio DOUBLE PRECISION;

-- last_external_sync: timestamp of last external sync
ALTER TABLE tracks
    ADD COLUMN IF NOT EXISTS last_external_sync TIMESTAMPTZ;

-- Sync-freshness index for pipeline query
CREATE INDEX IF NOT EXISTS idx_tracks_last_external_sync
    ON tracks (last_external_sync ASC NULLS FIRST);
```

- [ ] **Step 2: Update enrichment/__init__.py exports**

```python
"""Background API enrichment pipeline."""

from spotify_ai.enrichment.pipeline import EnrichmentPipeline, EnrichmentResult

__all__ = [
    "EnrichmentPipeline",
    "EnrichmentResult",
]
```

- [ ] **Step 3: Run full test suite**

Run: `uv run pytest -v --tb=short`
Expected: All tests pass

- [ ] **Step 4: Commit**

```bash
git add migrations/003_enrichment_ensure_columns.sql src/spotify_ai/enrichment/__init__.py
git commit -m "feat: add migration 003 and enrichment package exports"
```

---

### Task 8: Run CI checks and fix any issues

**Files:** All previously created/modified files

- [ ] **Step 1: Run CI suite**

Run: `./scripts/ci.sh`
Expected: All checks pass (ruff format, ruff check, mypy, pytest)

- [ ] **Step 2: Fix any CI failures**

If ruff format fails:
Run: `uv run ruff format .`

If ruff check fails:
Run: `uv run ruff check --fix .`

If mypy fails:
Check the type errors and fix them.

If pytest fails:
Check which tests fail, fix the issues.

- [ ] **Step 3: Re-run CI until clean**

Run: `./scripts/ci.sh` (or individual checks)
Expected: All pass

- [ ] **Step 4: Commit any fixups**

```bash
git add -A
git commit -m "style: fix formatting and type issues from CI"
```

---
