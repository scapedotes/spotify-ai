# Changelog

What shipped, per **image tag**.

The tag is not a semver release. `scripts/deploy.sh` and `deploy/gcp/cloudbuild.yaml` tag the image
with `git rev-parse --short HEAD`, so a tag names the commit the running Cloud Run revision was built
from — which is also what the deploy script's own assertion and `A-5`'s smoke check compare against
the live service. `docs/deployment-status.md` records which revision is current and which image tag
it runs; that file is the authority, and this one follows it.

`tests/test_changelog.py` holds the two documents together: the newest **released** entry here must
name the tag `docs/deployment-status.md` records as the current revision, and every commit cited
below must exist in this repository.

Newest first. Work that has landed on the branch but has not been deployed stays in *Unreleased* —
the deployed half of every roadmap item is open until the owner deploys, and moving an entry up into
a released section is what marks that it shipped. Since 2026-12-15 production is not a container
image: `https://spotrecap.cloud` runs a VPS git checkout of `master` restarted by systemd, so a
released section names the deployed **commit** — `app:<sha>` is the deploy identity, not a tag an
image registry holds (`docs/deployment-status.md` is the authority).

## Unreleased — no image tag yet

`master` has moved past the deployed `app:e8b3bd6` through `86c21b2` and `ec7ab75` (2026-12-16), and
the execution pass on branch `feat/next-tasks-execution` implements all `TASK-001`–`TASK-011` of
`NEXT_TASKS_TO_BEGIN.md`:

- **TASK-001** — reconciled deployment/completion evidence across progress, deployment and
  changelog docs; changelog validation explicitly skips history-dependent checks in shallow/no-git
  checkouts while staying strict on full clones.
- **TASK-002** — removed the misleading Streaming UI toggle/client payload while keeping the
  always-SSE server contract for existing clients.
- **TASK-003** — agent propagates executed SQL; `show_sql=true` emits real `sql` or an explicit
  `sql_none` notice; `show_sql=false` never emits/leaks SQL; client renders the notice without a
  fake SQL block.
- **TASK-004** — deterministic Hindsight recall source/fallback reporting, local-write survival on
  mirror failure, injector telemetry safety, and an opt-in isolated live verification script
  (`scripts/verify_hindsight_recall.py`, `docs/hindsight-verification.md`).
- **TASK-005** — provider-reported usage capture in `LLMClient`, honest `chat_usage.build_chat_meta`
  with labelled estimates, nullable missing fields, and `cost_usd` only for provider usage with
  explicitly configured pricing; chat footer shows `~` estimates and `cost n/a`.
- **TASK-006** — mobile chat suggestions become a 2×2 grid with 44px targets and quieter rail
  actions; dashboard mobile shows top 5 artists/tracks/genres with 44px `Show all` expanders
  (all rows preserved in DOM, desktop unchanged; audited at 380/390 with no page overflow or
  sub-44px targets; `audit/task-006/`).
- **TASK-007** — artwork preference with reliable fallbacks: only safe Spotify CDN artwork URLs
  are accepted, library cards and the playlist header use square object-fit covers with an
  `onerror` fallback to the deterministic monogram route, and artwork/missing/load-failure states
  are covered by `tests/test_artwork_fallbacks.py`.
- **TASK-008** — extracted the first-run onboarding page group to
  `src/spotify_ai/web/onboarding_routes.py` and the shared rendering primitives to
  `src/spotify_ai/web/rendering.py`, removing ~287 lines from `web/pages.py` while preserving
  URLs, legacy module attributes, and route dependencies.
- **TASK-009** — revision-pinned chat latency/memory benchmark harness
  (`spotify_ai/services/chat_benchmark.py`, `scripts/benchmark_chat.py`): reports cold start,
  time-to-first-token, total turn, tool time, memory source and provider fallback with
  p50/p95/p99 summaries against the current git revision; supports hermetic local mode and
  opt-in `--base-url` deployed runs; baseline artifact under `audit/task-009/`.
- **TASK-010** — real-browser chat and memory smoke harness (`scripts/chat_memory_smoke.py`,
  `smoke/test_chat_memory_smoke.py`, `docs/chat-memory-smoke.md`): verifies visible response,
  persisted history turn, memory provenance and desktop 1440×900 / mobile 390×844 rendering,
  with both configured-deployment and hermetic local-fixture modes; evidence under
  `audit/task-010/`.
- **TASK-011** — explainable, actionable taste learning verified end to end
  (`tests/test_taste_learning_explainability.py`): explicit feedback flips candidate ranking,
  explanations cite structured supporting signals from the named evidence vocabulary, and the
  recommend page shows the reason plus feedback controls; evidence under `audit/task-011/`.

None of it is deployed: the last recorded deploy remains the 2026-12-15 release below, and no
verification has been recorded since. The previous wording here — "nothing has landed on `master` since `app:c7e4f35`" — was wrong:
`master` advanced through `app:e8b3bd6` (deployed 2026-12-15) and beyond it.

## app:e8b3bd6 — 2026-12-15 · **currently deployed** (spotrecap.cloud VPS checkout)

The 2026-12-15 release: `master` @ `e8b3bd6`, fast-forwarded from `51b36b9` onto the onecom VPS
(`164.37.124.101`, Traefik → `127.0.0.1:8770`, systemd user unit `spotify-ai.service`) and verified
the same day — both public `/health` endpoints answered
`{"status":"ok","db_available":true,"ai_available":true}`, `/chat` on both origins carried the new
focus/verbose controls, and `/discover/liked` answered 200 (`docs/deployment-status.md` § Live
topology; `audit/origin-comparison-2026-12-15.md`). `https://spotrecap.com` is served from the WSL
checkout over the EC2 relay tunnel; the origin comparison recorded both origins on app version 0.2.0
with identical code, but no commit SHA is pinned for that surface in the deploy record. The release
carries everything `master` held at `e8b3bd6` — the two waves below had accumulated on the branch
and are listed here because this is the deploy that brought the checkout live; the record does not
decompose which earlier VPS pull first shipped which commit. Still broken after this release: the
Appwrite broker answers HTTP 402 `team_read_only`, so the fixed `spotify-oauth` function could not
be redeployed and the app cannot persist refreshed Spotify tokens through the broker.

### v0.2.0 — Enterprise UI overhaul, shared date windows & chat telemetry (2026-12-15)

- **Shared trailing calendar window** — `analytics/date_windows.py` + `db/queries.py`
  now count the same exact N calendar days for the KPI row and `get_daily_trend`
  (fixes the 987-vs-1017 off-by-one); platform, monthly and skip-rate queries share it.
- **Normalized Platform Breakdown** — `analytics/platforms.py` groups raw Spotify
  device strings into iOS / Android / Windows / macOS / Linux / Google Cast / Web
  Player / Sonos / Other, cleans truncated labels, and adds a "View raw devices (N)"
  drawer plus `GET /api/platforms/families`.
- **Timezone-aware Listening Clock** — Local | UTC pill converts the 24 hour buckets
  to the browser's timezone by default and remembers the choice.
- **Design system polish** — collapsible desktop sidebar (240px ↔ 64px) with grouped
  Core/Library/Discover/System sections, global `Ctrl/Cmd+K` command palette
  (routes, artists, tracks, commands), tabular numerals, skeleton loaders for async
  hydration, and `ⓘ Query info` popovers for chart provenance.
- **Chat workspace** — generation controls popover (temperature, effort, max tokens,
  persona, streaming), per-turn telemetry footer (model · latency · tokens · cost),
  "Saved to Memory" pill with Edit/Undo, slash commands (`/recap`, `/compare`,
  `/memory`, `/playlist`, `/sql`, `/clear`), prompt refresh, interactive memory
  panel (pin/edit/enable/disable/delete) and "Pin to Memory" on answers.
- **Deep usage telemetry** — `/system-status` shows chat turns, auto-saved memories,
  p50/p95 LLM latency, fallback rate and model distribution; Insights charts gain
  "Ask Chat about this" deep links.

### Live Spotify controller, chat tool-calling, PWA shell and Spotify sign-in (2026-11-10)

The app stops being a viewer and becomes a controller, and the shell becomes installable. Every
Spotify write path is gated and states the reason it cannot act rather than pretending.

- **Live player.** `GET/POST /api/spotify/player/{state,devices,command,token,features}` speak Spotify
  Connect in JSON: state, device list, transport (play, pause, next, previous, seek, volume, shuffle,
  repeat, transfer, queue, play-by-URI), and the SDK token. Every modify call is followed by a read-back
  and the response carries `agrees`, so the UI draws what the device reported, not what the request
  hoped. The mini player and the full-screen drawer are mounted at the root, so they survive route
  changes; a play/pause + queue button now appears on every track row and card.
- **Chat acts.** New intents `playback_control` and `create_playlist` with two tools —
  `control_playback` and `create_spotify_playlist` — plus named-track resolution: *"Play Liquor Sto' by
  EARTHGANG"* resolves to a URI through the catalogue and then Spotify search, and refuses with
  `track_not_found` instead of playing something else. Playlist creation calls
  `POST /v1/users/{id}/playlists` and inserts in chunks of 100, and renders an interactive playlist card
  in the message stream. Three new SSE events carry it: `playlist`, `player`, `memory_used`.
- **Hindsight 2.0.** Memory cards get confidence/sentiment rings, fixed timestamp badges and an inline
  drawer for edit/retire/restore/delete; every reply that recalled something shows
  `🧠 Hindsight Active (N memories used)` opening the exact memories that shaped it, fed by
  `memory_used`. Playback sessions can now produce insight memories.
- **Persistent debug console.** A draggable, collapsible overlay mounted above the router outlet,
  persistent across navigation and reloads (`localStorage` + a shared store), with pause/clear and
  filters for API/network, AI intent \& SQL, Spotify SDK, Hindsight and errors. `window.HermesDebug`
  is the seam.
- **PWA.** The manifest carries shortcuts, real screenshots and `display_override`; the service worker
  precaches the new shell (cache v6) and answers HEAD; the install prompt is wired to
  `beforeinstallprompt` with an honest iOS hint. Mobile audit: zero horizontal overflow at 390×844 on
  every tab.
- **Ingest tells the truth.** The Appwrite broker's HTTP 402 is now the category's own `last_error`
  with a root cause code, a human sentence and a remediation, surfaced in the banner, the pill, the
  table and *Sync now* — instead of seven categories reading "never synced".
- **Fixes.** The vibe-similarity SQL no longer uses a `::vector(128)` cast asyncpg rejects (playlist
  creation used to die as "Database timeout"); the page-call security guard, the stylesheet roster and
  the E-11 endpoint disposition record were reconciled with the new shell; `/sw.js` answers HEAD.


## app:c7e4f35 — 2026-09-30 · GCP Cloud Run, retired (final revision `spotify-ai-00013-q27`)

This was the deployed truth of the GCP Cloud Run deployment until the 2026-12-15 release above
replaced it; that deployment is retired (`docs/deployment-status.md`).

The `master` merge commit (roadmap **I-2**). It carries everything that had accumulated on
`feat/personalization-learning-loop` since `app:24e3d6e`, plus this session's work on the deploy
itself: **A-5**'s `deploy/gcp/verify_deploy.sh`, run by `scripts/deploy.sh` on every deploy (the image
tag must be `HEAD`'s short SHA, `/favicon.ico` must answer 307, the deployed `chat.js` must carry its
fix marker) with the three defects that had kept the deploy's own smoke gate red fixed; and **A-13**'s
measured cold start (4.1–5.3 s from zero, 0.13–0.30 s warm) with the decision to keep `minScale=0`.
The deployed revision was built from this commit and its own assertions passed green — the output is
in `docs/deployment-status.md` § A-5.

Everything the branch had accumulated and this deploy ships:

- **`F-7` — memory is reconstructible: the semantic index is rebuilt from `listening_history` +
  `chat_messages` + `feedback` alone.** `spotify_ai.ai.memory.rebuild` reads those three tables
  and nothing else, with one deterministic rule per source: `rebuild.listening_month` (one memory
  per calendar month with ≥ 10 plays, its counts and most-played artist), F-9's own
  `chat.turn_extraction` re-run over each stored (question, answer) pair through the same
  extraction and the same worth-remembering gate, and F-9's own `feedback.explicit_signal` over the
  raw signals — `signal = 'remember'` rows are the index's provenance, not activity, and are not an
  input. **Idempotency is a key derived from the source row(s)** (`rebuild.listening_month:2026-06`,
  `feedback.explicit_signal:9000001`, `chat.turn_extraction:<session>:<message id>:<n>`) recorded in
  the memory's provenance row, so a second run writes nothing and a run *after the index is deleted*
  re-creates exactly the same rows. `clear_index()` deletes the memories and their provenance rows
  and nothing else, scoped so it can never be aimed at the whole shared store by accident. The job
  reports **rows in / rows out** (`spotify-ai job memory-rebuild`, also reachable from
  `LearningScheduler.run_job`). Measured against the recorded fixture
  (`tests/fixtures/memory_rebuild_fixture.json`, built by `scripts/build_memory_rebuild_fixture.py`):
  the rebuild derives 10/10 of the recorded corpus, deleting all 20 index rows and re-running
  restores **10/10 = 100 % of the recorded hits** (bar 95 %), and the third run writes 0 rows and
  reports 10 already present. Proven in a scratch schema inside a rolled-back transaction, so the
  live database is untouched; a faithful rebuild of *chat* memories needs the extractor's model
  reachable (the fixture's extraction is recorded, and that is stated in
  `docs/memory-strategy.md`).
- **`D-7` — bulk like / follow sync: IMG-7's six syncing tools, preview-first** (commit 535929c).
  `GET /playlist/<id>/sync` renders all six — *Like all songs*, *Unlike all songs*,
  *Remove liked songs*, *Remove unliked songs*, *Follow all artists*, *Unfollow all artists* —
  each with **the exact number of items it would affect** before anything happens, a sample of
  them, the membership rows it cannot touch (KI-027's synthetic `local:` identities, reported
  with their reason and never silently dropped), and the A-11 capability that gates its write.
  `POST /playlist/<id>/sync/run` runs one operation: **the dry run is the default and sends
  nothing**, a real write must hand back the count the preview stated as its confirmation, and
  the plan is chunked to Spotify's documented ceilings (50 for `/me/tracks` and `/me/following`,
  100 for a playlist's tracks) with exponential backoff that honours `Retry-After`. **Every
  batch writes one `learning_runs` audit row** — success or failure; a batch whose row cannot be
  written degrades the run to `partial` instead of being swallowed. A-11 pins `library_write`
  and `follow_write` to this item and `playlist_write` to `D-9`, so the two playlist operations
  are planned and previewed but refused while that scope is measurably missing. The owner's
  token carries none of the write scopes, so **the deployed half stays open** until the one
  re-consent plus a scratch playlist — nothing here has been exercised against the real account.

- **CI — the gates now run in the environment they declare** (`c10acd5`, `001446f`, `68fdc92`,
  `cb7cd24`, orchestrator work on `I-1`'s runner). GitLab gives **project CI/CD variables higher
  precedence than a job's own `variables:` block**, so the `pytest` job's declared AWS-shaped
  environment was replaced at runtime by this project's `CLOUD_PROVIDER=google` and masked
  `GCP_HOST` — the suite derived a Google DSN aimed at a host nothing listens on, and the run
  reddened with `42 failed, 3557 passed, 27 errors` for a reason that was in the CI definition
  rather than in the code. `scripts/ci_test_env.sh` (new) is sourced by both test jobs and pins the
  environment at runtime, where nothing can override it; it also reaches the service by its **alias**
  (`localhost` resolves to `::1` first inside a job container, and the IPv4 literal is not published
  on the job's loopback either — both measured, both refused) and builds the service database with
  `bootstrap_schema.py` **then** `apply_migrations.py`, because the base tables are owned by the ORM
  models and the SQL migrations only ALTER them (`apply_migrations.py` alone dies on
  `relation "tracks" does not exist`). The live `smoke/` suite leaves the unit gate on both runners,
  with `scripts/ci_gate_contract.py` re-run to PASS so the two gate commands stay in parity. The
  pipeline now executes the suite for real (`36 failed, 3626 passed, 93 skipped, 3 errors`) and every
  remaining failure is a live-data assertion or an uninstalled tool — itemised in `docs/ci.md`.

- **`E-2` — similar songs: one seed track, five moods, a reason on every row** (commit 3ee4643).
  `GET /discover/similar` is the surface `E-1`'s first card opens (`IMG-11`/`IMG-12`). With no seed
  it offers the owner's most-played tracks (`most_played_seed_tracks`) and `E-9`'s name lookup; with
  a seed it ranks the library by two cosines — 1 − cosine on
  `track_features.feature_vector_norm` plus the pgvector `semantic_vibe_vectors` term at
  `SIMILAR_VIBE_WEIGHT = 0.25` — and *ranks, never slices*: the mood (*Any · Instrumentality ·
  Energetic · Positiveness · Danceable*) is a cut-off read from the features table
  (instrumentalness ≥ 0.50, energy ≥ 0.70, valence ≥ 0.70, danceability ≥ 0.70; measured coverage
  20.0 %, 40.6 %, 18.2 %, 35.8 % of the 79,560 tracks that carry a vector), so two moods over one
  seed are two different sets. Every row says why in its own numbers (`vibe-vector cosine 0.40 to
  the seed; 12-d feature cosine 1.10 to the seed. ENERGETIC: energy 0.91 ≥ 0.70.`) and carries
  `B-6`'s dual
  action row. *Create playlist* hands off to `D-3`'s preview — **`D-3` has not landed, so the
  button renders disabled and says so** (documented default path, one place to change) rather than
  pointing at a 404, and a seed with no usable 12-d vector says that instead of ranking `NaN`s;
  497 of the 84,207 tracks carry a vibe vector, so most rows are ranked on features alone and
  disclose it. The deployed half of this item stays open until the owner deploys.
- **`C-12` — the year in review: any year on demand, exportable as an image or a PDF**
  (commits fa8bbbb, aa9b311). `GET /year-in-review` answers *what did calendar year N sound like?* for
  every year the app holds listening: a month chart, the year's top artists, tracks and genres with
  real names and links, and a year picker built from the database's own per-year index — so the year
  it opens on is the newest year with listening, not the newest year on a calendar. A year is asked
  for by number, not by width: the predicate is built from the display timezone and stays a plain
  range on `lh.ts`, and the year a row was counted for travels on the row (`:year AS year`).
  `GET /year-in-review/export.svg` and `…/export.pdf` hand back the same payload as a *drawn*
  poster — no browser and no screenshot — with an ETag for revalidation, and the page sits in the
  Library section beside Insights. A year the data does not hold gets an honest empty state, never
  another year's numbers. Verified locally (offline suite plus live tests against the shared
  database); the deployed-URL half stays open until the owner deploys.
- **`C-13` — the chart honesty pass: every chart states its query, its period, its row count and its
  coverage, and no chart interpolates a series.** A new vocabulary
  (`spotify_ai.analytics.provenance` — `Coverage`, `ChartProvenance`, `DailyTrendSeries`) and one
  Jinja macro (`chart_provenance`, in `_macros.html`) put a footer on **every** chart surface — the ten chart
  partials (daily trend, the explorer's bar/line/heatmap, mood map, tempo breakdown, listening clock, hourly
  heatmap, streak calendar, platform bars and the three leaderboards) and the five charts inlined in a page:
  the two all-time leaderboards and the skip-rate bars on `/insights`, the artist page's windowed track bars
  and the track page's feature bars. Each footer names the `db.queries`
  function that produced it, the window it was counted over, how many rows it returned, and its
  coverage — partial coverage states the fraction *and its denominator*
  (*"99.00 % of 100 played tracks have audio features"*), and a complete series says so in words
  rather than inventing a percentage. The pass found real slices that were previously silent:
  `/insights`'s all-time cards draw 15 of the 20 rows the query returns, and the track page draws 7 of the
  12 stored features as a bar, so both now say so. The daily trend is the substantive fix: `daily_listening` has
  one row per day **with** plays, so a day with none was simply absent and the line was drawn between
  the rows either side of it — `daily_trend_series` now lays the query's rows over the window they
  were measured against, one point per calendar day, marking a day the query returned nothing for as
  a gap with no value. The SVG draws one path per run of consecutive present days (`line_segments`),
  so the line cannot span a gap, and the gap renders as its own marker at its own calendar position;
  the explorer's line chart breaks the same way. `tests/test_chart_honesty.py` (72 tests) renders
  every chart partial and every page that inlines one, reads the four facts off the footer, pins the
  rendered series to a fixture query in both directions, counts the runs and the gap markers, holds
  the template's percentage format to `coverage_phrase` to the character, and re-checks the
  series-equals-the-query invariant against the live database.
- **`E-1` — the discovery hub: five named entry points on one screen** (commit 8a0a36b).
  `GET /discover` is the images' discovery home (`IMG-3`/`IMG-4`): *Similar songs · Artist
  discography · Explore genres · Discover unknown · Releases*, each a card whose one sentence says
  what it opens, and each card is a single link over its whole surface — so every entry point is one
  tap away. The five rows are one registry (`spotify_ai.web.discovery.ENTRY_POINTS`) that the hub,
  each surface's entry screen and the tests read, so a card and the screen behind it cannot state
  different things; nothing on the page needs a seed track, artist, genre or period, so the hub
  renders with nothing chosen. The Discover tab now lands on `/discover` and `/recommend` keeps its
  place in the tab's section switcher. The ranked results behind each entry point are `E-2`–`E-6`'s
  work — a surface's entry screen names the item that fills it rather than inventing a list.
- **`H-8` — cost guardrails: alerts at 50/80/100 %, a monthly cost line and a spend brake**
  (commit a99a5ac). `spotify_ai.services.cost_guardrails` prices the month (the deployment doc's list
  prices plus the measured `learning_runs.details->>'cost_usd'`), fires each threshold **once per
  month** as a `learning_runs` row (`kind='cost.alert'`) and a `COST_ALERT` log line, and at 100 %
  stops the scheduled LLM jobs (`enrich`, `vibe-backfill`) with `status="skipped"` instead of a
  failure. Surfaces: `spotify-ai cost [--check]`, `spotify-ai job cost` (daily, via
  `deploy/gcp/jobs.sh`), `GET /api/system/cost`. `docs/deployment-status.md` now states which
  resources are free-tier and when that ends — including that the $300 credit's expiry date is not
  recorded in this repository, so the owner reads it.
- **`A-7` — the data anchor is derived from the newest play** (`3a954d6`, `b2c6f7d`, `c7da7d3`).
  `DATA_ANCHOR_DATE` when set, otherwise `MAX(listening_history.ts)`, drawn lazily so `Settings()`
  never opens a connection; `db.session` now builds both engines from the same `dsn_for()`.
- **`B-1` — design tokens and the component set every page inherits** (`919f562`, `a0d14eb`).
  A 191-line custom-property file, a 269-line `ui-*` component layer, a `/demo/components` gallery
  in both themes, and the ad-hoc-CSS ratchet: 273 colour / 925 spacing literals pinned as a ceiling
  that may only fall.
- **`A-6` — the chat answer carries its SQL** (`5aba965`). The smoke run asserts the `sql` event
  behind an answer, and fails on rail-error text anywhere in the stream — the shape the original
  `boto3` leak took.
- **`A-4` — local dev a stranger can start** (`1d90e7b`): `scripts/dev_up.sh` plus the committed
  fixture.
- **`A-3` — local/remote parity in one command** (`0116180`): `scripts/env_check.py` prints both
  environments side by side with a data-derived row tolerance.
- **`A-1`, `A-2` — the access path** (`68dd8e6`): a long-lived signed session cookie and the sign-in
  page in front of every surface.
- Tooling that no item owns: the campaign driver and its state files, the doc-reference checker, the
  Telegram milestone reporter.

## app:24e3d6e — 2026-09-26

- **`P0-4`** — background work leaves the web process: four Cloud Run Jobs (`ingest`, `enrich`,
  `taste`, `learning`) plus Cloud Scheduler, and the scheduler flags turned off in the service env
  (`08de3ab`, `4358be2`).
- **`P0-5`** — durable exports in GCS with signed, credential-free downloads (`09008f4`).
- **`P0-7`** — the rate limiter gives each category its own bucket per client (`0056835`).
- **`P0-9`** — CI that at least runs the suite on every branch and makes the e2e suite runnable
  (`e5f289e`, `547378a`); the account-level refusal that still blocks a green run is `I-1`.
- **`chore(deploy)`** — the Cloud Run Jobs are re-pointed after every deploy, so a job never keeps
  the previous image (`24e3d6e`).

## app:9f2a04e — 2026-09-26

- **`P0-10` (first pass)** — `scripts/deploy.sh` as the one command that builds, deploys, waits for
  `Ready`, asserts the running image tag and runs `smoke/test_deployed.py` (`9f2a04e`).
- The Phase 0 correction pass that followed it: what the first pass disproved was written down
  (`15296a3`).

## app:11dc1f9 — the stale revision *(commit not in this history)*

- The image the service served for ten hours without anyone noticing. Its commit predates this
  repository's squashed import (`734c30b Import the Spotify app into a clean tree`), so the tag
  cannot be resolved here; `docs/deployment-status.md` records it as the revision that made `A-5`'s
  tag assertion necessary. It is listed rather than deleted because a changelog that hides a bad
  release teaches nothing.
