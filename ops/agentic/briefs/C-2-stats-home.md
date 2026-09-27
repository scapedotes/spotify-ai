# C-2: the stats home, period-aware

The roadmap's own caveat is the real work: `artist_affinity` is a GLOBAL rolling materialised view
with no period dimension, so only the default period is cheap. Every other period needs SQL that
names its window.

Deliver: a stats home with collapsible *Top artists / Top songs / Top genres* rows, proportional
bars (width = plays / max(plays) within the rendered set), and play counts.

The period vocabulary is already centralised and MUST be used rather than re-derived:
`spotify_ai/services/period.py` (`parse_period`, `resolve_period`, `DEFAULT_PERIOD`, five values
7d/30d/90d/1y/all), and the page routes already resolve a period and pass `period`, `period_slug`
and `period_label` in the template context (commit `949a889`). Note `/dashboard`'s nine hardcoded
period buttons are being replaced by one control in a sibling task this wave - do not touch
`dashboard.html`'s period control, and do not edit `pages.py`; if a route change is needed, flag it.

Ownership: `src/spotify_ai/db/queries.py`, `src/spotify_ai/analytics/service.py`,
`src/spotify_ai/analytics/schemas.py`, `src/spotify_ai/web/templates/insights.html`,
`src/spotify_ai/web/templates/partials/_top_artists.html`, `_top_tracks.html`, `_genres.html`,
plus new partials you add, and `tests/test_*.py` files you create or extend. Nothing else.

Evidence required: each period's numbers come from a query that names its window (show the SQL and
one real row per period against the live database, with `period_days` visible); a test asserts the
rendered bar count equals the query's row count; collapsed state persists; the design ratchet passes;
380 px has no horizontal overflow.
