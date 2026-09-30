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

### J-2 · The migration ledger still disagrees with the live schema (P0, open)

`apply_migrations.py --status` reports 001–013 and 021–023 as *pending*, but 001–013 and 021/022
are applied live (the tables exist; `lifecycle.memory_entry` and `lifecycle.data_erasure_log` are
there). Only 014–017 are ledgered. Consequences: `--check-drift` cannot pass, a future runner run
cannot tell "already applied" from "pending", and CI cannot gate the schema.

Acceptance: for every file, either the ledger row exists *because the live schema was checked
against what the file creates*, or the file is listed with a named, justified exception. Then
`--dry-run` reports **0 pending** and `--status` is truthful. Nothing is baselined blindly.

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

### J-4 · Startup runs a full Spotify sync on the request path (P1)

The lifespan fetches the whole library and every playlist before the app binds its port. Measured
today: a second instance sat in that sync for **9 minutes** without ever binding, and while the
first was syncing, requests returned 500s and the broker refresh failed with a DNS error. One
restart also stalled at saved-tracks offset 4,950 and never resumed.

Acceptance: the app answers `/health` and its first page within a stated bound regardless of sync
size; two instances can run at once; a request during a sync is never a 500.

### J-5 · Four worklog entries are blank (P2, hygiene)

`D-4`, `D-6`, `C-9` and `E-2` carry `status: done_local` with **empty notes and no commit** — the
features work (verified live above), but the campaign's record of what was done and how it was
proved is missing. Acceptance: each entry names its commit and the evidence, or the item is
re-opened.

## Order of work

J-1 is done and verified. Next: **J-3** (the only missing feature), then J-2 (schema truth, because
it is what makes every later migration safe), then J-4, then J-5.
