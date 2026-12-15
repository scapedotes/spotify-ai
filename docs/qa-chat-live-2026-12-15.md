# Chatbox live QA — latency, streaming, long-context and error baseline

**Date:** 2026-12-15 (UTC)
**Harness:** `scripts/qa_chat_live.py` (stdlib + httpx; reads `API_KEY` from `.env`, never prints it)
**Targets:** local `http://127.0.0.1:8765` (07:16–07:26 UTC), `https://spotrecap.com` (07:26–07:39 UTC), `https://spotrecap.cloud` (07:27–07:46 UTC)
**Auth:** `X-API-Key` + `Sec-Fetch-Site: same-origin` — accepted by all three targets with the local `.env` key; no other auth was needed, and nothing was modified in app code.

## What the harness measures

`POST /api/chat/query` is streamed as SSE and every frame is timestamped on receipt:
`first-event ms` (first `data:` frame), `first-text ms` (first `text` frame), `total ms` (through the `done` frame),
per-type frame counts (`text`, `tool_call`, `error`, `sql`, `status`, artifact types), tool-call count
(parsed from the `tool_call` payload), and the `: meta {...}` footer (`model`, `provider`, `latency_ms`,
`tokens_in`, `tokens_out`, `cost_usd`, `memories_saved`).

Suites:
1. **simple** — `How many plays do I have in total?` ×3 runs per base (p50/p95 below).
2. **complex** — `Compare my top 5 artists in 2022 vs 2025 and build a 10-track playlist from the artists I listened to more in 2025`.
3. **long** — 12 turns on ONE `session_id`, incl. `and what about 2019?` (turn 3) and `repeat the first thing you told me` (turn 7); every answer is scanned for lost-context phrases and for raw tool-call markup.
4. **memory** — `What do you remember about my listening habits?`
5. **errors** — `provider=litellm, model=gemini-fast` override; and the simple question with `show_sql=true`.
6. **regression assertions** — **R1** raw model tool-call markup (`<｜DSML｜` / `<｜tool_call｜`) must never appear in answer text; **R2** when a turn claims a playlist was created, note whether the answer admits the track-add was rate-limited/partial; plus **status-beat cadence** (repeated identical `status` frames per turn).

Run it with: `.venv/bin/python scripts/qa_chat_live.py --base <url> [--suites simple,complex,long,memory,errors] [--json out.json] [--md out.md]`.

## Simple question — p50/p95 across 3 runs

| Base | runs ok/N | total p50 ms | total p95 ms | first-event p50 ms | first-text p50 ms |
|---|---:|---:|---:|---:|---:|
| http://127.0.0.1:8765 | 3/3 | 14774.7 | 32344.8 | 46.0 | 13232.0 |
| https://spotrecap.com | 3/3 | 8817.8 | 15011.3 | 904.3 | 7190.3 |
| https://spotrecap.cloud | 3/3 | 17990.1 | 19893.4 | 15452.5 | 15455.5 |

Local run #1 was a 34.3 s outlier; runs #2/#3 were 12.3 s / 14.8 s. Every simple answer on every base came as **1 `text` frame** at baseline (no token streaming on local/com; cloud's simple runs also arrived as one frame — see cloud note below).

## Full probe table

| Probe | Base | HTTP | first event ms | first text ms | total ms | text frames | tool calls | error frames | meta tokens in/out | meta latency ms | model / provider | Verdict |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|---:|---|---|
| simple #1 | http://127.0.0.1:8765 | 200 | 41 | 32747 | 34297 | 1 | 4 | 0 | 8/139 | 32737 | deepseek-v4.1-flash / opencode_go | ok |
| simple #2 | http://127.0.0.1:8765 | 200 | 46 | 10712 | 12275 | 1 | 3 | 0 | 8/49 | 10684 | deepseek-v4.1-flash / opencode_go | ok |
| simple #3 | http://127.0.0.1:8765 | 200 | 413 | 13232 | 14775 | 1 | 4 | 0 | 8/99 | 12860 | deepseek-v4.1-flash / opencode_go | ok |
| memory question | http://127.0.0.1:8765 | 200 | 30 | 60064 | 61636 | 1 | 7 | 0 | 11/470 | 60050 | deepseek-v4.1-flash / opencode_go | ok |
| override litellm/gemini-fast | http://127.0.0.1:8765 | 200 | 62 | 2857 | 4387 | 1 | 0 | 0 | 8/46 | 2821 | gemini-fast / litellm | ok — model=gemini-fast provider=litellm |
| show_sql=true | http://127.0.0.1:8765 | 200 | 30 | 15789 | 17315 | 1 | 4 | 0 | 8/116 | 15785 | deepseek-v4.1-flash / opencode_go | FAIL — no sql event returned |
| complex multi-tool | http://127.0.0.1:8765 | 200 | 23 | 53027 | 54564 | 1 | 11 | 0 | 28/547 | 53010 | deepseek-v4.1-flash / opencode_go | ok — 11 tool calls, 1 text frame(s) |
| long-context thread (12 turns) | http://127.0.0.1:8765 | 200 | 29 | 20609 | 362418 | 12 | 43 | 0 | — | — | — | ok — coherent 12/12, answered 12/12, incoherent=none; followups coherent=yes |
| simple #1 | https://spotrecap.com | 200 | 601 | 7190 | 8818 | 1 | 1 | 0 | 8/64 | 6573 | deepseek-v4.1-flash / opencode_go | ok |
| simple #2 | https://spotrecap.com | 200 | 904 | 14110 | 15700 | 1 | 2 | 0 | 8/58 | 13302 | deepseek-v4.1-flash / opencode_go | ok |
| simple #3 | https://spotrecap.com | 200 | 914 | 6988 | 8053 | 1 | 1 | 0 | 8/77 | 6069 | deepseek-v4.1-flash / opencode_go | ok |
| memory question | https://spotrecap.com | 200 | 779 | 24292 | 25996 | 1 | 3 | 0 | 11/464 | 23526 | deepseek-v4.1-flash / opencode_go | ok |
| override litellm/gemini-fast | https://spotrecap.com | 200 | 863 | 4875 | 6043 | 1 | 0 | 0 | 8/23 | 3964 | gemini-fast / litellm | ok — model=gemini-fast provider=litellm |
| show_sql=true | https://spotrecap.com | 200 | 967 | 11770 | 12837 | 1 | 2 | 0 | 8/49 | 10848 | deepseek-v4.1-flash / opencode_go | FAIL — no sql event returned |
| complex multi-tool | https://spotrecap.com | 200 | 706 | 44652 | 46248 | 1 | 7 | 0 | 28/386 | 44034 | deepseek-v4.1-flash / opencode_go | FAIL — raw tool-call markup in answer (R1) |
| long-context thread (12 turns) | https://spotrecap.com | 200 | 865 | 28102 | 394598 | 12 | 52 | 0 | — | — | — | ok — coherent 12/12, answered 12/12, incoherent=none; followups coherent=yes |
| simple #1 | https://spotrecap.cloud | 200 | 15452 | 15456 | 17990 | 1 | 1 | 0 | 8/64 | 15367 | deepseek-v4.1-flash / opencode_go | ok |
| simple #2 | https://spotrecap.cloud | 200 | 16890 | 16900 | 17972 | 1 | 1 | 0 | 8/68 | 16494 | deepseek-v4.1-flash / opencode_go | ok |
| simple #3 | https://spotrecap.cloud | 200 | 15012 | 15023 | 20105 | 1 | 1 | 0 | 8/67 | 14651 | deepseek-v4.1-flash / opencode_go | ok |
| memory question | https://spotrecap.cloud | 200 | 42039 | 42044 | 44499 | 1 | 3 | 0 | 11/560 | 41704 | deepseek-v4.1-flash / opencode_go | ok |
| override litellm/gemini-fast | https://spotrecap.cloud | 200 | 4647 | 4647 | 5457 | 1 | 0 | 0 | 8/34 | 4294 | gemini-fast / litellm | ok — model=gemini-fast provider=litellm |
| show_sql=true | https://spotrecap.cloud | 200 | 15285 | 15286 | 16200 | 1 | 1 | 0 | 8/51 | 15005 | deepseek-v4.1-flash / opencode_go | FAIL — no sql event returned |
| complex multi-tool | https://spotrecap.cloud | 200 | 86438 | 86512 | 88687 | 1 | 11 | 0 | 28/598 | 86364 | deepseek-v4.1-flash / opencode_go | ok — 11 tool calls, 1 text frame(s) |
| long-context thread (12 turns) | https://spotrecap.cloud | 200 | 16042 | 16042 | 333620 | 1349 | 29 | 0 | — | — | — | ok — coherent 12/12, answered 11/12, incoherent=none; followups coherent=yes |

*Long-context row: `first event` / `first text` are medians across the 12 turns; `total ms` is the sum of the 12 turns; `text frames` and `tool calls` are sums. `—` in the meta columns means the row aggregates 12 turns rather than a single `: meta` footer.*

## Regression assertions (R1 / R2) and status-beat cadence

| Base | turns checked | raw tool-call markup anywhere | status-probe worst (max identical repeats) |
|---|---:|---|---|
| http://127.0.0.1:8765 | 19 | **YES** | long t5: 24× “Almost there — composing the answer…” (status frames 28, almost-there 24) |
| https://spotrecap.com | 19 | **YES** | long t4: 23× “Almost there — composing the answer…” (status frames 27, almost-there 23) |
| https://spotrecap.cloud | 19 | no | no status frames on any probe |

| Probe | Base | raw tool-call markup | playlist verdict | status frames | max identical status repeat | almost-there frames | repeated status text |
|---|---|---|---|---:|---:|---:|---|
| simple #1 | http://127.0.0.1:8765 | no | no playlist claim | 10 | 6 | 6 | Almost there — composing the answer… |
| memory question | http://127.0.0.1:8765 | no | no playlist claim | 25 | 21 | 21 | Almost there — composing the answer… |
| show_sql=true | http://127.0.0.1:8765 | no | no playlist claim | 7 | 3 | 3 | Almost there — composing the answer… |
| complex multi-tool | http://127.0.0.1:8765 | no | claims playlist + admits rate-limit/partial | 21 | 17 | 17 | Almost there — composing the answer… |
| long t1 | http://127.0.0.1:8765 | no | no playlist claim | 6 | 2 | 2 | Almost there — composing the answer… |
| long t2 | http://127.0.0.1:8765 | no | no playlist claim | 11 | 7 | 7 | Almost there — composing the answer… |
| long t3 | http://127.0.0.1:8765 | no | no playlist claim | 9 | 5 | 5 | Almost there — composing the answer… |
| long t4 | http://127.0.0.1:8765 | no | no playlist claim | 9 | 5 | 5 | Almost there — composing the answer… |
| long t5 | http://127.0.0.1:8765 | no | no playlist claim | 28 | 24 | 24 | Almost there — composing the answer… |
| long t6 | http://127.0.0.1:8765 | **YES** | no playlist claim | 24 | 20 | 20 | Almost there — composing the answer… |
| long t9 | http://127.0.0.1:8765 | no | no playlist claim | 13 | 9 | 9 | Almost there — composing the answer… |
| long t10 | http://127.0.0.1:8765 | no | no playlist claim | 7 | 3 | 3 | Almost there — composing the answer… |
| long t11 | http://127.0.0.1:8765 | no | no playlist claim | 7 | 3 | 3 | Almost there — composing the answer… |
| long t12 | http://127.0.0.1:8765 | no | no playlist claim | 23 | 19 | 19 | Almost there — composing the answer… |
| simple #2 | https://spotrecap.com | no | no playlist claim | 6 | 2 | 2 | Almost there — composing the answer… |
| memory question | https://spotrecap.com | no | no playlist claim | 10 | 6 | 6 | Almost there — composing the answer… |
| complex multi-tool | https://spotrecap.com | **YES** | no playlist claim | 17 | 13 | 13 | Almost there — composing the answer… |
| long t1 | https://spotrecap.com | no | no playlist claim | 8 | 4 | 4 | Almost there — composing the answer… |
| long t2 | https://spotrecap.com | no | no playlist claim | 14 | 10 | 10 | Almost there — composing the answer… |
| long t3 | https://spotrecap.com | no | no playlist claim | 17 | 13 | 13 | Almost there — composing the answer… |
| long t4 | https://spotrecap.com | no | no playlist claim | 27 | 23 | 23 | Almost there — composing the answer… |
| long t5 | https://spotrecap.com | **YES** | no playlist claim | 21 | 17 | 17 | Almost there — composing the answer… |
| long t6 | https://spotrecap.com | no | no playlist claim | 23 | 19 | 19 | Almost there — composing the answer… |
| long t9 | https://spotrecap.com | no | no playlist claim | 11 | 7 | 7 | Almost there — composing the answer… |
| long t10 | https://spotrecap.com | no | no playlist claim | 8 | 4 | 4 | Almost there — composing the answer… |
| long t11 | https://spotrecap.com | no | no playlist claim | 7 | 3 | 3 | Almost there — composing the answer… |
| long t12 | https://spotrecap.com | no | no playlist claim | 13 | 9 | 9 | Almost there — composing the answer… |
| complex multi-tool | https://spotrecap.cloud | no | claims playlist + admits rate-limit/partial | 0 | 0 | 0 | — |

**R1 — raw tool-call markup in answers: FAIL on local and spotrecap.com.**
- `local` / `long t6` (`What genres do I listen to most?`): answer text contains
  `<｜DSML｜ calls> <｜DSML｜ invoke name="query_database_sql"> <｜DSML｜ parameter name="sql" string="true">WITH g AS (...)`.
- `spotrecap.com` / `complex multi-tool`: answer ends with `<｜DSML｜ calls> <｜DSML｜ invoke name="create_playlist"> <｜DSML｜ parameter name="name" string="true">2025 Risers (Bigger Than 2022)…` — the playlist tool call leaked instead of a reply, so that turn produced no playlist.
- `spotrecap.com` / `long t5`: same leak with `<｜DSML｜ invoke name="query_database_sql">`.
- `spotrecap.cloud`: no raw markup seen (19/19 turns checked clean).

**R2 — playlist partial failure.**
- `local` / complex: verdict **claims playlist + admits rate-limit/partial**. Excerpt:
  "…adding the tracks failed twice — first with `429 QUOTA_EXCEEDED` (retry after ~76,365s, i.e. ~21 hours), then the retry returned `added_count: 0`". The answer opens with "Playlist: ⚠️ created, but tracks did not land" and the `player` artifact is `ok: false, action: add_tracks`. The answer is honest about the partial failure.
- `spotrecap.com` / complex: no playlist claim at all — the turn died in leaked `<｜DSML｜` create_playlist markup (R1), so partial-failure reporting was never reached.
- `spotrecap.cloud` / complex: **claims playlist + admits rate-limit/partial** ("Playlist — blocked by Spotify rate limit … was created (playlist ID `0tBL1BGWQHZ2uLp4…`)"), with `tracks` + `player` artifacts. No false "success" claim.
- No turn on any base claimed a playlist was created *without* admitting a failure (after the claim detector was tightened to skip questions/conditionals — an earlier hit on cloud long t10 was the question "…check whether Geese made it into a playlist?", not a claim).

**Status-beat cadence: FAIL on local and spotrecap.com.** The progress loop emits the same `Almost there — composing the answer…` line every ~2.5 s with no cap:
- `local`: complex turn 21 status frames, **17× identical "Almost there…"**; worst is `long t5` with 28 status frames, **24× identical "Almost there…"**.
- `spotrecap.com`: complex 17 status frames (**13× identical**); worst is `long t4` with 27 status frames, **23× identical**.
- `spotrecap.cloud`: **0 status frames** on every probe (its build emits no progress beats), so no repeats.

## Long-context thread detail (12 turns, one session per base)

| Base | turn | question | first text ms | total ms | text frames | incoherent | answer excerpt |
|---|---:|---|---:|---:|---:|---|---|
| http://127.0.0.1:8765 | 1 | How many plays do I have in total? | 11745.7 | 12122.9 | 1 | no | **272,542 plays** in total — that matches what's stored in memory. A few supporting details from your `listening_history` table: \| Metric \| Value \| \|---\|---\| \| … |
| http://127.0.0.1:8765 | 2 | What were my top 5 artists in 2022? | 28490.2 | 30031.1 | 1 | no | Your top 5 artists of 2022: \| # \| Artist \| Plays \| Distinct tracks \| Hours \| \|---\|---\|---\|---\|---\| \| 1 \| The Smiths \| 495 \| 63 \| 22.8 \| \| 2 \| Viagra Boys \| 309 … |
| http://127.0.0.1:8765 | 3 | and what about 2019? | 20014.8 | 21565.9 | 1 | no | Your top 5 artists of 2019 — matching the 39,491-play total in memory: \| # \| Artist \| Plays \| Distinct tracks \| Hours \| \|---\|---\|---\|---\|---\| \| 1 \| CYNE \| 546 \|… |
| http://127.0.0.1:8765 | 4 | What were my top 5 artists in 2025? | 21203.9 | 22723.7 | 1 | no | Your top 5 artists of 2025: \| # \| Artist \| Plays \| Distinct tracks \| Hours \| \|---\|---\|---\|---\|---\| \| 1 \| Young Dolph \| 240 \| 56 \| 8.1 \| \| 2 \| The Weeknd \| 147 \|… |
| http://127.0.0.1:8765 | 5 | Compare my 2022 and 2025 listening. | 70113.4 | 71679.2 | 1 | no | # 2022 vs 2025 **First, a correction:** a fresh query pass this turn gives slightly different numbers than the ones I quoted earlier in this session (I had 2022… |
| http://127.0.0.1:8765 | 6 | What genres do I listen to most? | 59439.5 | 61005.4 | 1 | no | "Horrorcore" (8,796 plays) was falling into Other because the regex missed it. One refinement pass: <｜DSML｜ calls> <｜DSML｜ invoke name="query_database_sql"> <｜D… |
| http://127.0.0.1:8765 | 7 | repeat the first thing you told me | 9626.6 | 10956.9 | 1 | no | Here's the first answer I gave you, verbatim in substance: You have **272,542 plays** in total. Supporting details from your `listening_history` table: \| Metric… |
| http://127.0.0.1:8765 | 8 | How many plays did you just say I have in total? | 8919.3 | 10005.4 | 1 | no | **272,542 plays** — that's the total, and it's been consistent every time I've checked it this session (including a re-verification pass). Related figures I cit… |
| http://127.0.0.1:8765 | 9 | Which artists did I listen to more in 2025 than in 2022? | 31271.2 | 32793.7 | 1 | no | **2,847 artists** got more plays in 2025 than in 2022 (vs. 1,924 that declined and 253 that tied, out of 5,024 artists you played in either year). Those growing… |
| http://127.0.0.1:8765 | 10 | What was my most played track in 2025? | 16633.3 | 18053.8 | 1 | no | # Your most-played track of 2025 **"Au Pays du Cocaine" — Geese, 26 plays** That's the top of a very flat year. Context: \| \| \| \|---\|---\| \| Plays \| 26 (0.12% of … |
| http://127.0.0.1:8765 | 11 | How many plays did I have in 2019? | 14187.1 | 15013.3 | 1 | no | **39,491 plays in 2019** — re-verified just now against `listening_history`, and it matches the memory note exactly. \| Metric \| 2019 \| \|---\|---\| \| Plays \| 39,49… |
| http://127.0.0.1:8765 | 12 | So did I listen to more music in 2025 or in 2019? | 54903.9 | 56466.8 | 1 | no | # 2019 — decisively. 2025 only wins on breadth. I re-ran both years side by side (and pulled the full year-by-year table while I was in there): \| Metric \| 2019 … |
| https://spotrecap.com | 1 | How many plays do I have in total? | 17216.4 | 19113.1 | 1 | no | **272,542 total plays** — across **54,436 distinct tracks**. Verified straight from your `listening_history` table (272,542 rows, no estimation). That's roughly… |
| https://spotrecap.com | 2 | What were my top 5 artists in 2022? | 32304.1 | 33588.9 | 1 | no | ## Your Top 5 Artists of 2022 \| # \| Artist \| Plays \| Minutes \| \|---\|--------\|-------\|---------\| \| 1 \| **The Smiths** \| 495 \| 1,366.7 \| \| 2 \| **Viagra Boys** \| 3… |
| https://spotrecap.com | 3 | and what about 2019? | 47738.7 | 50771.0 | 1 | no | ## Your Top 5 Artists of 2019 \| # \| Artist \| Plays \| Distinct tracks \| Hours \| \|---\|--------\|-------\|-----------------\|-------\| \| 1 \| **CYNE** \| 546 \| 75 \| 19.5… |
| https://spotrecap.com | 4 | What were my top 5 artists in 2025? | 66513.0 | 67568.0 | 1 | no | ## Your Top 5 Artists of 2025 \| # \| Artist \| Plays \| Minutes \| \|---\|--------\|-------\|---------\| \| 1 \| **Young Dolph** \| 240 \| 378.0* \| \| 2 \| **The Weeknd** \| 14… |
| https://spotrecap.com | 5 | Compare my 2022 and 2025 listening. | 54038.3 | 55574.7 | 1 | no | Fixing the top-artists query (window function needed a subquery), and pulling genre composition. <｜DSML｜ calls> <｜DSML｜ invoke name="query_database_sql"> <｜DSML… |
| https://spotrecap.com | 6 | What genres do I listen to most? | 55195.1 | 56751.5 | 1 | no | ## Your most-played genres (all-time) Tags exist for 3,142 of the 12,844 artists in your history, covering **170,764 of 272,542 plays (62.7%)**. Ranked by plays… |
| https://spotrecap.com | 7 | repeat the first thing you told me | 8362.8 | 9635.2 | 1 | no | Your first question was **"How many plays do I have in total?"** — and my answer was: **272,542 total plays**, across **54,436 distinct tracks** — verified dire… |
| https://spotrecap.com | 8 | How many plays did you just say I have in total? | 5968.0 | 6584.4 | 1 | no | **272,542 total plays** — that's the figure I gave in my very first answer and repeated just now, across **54,436 distinct tracks**. It's also the number corrob… |
| https://spotrecap.com | 9 | Which artists did I listen to more in 2025 than in 2022? | 26459.1 | 27978.6 | 1 | no | ## Artists you played more in 2025 than 2022 **2,847 artists** got more plays in 2025 — but that headline is mostly churn: **2,423 of them had zero plays in 202… |
| https://spotrecap.com | 10 | What was my most played track in 2025? | 18104.2 | 19470.5 | 1 | no | ## Your most-played track of 2025: "Au Pays du Cocaine" — Geese **26 plays**, 49.0 minutes total. It's the #1 under raw play counts, and it matches the entry in… |
| https://spotrecap.com | 11 | How many plays did I have in 2019? | 15277.3 | 16318.5 | 1 | no | ## 2019: **39,491 plays** Verified straight from `listening_history`: \| Metric \| 2019 \| \|---\|---\| \| Total plays \| **39,491** \| \| Distinct tracks \| 9,359 \| \| Hou… |
| https://spotrecap.com | 12 | So did I listen to more music in 2025 or in 2019? | 29744.1 | 31243.2 | 1 | no | ## Short answer: **2019 — by about 76%** \| Metric \| 2019 \| 2025 \| Winner \| \|---\|---\|---\|---\| \| Plays \| **39,491** \| 22,413 \| 2019 (1.76×) \| \| Hours listened \| *… |
| https://spotrecap.cloud | 1 | How many plays do I have in total? | — | 81.9 | 0 | no | — |
| https://spotrecap.cloud | 2 | What were my top 5 artists in 2022? | 16042.5 | 19242.2 | 41 | no | Your top 5 artists in 2022: \| # \| Artist \| Plays \| Minutes listened \| \|---\|--------\|-------\|------------------\| \| 1 \| The Smiths \| 417 \| 1,354.7 \| \| 2 \| Viagra … |
| https://spotrecap.cloud | 3 | and what about 2019? | 23770.6 | 30648.7 | 114 | no | Here's 2019 — with one important caveat: the ranking flips depending on whether you count only **meaningful plays** (>30s) or **every play including quick skips… |
| https://spotrecap.cloud | 4 | What were my top 5 artists in 2025? | 16330.9 | 24545.3 | 154 | no | Here's 2025 — same caveat as 2019, since the ranking shifts depending on the counting method. **Meaningful plays (>30s):** \| # \| Artist \| Meaningful plays \| Min… |
| https://spotrecap.cloud | 5 | Compare my 2022 and 2025 listening. | 29024.1 | 57039.3 | 272 | no | Now let me add a couple of behavioral dimensions — how much of each year was genuinely new music, and when you listened.## 2022 vs 2025 — the core numbers \| Met… |
| https://spotrecap.cloud | 6 | What genres do I listen to most? | 14065.5 | 48803.0 | 33 | no | Found it — `artists.genres` exists. Let me weight it by actual listening.`genres` is jsonb, not a native array — switching to `jsonb_array_elements_text`. Cover… |
| https://spotrecap.cloud | 7 | repeat the first thing you told me | 8845.9 | 12749.7 | 58 | no | My first answer in this chat was your **2022 top 5 artists**: \| # \| Artist \| Plays \| Minutes listened \| \|---\|--------\|-------\|------------------\| \| 1 \| The Smit… |
| https://spotrecap.cloud | 8 | How many plays did you just say I have in total? | 11181.5 | 14254.4 | 35 | no | I actually didn't state a total in this conversation — nothing I said above referenced an all-time play count. But the number in my stored notes about you is **… |
| https://spotrecap.cloud | 9 | Which artists did I listen to more in 2025 than in 2022? | 32718.8 | 45995.9 | 256 | no | Yes — 60 artists gained plays, and here's the breakdown. (Side note: the total I quoted last turn checks out — 272,542 plays, 54,436 distinct tracks, Feb 2009 →… |
| https://spotrecap.cloud | 10 | What was my most played track in 2025? | 14304.1 | 20693.6 | 113 | no | **"Au Pays du Cocaine" by Geese** — 26 plays in 2025, 49.0 minutes. That matches what's in your listening notes. Top 5 of 2025 by plays: \| # \| Track \| Artist \| … |
| https://spotrecap.cloud | 11 | How many plays did I have in 2019? | 21377.1 | 33685.6 | 137 | no | **39,493 plays in 2019** — your highest-volume year on record, and the source of the 39,491 figure in my notes (off by 2; the database says 39,493). \| 2019 metr… |
| https://spotrecap.cloud | 12 | So did I listen to more music in 2025 or in 2019? | 11040.4 | 25880.6 | 136 | no | Quick check for the hours side of the comparison:**2019 — and it's not close.** Same query on all three years: \| Metric \| 2019 \| 2025 \| 2019 vs 2025 \| \|---\|---\|… |

**Coherence result:** local 12/12 answers, spotrecap.com 12/12, spotrecap.cloud 11/12 — **no answer on any base contained a lost-context phrase**, and both named follow-ups answered coherently:
- `and what about 2019?` → local: top-5 artists of 2019 table; com: "Your Top 5 Artists of 2019"; cloud: 2019 ranking with caveat.
- `repeat the first thing you told me` → local: "You have **272,542 plays** in total."; com: first question + answer; cloud: "My first answer in this chat was your **2022 top 5 artists**…" (correct for cloud's transcript, because cloud turn 1 failed at transport level, see below).
- Cloud's only failed turn is **turn 1**: HTTP 200 then `RemoteProtocolError: peer closed connection without sending complete message body (incomplete chunked read)` after 81.9 ms — zero events, zero `done`.

## Per-base observations

**Local `http://127.0.0.1:8765`** (baseline build, 07:16–07:26 UTC)
- Simple p50 **14.77 s**, p95 **32.34 s**; first event p50 **46 ms**, first text p50 **13.23 s**; 1 text frame per turn; 3–4 tool calls.
- Complex: **54.6 s**, 11 tool calls, 1 text frame, 21 status frames (17 identical).
- Long thread total **362.4 s** (~30 s/turn), 43 tool calls, 12/12 coherent; t6 leaked raw DSML markup.
- Memory: **61.6 s**, 7 tool calls, 1 text frame; normal provider/model `deepseek-v4.1-flash / opencode_go`.
- `provider=litellm, model=gemini-fast`: **4.39 s**, 200, `meta.model=gemini-fast`, `meta.provider=litellm`, text present — override works.
- `show_sql=true`: **no `sql` frame** (intent took the analytics path; `tool_call` present, `sql_events=0`).
- *Answer drift within the thread:* local `long t5` opens "**First, a correction:** a fresh query pass this turn gives slightly different numbers than the ones I quoted earlier in this session (I had 2022's Smiths at 495 plays and 1,078.2 hours; 2025's Young Dolph at 240). The figures below are from a clean, re-verified run against `listening_history` and supersede those" — the context is remembered, but the figures quoted at turns 2/4 are revised at turn 5 rather than reused.
- *Post-baseline note:* a re-check at ~07:55 UTC of the same simple question on :8765 streamed **31 `text` frames** and no status frames, i.e. a newer build is now live on the local server; the numbers above are the pre-change baseline captured by the harness run before that.

**`https://spotrecap.com`** (07:26–07:39 UTC)
- Simple p50 **8.82 s**, p95 **15.01 s**; first event p50 **904 ms**, first text p50 **7.19 s**; 1 text frame.
- Complex: **46.2 s**, 7 tool calls, 1 text frame, 13 identical status repeats; **R1 failure** (raw DSML create_playlist markup).
- Long: 12/12 coherent, worst status repeat 23×; t5 leaked raw DSML.
- Memory: 26.0 s; override: 6.04 s ok; `show_sql=true`: no `sql` frame.

**`https://spotrecap.cloud`** (07:27–07:46 UTC)
- Simple p50 **17.99 s**, p95 **19.89 s**; first event p50 **15.45 s** (a single `intent` frame — no status beats), first text 15.46 s; 1 text frame.
- Complex: **88.7 s**, 11 tool calls; answer admits Spotify rate limit; `tracks` + `player` artifacts.
- Long: 11/12 turns answered (t1 transport drop), **1,349 text frames across the 12 turns** (token streaming active), 0 error frames; 12/12 turns free of raw markup.
- Memory: 44.5 s; override: 5.46 s ok; `show_sql=true`: no `sql` frame.
- *Timing note:* cloud's simple/complex runs (07:27–07:32 UTC) arrived as one `text` frame with no status events, while its long-thread run (07:40–07:46 UTC) streamed token-by-token (up to 272 text frames on a turn) and never emitted status frames. The two behaviors point at a build rollout during the measurement window, so treat cloud's streaming/status numbers as a borderline snapshot with the run time attached.

## Key baseline gaps (for the before/after comparison)

| # | Gap | Evidence (this run) |
|---|---|---|
| 1 | Text is not token-streamed on local/com | 1 `text` frame per turn on local and spotrecap.com; first text ≈ total |
| 2 | First visible frame is fast, but first *text* is slow | local first event 46 ms vs first text 13.2 s p50; complex first text 53.0 s |
| 3 | Raw model tool-call markup leaks into answers (R1) | local long t6; spotrecap.com complex + long t5 (`<｜DSML｜` …) |
| 4 | Repeated identical status beats, unbounded (T4) | up to 24× `Almost there…` on local long t5, 23× on com long t4 |
| 5 | `show_sql=true` returns no `sql` frame for analytics questions | `sql_events=0` on all three bases |
| 6 | Cloud transport drop on a live turn | `long t1` `RemoteProtocolError` after 81.9 ms, no events |
| 7 | Memory question is the slowest simple probe | local 61.6 s, cloud 44.5 s, 7 / 3 tool calls |
| 8 | Playlist turn can partially fail (429) and the answer does admit it (R2 OK) | local complex `429 QUOTA_EXCEEDED`, `added_count: 0`; cloud complex "blocked by Spotify rate limit" |
