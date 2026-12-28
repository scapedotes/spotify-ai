/* Shared Recent Pulse (Today / This Week / This Month) controller for /insights & /discover. */
(function () {
  "use strict";

  function esc(v) {
    return String(v == null ? "" : v)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function initWidget(root) {
    if (!root || root.dataset.rpInit === "1") return;
    root.dataset.rpInit = "1";

    var listEl = root.querySelector("[data-rp-list]");
    var statusEl = root.querySelector("[data-rp-status]");
    var chatLink = root.querySelector("[data-rp-explore-chat]");
    var createBtn = root.querySelector("[data-rp-create-playlist]");

    var activeWindow = "week";
    var activeKind = "tracks";
    var currentItems = [];

    function windowLabel(w) {
      if (w === "today") return "Today";
      if (w === "week") return "This Week";
      if (w === "month") return "This Month";
      return "Recent";
    }

    function updateChatHref() {
      if (!chatLink) return;
      var names = currentItems
        .slice(0, 5)
        .map(function (it) {
          return activeKind === "artists"
            ? it.name
            : (it.name || "") + (it.artist_name ? " by " + it.artist_name : "");
        })
        .filter(Boolean);
      var prompt = names.length
        ? "Based on what I played " +
          windowLabel(activeWindow).toLowerCase() +
          " (" +
          names.join(", ") +
          "), recommend 10 similar tracks and explain the connection."
        : "Explore music similar to what I played " + windowLabel(activeWindow).toLowerCase() + ".";
      chatLink.setAttribute("href", "/chat?q=" + encodeURIComponent(prompt));
    }

    function render(items, note) {
      currentItems = Array.isArray(items) ? items : [];
      updateChatHref();
      if (statusEl) {
        if (note) {
          statusEl.textContent = note;
          statusEl.hidden = false;
        } else {
          statusEl.hidden = true;
        }
      }
      if (!listEl) return;
      if (!currentItems.length) {
        listEl.innerHTML =
          '<li class="ui-text-muted" style="padding:8px 0;">No plays recorded in ' +
          esc(windowLabel(activeWindow)) +
          " yet.</li>";
        return;
      }
      listEl.innerHTML = currentItems
        .slice(0, 8)
        .map(function (it, idx) {
          var isArtist = activeKind === "artists";
          var title = esc(it.name || "Untitled");
          var sub = isArtist
            ? esc((it.plays || 0) + " plays · " + (it.unique_tracks || 0) + " tracks · " + (it.minutes || 0) + " min")
            : esc((it.artist_name || "Unknown artist") + " · " + (it.plays || 0) + " play" + (it.plays === 1 ? "" : "s"));
          var uri = isArtist ? String(it.top_track_uri || "") : String(it.spotify_uri || "");
          var sid = isArtist ? String(it.top_track_spotify_id || "") : String(it.spotify_id || "");
          var chatQ = isArtist
            ? "Recommend artists and tracks similar to " + (it.name || "") + " tailored to my taste"
            : "Find 8 songs similar to " + (it.name || "") + " by " + (it.artist_name || "") + " based on my Hindsight memories";
          var playBtn = uri
            ? '<button type="button" class="ui-btn ui-btn-secondary" style="min-height:34px;padding:4px 10px;font-size:12px;" data-play-uri="' +
              esc(uri) +
              '" data-track-uri="' +
              esc(uri) +
              '" data-track-name="' +
              esc(isArtist ? it.top_track_name || it.name : it.name) +
              '" data-track-artist="' +
              esc(isArtist ? it.name : it.artist_name || "") +
              '">&#9654;</button>'
            : "";
          var saveBtn = sid
            ? '<button type="button" class="ui-btn ui-btn-ghost" style="min-height:34px;padding:4px 10px;font-size:12px;" data-track-save data-spotify-id="' +
              esc(sid) +
              '" data-spotify-uri="' +
              esc(uri) +
              '" aria-pressed="false">&#9829;</button>'
            : "";
          return (
            '<li style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:8px 10px;border-radius:var(--radius-md,8px);background:var(--bg-input,rgba(255,255,255,0.03));">' +
            '<div style="display:flex;align-items:center;gap:10px;min-width:0;flex:1 1 auto;">' +
            '<span class="ui-text-muted" style="width:18px;text-align:right;font-variant-numeric:tabular-nums;flex:0 0 auto;">' +
            (idx + 1) +
            "</span>" +
            '<div style="min-width:0;display:flex;flex-direction:column;">' +
            '<strong style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:14px;">' +
            title +
            "</strong>" +
            '<span class="ui-text-muted" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:12px;">' +
            sub +
            "</span></div></div>" +
            '<div style="display:flex;gap:4px;flex:0 0 auto;align-items:center;">' +
            playBtn +
            saveBtn +
            '<a class="ui-btn ui-btn-ghost" style="min-height:34px;padding:4px 10px;font-size:12px;" href="/chat?q=' +
            encodeURIComponent(chatQ) +
            '">💬 Similar</a>' +
            "</div></li>"
          );
        })
        .join("");
    }

    function load(win, kind, allowFallback) {
      if (listEl) listEl.style.opacity = "0.7";
      fetch(
        "/api/recommend/listening-seeds?window=" +
          encodeURIComponent(win) +
          "&kind=" +
          encodeURIComponent(kind) +
          "&limit=8",
        { headers: { Accept: "application/json" }, credentials: "same-origin", cache: "no-store" }
      )
        .then(function (r) {
          return r.ok ? r.json() : null;
        })
        .then(function (data) {
          if (listEl) listEl.style.opacity = "";
          var items = data && Array.isArray(data.items) ? data.items : [];
          if (!items.length && allowFallback && win === "today") {
            load("week", kind, false);
            if (statusEl) {
              statusEl.textContent = "No plays logged today yet — showing This Week instead.";
              statusEl.hidden = false;
            }
            return;
          }
          render(items, "");
        })
        .catch(function () {
          if (listEl) {
            listEl.style.opacity = "";
            listEl.innerHTML =
              '<li class="ui-text-muted" style="padding:8px 0;">Recent listening is unavailable right now.</li>';
          }
        });
    }

    root.addEventListener("click", function (ev) {
      var winBtn = ev.target && ev.target.closest ? ev.target.closest("[data-rp-window]") : null;
      if (winBtn) {
        activeWindow = winBtn.getAttribute("data-rp-window") || "week";
        root.querySelectorAll("[data-rp-window]").forEach(function (b) {
          var active = b === winBtn;
          b.classList.toggle("is-active", active);
          b.setAttribute("aria-selected", active ? "true" : "false");
        });
        load(activeWindow, activeKind, false);
        return;
      }

      var kindBtn = ev.target && ev.target.closest ? ev.target.closest("[data-rp-kind]") : null;
      if (kindBtn) {
        activeKind = kindBtn.getAttribute("data-rp-kind") || "tracks";
        root.querySelectorAll("[data-rp-kind]").forEach(function (b) {
          var active = b === kindBtn;
          b.classList.toggle("is-active", active);
          b.setAttribute("aria-selected", active ? "true" : "false");
        });
        load(activeWindow, activeKind, false);
        return;
      }

      var plBtn = ev.target && ev.target.closest ? ev.target.closest("[data-rp-create-playlist]") : null;
      if (plBtn) {
        var tracks = currentItems
          .map(function (it) {
            return activeKind === "artists"
              ? {
                  track_name: it.top_track_name || "",
                  artist_name: it.name || "",
                  spotify_uri: it.top_track_uri || "",
                }
              : {
                  track_name: it.name || "",
                  artist_name: it.artist_name || "",
                  spotify_uri: it.spotify_uri || "",
                };
          })
          .filter(function (t) {
            return !!t.spotify_uri;
          });
        if (!tracks.length) {
          if (statusEl) {
            statusEl.textContent = "No playable tracks in this window yet — switch to This Week or This Month.";
            statusEl.hidden = false;
          }
          return;
        }
        plBtn.disabled = true;
        plBtn.textContent = "Creating…";
        fetch("/api/spotify/playlists/export", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            name: "SpotRecap · " + windowLabel(activeWindow) + " Pulse",
            description: "Built from your " + windowLabel(activeWindow).toLowerCase() + " listening on SpotRecap",
            tracks: tracks,
          }),
        })
          .then(function (r) {
            return r.json();
          })
          .then(function (res) {
            if (statusEl) {
              statusEl.textContent = res.message || (res.success ? "Playlist created in Spotify!" : "Could not create playlist.");
              statusEl.hidden = false;
            }
          })
          .catch(function () {
            if (statusEl) {
              statusEl.textContent = "Could not create playlist right now.";
              statusEl.hidden = false;
            }
          })
          .finally(function () {
            plBtn.disabled = false;
            plBtn.textContent = "＋ Turn Into Playlist";
          });
      }
    });

    load(activeWindow, activeKind, true);
  }

  document.querySelectorAll("[data-recent-pulse]").forEach(initWidget);
})();
