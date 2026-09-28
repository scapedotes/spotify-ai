/* E-9 — the library header's one search field.
 *
 * One input, four catalogues: /api/search ranks tracks, artists, albums and
 * playlists together (see spotify_ai.db.queries.search_catalog), and this file
 * renders what it returns.
 *
 * Keyboard, while focus stays in the input:
 *   ArrowDown / ArrowUp   move through the hits, wrapping at both ends
 *   Home / End            first / last hit
 *   Enter                 open the active hit (the row is also a real link, so
 *                         Tab + Enter works without any of this)
 *   Escape                close the listbox, then clear the field
 * The active hit is announced with aria-activedescendant, and the count with a
 * polite role="status" region, so the field is usable without seeing it.
 *
 * The listbox reuses the existing ``.search-results`` class, whose contract is
 * ``display: none`` until ``.visible`` is added — that is how a closed listbox
 * is kept out of the accessibility tree as well as off the screen.
 *
 * The field debounces at DEBOUNCE_MS and aborts the request in flight when the
 * user types on.  This search is not instant on the current database — four
 * unindexed name columns, measured 490-990 ms server-side (see the E-9 note in
 * db/queries.py) — so the status line says "Searching…" while a request is
 * open rather than leaving the field looking dead.
 */
(function () {
  "use strict";

  var DEBOUNCE_MS = 200;
  var RESULT_LIMIT = 20;
  var KIND_LABELS = {
    artist: "Artist",
    track: "Track",
    album: "Album",
    playlist: "Playlist",
  };
  var SPOTIFY_WEB = "https://open.spotify.com/";

  var root = document.querySelector("[data-catalog-search]");
  if (!root) return;

  var input = root.querySelector("[data-search-input]");
  var list = root.querySelector("[data-search-results]");
  var status = root.querySelector("[data-search-status]");
  if (!input || !list || !status) return;

  var timer = null;
  var controller = null;
  var hits = [];
  var active = -1;

  function node(tag, className, text) {
    var el = document.createElement(tag);
    if (className) el.className = className;
    if (text !== undefined && text !== null) el.textContent = text;
    return el;
  }

  /* The web URL for the hit's own kind; a row whose Spotify identity is
   * synthetic (a local: URI, or a null playlist id) falls back to Spotify's
   * search URL rather than linking a page that does not exist (KI-027). */
  function spotifyHref(hit) {
    if (hit.spotify_id) {
      return SPOTIFY_WEB + hit.kind + "/" + hit.spotify_id;
    }
    var term = [hit.name, hit.subtitle || hit.artist_name].filter(Boolean).join(" ");
    return SPOTIFY_WEB + "search/" + encodeURIComponent(term);
  }

  /* E-10 · the same action in Spotify's own URI scheme, so a phone opens the
   * app on the hit instead of a browser tab.  The shape and the id check come
   * from deep-link.js (the one place they are written down), which is loaded
   * before this file; without it the row keeps the web href above, which is
   * the documented fallback anyway. */
  function spotifyUri(hit) {
    var api = window.SpotifyDeepLink;
    if (!api || !hit.spotify_id) return null;
    return api.uriFor(hit.kind, hit.spotify_id);
  }

  function close() {
    list.classList.remove("visible");
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
    active = -1;
  }

  function open() {
    if (!hits.length) return;
    list.classList.add("visible");
    input.setAttribute("aria-expanded", "true");
  }

  function setActive(index) {
    active = index;
    Array.prototype.forEach.call(list.children, function (item, position) {
      var selected = position === index;
      item.setAttribute("aria-selected", selected ? "true" : "false");
    });
    if (index < 0) {
      input.removeAttribute("aria-activedescendant");
      return;
    }
    var activeItem = list.children[index];
    if (activeItem) {
      input.setAttribute("aria-activedescendant", activeItem.id);
      activeItem.scrollIntoView({ block: "nearest" });
    }
  }

  function render(results, term) {
    hits = results;
    list.textContent = "";
    if (!results.length) {
      status.textContent = 'No matches for "' + term + '".';
      close();
      return;
    }
    results.forEach(function (hit, index) {
      var item = node("li", "catalog-search-item");
      item.id = "catalog-search-option-" + index;
      item.setAttribute("role", "option");
      item.setAttribute("aria-selected", "false");

      var link = node("a", "catalog-search-link");
      link.href = spotifyHref(hit);
      /* E-10 · the URI rides the same anchor: deep-link.js hands the click to
       * the app first and falls back to this href. */
      var uri = spotifyUri(hit);
      if (uri) link.setAttribute("data-spotify-uri", uri);
      link.target = "_blank";
      link.rel = "noopener";

      var text = node("span", "catalog-search-text");
      text.appendChild(node("span", "catalog-search-name", hit.name));
      var subtitle = hit.subtitle || (hit.kind === "track" ? hit.artist_name : "");
      if (subtitle) {
        text.appendChild(node("span", "catalog-search-subtitle", subtitle));
      }

      link.appendChild(
        node("span", "catalog-search-kind ui-badge", KIND_LABELS[hit.kind] || hit.kind)
      );
      link.appendChild(text);
      item.appendChild(link);

      item.addEventListener("mousemove", function () {
        setActive(index);
      });
      list.appendChild(item);
    });
    status.textContent =
      results.length + (results.length === 1 ? " result for " : " results for ") + '"' + term + '"';
    setActive(-1);
    open();
  }

  function run() {
    var term = input.value.trim();
    if (!term) {
      hits = [];
      list.textContent = "";
      status.textContent = "";
      close();
      return;
    }
    if (controller) controller.abort();
    controller = new AbortController();
    status.textContent = "Searching…";
    fetch(
      "/api/search?q=" + encodeURIComponent(term) + "&limit=" + RESULT_LIMIT,
      { signal: controller.signal }
    )
      .then(function (response) {
        if (!response.ok) throw new Error("HTTP " + response.status);
        return response.json();
      })
      .then(function (results) {
        /* A slower answer to an older keystroke must not overwrite a newer one. */
        if (input.value.trim() !== term) return;
        render(results || [], term);
      })
      .catch(function (error) {
        if (error && error.name === "AbortError") return;
        hits = [];
        list.textContent = "";
        status.textContent = 'Search failed for "' + term + '".';
        close();
      });
  }

  function schedule() {
    window.clearTimeout(timer);
    timer = window.setTimeout(run, DEBOUNCE_MS);
  }

  input.addEventListener("input", schedule);
  input.addEventListener("focus", open);
  input.addEventListener("search", schedule);

  input.addEventListener("keydown", function (event) {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      if (!hits.length) return;
      event.preventDefault();
      open();
      var step = event.key === "ArrowDown" ? 1 : -1;
      var next = active + step;
      if (next < 0) next = hits.length - 1;
      if (next >= hits.length) next = 0;
      setActive(next);
      return;
    }
    if (event.key === "Home" && list.classList.contains("visible")) {
      event.preventDefault();
      setActive(0);
      return;
    }
    if (event.key === "End" && list.classList.contains("visible")) {
      event.preventDefault();
      setActive(hits.length - 1);
      return;
    }
    if (event.key === "Enter") {
      if (active < 0) return;
      event.preventDefault();
      var item = list.children[active];
      var link = item && item.querySelector("a");
      if (link) link.click();
      return;
    }
    if (event.key === "Escape") {
      if (list.classList.contains("visible")) {
        event.preventDefault();
        close();
      } else if (input.value) {
        input.value = "";
        status.textContent = "";
      }
    }
  });

  document.addEventListener("click", function (event) {
    if (!root.contains(event.target)) close();
  });
})();
