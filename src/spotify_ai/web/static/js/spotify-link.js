/* Reflect the real Spotify connection in the shell's Connect links.
 *
 * The server renders Connect links on every page without reading the token
 * table, so a connected account used to see a large "Connect Spotify" bar on
 * every phone page and a misleading sidebar button.  This keeps the shell
 * truthful from /api/spotify/connection, cached briefly so navigating between
 * pages stays smooth.  If the read fails, the links are left exactly as the
 * server rendered them.
 */
(function () {
  "use strict";

  var CACHE_KEY = "spotify_link_connection_v1";
  var CACHE_TTL_MS = 120000;

  function readCache() {
    try {
      var raw = window.localStorage.getItem(CACHE_KEY);
      if (!raw) return null;
      var parsed = JSON.parse(raw);
      if (!parsed || typeof parsed.connected !== "boolean") return null;
      if (Date.now() - Number(parsed.at || 0) > CACHE_TTL_MS) return null;
      return parsed;
    } catch (_) {
      return null;
    }
  }

  function writeCache(state) {
    try {
      window.localStorage.setItem(
        CACHE_KEY,
        JSON.stringify({ connected: !!state.connected, at: Date.now() })
      );
    } catch (_) {
      /* private mode or storage disabled — the links still work */
    }
  }

  function apply(state) {
    if (!state || typeof state.connected !== "boolean") return;
    var connected = state.connected;
    document.documentElement.setAttribute(
      "data-spotify-connected",
      connected ? "true" : "false"
    );

    var mobile = document.querySelector('[data-testid="spotify-connect-mobile"]');
    if (mobile) mobile.hidden = connected;

    var sidebar = document.querySelector('[data-testid="spotify-connect"]');
    if (sidebar) {
      if (connected) {
        sidebar.textContent = "Spotify connected";
        sidebar.setAttribute("href", "/settings#spotify");
        sidebar.setAttribute(
          "data-tooltip",
          "Spotify connected — manage in Settings"
        );
        sidebar.classList.add("is-connected");
      } else {
        sidebar.textContent = "Connect Spotify";
        sidebar.setAttribute("href", "/api/spotify/connect");
        sidebar.setAttribute(
          "data-tooltip",
          "Connect or reconnect your Spotify account"
        );
        sidebar.classList.remove("is-connected");
      }
    }
  }

  var cached = readCache();
  if (cached) apply(cached);

  function load() {
    window
      .fetch("/api/spotify/connection", {
        headers: { Accept: "application/json" },
        credentials: "same-origin",
        cache: "no-store",
      })
      .then(function (response) {
        return response.ok ? response.json() : null;
      })
      .then(function (state) {
        if (state && typeof state.connected === "boolean") {
          writeCache(state);
          apply(state);
        }
      })
      .catch(function () {
        /* leave the server-rendered links untouched */
      });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", load, { once: true });
  } else {
    load();
  }
})();
