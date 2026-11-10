/* =========================================================================
   Spotify AI Analytics — service worker (roadmap item B-3)
   =========================================================================
   Conservative, explicit cache policy.  The documented fear is stale HTML:
   a cached dashboard that keeps showing yesterday's numbers, or a page that
   survives a deploy.  So this worker stores ASSETS ONLY.

     · install      — precache the app shell: the stylesheets, the chat
                      script, the manifest, the favicon and the icons.
                      Nothing else, and nothing that is not under /static/.
     · navigation   — network first, with a cached copy as the fallback and a
                      minimal offline notice when there is none.  An HTML
                      response is NEVER written to the cache: not from a
                      navigation, not from a fragment swap, not from /api/.
     · static asset — cache first, refreshed in the background, and only for
                      the allow-listed extensions below.
     · /api/ and everything else — network only: no respondWith(), so the
                      worker is invisible to the API.

   KI-025 · served from /sw.js — the URL root — by spotify_ai/api/main.py, so
   the browser gives it the scope "/" and the navigation branch below is live.
   It used to be fetched from /static/sw.js, whose scope was /static/, which
   left every navigation path dormant.  The response is sent with
   Service-Worker-Allowed: / and Cache-Control: no-cache.

   Shipping a new cache is a version bump and nothing else: change
   CACHE_VERSION, redeploy, and the browser revalidates this script on the next
   visit, sees a different body, installs the new worker whose activate deletes
   every `spotify-ai-shell-*` cache that is not the current name.  Nothing
   cached is reused across a bump.

   What the app can do offline, stated plainly (KI-025, B-4).  Every page this
   app draws is rendered per request from live analytics, and this worker still
   refuses to store a document — so offline, a navigation gets the *app shell*
   ``renderOfflineShell()`` draws below, not a cached page and not a browser
   error page.  The shell is the real chrome: the cached stylesheets, the tab
   bar, the connection state saying "offline", and every data surface this
   worker knows about named one by one as unavailable.  B-3 served a bare "You
   are offline" notice here; the roadmap's B-4 is what asked for the shell, its
   navigation and its list of what is missing.

   That list is a copy of ``src/spotify_ai/web/surfaces.py``'s registry, and it
   has to be: this file is static and cannot import Python.  The copy is pinned
   — ``tests/test_offline_states.py`` fails when the two disagree, in either
   direction — so a surface added to a page cannot quietly go missing from the
   offline shell.  It is still not an offline *app*: the shell names what is
   unavailable rather than pretending to draw it.
   ========================================================================= */

const CACHE_PREFIX = 'spotify-ai-shell';
/* v6 · campaign wave 2 (L1).  The shell grew a whole layer of root-mounted
   chrome — the install card (pwa.css/pwa.js), the player (player.*), the chat
   play bar (chat-player.*), the debug console and the write-path scripts
   (store, memory-pill, chat-playlist-card).  A phone that had visited before
   would have served v5's shell next to a network-fetched pwa.css: the install
   card would have been unstyled and the player's own classes missing.  Bump
   this whenever an asset in PRECACHE_URLS changes: cache-first never
   revalidates on its own. */
const CACHE_VERSION = '6';
const CACHE_NAME = `${CACHE_PREFIX}-v${CACHE_VERSION}`;

/* The app shell.  Every entry is a static file under /static/, so a typo
   fails the install loudly instead of poisoning the cache with a page. */
/* The redesign's layer — studio.css — was missing from this list in v4: the
   page's whole header/tab-bar layout is described by it, so the shell could not
   even be laid out, not just left unstyled. */
const PRECACHE_URLS = [
  '/static/css/design-tokens.css',
  '/static/css/components.css',
  '/static/style.css',
  '/static/css/studio.css',
  /* v6 · shell chrome that mounts on every page.  Without these the offline
     shell (and a first load straight after install) would render the player,
     the chat play bar and the install card with no styling at all. */
  '/static/css/pwa.css',
  '/static/css/player.css',
  '/static/css/chat-player.css',
  '/static/css/debug.css',
  '/static/js/shell.js',
  '/static/chat.js',
  '/static/js/chat-sheet.js',
  '/static/js/connection.js',
  '/static/js/surface-state.js',
  '/static/js/store.js',
  '/static/js/player.js',
  '/static/js/pwa.js',
  '/static/js/debug-console.js',
  '/static/js/chat-player.js',
  '/static/js/chat-playlist-card.js',
  '/static/js/memory-pill.js',
  '/static/favicon.svg',
  '/static/icons/icon.svg',
  '/static/icons/icon-192.png',
  '/static/icons/icon-512.png',
  '/static/icons/icon-maskable-512.png',
  '/static/manifest.webmanifest',
];

/* Path prefixes that are never intercepted with a cached answer. */
const NEVER_CACHE_PREFIXES = ['/api/'];

/* The only extensions an asset response may be written to the cache with.
   There is deliberately no '.html' or '.htm' here: every page in this app is
   rendered per request from live analytics, so a stored document would go
   stale the moment the data moved. */
const CACHEABLE_ASSET_EXTENSIONS = [
  '.css',
  '.js',
  '.svg',
  '.png',
  '.webmanifest',
  '.ico',
  '.woff2',
];

/* ── B-4 · what the offline shell draws ───────────────────────────────── */

/* The tab bar's five destinations — the same five ``base.html`` renders, in
   the same order, so the shell's navigation is the app's navigation.
   ``tests/test_offline_states.py`` parses both and fails when they diverge. */
const SHELL_DESTINATIONS = [
  { href: '/', label: 'Home' },
  { href: '/library', label: 'Library' },
  { href: '/discover', label: 'Discover' },
  { href: '/chat', label: 'Chat' },
  { href: '/memory', label: 'You' },
];

/* Every data surface this app draws, from ``web/surfaces.py``.  The shell names
   each one as unavailable rather than leaving the owner to guess what is
   missing and what is merely slow.  Same pin, same test. */
const OFFLINE_SURFACES = [
  { name: 'stats-bar', label: 'Lifetime totals' },
  { name: 'streak', label: 'Listening streak' },
  { name: 'top-artists', label: 'Top artists' },
  { name: 'top-tracks', label: 'Top tracks' },
  { name: 'genres', label: 'Genre mix' },
  { name: 'daily-trend', label: 'Daily trend' },
  { name: 'platforms', label: 'Platform breakdown' },
  { name: 'hourly-heatmap', label: 'Hourly heatmap' },
  { name: 'listening-clock', label: 'Listening clock' },
  { name: 'tempo-breakdown', label: 'Tempo breakdown' },
  { name: 'mood-map', label: 'Mood map' },
  { name: 'sound-radar', label: 'Recent-sound radar' },
  { name: 'explore-chart', label: 'Explorer chart' },
  { name: 'history', label: 'Playback history' },
  { name: 'ingest-health', label: 'Ingest health' },
  { name: 'similar-songs', label: 'Similar songs' },
  { name: 'genre-explore', label: 'Genre playlist' },
  { name: 'releases', label: 'Releases' },
  { name: 'unknown-tracks', label: 'Unknown tracks' },
  { name: 'create-similar', label: 'Create similar' },
  { name: 'mood-dj', label: 'Mood DJ' },
  { name: 'now-playing', label: 'Now playing' },
];

function isNeverCached(pathname) {
  return NEVER_CACHE_PREFIXES.some(function (prefix) {
    return pathname.startsWith(prefix);
  });
}

function isCacheableAsset(request, url) {
  if (request.mode === 'navigate') return false;
  if (request.method !== 'GET') return false;
  if (isNeverCached(url.pathname)) return false;
  if (!url.pathname.startsWith('/static/')) return false;
  const accept = request.headers.get('accept') || '';
  if (accept.indexOf('text/html') !== -1) return false;
  return CACHEABLE_ASSET_EXTENSIONS.some(function (extension) {
    return url.pathname.endsWith(extension);
  });
}

/* ── install ──────────────────────────────────────────────────────────── */

self.addEventListener('install', function (event) {
  event.waitUntil(
    caches
      .open(CACHE_NAME)
      .then(function (cache) {
        return cache.addAll(PRECACHE_URLS);
      })
      .then(function () {
        return self.skipWaiting();
      })
  );
});

/* ── activate: retire every older version of this shell ───────────────── */

self.addEventListener('activate', function (event) {
  event.waitUntil(
    caches
      .keys()
      .then(function (names) {
        return Promise.all(
          names.map(function (name) {
            if (name.startsWith(CACHE_PREFIX) && name !== CACHE_NAME) {
              return caches.delete(name);
            }
            return Promise.resolve(false);
          })
        );
      })
      .then(function () {
        return self.clients.claim();
      })
  );
});

/* ── fetch ────────────────────────────────────────────────────────────── */

self.addEventListener('fetch', function (event) {
  const request = event.request;
  const url = new URL(request.url);

  /* Cross-origin (the htmx CDN) and /api/ get no respondWith() at all. */
  if (url.origin !== self.location.origin) return;
  if (isNeverCached(url.pathname)) return;
  if (request.method !== 'GET') return;

  if (request.mode === 'navigate') {
    event.respondWith(networkFirst(request));
    return;
  }

  if (isCacheableAsset(request, url)) {
    event.respondWith(cacheFirst(request));
  }
});

/* HTML: always ask the network, and never store the answer.
   `cache: 'no-store'` on purpose: a navigation to an authenticated page must
   not be answered out of the browser's own HTTP cache either, or the owner
   could still be shown a page rendered for an earlier session.  The request
   goes to the network or it fails; failure falls through to the offline
   notice, never to a stored document. */
function networkFirst(request) {
  return fetch(request, { cache: 'no-store' }).catch(function () {
    return caches.match(request).then(function (cached) {
      return cached || offlineNotice();
    });
  });
}

/* Shell assets: serve the copy, *then* refresh it in the background.

   The refresh is the safety net for the version bump.  Cache-first alone means
   a deploy that forgot to bump CACHE_VERSION leaves every returning browser on
   the old stylesheet until the next bump — which is exactly how the redesign
   shipped half-styled to a phone.  Stale-while-revalidate turns that failure
   into one stale load instead of an indefinite one. */
function cacheFirst(request) {
  return caches.match(request).then(function (cached) {
    if (cached) {
      fetch(request)
        .then(function (response) {
          if (!response || response.status !== 200 || response.type === 'opaque') return;
          caches.open(CACHE_NAME).then(function (cache) {
            cache.put(request, response.clone());
          });
        })
        .catch(function () {});
      return cached;
    }
    return fetch(request).then(function (response) {
      if (!response || response.status !== 200 || response.type === 'opaque') {
        return response;
      }
      const copy = response.clone();
      caches.open(CACHE_NAME).then(function (cache) {
        cache.put(request, copy);
      });
      return response;
    });
  });
}

function offlineNotice() {
  return new Response(renderOfflineShell(), {
    status: 200,
    headers: { 'Content-Type': 'text/html; charset=utf-8' },
  });
}

/* B-4 · the app shell, drawn with no network.

   It is a real page, not a notice: the same stylesheets the precache holds (so
   it arrives already styled), the tab bar, the connection state, and one line
   per data surface that cannot be read.  Every surface it lists carries
   `data-surface-state="error"`, which is the same contract the server-rendered
   surfaces use — a region that cannot be read says so.

   `networkFirst` is what calls this, through `offlineNotice()`: that name is
   B-3's published entry point and stays the call site. */
function renderOfflineShell() {
  const navigation = SHELL_DESTINATIONS.map(function (destination) {
    return (
      '<a class="tabbar-link" href="' + destination.href + '">' +
      '<span class="tabbar-label">' + destination.label + '</span>' +
      '</a>'
    );
  }).join('');

  const unavailable = OFFLINE_SURFACES.map(function (surface) {
    return (
      '<li class="offline-surface" data-surface="' + surface.name + '" ' +
      'data-surface-state="error">' + surface.label + '</li>'
    );
  }).join('');

  return (
    '<!doctype html><html lang="en" data-theme="dark" data-connection-state="offline">' +
    '<head><meta charset="utf-8">' +
    '<meta name="viewport" content="width=device-width, initial-scale=1">' +
    '<title>Offline — Spotify AI Analytics</title>' +
    '<link rel="stylesheet" href="/static/css/design-tokens.css">' +
    '<link rel="stylesheet" href="/static/css/components.css">' +
    '<link rel="stylesheet" href="/static/style.css">' +
    '</head><body data-offline-shell>' +
    '<main class="main-content" id="main-content">' +
    '<div id="connection-status" class="ui-connection-status" ' +
    'data-connection-status data-connection-state="offline" ' +
    'role="status" aria-live="polite">' +
    '<span class="ui-connection-dot" aria-hidden="true"></span>' +
    '<span class="ui-connection-label">You are offline</span>' +
    '<span class="ui-connection-detail">This is the app shell from the cache. ' +
    'Every number in this app is read live from the analytics database, so ' +
    'nothing below can be filled in until the connection comes back.</span>' +
    '</div>' +
    '<div class="ui-banner ui-banner-warning" role="status" ' +
    'data-testid="offline-unavailable">' +
    '<strong>Unavailable while offline</strong>' +
    '<p>These regions are read live and cannot be cached. They are not empty ' +
    'and they are not zero: they are unknown until you are back online.</p>' +
    '<ul class="offline-surfaces">' + unavailable + '</ul>' +
    '<p><a href="/">Try again</a></p>' +
    '</div>' +
    '</main>' +
    '<nav class="tabbar" data-testid="tabbar" aria-label="Primary navigation">' +
    navigation +
    '</nav>' +
    '</body></html>'
  );
}

/* ── message: let the page retire a waiting worker ──────────────────────

   install already calls skipWaiting(), so a waiting worker only appears when a
   browser ignored that (some Safari versions) or when a cached script was
   served.  ``pwa.js`` posts this after it has told the owner a new version is
   ready; the worker then activates on its own and the page reloads once, once.
   Nothing here touches the cache: it only moves the update forward. */
self.addEventListener('message', function (event) {
  const data = event.data;
  if (!data || data.type !== 'SKIP_WAITING') return;
  self.skipWaiting();
});
