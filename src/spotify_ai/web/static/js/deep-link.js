/* E-10 · the deep-link round trip.
 *
 * Every external Spotify action carries two addresses, and both come from the
 * server (spotify_ai/web/deep_links.py):
 *
 *   href               https://open.spotify.com/track/<id>   — the web page
 *   data-spotify-uri   spotify:track:<id>                    — the native app
 *
 * The web URL is what a plain anchor does, so a page with no script at all
 * still works.  This file upgrades that click to the URI scheme — on a phone
 * that opens the Spotify app on the track, which is the point of a companion —
 * and takes the documented fallback when the device has no handler for the
 * scheme: HANDOFF_TIMEOUT_MS after the handoff the page is still in front
 * (nothing blurred the window, the document was never hidden), so nothing took
 * the URI and the browser follows the anchor's own href, the web URL.
 *
 * The rule itself is three pure functions — uriFor, hrefFor, fallbackNeeded —
 * and tests/test_deep_links.py runs this file under node to assert the
 * fallback both ways and that these constants still agree with the Python
 * module.  Everything else in the file is the browser binding.
 *
 * The binding is delegated on document, so rows that arrive later — an HTMX
 * fragment, or a list built in the browser by search.js or recommend.html — are
 * covered without any of them calling into this file beyond marking the anchor
 * with data-spotify-uri.
 */
(function (root, factory) {
  "use strict";

  var api = factory();

  /* Node: the tests require this file to run the rule directly.  A browser gets
     the same object as window.SpotifyDeepLink, plus the click binding. */
  if (typeof module === "object" && module.exports) {
    module.exports = api;
    return;
  }
  root.SpotifyDeepLink = api;
  if (typeof document !== "undefined") {
    api.bind(document);
  }
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  /* Mirrored by spotify_ai/web/deep_links.py; the test asserts the two still
     agree, so a shape cannot change in one half only. */
  var URI_SCHEME = "spotify:";
  var WEB_ORIGIN = "https://open.spotify.com";
  var ID_PATTERN = /^[A-Za-z0-9]{22}$/;
  var HANDOFF_TIMEOUT_MS = 1200;

  /* Spotify's own URI for a catalogue entity: spotify:track:<id>,
     spotify:artist:<id>, … — null for an identity no app can open (a
     synthetic import-era id, KI-027). */
  function uriFor(kind, id) {
    if (!id || !ID_PATTERN.test(String(id))) return null;
    return URI_SCHEME + kind + ":" + id;
  }

  /* The documented routing rule, in one place: the URI when the device has a
     handler for the scheme, the web URL when it does not. */
  function hrefFor(link, uriHandlerAvailable) {
    if (!link) return null;
    if (uriHandlerAvailable && link.uri) return link.uri;
    return link.web;
  }

  /* The fallback trigger: after the handoff the page is still in front, so no
     handler took the URI.  A handler that opened the app blurs the window or
     hides the document on the way out; one that does neither still gets the
     web page, which is the safe direction — the action always goes somewhere
     real. */
  function fallbackNeeded(state) {
    if (!state) return true;
    return !state.blurred && !state.hidden;
  }

  /* ---- the browser binding ---- */

  function anchorFrom(node) {
    while (node && node.nodeType === 1) {
      if (node.matches && node.matches("a[data-spotify-uri]")) return node;
      node = node.parentNode;
    }
    return null;
  }

  function handoff(anchor, doc, win) {
    var uri = anchor.getAttribute("data-spotify-uri");
    var web = anchor.getAttribute("href");
    if (!uri) return;

    var state = { blurred: false, hidden: false };

    function onBlur() {
      state.blurred = true;
    }
    function onVisibility() {
      state.hidden = doc.visibilityState === "hidden";
    }
    function stop() {
      win.clearTimeout(timer);
      win.removeEventListener("blur", onBlur);
      doc.removeEventListener("visibilitychange", onVisibility);
    }

    var timer = win.setTimeout(function () {
      stop();
      /* Nothing took the URI, so the device has no handler: use the fallback. */
      if (!fallbackNeeded(state)) return;
      var fallback = hrefFor({ uri: uri, web: web }, false);
      if (fallback) win.location.assign(fallback);
    }, HANDOFF_TIMEOUT_MS);

    win.addEventListener("blur", onBlur);
    doc.addEventListener("visibilitychange", onVisibility);
    /* The handoff itself.  The page keeps its address first: a handler either
       takes it (and this tab is left behind) or is absent, and the timer above
       brings the web URL up. */
    win.location.href = hrefFor({ uri: uri, web: web }, true);
  }

  function bind(doc) {
    var win = doc.defaultView || (typeof window !== "undefined" ? window : null);
    if (!win) return;
    doc.addEventListener("click", function (event) {
      /* A modified click ("open in new tab" and friends) keeps the browser's
         own behaviour, which is the web URL — the documented fallback. */
      if (event.defaultPrevented) return;
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      var anchor = anchorFrom(event.target);
      if (!anchor) return;
      event.preventDefault();
      handoff(anchor, doc, win);
    });
  }

  return {
    URI_SCHEME: URI_SCHEME,
    WEB_ORIGIN: WEB_ORIGIN,
    ID_PATTERN: ID_PATTERN,
    HANDOFF_TIMEOUT_MS: HANDOFF_TIMEOUT_MS,
    uriFor: uriFor,
    hrefFor: hrefFor,
    fallbackNeeded: fallbackNeeded,
    bind: bind,
  };
});
