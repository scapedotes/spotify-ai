# SpotRecap Full-App & Web UI Overhaul Plan

- **Branch:** `feat/spotrecap-full-ui-overhaul`
- **Primary Target:** Mobile-First PWA (`380×844`, touch enabled) + Desktop (`1440×900`), Dark & Light themes

## 1. Unified 5-Domain Shell, Branding & Page-Aware Chat
- **Files:** `src/spotify_ai/web/templates/base.html`, `src/spotify_ai/web/templates/login.html`, `src/spotify_ai/web/static/css/studio.css`, `src/spotify_ai/web/static/js/shell.js`
- **Upgrades:**
  - Unify brand identity to **SpotRecap** across sidebar, mobile header, and login page while preserving all test contracts.
  - Align desktop sidebar 1-to-1 with the 5-domain mobile bottom tab bar (`Home`, `Library`, `Discover`, `Chat`, `You / System`) and gate developer/ops tools (`Status`, `Jobs`, `Debug Console`, build telemetry) cleanly under **Developer Mode** (`Ctrl+Shift+D` / Settings toggle).
  - Auto-attach active page context (`Insights`, `Recommend`, `History`, `Library`, `Memory`) when opening `#chat-sheet` so contextual queries work seamlessly from any route.

## 2. Interactive Charts Suite & Taste Drift / Era Explorer
- **Files:** `src/spotify_ai/web/static/js/interactive-charts.js`, `src/spotify_ai/web/templates/insights.html`, `src/spotify_ai/api/ui_routes.py`
- **Upgrades:**
  - Build a 60fps Canvas/SVG **Interactive Charts Suite** (`interactive-charts.js`) with touch-scrubbing tooltips, time-range toggles (`7D`, `30D`, `90D`, `1Y`, `All-Time`), and drill-down bottom sheets / side panels with one-tap **"Ask Chat about this"**:
    1. **Listening Velocity & Streak Heatmap** (day-of-week × hour-of-day matrix backed by real listening history).
    2. **Audio-Feature Radar** (`Energy`, `Valence`, `Danceability`, `Acousticness`, `Tempo` vs. historical baseline).
    3. **Artist & Genre Trajectory Curves** (multi-series evolution across periods).
  - Add **Taste Drift & Era Explorer** (`GET /api/insights/taste-drift` + interactive comparison widget on `/insights`) comparing two time windows side-by-side with top shifting artists, play velocity deltas, and one-tap chat handoff.

## 3. Discovery Smart Vibe Presets, Player & Global Command Palette (`Cmd+K`)
- **Files:** `src/spotify_ai/web/templates/recommend.html`, `src/spotify_ai/web/static/js/command-palette.js`, `src/spotify_ai/web/static/css/studio.css`
- **Upgrades:**
  - Add **Smart Vibe Presets** (*Late-Night Focus*, *High-Energy Run*, *Deep Cuts Only*, *Familiar Favorites*) to `/recommend` that dynamically configure Novelty/Diversity sliders and refresh recommendations live.
  - Enhance `command-palette.js` (`Cmd+K` / `Ctrl+K` / Header search icon) with instant quick-jump to all 5 domains, Smart Vibe Presets, Taste Drift, and one-tap Chat commands.
  - Ensure clean artwork fallbacks and zero duplicate timers in player bars.

## 4. Verification & Independent Read-Only Critic Gate
- Run pytest regression suite (`228+` tests).
- Run exhaustive Playwright E2E sweep across `380×844` (Mobile) and `1440×900` (Desktop) in **both Dark and Light themes**, exercising every domain, interactive chart drill-down, Taste Drift comparison, Smart Vibe Presets, `Cmd+K` palette, and page-aware chat.
- Invoke a **Read-Only Sub-Agent Critic** scoring all 6 weighted categories (0.0–10.0) and loop until **Total >= 9.0/10**, **no category < 8.5/10**, **0 P0/P1**, **0 console/network errors**, and **0 horizontal overflows at `380×844`**.
