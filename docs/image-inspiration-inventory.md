# What the 18 reference images actually show, and what we take from each

Source: `C:\Users\primo\OneDrive - lunaclone.me\Desktop\SPOTIFY-AI-CSV-JSON\images for implemantion ideas\`
(18 JPEG screenshots, all captured 2026-09-26 20:24–20:31). Each was read individually with a
vision pass; the transcription below is the evidence for every roadmap item in Phase B–E that
claims an image as its source.

The screenshots are **not** of one app. They are of a set of third-party Spotify companions — the
dominant one is **Laplace** (developed by the author of the open-source *SimpMusic* project; three
of the screens belong to SimpMusic proper) — plus a couple of general playlist-manager UIs. They
show what a *power-user companion to Spotify* looks like in 2026, which is exactly the product
being built here. Feature names in `code` are the roadmap item ids that deliver them.

## Image-by-image transcription

| # | Screen | What it contains | What we take |
|---|---|---|---|
| 1 | `STATS` (Laplace) | Time filters `Last hours / Last 4 weeks / Last 6 months / Last 12 months`; three collapsible sections *My top artists*, *My top songs*, *My top genres*; a social strip (*"There are 193 users online"*, avatar grid, `+173`); five-tab bottom bar | The **stats surface with relative time filters** that already exists in this repo but has no period selector in the mobile UI → `C-1`, `C-2`. **We drop the social presence strip** — single-user app, anti-scope |
| 2 | Playlist *sort/filter* sheet | Sort by custom order / name A↓ / name A↑; *Show only* collaborative / not; *Must be* modifiable (owned) / unmodifiable; `CANCEL` / `APPLY` | Library list controls → `D-2`: server-side sort + filter with a URL-encoded state, not a modal |
| 3 | `LAPLACE` discovery home | *"Find new music based on artists and songs you love."* Cards: **Similar Songs**, **Artist Discography**, **Explore Genres**, **Discover Unknown** | The discovery hub IA → `E-1` (hub), `E-2` (similar), `E-3` (discography), `E-4` (genres), `E-5` (unknown) |
| 4 | Discovery (scrolled) | Same cards plus **Releases** — *"New albums and singles from artists matching your taste"* | `E-6` release radar from followed artists × taste profile |
| 5 | Labs / experimental list | **Save Daylist** (archive your Daylist), **Setlist Creator** (playlist from a recent concert's setlist), **Embed Code Studio**, **Data Backup** (BETA) | `G-3` daylist-style auto-playlist, `G-4` setlist creator, `D-9` export, `H-4` backup/restore |
| 6 | Automation / tools list | **Discover Daily** (*"songs you might like, based on your recently played"*), **Save Discover Weekly**, **Save Release Radar**, **Save Daylist** — each an *automated archive playlist* that must run on a schedule without the user | `G-1` daily mix, `G-2` archive playlists driven by the existing Cloud Run Jobs + Cloud Scheduler |
| 7 | `PLAYLIST` → tools (scrolled) | **VISUALIZATION TOOLS**: *List items* (BETA), *View insights* (BETA). **TRANSFER TOOLS**: *Make a copy*, *Export to file*. **SYNCING TOOLS**: *Like all songs*, *Unlike all songs*, *Remove liked songs*, *Remove unliked songs*, *Follow all artists*, *Unfollow all artists* | `D-6` playlist insights, `D-7` bulk like/follow sync, `D-8` copy/export |
| 8 | `PLAYLISTS` library grid | 3-column cover grid; search field; filter control; profile + notification badge; five-tab bottom bar | The **library as a grid with search** → `B-4` (nav), `D-1` (library grid) |
| 9 | `PLAYLIST` → creation tools | **CREATE SIMILAR**, **FILTERED BY BPM / GENRE / MOOD / POPULARITY / RELEASE DECADE / RELEASE YEAR**, **MERGE**, **SPLIT**, **SPLIT BY MOOD**, **GENERATE AI IMAGES** | The whole **Playlist Studio** → `D-3` (similar), `D-4` (filters), `D-5` (merge/split), `D-10` (cover art — AI images are a *maybe*, see anti-scope) |
| 10 | `PLAYLIST` → editing tools | **ORDER**, **SHUFFLE**, **DEDUPLICATE**, **NORMALIZE TRACKS**, **DELETE PLAYLIST** (+ the tools of #7) | `D-5` order/shuffle/dedupe; *normalize* means loudness-normalisation of the sequence → `D-11`, why it matters is in the pitch |
| 11 | `SIMILAR SONGS` results | Per-row album art, title, artist, year, and two actions: **ADD TO QUEUE** and **OPEN ON SPOTIFY**; a green **CREATE PLAYLIST** button | `E-2` result list; the **dual action per row (queue vs deep link)** is the pattern we copy everywhere → `B-6` |
| 12 | `SIMILAR SONGS` mood filter | Searchable mood list with icons + descriptions: **ANY**, **INSTRUMENTALITY**, **ENERGETIC**, **POSITIVENESS**, **DANCEABLE**; single-select; `NEXT` | `E-2`'s mood pre-filter — and note the mapping is **directly onto audio-feature columns this database already has** (`instrumentalness`, `energy`, `valence`, `danceability`), so no new data is needed |
| 13 | `MY PLAYBACK HISTORY` → Recently played | Per-row: art, title, artist, relative time (*"a day ago"*), a **genre tag** (*Emo*), and **OPEN CONTEXT** / **OPEN ON SPOTIFY** | `C-5` playback history with *open context*; the genre tag proves the genre work (`P1-8`) is user-visible value, not plumbing |
| 14 | `MY PLAYBACK HISTORY` → charts | **Mood map** — every recent track placed by *energy* × *positivity*, with quadrant counts (*Angry 36, Happy 12, Sad 2, Chill 0*); **Top genres** — horizontal bar chart | `C-3` mood map, `C-4` genre bars. Both are pure functions of `track_features` we already hold |
| 15 | `MY PLAYBACK HISTORY` → lists | **Top artists** ranked with play counts and proportional bars (`1 My Chem… 22 plays`); **Listening clock** — hour-of-day histogram with the peak bar highlighted | `C-6` top artists, `C-7` listening clock. The repo already has `hourly_patterns` and `artist_affinity` matviews — this is a **surfacing** job, not a data job |
| 16 | `MY PLAYBACK HISTORY` → tempo | **Listening clock** again plus **Tempo breakdown** — *"How fast your recent tracks move"*, bucketed (`Slow < 90 BPM`, …) | `C-8` tempo breakdown. `tempo` is already a column |
| 17 | `MY PLAYBACK HISTORY` → radar | **Your recent sound** — radar of average audio features: *Danceability, Energy, Speechiness, Instrumental, Positiveness, Acousticness*; plus mood map | `C-9` recent-sound radar; this is the exact set of columns `track_features` holds |
| 18 | `NOW PLAYING` (SimpMusic) | Progress bar; cards **Similar Songs**, **My Playback History**; tabs **Lyrics / Comments / Trivia / Video**; font-size control; **Synced lyrics** + **Translate** toggles; *Lyrics by LRCLIB* | `F-3` now-playing context panel, `F-4` lyrics pane with sync/translate. LRCLIB is a free, no-key lyrics API — see the roadmap note |

## Conclusions drawn from the set as a whole

1. **Every chart in these images is a function of data this repository already holds.** `track_features`
   (79,560 rows: energy, valence, danceability, instrumentalness, acousticness, speechiness, tempo)
   plus `listening_history` (271,613 plays) is sufficient for the mood map, radar, clock, tempo
   breakdown, top lists and genre bars. The gap is **presentation**, not data. That is why Phase C is
   written as surfacing work with tight acceptance criteria rather than as an analytics rebuild.
2. **The playlist tools are mostly set arithmetic over rows we already have.** 1,739 playlists and
   636,229 `playlist_tracks` rows are imported and unused (`P2-4`). Create-similar, merge, split,
   filter-by-feature, dedupe and order are all local computation; only *write-back to Spotify* needs
   a scope, which is why `D-3`…`D-8` are specified as **preview-first** with an explicit
   write-back path.
3. **The automation family (images 5, 6) is a scheduled-job problem, and we already run scheduled
   jobs.** Four Cloud Run Jobs + Cloud Scheduler exist and were verified in `P0-4`. `G-1`/`G-2` reuse
   that machinery instead of inventing a second scheduler.
4. **The phone is the target.** Every screenshot is a portrait phone UI with a five-tab bottom bar.
   The current app is a desktop-first 13-page site with a top nav. So Phase B is not cosmetic: it is
   the interface the owner will actually use, and it is a **prerequisite** for judging every other
   phase.
5. **What is *not* in these images, and is our advantage:** none of them knows 17 years of the
   owner's history, none can answer a question in words, and none remembers anything between
   sessions. Semantic memory + narrated insight + a chat that lives inside every surface (Phase F)
   is the differentiator, not an add-on.

## Anti-scope drawn from these images

- **Social presence / online-user strips** (image 1): needs other users; contradicts `R-5`'s default
  of a private single-user tool.
- **Comments and Video tabs** (image 18): YouTube-Music-shaped features with no data source here.
- **AI-generated cover images** (image 9): **deferred by `D-10`, recorded here for its reason rather
  than left as an unimplemented stub.** The reason is cost against value: a paid image model (its
  per-image price, a new network dependency and a second failure mode on the request path) buys a
  purely cosmetic result, while `D-10` already covers the functional need — a cover is chosen from
  the album artwork this database already holds, or uploaded as real bytes. Nothing in
  `spotify_ai.db.playlist_covers` or `spotify_ai.web.covers` generates, or calls out for, an image,
  and none of it sits behind a disabled flag: there is nothing to switch on. The roadmap's own
  `## Anti-scope` section carries the same record under `IMG-9`.
