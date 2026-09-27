# KI-025: the service worker is served from a scope it cannot serve

Registered defect: the worker is fetched from /static/sw.js, so its scope is /static/ - the
navigation paths (network-first HTML, cached fallback, the offline notice) are all dormant in
production. "Installable with a conservative cache policy" is accurate; "offline-capable" would not be.

Fix it so the registration is honest, and say what the app can actually do afterwards.

Ownership (yours alone this wave): src/spotify_ai/api/main.py (serve the same worker file from the
root - do NOT add routes to src/spotify_ai/web/pages.py, another agent owns that file this wave),
src/spotify_ai/web/static/sw.js, src/spotify_ai/web/templates/base.html, tests/test_pwa.py and any
test file you add. Nothing else.

Careful: an over-broad service worker is worse than a dormant one. Whatever you cache must never serve
a stale authenticated page to the owner, and a version bump must be the documented way to ship a new
cache. Follow the existing conservative policy rather than widening it silently.

Evidence required: the worker is fetched from the root with a scope that covers navigation (show the
real response headers and the scope the browser reports); a test pins the served path and scope; the
offline path is exercised (a real Chromium run in tests/e2e/ - never under tests/); and the update
path is stated: what happens on a version bump. Report the exact scope string and the header.
