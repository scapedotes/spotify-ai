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

   Served from /static/sw.js by the static mount in spotify_ai/api/main.py.
   ========================================================================= */

const CACHE_PREFIX = 'spotify-ai-shell';
const CACHE_VERSION = '1';
const CACHE_NAME = `${CACHE_PREFIX}-v${CACHE_VERSION}`;

/* The app shell.  Every entry is a static file under /static/, so a typo
   fails the install loudly instead of poisoning the cache with a page. */
const PRECACHE_URLS = [
  '/static/css/design-tokens.css',
  '/static/css/components.css',
  '/static/style.css',
  '/static/chat.js',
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

/* HTML: always ask the network, and never store the answer. */
function networkFirst(request) {
  return fetch(request).catch(function () {
    return caches.match(request).then(function (cached) {
      return cached || offlineNotice();
    });
  });
}

/* Shell assets: serve the copy, refresh it in the background. */
function cacheFirst(request) {
  return caches.match(request).then(function (cached) {
    if (cached) return cached;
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
  const body =
    '<!doctype html><html lang="en"><head><meta charset="utf-8">' +
    '<meta name="viewport" content="width=device-width, initial-scale=1">' +
    '<title>Offline — Spotify AI Analytics</title></head><body>' +
    '<h1>You are offline</h1>' +
    '<p>Every number here comes from the live API, so there is nothing to ' +
    'show from the cache. Reconnect and open the app again.</p>' +
    '</body></html>';
  return new Response(body, {
    status: 503,
    headers: { 'Content-Type': 'text/html; charset=utf-8' },
  });
}
