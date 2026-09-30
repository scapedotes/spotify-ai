# Roadmap v4 — image-parity gap closure

Status: **2026-09-30**. Written after a fresh vision pass over all 18 reference images in
`C:\Users\primo\OneDrive - lunaclone.me\Desktop\SPOTIFY-AI-CSV-JSON\images for implemantion ideas\`
and a live HTTP sweep of every surface those images imply, against the running app on
`http://127.0.0.1:8765`.

## What the recheck found

The transcription in [`image-inspiration-inventory.md`](image-inspiration-inventory.md) is **accurate**:
all 18 images were re-read individually and every feature list in that document matches what the
pixels actually show. Two app attributions in it are guesses rather than facts (image 1 reads as
Stats.fm's `STATS` screen; image 3's title is cut off, so "LAPLACE" is inferred) — the *features*
are what the roadmap cites, and those are correct.

The features themselves are, with one exception, **built and serving**:

| Surface | Images | Live result |
|---|---|---|
| Phase C charts (mood map, top genres, top artists, listening clock, tempo, recent-sound radar, stats home, period selector) | 1, 14, 15, 16, 17 | all on `/insights`; every marker present |
| Playback history rows with genre tag and `Open context` / `Open on Spotify` | 13 | `/history` + `/history/rows` |
| Library grid, search, sort/filter (custom order / name / collaborative / modifiable) | 2, 8 | `/library`, all six filter dimensions present as form fields |
| Discovery hub and its five entry points | 3, 4 | `/discover` → similar, discography, genres, unknown, releases |
| Similar songs: mood pre-filter (`ANY`…`DANCEABLE`), dual-action rows, *Create playlist* | 11, 12 | `/discover/similar?seed=…` — all three present |
| Playlist Studio: create similar, filters (BPM/genre/mood/popularity/decade/year), merge, split, order ×8 rules, shuffle, dedupe, view insights, copy/export, cover, write-back, sync likes & follows | 7, 9, 10 | `/playlist/879/studio` + `?op=…` — 11 operation links, all 200 |
| Now-playing, lyrics pane with LRCLIB / synced / translate | 18 | `/dashboard/now-playing`, `/track/<id>/lyrics` |
| Automation family (Discover Daily, Discover Weekly / Release Radar / Daylist archives, setlist) | 5, 6 | `/jobs`, `/setlist` |
| Five-destination bottom tab bar | all | Home · Library · Discover · Chat · You |

Live sweep of 52 page, fragment and playlist surfaces: **48 answered 200**. Of the four that did
not, three were the sweep's own wrong URLs (`/mood-journey`, `/playlist/{id}/transfer`, and
`/insights/session` without its required parameter). The fourth was real, and it is J-1 below.

## The gaps, in priority order

### J-1 · Three migrations were never applied to the live database — DONE 2026-09-30

`/track/<id>/lyrics` answered **500** with
`relation "lyrics.track_lyrics" does not exist`. `migrations/015_playlist_covers.sql`,
`016_playlist_copies.sql` and `017_lyrics_cache.sql` had never been run against the live
`spotify` database, so F-4's lyrics cache, D-10's covers and D-8's copies had no tables. The
features looked finished in the campaign because their *code* was; their schema was missing.

Applied (all three are purely additive — `CREATE SCHEMA/TABLE/INDEX IF NOT EXISTS`, no `DROP`,
`TRUNCATE` or `DELETE`): `covers`, `studio` and `lyrics` schemas now exist, the ledger records all
three with their checksums, `/track/89305/lyrics` answers 200 with its LRCLIB attribution and
synced-lyrics control, and row counts are unchanged (271,773 plays · 79,560 features · 1,829
playlists).

### J-2 · The migration ledger still disagrees with the live schema — DONE 2026-09-30

`apply_migrations.py --status` reported 001–013 and 021–023 as *pending* although 001–013 and
021/022 were applied live. Only 014–017 were ledgered. `--check-drift` could not pass, a future
runner run could not tell "already applied" from "pending", and CI could not gate the schema.

Reconciled from evidence, not by baselining: a checker read every object each file creates (schemas,
tables, views, materialised views, indexes, extensions, types, `ALTER TABLE … ADD COLUMN`) and
confirmed it against the live database **before** anything was recorded. Fifteen files verified
object-for-object, then twenty recorded with their checksums. `--dry-run` now reports **1 pending**:
`023_semantic_memory_service.sql`, whose own header says it applies only to the `spotify_memory`
database — a named exception, checked there instead, not a silent skip.

**The deeper finding is why the guard missed J-1 at all.** `schema_portrait` is scoped to
`public` — deliberately, because its hash must equal `env_check`'s, which a test asserts. So
`covers`, `studio` and `lyrics` were invisible to `--check-drift`: three whole schemas could be
absent while the hash reported a match, which is exactly what happened while F-4's lyrics pane
answered 500.

Closed with a second question rather than a widened hash: `--check-objects` asserts that every
object the plan creates exists, in every schema, and names what is missing. Four tests cover it,
including the negative — the guard is shown to name `lyrics.track_lyrics` when it is hidden, which
replays J-1's failure and proves the guard is not vacuous.

### J-3 · `NORMALIZE TRACKS` (image 10) is the one image feature with no home and no code (P1)

Image 10's `EDITING TOOLS` block is `ORDER · SHUFFLE · DEDUPLICATE · NORMALIZE TRACKS · DELETE
PLAYLIST`. Order, shuffle, dedupe and delete exist. **Normalize does not.** The string `D-11`
appears in exactly one place in the repository — the inventory table — and `ROADMAP.md` has no
`D-11` row at all, so the reference dangles and the feature was never in the campaign plan.

Normalize means *loudness normalisation of the sequence*: reorder (or annotate) a playlist so
successive tracks sit at comparable perceived level, using the `loudness` column
`track_features` already holds (79,560 rows). It belongs in the same studio as D-5's other
editing operations, preview-first, with the URL as state.

Acceptance: a `normalize` operation in the studio reachable by a plain `<a href>`, a preview that
states the target, the per-track gain and the resulting order, a ROADMAP row so the inventory's
`D-11` resolves, and tests that fail before the change.

### J-4 · The startup path could hang the app — DONE 2026-09-30

Two measured causes, neither of them the one first suspected:

1. **The database probe had no timeout.** uvicorn binds its socket only after the lifespan yields, so
   a wedged pool — KI-022's documented failure mode, where a connection is neither accepted nor
   refused — meant the app never served at all. Observed: a second instance sat in startup for nine
   minutes without binding while its sibling was mid-ingest, and a restart looked like a hang rather
   than a degraded start.
2. **The learning loop ran every job on its first tick.** `last_run` is per-process state, so at boot
   every job is "due": ingest began fetching the whole Spotify library and every playlist the moment
   the process came up, competing with startup and with any sibling instance for the same account.
   Requests during a sync returned 500s.

Both are bounded now: `STARTUP_DB_PROBE_TIMEOUT` (10 s) turns a wedged pool into the degraded mode
the lifespan already implemented, and `STARTUP_GRACE_SECONDS` (20 s) lets the app bind and serve
before the first tick runs its jobs — the jobs still run, they are delayed, not cancelled.

Measured after the change: **0.12 s** from start to a 200 on `/health`, still serving while the
enrich job runs. Five tests cover it, including a wedged-engine stub that hung the old code.

While verifying this, the log showed a separate defect, now tracked as **J-6**: the vibe-vector
enrichment logs `Failed to parse vibe vector: Expected 128-dim vector, got 129 dims` once per track
and skips it.

### J-5 · Blank worklog entries — DONE 2026-09-30

The campaign's own record was empty for **thirteen** items, not the four first noticed:
`D-4`, `D-6`, `C-9`, `E-2` and `B-2`, `B-5`, `B-6`, `C-10`, `C-11`, `C-12`, `C-13`, `E-3`, `F-5` —
each `status: done_local` with no commit and no notes. That is how J-1's class of gap stays
invisible: a feature can be broken in the live environment for weeks while its record says nothing
about how it was proved.

All thirteen now name their implementing commits. Where the image recheck actually exercised the
surface, the entry says what was seen (`/time-machine` 200, `/year-in-review` 200,
`/discover/discography` 200, the five tab labels, the dual-action row on three surfaces, six pages
clean at 390×844) and where it did not, the entry says *that* instead — `C-13`'s entry records the
commits and states that the audit did not re-read every chart's honesty line. Three of the thirteen
(`B-2`, `B-5`, `B-6`) name no item id in any commit message, so their commits were found by the code
they introduced rather than by grepping for the id. Zero blanks remain.

## Order of work

J-1 is done and verified. Next: **J-3** (the only missing feature), then J-2 (schema truth, because
it is what makes every later migration safe), then J-4, then J-5.
