# C-3: the mood map

Every track in the period plotted energy x valence, with quadrant counts named Angry / Happy / Sad /
Chill. The point is that the quadrant labels make 79,560 feature rows legible at a glance.

Ownership (yours alone this wave): src/spotify_ai/web/pages.py, src/spotify_ai/db/queries.py,
src/spotify_ai/analytics/service.py, src/spotify_ai/analytics/schemas.py,
src/spotify_ai/web/templates/insights.html, src/spotify_ai/web/templates/partials/new partials you
add, and the tests you write. Nothing else - two other agents are working in this repository, and
pages.py is yours this wave so nobody else touches it.

Reuse, do not re-derive:
- the period vocabulary in spotify_ai/services/period.py (five values) and the page context helper
  `_period_context()`; `page_insights` already resolves a period and builds `stats_home` - follow that
  shape for the mood map.
- the design tokens in static/css/design-tokens.css: the ad-hoc CSS census in
  tests/test_design_tokens.py has a ceiling that may never be raised, so use tokens, not literals.
- the data anchor discipline: no aggregate may drift with the wall clock (see `_trailing_window()` in
  db/queries.py and the no-wall-clock test in tests/test_date_anchor.py).

Acceptance, proved with numbers: the quadrant counts are real counts from the period's rows (show the
SQL and one real result set per period against the live database); a test asserts the number of
plotted points equals the query's row count; a track with a feature row but no mood cannot be silently
counted as a mood - say in the page or the test what happens to it; 380 px has no horizontal overflow.
