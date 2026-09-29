# Listening sessions — the definition, and where it shows

Roadmap item **C-10**. v2 shipped session analytics and left them unexposed; this is the definition
they are computed with, the two surfaces that now show them, and the evidence behind both.

## The definition, in one paragraph

Order the plays of the window by `(ts, id)`. Walk them in that order and **start a new session
whenever the pause before a play is strictly longer than the threshold** — so a pause of *exactly*
the threshold stays inside the session that is already running, and one second more starts the next.
The window is the trailing *N* days (90 by default). A session is therefore a run of plays with no
long pause in it, and it is named by the instant its own first play happened.

The rule is written **once**, as SQL, in `src/spotify_ai/db/queries.py`:

| What | Where |
|---|---|
| The rule itself (the islands CTE) | `db/queries.py` → `SESSION_ISLAND_CTES` |
| One session's plays, in order | `db/queries.py` → `get_session_plays()` |
| The summary, the openers, the detail | `services/insight_service.py` (`sessions`, `session_openers`, `session_detail`) |
| The address token | `analytics/cursor.py` → `encode_session_address` / `decode_session_address` |
| The tests that pin it | `tests/test_listening_sessions.py` |

`SESSION_ISLAND_CTES` is interpolated by all three session queries — the summary, the openers and the
detail — so no surface can disagree with another about where a session ends. A test asserts the
predicate is not restated anywhere else.

## The threshold is configurable

| Knob | Where | Range |
|---|---|---|
| Deployment default | `LISTENING_SESSION_GAP_MINUTES` (`Settings.listening_session_gap_minutes`) | any int; **30** when unset |
| One request | `?gap_minutes=` on `/api/insights/sessions`, `/api/insights/session` and `/insights/session` | 5…240 (`SESSION_GAP_FLOOR` … `SESSION_GAP_CEILING`) |

Both bounds are real, which is why they are enforced rather than documented: a 1-minute gap cuts
every pause into its own session, and a 240-minute one calls an afternoon a single session. Measured
on the campaign's database (2026-09-28), the same 365 days cut at 30 minutes hold **824** sessions
and the same window cut at 120 minutes holds **519** — the threshold is not decoration.

The boundary is pinned from both sides, and against the real plays: the rule is re-derived in Python
in `tests/test_listening_sessions.py` (independently of the SQL), and `TestTheLiveDatabase` runs that
re-derivation and the SQL over the same 90 days of real plays and asserts they cut them into the
same number of sessions at gaps of 5, 30 and 60 minutes.

## Where it shows

- **The insight card** (`/insights`) reports the gap it used (`data-session-gap`) and lists the five
  longest sessions with links into the detail page.
- **`GET /api/insights/session?session=<address>`** — the plays of one session, in order, with the
  tracks repeated inside it. A session that no longer exists is a **404** (`{"status": "not_found"}`);
  an address this app never minted is a **422**.
- **`GET /insights/session?session=<address>`** — the page. It lists the session's plays **in the
  order they were heard**, each with the clock time it started, marks the ones played more than once
  inside the sitting, and states the definition it used (gap and window) in the header. A missing
  session is a 404 that says so; a database that could not be read renders the degraded banner
  instead, because "we could not look" and "it is not there" are different answers.

### A session's address is a token

A session is addressed by its start instant, handed out as an opaque base64url token (prefix `s1`)
rather than as a raw ISO string, for a concrete reason: an ISO offset contains `+`, and `+` in a
query string decodes as a space, so `?start=…T22:30:01+00:00` arrives as `…T22:30:01 00:00` and
parses as nothing. The token is copied from the card, survives a paste, and is validated on the way
back in (`InvalidCursor` on anything the app did not mint). This is the same convention C-5 and D-2
use for their paging cursors — see `analytics/cursor.py`.

## Limits, stated

- **The window is the trailing *N* days against the wall clock.** The first session of a window can
  therefore be a *fragment* of an earlier sitting: a session that started before the window opens
  begins, in the window, at the window's first play. Session counts move as the window slides.
- **A long session is truncated in the listing, visibly.** The detail page renders at most
  `SESSION_PLAYS_LIMIT` (500) plays and says so on the page (`data-session-truncated`) instead of
  quietly shortening the list. The all-time longest session holds 1,167 plays (measured 2026-09-28),
  so the cap is reachable; the count in the header is the session's own, always.
- **Nothing here is verified on the deployed URL.** The deploy is the owner's; every measurement
  below is against the Cloud SQL instance through the read-only proxy from this checkout.

## Measured (2026-09-28, read-only, this checkout)

```
live 90d : plays=476 sessions=34 avg_minutes=40.7 total_hours=23.0 longest=188.5 min / 60 plays
live 365d: nights_at_30min=824 sittings_at_120min=519
live longest (365d): start=2026-05-11T09:50:59+00:00 minutes=1620.5 plays=516
                     distinct=413 listed=500 repeats=43
```

Every number above is printed by `tests/test_listening_sessions.py` when it runs with `-s` against a
reachable database, except the all-time longest session in the limits above: that one comes from the
same `SESSION_ISLAND_CTES` with the window removed (`GROUP BY session_id ORDER BY plays DESC`), read
once through the proxy.  Nothing in this file is a projection — a reader can reproduce each line with
the query it names.
