# S6 — Headless browser audit (read-only)

You are the QA lane. **You change no product code.** You measure, click, and
report. If you find a defect, you write it down; the owning lane fixes it.

## Context
App: `/home/hoffe/repos/my-repo`, served with `--reload` at
`http://localhost:8766` (already running — do not start, stop or restart
anything). Python + Playwright are installed; use
`uv run python scripts/audit_shot.py` for single shots and short ad-hoc
Playwright snippets for interaction.

## Evidence to produce, at BOTH 390x844 and 1440x900
Pages: `/`, `/library`, `/discover`, `/chat`, `/memory`, `/settings`.
For each page and viewport:
1. `scripts/audit_shot.py` run → PNG in `/tmp/audit/wave/` (viewport shot, not
   full-page, plus one full-page at mobile only).
2. Record: `console` array and `pageErrors` from the JSON (must be empty),
   `scrollWidth <= clientWidth`, and the boxes of `.app-header`, `nav.tabbar`
   (mobile), `main`, plus the page's primary card.
3. Verify nothing is covered by the tab bar: for the last visible card in the
   DOM, assert its bottom edge (if the page is scrolled to the end) is above
   `tabbar.top`.

## Interaction tests (Playwright snippet, headless)
- **Memory**: on `/memory`, before any click, assert there is **no visible
  `textarea`, `select` with name/label matching Type/Sentiment/Mood, and no
  visible Save/Cancel/Edit/Retire button**. Then click the first `...` menu
  (selector from the page source: read `memory.html`), assert the menu opens,
  click Edit, assert an editor appears, press Escape, assert it closes. Assert
  the visible text of the first card matches `/\b(19|20)\d\d\b/` and `•`
  separators and does **not** match `/0\.\d{2}\d{4}-/`.
- **Chat**: assert `.chat-composer` (or the composer form) is visible, that its
  bottom edge is above the tab bar on mobile, and that it stays at the same
  viewport position after `window.scrollBy(0, 400)`. Click each rail chip
  (`[data-provider]` or `.chat-rail-chip`) and assert the active state moves and
  no console error appears. Then restore the original rail.
- **Settings**: for each of `#models #ingest #spotify #memory #appearance`
  assert the section exists and is visible; assert there is at least one
  `<button>` inside `#models` and one inside `#ingest`; assert no button is
  `disabled` without an adjacent explanation text. Click the "Test" button for
  the active rail and assert a result line appears within 15 s (text change).
- **Dashboard**: assert exactly one `.bento-hero`; assert the number of
  `.ranked-item` rows equals the number of distinct `.ranked-name` texts
  (case-insensitive) — duplicates are a blocker; assert no `.ranked-bar` or
  `.ranked-metrics` box extends beyond `main`'s right edge.
- **Global**: assert `document.querySelectorAll('h1').length === 1` on every
  page; assert no element's box exceeds the viewport width; assert the Ask
  button is **not** visible on `/chat`.

## Output
Write `/tmp/audit/wave/report.json`:
```json
{
  "captured_at": "<iso>",
  "pages": [{"path": "/", "viewport": "390x844", "shot": "...", "console": [], "pageErrors": [], "scroll": {"w":0,"cw":0}}],
  "checks": [{"name": "memory.readonly_on_load", "pass": true, "evidence": "..."}],
  "defects": [{"severity": "blocker|major|minor", "lane": "S2|S3|S4|S5|S1", "where": "/memory", "what": "...", "evidence": "selector + measured box or screenshot path"}]
}
```
Every entry needs evidence — a path, a box, or an assertion result. No
speculation, no "probably".

Then reply with: the JSON path, a count of blockers/major/minor per lane, and
the 5 most important defects verbatim. Keep it under 40 lines.
