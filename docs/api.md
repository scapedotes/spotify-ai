# The API — and the disposition of every key-only path (E-11)

The app serves two surfaces over the same data. The **pages** are rendered server-side (Jinja2 +
HTMX fragments) and their own JavaScript calls a small, allowlisted set of `/api/*` paths that the
auth middleware exempts for a proven same-origin request. Everything else under `/api/` needs the
**API key**. That second set is the programmatic API — and until E-11 nobody had written down what
it is for.

`KI-017` found **15 paths (17 method-paths)** that answered 401 to a browser-like request and were
called by no page: a surface that looks like a product API but is invisible to the product. E-11
decided each one. This file is the documentation half of that decision: it is what makes a
*"documented admin API"* verdict true rather than a restatement, it names each path's page twin or
in-repo consumer, and it states the rule a new endpoint has to follow so the next dead path cannot
appear unnoticed.

| Artefact | What it is |
|---|---|
| [`known-issues.md`](known-issues.md) → KI-017 → *Disposition (E-11)* | The verdicts, recorded next to the issue they close out |
| [`scripts/endpoint_verdicts.json`](../scripts/endpoint_verdicts.json) | The same verdicts, machine-readable: path, method-paths, verdict, evidence |
| [`scripts/check_doc_refs.py`](../scripts/check_doc_refs.py) | Check 7 asserts the table and the record agree, that the counts are 15/17, and that every verdict names a file that really exists and really carries the path |
| [`tests/test_endpoint_dispositions.py`](../tests/test_endpoint_dispositions.py) | Asserts each verdict against the live route table, and fails when a new key-only `/api/` path appears with no verdict |

**Nothing was deleted.** Each of the fifteen had either a page twin (the same numbers reach a page
through a fragment rendered server-side) or an in-repo consumer; none was dead weight on its face.
Deleting a working read endpoint that the generated client and `scripts/validate_api.py` both carry
would have removed the app's programmatic surface to satisfy a count.

## The auth model these paths live in

- **The key.** `X-API-Key: <key>` or `Authorization: Bearer <key>` on every path below. Without it
  the answer is `401 {"detail":"Unauthorized"}` with `WWW-Authenticate: Bearer`. `api_key` is a
  setting, so an app started without one runs key-less — that is a developer choice, not a
  deployment posture.
- **What the key is not.** It is not the session cookie: `/signin` and the pages are the human
  surface and never carry the key. The two are independent by design, which is why these paths are
  reachable with the key alone and never from a page.
- **Rate limits.** Every `/api/*` request is charged to a `(category, client)` bucket —
  `analytics` (default), `chat`, `enrichment`, `login` — with per-category budgets. See
  `src/spotify_ai/api/security.py`.
- **The three verdicts.** *documented admin API* (kept, and documented here), *wired into the UI*
  (it became a page surface), *deleted* (gone from the app and from the generated client).

## 1. The analytics read API — 8 paths, 8 method-paths

The JSON twins of the dashboard and explore fragments. The pages get the same numbers by calling
`AnalyticsService` server-side; these paths are what a non-browser caller (a script, a phone, the
generated client) uses. Five of the eight — `top-artists`, `top-tracks`, `stats`, `genres` and
`platforms` — are probed by `scripts/validate_api.py` through the generated typed client; the other
three are the same aggregates the pages render, exposed for a key-holding caller.

| method-paths | returns | the page that renders the same data | verdict |
|---|---|---|---|
| `GET` `/api/top-artists` | artists ranked by plays, `period` + `limit` | dashboard `/dashboard/top-artists` | documented admin API |
| `GET` `/api/top-tracks` | tracks ranked by plays, `period` + `limit` | dashboard `/dashboard/top-tracks`, explore bar chart | documented admin API |
| `GET` `/api/stats` | plays, hours, unique artists/tracks for `from_date`…`to_date` | dashboard `/dashboard/stats-bar` (trailing window only) | documented admin API |
| `GET` `/api/genres` | play counts per genre tag, `period` | dashboard `/dashboard/genres`, explore bar chart | documented admin API |
| `GET` `/api/patterns/hourly` | listening volume per hour of day (lifetime) | explore heatmap `/explore/chart?chart_type=heatmap`, insights page | documented admin API |
| `GET` `/api/trends/daily` | daily plays, hours, skip rate over `days` | dashboard `/dashboard/daily-trend`, explore line chart | documented admin API |
| `GET` `/api/platforms` | per-platform listening metrics | explore and insights pages (server-side tables) | documented admin API |
| `GET` `/api/summary` | top artists, top tracks, lifetime totals, hourly patterns, platforms and the 30-day trend in one response | the dashboard page itself | documented admin API |

Why these are not the dead weight KI-017 suspected:

- **`/api/stats` takes parameters no fragment takes.** `from_date`/`to_date` are arbitrary
  (default: the current month), and the deploy runbook's own example call is
  `curl -H 'X-API-Key: …' …/api/stats?from_date=…&to_date=…` (`deploy/gcp/README.md`). It is the
  only way to ask the app about a date range that is not a trailing window.
- **`/api/summary` is a client-side shortcut.** The dashboard renders it server-side in one
  request; a key-holding client would otherwise assemble it from six calls.
- **The trailing `period` parameter is shared vocabulary.** `/api/*` accepts the same slugs as every
  page (`7d`/`30d`/`90d`/`1y`/`all`, or a day count) and resolves an unrecognised value to the
  default instead of a 422, so a stale link still returns numbers (`C-1`).
- **They are generated-client territory.** `spotify_ai.api_client` is generated from this app's own
  OpenAPI document and kept honest by [`tests/test_api_client.py`](../tests/test_api_client.py)
  (`I-9`); `scripts/validate_api.py` drives its typed methods, and `tests/test_api_client.py` proves
  that it does — so these paths have a checked-in caller, not just an audience.

## 2. The Spotify bridge's operator surface — 5 paths, 6 method-paths

The Appwrite broker owns the Spotify credentials; these paths are how the app and its operator talk
to it. `connect` is now the UI's own affordance (the "Connect Spotify" anchor in `base.html`) and is
a page surface in `api/security.py`: a top-level navigation carries no key, and a proven same-origin
one is exempted, so the button works in the browser. The remaining four act on the owner's token and
stay key-only, which is why the owner runs them by hand or through the deploy runbook.

| method-paths | does | verdict |
|---|---|---|
| `GET` `/api/spotify/connect` | 302 to the broker's login page (the Appwrite Function at `https://auth.lunaclone.me`) | wired into the UI |
| `GET` `/api/spotify/broker-status` | broker configured/token state plus the granted/missing table for the scopes `A-11` needs | documented admin API |
| `GET` `/api/spotify/me` | calls Spotify `/v1/me` with the stored token — the token sanity check | documented admin API |
| `GET` + `POST` `/api/spotify/refresh` | refreshes the stored access token | documented admin API |
| `GET` `/api/spotify/sync-status` | the sync engine's state; the same handler as `/api/spotify/playlists/sync-status`, inside the playlist prefix the UI owns | documented admin API |

`README.md`'s *Spotify authentication* section names `connect`, `broker-status` and `me`; the two
remaining paths are covered here. The playlist buttons on the recommend page use
`/api/spotify/playlists/export` and `/api/spotify/playlists/trigger-sync`, which are page surfaces —
so the older `/api/spotify/refresh` and `/api/spotify/sync-status` stay on the operator side rather
than becoming a second, redundant UI path.

## 3. Data rights — 1 path, 2 method-paths

| method-paths | does | verdict |
|---|---|---|
| `GET` `/api/gdpr/data` | exports every table the app owns as JSON | documented admin API |
| `DELETE` `/api/gdpr/data` | erases every row the app owns, in dependency order, after writing an audit row that survives it | documented admin API |

Deliberately never a page affordance: the GET response is the owner's whole dataset and the DELETE
is irreversible, so both stay behind the key. The table list and the order live in
`src/spotify_ai/services/data_lifecycle.py`; `tests/test_gdpr_routes.py` covers both directions and
`tests/test_data_lifecycle.py` proves the erasure removes the rows and leaves the audit row that
records it (`lifecycle.data_erasure_log`, migration `021`).

## 4. Wired into the UI — 1 path

| method-paths | does | verdict |
|---|---|---|
| `GET` `/api/search` | one ranked search across tracks, artists, albums and playlists | wired into the UI |

E-9 took this path out of the sweep's column: the library header on `insights.html` is its caller
(`src/spotify_ai/web/static/js/search.js`), and `UI_API_PREFIXES` in `api/security.py` makes it a
page surface, so the browser's own fetch carries no key. `tests/test_search.py` asserts the wiring;
`tests/test_endpoint_dispositions.py` asserts that the verdict is still true.

## After the sweep — key-protected paths that came later, on purpose

These are key-only and used by no page as well, but they were added **after** the 2026-09-26 sweep
that produced KI-017's fifteen, and each is key-only by design. They are listed so the record is
complete: a key-only path that is neither in the disposition record nor here fails
`tests/test_endpoint_dispositions.py`.

| method-paths | why it is key-only |
|---|---|
| `GET` `/api/spotify/capabilities` | `A-11` owner instrumentation: which affordances the measured scopes enable, and the stated reason for each one that is hidden |
| `GET` `/api/spotify/scope-probe` | `A-11` owner diagnostic: refresh the token, call `/v1/me`, report the granted scopes that came back |
| `POST` `/api/system/learning/run/{job}` | the learning loop's job trigger — the same-origin exemption covers GET/HEAD only, so no page can fire a job |
| `GET` `/api/system/traces` | `I-13` observability: the in-process request-trace ring, an operator read |
| `GET` `/api/system/trace/{correlation_id}` | `I-13` observability: one trace by correlation id |
| `GET` `/api/system/cost` | `H-8` cost guardrail: the month's spend against the budget, which thresholds have fired and whether the brake is engaged — an operator/alerting read; the weekly digest renders its own cost line |
| `POST` `/api/ingest/sync-now` | `R1` manual ingest trigger for operators and scripts; key-only because the same-origin exemption covers GET/HEAD only, and the UI's Sync now button posts to `/ingest-health/sync-now` instead |
| `GET` `/api/platforms/families` | platform usage grouped into device families, the JSON twin of the explore page's platform split; probed by `scripts/qa_api_probe.py`, key-only because no page calls it directly |
| `GET` `/api/system/build` | operator read: build date, roadmap progress and the critic gate; probed by `scripts/qa_api_probe.py` and `scripts/qa_compare_origins.py`, key-only because no page calls it |

## 5. The live player and the chat's action surface — 5 player paths

The campaign that turned the app from a viewer into a controller. Every one of these is a **page
surface** (`api/security.py`'s `UI_API_PREFIXES`), because the browser's own player, cards and chat
are what call them; off a page they still need the API key.

| method | path | what it answers |
|--------|------|-----------------|
| `GET` | `/api/spotify/player/state` | what the active Connect device reports: track, progress, duration, shuffle, repeat, device list, and the controls that can land. `503 {reason: no_token}` when no credential exists, `403 {missing_scopes}` when the token cannot read the player, `502 {reason: read_failed}` when Spotify refused. |
| `GET` | `/api/spotify/player/devices` | the Connect devices plus `active_id`, so the UI can offer a transfer instead of a play that would target nothing. |
| `POST` | `/api/spotify/player/command` | one transport action — `play`, `pause`, `next`, `previous`, `seek`, `volume`, `transfer`, `queue`, `play_uri`, `shuffle`, `repeat`. It issues the modify call and **then reads the device back**; the response's `agrees` is that read-back's verdict, so a UI built on it never draws a state the device did not enter. `422 {reason: unknown_action | bad_parameters}` for a request it cannot honour. |
| `GET` | `/api/spotify/player/token` | the access token the Web Playback SDK needs, plus the granted-scope map and whether `streaming` is among them — the SDK is bootstrapped only when it is. |
| `GET` | `/api/spotify/player/features?spotify_id=` | the local audio features for one track and the five radar values derived from them, or `404 {reason: no_audio_features}` — never an invented shape. |

The chat reaches the same capability through its tools (`control_playback`, `create_spotify_playlist`,
`find_tracks`) rather than through HTTP, and an in-chat playlist is created by
`POST /v1/users/{user_id}/playlists` + chunked track insertion. A name that does not resolve is refused
(`track_not_found`, `unresolved_tracks`), never substituted.

## Adding an endpoint: the rule E-11 leaves behind

A new `/api/` method-path that needs the key and is called by no page must arrive with a verdict:

1. add the row to this file (which page renders the same data, or which consumer calls it), and
2. add the entry to `scripts/endpoint_verdicts.json` and to KI-017's disposition table.

Skip either and `tests/test_endpoint_dispositions.py::test_every_key_protected_api_path_has_a_disposition`
fails with the path in the message, and `scripts/check_doc_refs.py` fails when the table and the
record disagree. That is the mechanism KI-017 asked for: the next dead endpoint shows up as a red
test instead of as a 401 nobody notices.

## What is not proved here

The sweep and these verdicts are measured on the **local** app and the local database. No verdict
was checked against the deployed revision — the deployed half of the roadmap's criteria stays with
the owner, and `scripts/validate_api.py` run against the deployed URL is what would close it.
