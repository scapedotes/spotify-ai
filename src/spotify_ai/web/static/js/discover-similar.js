/* Discover Hub Stats & Similar Songs AI + Memory Reasoning Controller
 *
 * Powers:
 *   1. /discover — live stats strip + Now Playing quick-launch card
 *   2. /discover/similar — Now Playing showcase, Today/Week/Month/All-Time
 *      Songs & Artists switcher, tap-any-song inline action bar, heavy
 *      LLM + Hindsight Memory similar-song discovery, track selection,
 *      direct Play, direct Heart, and 1-click Spotify Playlist creation.
 */
(function () {
  "use strict";

  function esc(str) {
    return String(str == null ? "" : str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function showToast(msg, isError) {
    var existing = document.getElementById("discover-ai-toast");
    if (existing) existing.remove();
    var node = document.createElement("div");
    node.id = "discover-ai-toast";
    node.className = "chat-toast" + (isError ? " chat-toast--error" : " chat-toast--ok");
    node.setAttribute("role", "status");
    node.textContent = msg;
    document.body.appendChild(node);
    window.setTimeout(function () { if (node.parentNode) node.remove(); }, 3400);
  }

  // ── 1 · Discover Hub Live Stats Strip (/discover) ──────────────────────
  var hubStats = document.getElementById("discover-hub-stats");
  if (hubStats) {
    fetch("/api/recommend/discover-stats", { headers: { Accept: "application/json" } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d || d.error) return;
        hubStats.hidden = false;
        var set = function (k, v) {
          var el = hubStats.querySelector('[data-dstat="' + k + '"]');
          if (el) el.textContent = String(v);
        };
        set("plays-today", d.plays_today != null ? d.plays_today : "0");
        set("plays-week", d.plays_week != null ? d.plays_week : "0");
        set("plays-month", d.plays_month != null ? d.plays_month : "0");
        set("tracks", d.total_tracks != null ? d.total_tracks.toLocaleString() : "—");
        set("artists", d.total_artists != null ? d.total_artists.toLocaleString() : "—");
        set("memories", d.active_memories != null ? d.active_memories : "0");
        set("top-artist", d.top_artist_week ? d.top_artist_week.name + " (" + d.top_artist_week.plays + ")" : "—");
      })
      .catch(function () {});
  }

  // ── 2 · Similar Songs Interactive Surface (/discover/similar) ──────────
  var root = document.getElementById("similar-ai-root");
  if (!root) return;

  var npMount = document.getElementById("similar-now-playing");
  var seedsList = document.getElementById("similar-window-list");
  var seedsStatus = document.getElementById("similar-window-status");
  var resultsPanel = document.getElementById("similar-ai-results");
  var resultsBody = document.getElementById("similar-ai-results-body");

  var activeWindow = "today";
  var activeKind = "tracks";
  var expandedKey = null;
  var lastResults = null;
  var selectedUris = new Set();

  function playTrack(track) {
    if (!track || (!track.spotify_uri && !track.uri)) {
      showToast("No Spotify URI available for this track.", true);
      return;
    }
    var uri = track.spotify_uri || track.uri;
    if (window.HermesPlayer && typeof window.HermesPlayer.command === "function") {
      window.HermesPlayer.command("play_uri", {
        uri: uri,
        track: {
          uri: uri,
          spotify_id: track.spotify_id || "",
          name: track.name || "",
          artist: track.artist || track.artist_name || "",
          cover_url: track.cover_url || null,
          preview_url: track.preview_url || null,
        },
      });
    } else {
      showToast("Player is still initializing…", true);
    }
  }

  function syncHeartButtons() {
    if (!window.HermesPlayer || typeof window.HermesPlayer.isSaved !== "function") return;
    document.querySelectorAll("[data-sim-heart]").forEach(function (btn) {
      var sid = btn.getAttribute("data-sim-heart");
      var liked = !!(sid && window.HermesPlayer.isSaved(sid));
      btn.classList.toggle("is-liked", liked);
      btn.setAttribute("aria-pressed", liked ? "true" : "false");
      btn.textContent = liked ? "♥" : "♡";
    });
  }

  window.addEventListener("hermes:saved-updated", syncHeartButtons);

  function toggleHeart(track, btn) {
    if (!track || !track.spotify_id) {
      showToast("Track ID unavailable to save.", true);
      return;
    }
    if (window.HermesPlayer && typeof window.HermesPlayer.toggleLike === "function") {
      window.HermesPlayer.toggleLike({
        spotify_id: track.spotify_id,
        uri: track.spotify_uri || ("spotify:track:" + track.spotify_id),
        name: track.name || "",
        artist: track.artist || track.artist_name || "",
      }).then(syncHeartButtons);
    }
  }

  // ── Now Playing Showcase ───────────────────────────────────────────────
  function renderNowPlaying(state) {
    if (!npMount) return;
    var tr = state && state.track;
    if (!tr || !tr.name) {
      npMount.innerHTML =
        '<div class="sim-np-empty">' +
          '<span class="sim-np-dot"></span>' +
          '<span>Nothing playing on Spotify right now — start a track or pick any song below to find relevant matches.</span>' +
        "</div>";
      return;
    }
    var sid = tr.spotify_id || tr.id || "";
    var uri = tr.uri || (sid ? "spotify:track:" + sid : "");
    var liked = !!(sid && window.HermesPlayer && window.HermesPlayer.isSaved && window.HermesPlayer.isSaved(sid));
    npMount.innerHTML =
      '<div class="sim-np-card">' +
        (tr.cover_url
          ? '<img class="sim-np-art" src="' + esc(tr.cover_url) + '" alt="" width="56" height="56">'
          : '<div class="sim-np-art sim-np-art--ph">♪</div>') +
        '<div class="sim-np-info">' +
          '<span class="sim-np-badge">' + (state.is_playing ? "● Now Playing" : "❚❚ Paused") + "</span>" +
          '<strong class="sim-np-title">' + esc(tr.name) + "</strong>" +
          '<span class="sim-np-artist">' + esc(tr.artist || tr.album || "") + "</span>" +
        "</div>" +
        '<div class="sim-np-actions">' +
          '<button type="button" class="ui-btn ui-btn-primary sim-find-btn" id="sim-np-find">✦ Find Relevant Songs</button>' +
          (sid
            ? '<button type="button" class="ui-btn ui-btn-ghost sim-heart-btn' + (liked ? " is-liked" : "") + '" data-sim-heart="' + esc(sid) + '" aria-label="Heart track">' + (liked ? "♥" : "♡") + "</button>"
            : "") +
        "</div>" +
      "</div>";

    var findBtn = document.getElementById("sim-np-find");
    if (findBtn) {
      findBtn.addEventListener("click", function () {
        runReasoningSimilar({
          track_name: tr.name,
          artist_name: tr.artist || "",
          spotify_id: sid,
          spotify_uri: uri,
        });
      });
    }
    var heartBtn = npMount.querySelector("[data-sim-heart]");
    if (heartBtn) {
      heartBtn.addEventListener("click", function () {
        toggleHeart({ spotify_id: sid, spotify_uri: uri, name: tr.name, artist: tr.artist || "" }, heartBtn);
      });
    }
    if (sid && window.HermesPlayer && window.HermesPlayer.checkSaved) {
      window.HermesPlayer.checkSaved([sid]);
    }
  }

  function initNowPlaying() {
    if (window.HermesPlayer && window.HermesPlayer.state && window.HermesPlayer.state()) {
      renderNowPlaying(window.HermesPlayer.state());
    } else {
      fetch("/api/spotify/player/state", { headers: { Accept: "application/json" } })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (st) { renderNowPlaying(st); })
        .catch(function () { renderNowPlaying(null); });
    }
    if (window.Store && typeof window.Store.subscribe === "function") {
      window.Store.subscribe("player", renderNowPlaying);
    }
  }

  // ── Time-Windowed Top Songs / Artists ──────────────────────────────────
  function loadWindowSeeds() {
    if (!seedsList || !seedsStatus) return;
    seedsStatus.textContent = "Loading your top " + (activeKind === "artists" ? "artists" : "songs") + "…";
    seedsList.innerHTML = "";

    fetch(
      "/api/recommend/listening-seeds?window=" + encodeURIComponent(activeWindow) +
      "&kind=" + encodeURIComponent(activeKind) + "&limit=18",
      { headers: { Accept: "application/json" } }
    )
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (payload) {
        var items = (payload && payload.items) || [];
        if (!items.length) {
          var label = activeWindow === "today" ? "today" : activeWindow === "week" ? "this week" : activeWindow === "month" ? "this month" : "yet";
          seedsStatus.textContent = "No listening history recorded for " + label + ". Try another time range.";
          return;
        }
        seedsStatus.textContent = items.length + " most-listened " + (activeKind === "artists" ? "artists" : "songs") + " — tap any row to find relevant songs";

        var savedCheckIds = [];
        items.forEach(function (item, idx) {
          var li = document.createElement("li");
          li.className = "sim-seed-item";
          var key = activeKind + ":" + (item.track_id || item.artist_id || idx);
          var isArtist = activeKind === "artists";
          var sid = isArtist ? item.top_track_spotify_id : item.spotify_id;
          if (sid) savedCheckIds.push(sid);

          var mainRow = document.createElement("div");
          mainRow.className = "sim-seed-main";
          mainRow.setAttribute("role", "button");
          mainRow.setAttribute("tabindex", "0");
          mainRow.innerHTML =
            '<span class="sim-seed-rank">' + (idx + 1) + "</span>" +
            '<div class="sim-seed-meta">' +
              '<strong class="sim-seed-name">' + esc(item.name) + "</strong>" +
              '<span class="sim-seed-sub">' +
                (isArtist
                  ? esc(item.unique_tracks + " tracks" + (item.top_track_name ? " · Top: " + item.top_track_name : ""))
                  : esc(item.artist_name || "")) +
              "</span>" +
            "</div>" +
            '<span class="sim-seed-plays">' + esc(item.plays) + " plays · " + esc(item.minutes) + "m</span>" +
            '<span class="sim-seed-chevron" aria-hidden="true">▾</span>';

          var drawer = document.createElement("div");
          drawer.className = "sim-seed-drawer";
          drawer.hidden = expandedKey !== key;

          var seedTrackName = isArtist ? (item.top_track_name || item.name) : item.name;
          var seedArtistName = isArtist ? item.name : (item.artist_name || "");
          var seedTrackId = isArtist ? item.top_track_id : item.track_id;
          var seedUri = isArtist ? item.top_track_uri : item.spotify_uri;

          drawer.innerHTML =
            '<div class="sim-seed-drawer-actions">' +
              '<button type="button" class="ui-btn ui-btn-primary sim-find-btn">✦ Find Relevant Songs (AI + Memory)</button>' +
              (seedTrackId
                ? '<a class="ui-btn ui-btn-secondary" href="/discover/similar?seed=' + encodeURIComponent(seedTrackId) + '">Audio-Feature Similar</a>'
                : "") +
              (seedUri
                ? '<button type="button" class="ui-btn ui-btn-ghost sim-play-btn" title="Play track">▶ Play</button>'
                : "") +
              (sid
                ? '<button type="button" class="ui-btn ui-btn-ghost sim-heart-btn" data-sim-heart="' + esc(sid) + '" title="Heart track">♡</button>'
                : "") +
              (isArtist
                ? '<a class="ui-btn ui-btn-ghost" href="/discover/discography?q=' + encodeURIComponent(item.name) + '">Discography ↗</a>'
                : "") +
            "</div>";

          var toggleDrawer = function () {
            var opening = drawer.hidden;
            seedsList.querySelectorAll(".sim-seed-drawer").forEach(function (d) { d.hidden = true; });
            seedsList.querySelectorAll(".sim-seed-item").forEach(function (el) { el.classList.remove("is-open"); });
            drawer.hidden = !opening;
            li.classList.toggle("is-open", opening);
            expandedKey = opening ? key : null;
          };

          mainRow.addEventListener("click", toggleDrawer);
          mainRow.addEventListener("keydown", function (ev) {
            if (ev.key === "Enter" || ev.key === " ") {
              ev.preventDefault();
              toggleDrawer();
            }
          });

          drawer.querySelector(".sim-find-btn").addEventListener("click", function () {
            runReasoningSimilar({
              track_name: seedTrackName,
              artist_name: seedArtistName,
              track_id: seedTrackId || null,
              spotify_id: sid || null,
              spotify_uri: seedUri || null,
            });
          });

          var pBtn = drawer.querySelector(".sim-play-btn");
          if (pBtn) {
            pBtn.addEventListener("click", function () {
              playTrack({
                spotify_uri: seedUri,
                spotify_id: sid,
                name: seedTrackName,
                artist: seedArtistName,
              });
            });
          }

          var hBtn = drawer.querySelector(".sim-heart-btn");
          if (hBtn) {
            hBtn.addEventListener("click", function () {
              toggleHeart({
                spotify_id: sid,
                spotify_uri: seedUri,
                name: seedTrackName,
                artist: seedArtistName,
              }, hBtn);
            });
          }

          li.appendChild(mainRow);
          li.appendChild(drawer);
          seedsList.appendChild(li);
        });

        if (savedCheckIds.length && window.HermesPlayer && window.HermesPlayer.checkSaved) {
          window.HermesPlayer.checkSaved(savedCheckIds).then(syncHeartButtons);
        }
      })
      .catch(function () {
        seedsStatus.textContent = "Could not load listening history right now.";
      });
  }

  // Bind window tabs & Songs/Artists toggle
  root.querySelectorAll("[data-sim-window]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      activeWindow = btn.getAttribute("data-sim-window") || "today";
      root.querySelectorAll("[data-sim-window]").forEach(function (b) {
        b.classList.toggle("active", b === btn);
        b.setAttribute("aria-pressed", b === btn ? "true" : "false");
      });
      loadWindowSeeds();
    });
  });

  root.querySelectorAll("[data-sim-kind]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      activeKind = btn.getAttribute("data-sim-kind") || "tracks";
      root.querySelectorAll("[data-sim-kind]").forEach(function (b) {
        b.classList.toggle("active", b === btn);
        b.setAttribute("aria-pressed", b === btn ? "true" : "false");
      });
      loadWindowSeeds();
    });
  });

  // ── Heavy Reasoning AI + Memory Similar Song Finder ────────────────────
  function updateSelectionSummary() {
    var createBtn = document.getElementById("sim-create-playlist-btn");
    var countEl = document.getElementById("sim-selected-count");
    var n = selectedUris.size;
    if (countEl) countEl.textContent = n + " selected";
    if (createBtn) {
      createBtn.disabled = n === 0;
      createBtn.textContent = "Create New Playlist (" + n + ")";
    }
  }

  function renderReasoningResults(data) {
    lastResults = data;
    selectedUris.clear();
    var tracks = (data && data.tracks) || [];
    var seed = (data && data.seed) || {};
    var mems = (data && data.memories_used) || [];

    tracks.forEach(function (t) {
      if (t.spotify_uri) selectedUris.add(t.spotify_uri);
    });

    var defaultPlName = "Similar to " + (seed.name || "Track") + " · AI Mix";
    var html =
      '<div class="sim-ai-header">' +
        '<div>' +
          '<h3 class="sim-ai-title">Relevant Songs for &ldquo;' + esc(seed.name) + '&rdquo;' + (seed.artist ? " · " + esc(seed.artist) : "") + "</h3>" +
          '<p class="sim-ai-summary">' + esc(data.reasoning_summary || "") + "</p>" +
        "</div>" +
        '<button type="button" class="ui-btn ui-btn-ghost" id="sim-ai-close" aria-label="Close results">&times;</button>' +
      "</div>";

    if (mems.length) {
      html += '<div class="sim-ai-mems"><span class="sim-ai-mems-lbl">🧠 Hindsight Memories Applied:</span><div class="sim-ai-mems-chips">' +
        mems.map(function (m) {
          return '<span class="sim-ai-mem-chip" title="' + esc(m.content) + '">' + esc(String(m.content || "").slice(0, 56)) + "</span>";
        }).join("") +
        "</div></div>";
    }

    if (!tracks.length) {
      html += '<p class="ui-text-muted">No tracks returned' + (data.error ? " (" + esc(data.error) + ")" : "") + ". Try again or check your active LLM provider in Chat.</p>";
      resultsBody.innerHTML = html;
      return;
    }

    html +=
      '<div class="sim-ai-curator-bar">' +
        '<div class="sim-ai-select-tools">' +
          '<button type="button" class="ui-btn ui-btn-ghost" id="sim-select-all">Select all</button>' +
          '<button type="button" class="ui-btn ui-btn-ghost" id="sim-select-none">Clear</button>' +
          '<span class="ui-text-muted" id="sim-selected-count">' + selectedUris.size + " selected</span>" +
        "</div>" +
        '<div class="sim-ai-playlist-form">' +
          '<input type="text" class="ui-input sim-playlist-name" id="sim-playlist-name" value="' + esc(defaultPlName) + '" aria-label="New playlist name">' +
          '<button type="button" class="ui-btn ui-btn-primary" id="sim-create-playlist-btn">Create New Playlist (' + selectedUris.size + ")</button>" +
          '<button type="button" class="ui-btn ui-btn-secondary" id="sim-play-first-btn">▶ Play First</button>' +
        "</div>" +
      "</div>" +
      '<div id="sim-playlist-created-banner" hidden></div>' +
      '<ul class="sim-ai-track-list" id="sim-ai-track-list"></ul>';

    resultsBody.innerHTML = html;

    var ul = document.getElementById("sim-ai-track-list");
    var checkIds = [];
    tracks.forEach(function (t, idx) {
      if (t.spotify_id) checkIds.push(t.spotify_id);
      var li = document.createElement("li");
      li.className = "sim-ai-track-row";
      var hasUri = !!t.spotify_uri;
      li.innerHTML =
        '<label class="sim-ai-chk-wrap">' +
          '<input type="checkbox" class="sim-ai-chk" data-uri="' + esc(t.spotify_uri || "") + '"' + (hasUri ? " checked" : " disabled") + ">" +
        "</label>" +
        (t.cover_url
          ? '<img class="sim-ai-art" src="' + esc(t.cover_url) + '" alt="" width="44" height="44">'
          : '<div class="sim-ai-art sim-ai-art--ph">♪</div>') +
        '<div class="sim-ai-track-info">' +
          '<div class="sim-ai-track-top">' +
            '<strong class="sim-ai-track-name">' + esc(t.name) + "</strong>" +
            '<span class="sim-ai-match">' + esc(t.match_score || 90) + "% match</span>" +
          "</div>" +
          '<span class="sim-ai-track-artist">' + esc(t.artist) + (t.album ? " · " + esc(t.album) : "") + "</span>" +
          '<p class="sim-ai-track-why">' + esc(t.reason || "") + "</p>" +
        "</div>" +
        '<div class="sim-ai-track-actions">' +
          '<button type="button" class="ui-btn ui-btn-secondary sim-row-play" ' + (hasUri ? "" : "disabled") + ' title="Play directly">▶</button>' +
          '<button type="button" class="ui-btn ui-btn-ghost sim-heart-btn" data-sim-heart="' + esc(t.spotify_id || "") + '" ' + (t.spotify_id ? "" : "disabled") + ' title="Heart song">♡</button>' +
        "</div>";

      var chk = li.querySelector(".sim-ai-chk");
      if (chk && hasUri) {
        chk.addEventListener("change", function () {
          if (chk.checked) selectedUris.add(t.spotify_uri);
          else selectedUris.delete(t.spotify_uri);
          updateSelectionSummary();
        });
      }
      li.querySelector(".sim-row-play").addEventListener("click", function () { playTrack(t); });
      var hBtn = li.querySelector(".sim-heart-btn");
      if (hBtn && t.spotify_id) {
        hBtn.addEventListener("click", function () { toggleHeart(t, hBtn); });
      }
      ul.appendChild(li);
    });

    if (checkIds.length && window.HermesPlayer && window.HermesPlayer.checkSaved) {
      window.HermesPlayer.checkSaved(checkIds).then(syncHeartButtons);
    }

    document.getElementById("sim-ai-close").addEventListener("click", function () {
      resultsPanel.hidden = true;
    });
    document.getElementById("sim-select-all").addEventListener("click", function () {
      ul.querySelectorAll(".sim-ai-chk:not(:disabled)").forEach(function (c) {
        c.checked = true;
        selectedUris.add(c.getAttribute("data-uri"));
      });
      updateSelectionSummary();
    });
    document.getElementById("sim-select-none").addEventListener("click", function () {
      ul.querySelectorAll(".sim-ai-chk").forEach(function (c) { c.checked = false; });
      selectedUris.clear();
      updateSelectionSummary();
    });
    document.getElementById("sim-play-first-btn").addEventListener("click", function () {
      var first = tracks.find(function (t) { return t.spotify_uri && selectedUris.has(t.spotify_uri); }) || tracks.find(function (t) { return t.spotify_uri; });
      if (first) playTrack(first);
    });
    document.getElementById("sim-create-playlist-btn").addEventListener("click", function () {
      var btn = document.getElementById("sim-create-playlist-btn");
      var nameInput = document.getElementById("sim-playlist-name");
      var uris = Array.from(selectedUris);
      if (!uris.length) return;
      btn.disabled = true;
      btn.textContent = "Creating playlist…";
      fetch("/api/spotify/playlists/create", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({
          name: (nameInput && nameInput.value.trim()) || defaultPlName,
          description: "Curated with heavy AI + Hindsight memory reasoning from " + (seed.name || "your listening"),
          uris: uris,
          public: false,
        }),
      })
        .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, data: d }; }); })
        .then(function (res) {
          if (res.ok && res.data) {
            var pl = res.data.playlist || res.data;
            var banner = document.getElementById("sim-playlist-created-banner");
            if (banner) {
              banner.hidden = false;
              banner.className = "sim-ai-created-banner";
              banner.innerHTML =
                '<strong>✓ Playlist created: ' + esc(pl.name || nameInput.value) + "</strong> (" + uris.length + " tracks) " +
                (pl.external_url || pl.url ? '<a class="ui-btn ui-btn-secondary" href="' + esc(pl.external_url || pl.url) + '" target="_blank" rel="noopener">Open in Spotify ↗</a>' : "");
            }
            showToast("Playlist created with " + uris.length + " tracks!", false);
          } else {
            showToast((res.data && res.data.detail) || "Could not create playlist.", true);
          }
          updateSelectionSummary();
        })
        .catch(function () {
          showToast("Network error while creating playlist.", true);
          updateSelectionSummary();
        });
    });
  }

  function runReasoningSimilar(seed) {
    if (!resultsPanel || !resultsBody) return;
    resultsPanel.hidden = false;
    resultsBody.innerHTML =
      '<div class="sim-ai-loading">' +
        '<span class="sim-ai-spinner" aria-hidden="true"></span>' +
        '<div><strong>Reasoning with LLM + Hindsight Memory…</strong>' +
        '<p class="ui-text-muted">Analyzing sonic DNA of &ldquo;' + esc(seed.track_name) + '&rdquo;' + (seed.artist_name ? " by " + esc(seed.artist_name) : "") + " alongside your memories and listening patterns.</p></div>" +
      "</div>";
    resultsPanel.scrollIntoView({ behavior: "smooth", block: "start" });

    fetch("/api/recommend/similar-reasoning", {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({
        track_name: seed.track_name,
        artist_name: seed.artist_name || "",
        track_id: seed.track_id || null,
        spotify_id: seed.spotify_id || null,
        spotify_uri: seed.spotify_uri || null,
        limit: 12,
      }),
    })
      .then(function (r) { return r.json(); })
      .then(renderReasoningResults)
      .catch(function (err) {
        resultsBody.innerHTML = '<p class="ui-text-muted">Failed to run AI similar search: ' + esc(String(err)) + "</p>";
      });
  }

  // Also enhance existing server-rendered picks in similar.html so pressing any adds AI Find
  document.querySelectorAll("[data-similar-pick]").forEach(function (li) {
    var link = li.querySelector("[data-seed-link]");
    var sub = li.querySelector(".ranked-sub");
    if (!link) return;
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "ui-btn ui-btn-secondary sim-inline-ai-btn";
    btn.textContent = "✦ AI Similar";
    btn.addEventListener("click", function () {
      runReasoningSimilar({
        track_name: (link.textContent || "").trim(),
        artist_name: (sub && sub.textContent || "").trim(),
        track_id: Number(li.getAttribute("data-similar-pick")) || null,
      });
    });
    var info = li.querySelector(".ranked-info");
    if (info) info.appendChild(btn);
  });

  initNowPlaying();
  loadWindowSeeds();
})();
