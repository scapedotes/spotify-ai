/* B-4 · harness that runs the real service worker's offline path.
 *
 * `tests/test_offline_states.py` asks for behaviour the worker's own text
 * cannot prove: that a navigation with no network answers with the app shell.
 * The script below loads `sw.js` in a bare V8 context with the three browser
 * globals it touches, dispatches a *navigation* fetch event through the
 * worker's own `fetch` listener with the network failing, and prints what came
 * back as JSON on stdout.
 *
 * It deliberately does not use a service-worker test framework: the worker has
 * no dependencies, and a harness that shares none of its text cannot drift from
 * it the way a mirror in Python would.
 *
 * Usage:  node tests/fixtures/sw_shell_probe.js src/spotify_ai/web/static/sw.js
 */

'use strict';

const fs = require('fs');
const vm = require('vm');

const ORIGIN = 'http://test';

/* The marker the fake cache holds for the shell's stylesheet: if a request for
   it is answered offline, this is what proves the answer came from the cache. */
const CACHED_ASSET_BODY = 'CACHED-STYLESHEET';

function cachedAsset(url) {
  return Promise.resolve(new Response(CACHED_ASSET_BODY, { status: 200 }));
}

function load(root) {
  const listeners = {};
  const sandbox = {
    URL: URL,
    Promise: Promise,
    console: console,
    Response: Response,
    caches: {
      open: function () {
        return Promise.resolve({ addAll: function () {} });
      },
      match: function (request) {
        /* The precache holds the shell's assets; a document never is. */
        return request.url.indexOf('/static/') === -1
          ? Promise.resolve(undefined)
          : cachedAsset(request.url);
      },
      keys: function () {
        return Promise.resolve([]);
      },
      delete: function () {
        return Promise.resolve(true);
      },
    },
    fetch: function () {
      return Promise.reject(new Error('network disabled'));
    },
    self: {
      location: { origin: ORIGIN },
      skipWaiting: function () {},
      clients: { claim: function () {} },
      addEventListener: function (type, handler) {
        (listeners[type] = listeners[type] || []).push(handler);
      },
    },
  };
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(root, 'utf8'), sandbox, { filename: 'sw.js' });
  return { sandbox: sandbox, listeners: listeners };
}

function navigationEvent() {
  const request = {
    url: ORIGIN + '/dashboard',
    method: 'GET',
    mode: 'navigate',
    headers: { get: function () { return 'text/html'; } },
  };
  let answer = null;
  const event = {
    request: request,
    respondWith: function (value) {
      answer = value;
    },
  };
  return { event: event, handled: function () { return answer; } };
}

function assetEvent(pathname, accept) {
  const request = {
    url: ORIGIN + pathname,
    method: 'GET',
    mode: 'no-cors',
    headers: { get: function () { return accept; } },
  };
  let answer = null;
  const event = {
    request: request,
    respondWith: function (value) {
      answer = value;
    },
  };
  return { event: event, handled: function () { return answer; } };
}

(async function main() {
  const sw = process.argv[2];
  const loaded = load(sw);
  const api = vm.createContext(loaded.sandbox);

  const nav = navigationEvent();
  const fetchListeners = loaded.listeners['fetch'] || [];
  fetchListeners.forEach(function (handler) {
    handler(nav.event);
  });
  const answered = nav.handled();
  const shell = answered === null ? '' : await (await answered).text();

  /* The other half of "cache-first": with the network failing, the shell's own
     stylesheet must still be answered — from the precache, not the network. */
  const asset = assetEvent('/static/style.css', 'text/css');
  fetchListeners.forEach(function (handler) {
    handler(asset.event);
  });
  const assetAnswer = asset.handled();
  const assetBody =
    assetAnswer === null ? '' : await (await assetAnswer).text();

  const report = {
    cache_version: vm.runInContext('CACHE_VERSION', api),
    precache: vm.runInContext('PRECACHE_URLS', api),
    destinations: vm.runInContext('SHELL_DESTINATIONS', api),
    offline_surfaces: vm.runInContext('OFFLINE_SURFACES', api),
    fetch_listeners: fetchListeners.length,
    answered_without_network: answered !== null,
    status: answered === null ? null : (await answered).status,
    content_type:
      answered === null ? null : (await answered).headers.get('Content-Type'),
    shell_bytes: shell.length,
    shell_has_doctype: shell.indexOf('<!doctype html>') === 0,
    shell_has_nav: shell.indexOf('<nav') !== -1,
    shell_has_tabbar: shell.indexOf('class="tabbar"') !== -1,
    shell_connection_state: (shell.match(/data-connection-state="(\w+)"/) || [])[1],
    shell_unavailable_named: (
      shell.match(/data-surface-state="error"/g) || []
    ).length,
    shell_assets: Array.from(
      new Set(shell.match(/\/static\/[a-z0-9.\/-]+/g) || [])
    ),
    asset_answered_offline: assetAnswer !== null,
    asset_body: assetBody,
  };
  report.shell_assets_precached = report.shell_assets.every(function (asset) {
    return report.precache.indexOf(asset) !== -1;
  });
  console.log(JSON.stringify(report));
})().catch(function (error) {
  console.error(error && error.stack ? error.stack : String(error));
  process.exit(1);
});
