# UI rubric — the bar this build is graded against

Scored by an independent critic from **rendered evidence only**: screenshots at
390x844 (mobile) and 1440x900 (desktop), the DOM dump next to them, and the
build's own test output. A category is not "met" because the code intends it;
it is met when the pixels show it.

Each category is scored 0–10. **Ship gate: every category >= 8.0, and no
unresolved "blocker" finding.** Scores must quote the evidence (file path,
selector, screenshot) they came from.

## 1. Visual hierarchy & typography (weight 1.0)

- One obvious primary action per screen; the eye lands on the number, then the
  label, then the chrome.
- A real type ramp: display / title / body / caption with distinct sizes and
  weights; no two adjacent text elements competing at the same weight.
- Numbers use tabular figures; labels are quiet (secondary colour, 11–12px
  equivalent, tracked).
- No cramped truncation where a two-line clamp or a wider column would do.

## 2. Layout & responsive behaviour (1.0)

- Mobile: content column with consistent gutters; nothing clipped, overlapped or
  under the bottom navigation; last card fully reachable.
- Dashboard KPIs are a **bento**: a full-width hero stat plus a 2-column grid,
  not five full-width rows.
- Desktop: the grid uses the width (2–3 columns); the sidebar is present and the
  tab bar is absent; max content width keeps line lengths readable.
- Every interactive element clears a 44px tap target.

## 3. Component craft — memory cards, list rows, controls (1.0)

- Memory nodes are **read-only by default**: badge, content, provenance and a
  relative timestamp; the edit form and destructive actions are behind a single
  `...` menu or an explicit edit toggle.
- No raw form (textarea + Type + Sentiment + Mood + 5 buttons) visible on load.
- Timestamps are formatted (`Nov 9, 2026 • 23:57`); no `0.502026-11-09`
  concatenation survives anywhere.
- Ranked lists: avatar/initial, name, `30 plays • 2.0h`, a full-width subtle bar
  or an inline micro-bar, no clipped right edge, **no duplicate artist rows**.
- Segmented controls read as one pill with a sliding active state, not boxy
  buttons.

## 4. Chat experience (1.0)

- The composer is **sticky at the bottom** on mobile and desktop, above the tab
  bar and inside the safe area; the transcript scrolls under it.
- The provider selector (LiteLLM | OpenCode Go | 9Router) is visible at the top
  of the chat, states the active rail, and switching it gives feedback.
- Messages are bubbles with a clear author distinction, generous line-height,
  and a streaming state that does not reflow the page.
- Starter prompt chips are present, tappable and legible on a phone.

## 5. Settings & system surfaces (1.0)

- A reachable Settings view from the header gear **and** the You tab.
- It contains: LLM router/model config with a per-rail test action, Spotify
  connection status, ingest/sync health with a working "Sync now", memory
  retention controls, and the theme toggle.
- Each control states its current state and the consequence of changing it; no
  dead buttons, no placeholder text pretending to be data.

## 6. Navigation & wayfinding (1.0)

- Five destinations (Home, Library, Discover, Chat, You) with a clear active
  state; the header states where you are.
- Gear and back affordances do not collide with the tab bar or the FAB.
- Cross-links (artist row -> artist page, now playing -> history) still work.

## 7. States, feedback & motion (1.0)

- Loading, empty, error and offline states are styled, not raw text or a bare
  spinner.
- Transitions are short, consistent and respect `prefers-reduced-motion`.
- Destructive actions ask once; success is acknowledged without a page flash.

## 8. Accessibility & code quality (1.0)

- Landmarks, one h1 per page, focus-visible rings, `aria-current` on the active
  destination, labelled controls.
- Contrast >= 4.5:1 for body text, >= 3:1 for large text, in both themes.
- `ruff check` clean; the UI test suites pass (the one pre-existing journal
  failure excepted); no new colour/spacing literals in page templates.

## Blocker findings (any one caps the score at 7.0)

- A form or editor visible on load where the rubric asks for read-only.
- Content clipped/covered by the navigation or the FAB on any tab.
- Duplicate rows in a ranked list.
- A Settings control that does nothing.
- A JS console error on any tab.
