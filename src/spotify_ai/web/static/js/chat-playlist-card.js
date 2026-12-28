/**
 * S3 · the in-chat playlist card and its full-screen viewer.
 *
 * The chat streams a ``playlist`` event (see ``ai/routes.py``) whose content is
 * the card payload::
 *
 *   {type: "playlist", ok: true, id, name, description, url, uri,
 *    track_count, duration_ms, cover_urls: [...],
 *    tracks: [{name, artist, uri, duration_ms}]}
 *
 * ``window.ChatPlaylistCard.render(payload, mountEl)`` clones
 * ``templates/partials/_playlist_card.html``'s ``<template>``, fills it, and
 * mounts it — once.  The card is deliberately *not* a link: each track row's
 * play/queue buttons call the in-page player (``window.HermesPlayer``), and
 * "Open in Spotify" is the escape hatch beside them.  When the player is not on
 * the page those two buttons render disabled with the reason in their title,
 * because a button that does nothing is worse than one that says why.
 *
 * Two rules the file keeps:
 *
 * * **no invented data** — a missing field renders as absent, not as a guess;
 *   a track with no ``uri`` gets no play/queue buttons at all;
 * * **no dependency on the server** — a payload it does not understand, or a
 *   card already mounted for the same payload, returns ``null`` and the caller
 *   carries on.  The transcript never breaks because a card was unexpected.
 */
(function () {
  "use strict";

  var TEMPLATE_ID = "chat-playlist-card-template";

  /* The same skeleton as the partial, for the surfaces whose template is not in
     the document (the floating sheet's markup belongs to another lane, and
     base.html is frozen).  Kept byte-for-byte equivalent in structure so the
     CSS and the tests see one card. */
  var FALLBACK_HTML =
    '<article class="chat-playlist-card" data-chat-role="playlist-card">' +
    '<div class="chat-playlist-head">' +
    '<div class="chat-playlist-covers" data-role="covers" aria-hidden="true"></div>' +
    '<div class="chat-playlist-meta">' +
    '<p class="chat-playlist-kicker">Spotify playlist</p>' +
    '<h3 class="chat-playlist-title" data-role="title"></h3>' +
    '<p class="chat-playlist-sub" data-role="subtitle"></p>' +
    '<p class="chat-playlist-count" data-role="count"></p>' +
    "</div></div>" +
    '<p class="chat-playlist-reason" data-role="reason" hidden></p>' +
    '<ol class="chat-playlist-tracks" data-role="tracks"></ol>' +
    '<div class="chat-playlist-actions">' +
    '<button type="button" class="ui-btn ui-btn-primary chat-playlist-action" data-role="play-all" ' +
    'data-needs-player="true">' +
    "Play entire playlist here</button>" +
    '<button type="button" class="ui-btn ui-btn-secondary chat-playlist-action" data-role="queue-all" ' +
    'data-testid="playlist-queue-all" data-needs-player="true">' +
    "Queue All</button>" +
    '<button type="button" class="ui-btn ui-btn-secondary chat-playlist-action" data-role="viewer">' +
    "Open viewer</button>" +
    '<button type="button" class="ui-btn ui-btn-secondary chat-playlist-action" data-role="share">' +
    "Share</button>" +
    '<a class="ui-btn ui-btn-secondary chat-playlist-action" data-role="open-spotify" href="#" ' +
    'target="_blank" rel="noopener noreferrer">Open in Spotify</a>' +
    "</div></article>";

  var PLAYER_MISSING = "No player on this page — open Spotify to play this.";
  var lastViewer = null;

  // ── Small helpers ──────────────────────────────────────────────────────

  function text(value) {
    return value === null || value === undefined ? "" : String(value);
  }

  /** ``m:ss`` for a track, ``h:mm`` for a playlist — empty when unknown. */
  function formatDuration(ms) {
    if (typeof ms !== "number" || !isFinite(ms) || ms <= 0) return "";
    var total = Math.round(ms / 1000);
    var hours = Math.floor(total / 3600);
    var minutes = Math.floor((total % 3600) / 60);
    var seconds = total % 60;
    if (hours > 0) return hours + " h " + minutes + " min";
    return minutes + ":" + (seconds < 10 ? "0" + seconds : String(seconds));
  }

  function plural(count, one, many) {
    return count === 1 ? one : many;
  }

  function node(tag, className, value) {
    var el = document.createElement(tag);
    if (className) el.className = className;
    if (value !== undefined && value !== null) el.textContent = String(value);
    return el;
  }

  /** The card skeleton: the document's template when present, else the fallback. */
  function skeleton() {
    var template = document.getElementById(TEMPLATE_ID);
    if (template && template.content && template.content.firstElementChild) {
      return template.content.firstElementChild.cloneNode(true);
    }
    var holder = document.createElement("template");
    holder.innerHTML = FALLBACK_HTML;
    return holder.content.firstElementChild;
  }

  // ── The player ─────────────────────────────────────────────────────────

  function player() {
    var api = window.HermesPlayer;
    return api && typeof api.command === "function" ? api : null;
  }

  /**
   * Send one command to the in-page player, if there is one.
   *
   * @returns {boolean} whether the player took it — the caller uses this to
   *   decide between "sent" and the disabled state's tooltip.
   */
  function playerCommand(name, payload) {
    var api = player();
    if (!api) return false;
    try {
      api.command(name, payload);
      return true;
    } catch (err) {
      if (window.HermesDebug && window.HermesDebug.log) {
        window.HermesDebug.log("Spotify SDK", "player command failed", {
          name: name,
          error: String(err && err.message ? err.message : err),
        });
      }
      return false;
    }
  }

  /** Paint the "no player" state on every player-dependent control of a card. */
  function syncPlayerState(card) {
    if (!card) return;
    var enabled = !!player();
    Array.prototype.forEach.call(
      card.querySelectorAll('[data-needs-player="true"]'),
      function (button) {
        // A row play button with a preview_url remains usable without a player.
        if (
          button.getAttribute("data-track-action") === "play" &&
          button.getAttribute("data-track-preview-source") === "true"
        ) {
          button.disabled = false;
          button.removeAttribute("title");
          button.setAttribute("aria-disabled", "false");
          return;
        }
        button.disabled = !enabled;
        if (enabled) button.removeAttribute("title");
        else button.setAttribute("title", PLAYER_MISSING);
        button.setAttribute("aria-disabled", enabled ? "false" : "true");
      }
    );
  }

  /** Re-check every mounted card — a player that arrives late is still usable. */
  function refreshPlayerState() {
    Array.prototype.forEach.call(
      document.querySelectorAll(".chat-playlist-card"),
      syncPlayerState
    );
  }

  // ── Render ─────────────────────────────────────────────────────────────

  function extractTrackId(track) {
    if (!track) return "";
    if (track.spotify_id) return String(track.spotify_id);
    if (track.id) return String(track.id);
    var uri = String(track.uri || "");
    if (uri.indexOf("spotify:track:") === 0) return uri.slice("spotify:track:".length);
    return "";
  }

  function syncSavedHearts(scope) {
    var api = window.HermesPlayer;
    if (!api || typeof api.isSaved !== "function") return;
    var root = scope || document;
    Array.prototype.forEach.call(
      root.querySelectorAll('.chat-playlist-track-btn--like'),
      function (btn) {
        var row = btn.closest(".chat-playlist-track");
        var tid = row ? row.getAttribute("data-track-id") : "";
        var saved = !!(tid && api.isSaved(tid));
        btn.setAttribute("aria-pressed", saved ? "true" : "false");
        btn.classList.toggle("is-liked", saved);
      }
    );
  }

  // 30-second preview fallback when no Connect player is on the page.
  var previewAudio = null;
  var previewButton = null;

  function stopPreview() {
    if (previewAudio) {
      try {
        previewAudio.pause();
      } catch (_) {
        /* audio element may already be gone */
      }
      previewAudio = null;
    }
    if (previewButton) {
      previewButton.textContent = "\u25B6";
      previewButton.classList.remove("is-playing");
      previewButton.setAttribute("aria-pressed", "false");
      previewButton = null;
    }
  }

  function togglePreview(button, previewUrl) {
    if (!previewUrl) return false;
    if (previewButton === button) {
      stopPreview();
      return true;
    }
    stopPreview();
    try {
      previewAudio = new Audio(previewUrl);
      previewButton = button;
      button.textContent = "\u25A0";
      button.classList.add("is-playing");
      button.setAttribute("aria-pressed", "true");
      previewAudio.addEventListener("ended", stopPreview);
      previewAudio.addEventListener("error", stopPreview);
      var played = previewAudio.play();
      if (played && typeof played.catch === "function") {
        played.catch(stopPreview);
      }
      return true;
    } catch (_) {
      stopPreview();
      return false;
    }
  }

  function spotifyTrackUrl(tid, name, artist) {
    if (tid) return "https://open.spotify.com/track/" + encodeURIComponent(tid);
    var query = [name, artist].filter(Boolean).join(" ").trim();
    return query
      ? "https://open.spotify.com/search/" + encodeURIComponent(query)
      : "https://open.spotify.com/";
  }

  function renderTrackRow(track, index) {
    var item = node("li", "chat-playlist-track");
    var uri = text(track && track.uri);
    var tid = extractTrackId(track);
    var previewUrl = text(track && track.preview_url);
    var name = text(track && track.name) || "Untitled";
    var artist = text(track && track.artist);
    item.setAttribute("data-track-uri", uri);
    if (tid) item.setAttribute("data-track-id", tid);
    if (previewUrl) item.setAttribute("data-track-preview", previewUrl);
    if (track && track.name) item.setAttribute("data-track-name", name);
    if (track && track.artist) item.setAttribute("data-track-artist", artist);
    if (track && (track.image_url || track.cover_url)) {
      item.setAttribute("data-track-image", text(track.image_url || track.cover_url));
    }

    var position = node("span", "chat-playlist-track-index", String(index + 1));
    item.appendChild(position);

    var meta = node("span", "chat-playlist-track-meta");
    meta.appendChild(node("span", "chat-playlist-track-name", name));
    meta.appendChild(node("span", "chat-playlist-track-artist", artist));
    item.appendChild(meta);

    var duration = formatDuration(track && track.duration_ms);
    if (duration) item.appendChild(node("span", "chat-playlist-track-time", duration));

    var actions = node("span", "chat-playlist-track-actions");

    var play = node("button", "ui-btn ui-btn-ghost chat-playlist-track-btn", "\u25B6");
    play.type = "button";
    play.setAttribute("data-track-action", "play");
    if (previewUrl) play.setAttribute("data-track-preview-source", "true");
    // A row play button is always actionable: in-page player when available,
    // else the 30s preview, else the per-row Spotify link beside it.
    play.setAttribute("aria-label", "Play " + name);
    play.setAttribute("aria-pressed", "false");
    actions.appendChild(play);

    var likedNow = !!(
      (track && track.liked) ||
      (tid && window.HermesPlayer && typeof window.HermesPlayer.isSaved === "function" && window.HermesPlayer.isSaved(tid))
    );
    var likeBtn = node("button", "ui-btn ui-btn-ghost chat-playlist-track-btn chat-playlist-track-btn--like", likedNow ? "\u2665" : "\u2661");
    likeBtn.type = "button";
    likeBtn.setAttribute("data-testid", "track-like-btn");
    likeBtn.setAttribute("data-track-action", "like");
    likeBtn.setAttribute("aria-pressed", likedNow ? "true" : "false");
    likeBtn.classList.toggle("is-liked", likedNow);
    likeBtn.setAttribute("aria-label", "Save " + name + " to Liked Songs");
    if (!tid && !uri) {
      likeBtn.disabled = true;
      likeBtn.setAttribute("aria-disabled", "true");
      likeBtn.title = "No Spotify id was returned for this track — open it in Spotify to save it.";
    }
    actions.appendChild(likeBtn);

    if (uri || tid) {
      var addPl = node("button", "ui-btn ui-btn-ghost chat-playlist-track-btn", "\u271A");
      addPl.type = "button";
      addPl.setAttribute("data-testid", "track-add-playlist-btn");
      addPl.setAttribute("data-track-action", "add-playlist");
      addPl.setAttribute("aria-label", "Add " + name + " to playlist");
      actions.appendChild(addPl);

      var queue = node("button", "ui-btn ui-btn-ghost chat-playlist-track-btn", "\uFF0B");
      queue.type = "button";
      queue.setAttribute("data-track-action", "queue");
      queue.setAttribute("data-needs-player", "true");
      queue.setAttribute("aria-label", "Add " + name + " to the queue");
      actions.appendChild(queue);

      var more = node("button", "ui-btn ui-btn-ghost chat-playlist-track-btn chat-playlist-track-btn--more", "\u22EF");
      more.type = "button";
      more.setAttribute("data-track-action", "more");
      more.setAttribute("data-testid", "track-more-btn");
      more.setAttribute("aria-label", "More actions for " + name);
      actions.appendChild(more);
    }

    var openLink = node("a", "ui-btn ui-btn-ghost chat-playlist-track-btn chat-playlist-track-open", "\u2197");
    openLink.href = spotifyTrackUrl(tid, name, artist);
    openLink.target = "_blank";
    openLink.rel = "noopener noreferrer";
    openLink.setAttribute("data-testid", "track-open-spotify");
    openLink.setAttribute("aria-label", "Open " + name + " in Spotify");
    openLink.title = "Open in Spotify";
    actions.appendChild(openLink);

    item.appendChild(actions);
    return item;
  }

  function fillCovers(container, payload) {
    container.innerHTML = "";
    var covers = (payload && payload.cover_urls) || [];
    var seen = 0;
    for (var i = 0; i < covers.length && seen < 4; i++) {
      var url = covers[i];
      if (!url) continue;
      var img = document.createElement("img");
      img.className = "chat-playlist-cover";
      img.src = url;
      img.alt = "";
      img.loading = "lazy";
      img.referrerPolicy = "no-referrer";
      container.appendChild(img);
      seen++;
    }
    if (!seen) {
      var placeholder = node("span", "chat-playlist-cover chat-playlist-cover-empty", "♪");
      container.appendChild(placeholder);
    }
    container.setAttribute("data-covers", String(seen));
  }

  function fillCard(card, payload) {
    var title = card.querySelector('[data-role="title"]');
    var subtitle = card.querySelector('[data-role="subtitle"]');
    var count = card.querySelector('[data-role="count"]');
    var reason = card.querySelector('[data-role="reason"]');
    var tracklist = card.querySelector('[data-role="tracks"]');
    var open = card.querySelector('[data-role="open-spotify"]');
    var playAll = card.querySelector('[data-role="play-all"]');
    var viewer = card.querySelector('[data-role="viewer"]');
    var share = card.querySelector('[data-role="share"]');

    var tracks = Array.isArray(payload.tracks) ? payload.tracks : [];
    var name = text(payload.name) || "Untitled playlist";
    if (title) title.textContent = name;
    if (subtitle) {
      subtitle.textContent = text(payload.description);
      if (!payload.description) subtitle.hidden = true;
    }

    var total = typeof payload.track_count === "number" ? payload.track_count : tracks.length;
    var duration = formatDuration(payload.duration_ms);
    if (count) {
      count.textContent =
        total + " " + plural(total, "track", "tracks") + (duration ? " · " + duration : "");
    }

    if (reason) {
      if (payload.ok === false) {
        reason.hidden = false;
        reason.textContent =
          text(payload.detail) ||
          "Spotify did not create this playlist (" + text(payload.reason || "blocked") + ").";
      } else {
        reason.hidden = true;
        reason.textContent = "";
      }
    }

    fillCovers(card.querySelector('[data-role="covers"]'), payload);

    if (tracklist) {
      tracklist.innerHTML = "";
      tracks.forEach(function (track, index) {
        tracklist.appendChild(renderTrackRow(track || {}, index));
      });
      tracklist.hidden = tracks.length === 0;
    }

    if (open) {
      if (payload.url) {
        open.href = payload.url;
        open.hidden = false;
        open.setAttribute("data-playlist-url", payload.url);
      } else {
        open.hidden = true;
        open.removeAttribute("href");
      }
    }
    if (playAll) playAll.hidden = !(typeof payload.uri === "string" && payload.uri.indexOf("spotify:") === 0);
    if (viewer) viewer.hidden = tracks.length === 0;
    if (share) share.hidden = !(payload.url || payload.uri || payload.name);

    card.setAttribute("data-playlist-id", text(payload.id));
    card.setAttribute("data-playlist-ok", payload.ok === false ? "false" : "true");

    card.addEventListener("click", function (event) {
      var target = event.target;
      if (!target || !target.closest) return;

      var trackButton = target.closest("[data-track-action]");
      if (trackButton && card.contains(trackButton)) {
        event.preventDefault();
        var row = trackButton.closest(".chat-playlist-track");
        var uri = row ? row.getAttribute("data-track-uri") : "";
        var tid = row ? row.getAttribute("data-track-id") : "";
        var trackObj = {
          uri: uri,
          spotify_id: tid,
          name: row ? row.getAttribute("data-track-name") || "" : "",
          artist: row ? row.getAttribute("data-track-artist") || "" : "",
          image_url: row ? row.getAttribute("data-track-image") || "" : "",
          preview_url: row ? row.getAttribute("data-track-preview") || "" : "",
        };
        var verb = trackButton.getAttribute("data-track-action");
        var api = player();
        if (verb === "like") {
          if (trackButton.disabled) return;
          if (api && typeof api.toggleLike === "function") {
            api.toggleLike(trackObj);
            return;
          }
          if (tid) {
            var wasLiked = trackButton.getAttribute("aria-pressed") === "true";
            var method = wasLiked ? "DELETE" : "PUT";
            var likeUrl = wasLiked
              ? "/api/spotify/player/like?spotify_id=" + encodeURIComponent(tid)
              : "/api/spotify/player/like";
            var likeOpts = { method: method, headers: { "Content-Type": "application/json" } };
            if (!wasLiked) {
              likeOpts.body = JSON.stringify({
                spotify_id: tid,
                uri: uri || "spotify:track:" + tid,
                name: trackObj.name,
                artist: trackObj.artist,
              });
            }
            fetch(likeUrl, likeOpts)
              .then(function (response) {
                return response.ok ? response.json() : null;
              })
              .then(function (body) {
                if (!body) return;
                var saved = body.liked != null ? !!body.liked : !wasLiked;
                trackButton.setAttribute("aria-pressed", saved ? "true" : "false");
                trackButton.classList.toggle("is-liked", saved);
                trackButton.textContent = saved ? "\u2665" : "\u2661";
              })
              .catch(function () {});
          }
          return;
        }
        if (verb === "more") {
          openTrackActionSheet(trackObj, row);
          return;
        }
        if (verb === "add-playlist") {
          if (api && typeof api.openPlaylistPicker === "function") {
            api.openPlaylistPicker(trackObj);
          }
          return;
        }
        if (verb === "play") {
          if (api && uri) {
            var played = playerCommand("play_uri", { uri: uri, track: trackObj });
            if (played) return;
          }
          if (trackObj.preview_url) {
            togglePreview(trackButton, trackObj.preview_url);
            return;
          }
          if (api && uri) {
            trackButton.setAttribute("title", PLAYER_MISSING);
          } else {
            // No in-page player and no preview: open Spotify for this track.
            var open = row
              ? row.querySelector('[data-testid="track-open-spotify"]')
              : null;
            if (open && typeof open.click === "function") open.click();
          }
          return;
        }
        if (!uri) return;
        var sent = playerCommand(
          verb === "queue" ? "queue" : "play_uri",
          verb === "queue" ? { uri: uri } : { uri: uri, track: trackObj }
        );
        if (!sent) trackButton.setAttribute("title", PLAYER_MISSING);
        return;
      }

      var role = target.closest(".chat-playlist-action");
      if (!role || !card.contains(role)) return;
      var action = role.getAttribute("data-role");
      if (action === "play-all") {
        event.preventDefault();
        if (!payload.uri || payload.uri.indexOf("spotify:") !== 0) return;
        if (!playerCommand("play_uri", { context_uri: payload.uri })) {
          role.setAttribute("title", PLAYER_MISSING);
        }
      } else if (action === "queue-all") {
        event.preventDefault();
        var uris = (tracks || []).map(function (t) { return t && t.uri; }).filter(Boolean);
        if (!uris.length) return;
        role.disabled = true;
        Promise.all(uris.slice(0, 20).map(function (u) { return playerCommand("queue", { uri: u }); }))
          .finally(function () {
            role.disabled = false;
            role.textContent = "Queued (" + uris.length + ")";
          });
      } else if (action === "viewer") {
        event.preventDefault();
        openViewer(payload);
      } else if (action === "share") {
        event.preventDefault();
        sharePlaylist(payload, role);
      }
    });
  }

  function sharePlaylist(payload, button) {
    if (!payload || typeof payload !== "object") return Promise.resolve(false);
    var title = text(payload.name) || "Spotify playlist";
    var url = text(payload.url || "");
    var shareText = text(payload.description) || title;
    var shareData = { title: title, text: shareText };
    if (url) shareData.url = url;

    if (typeof navigator !== "undefined" && typeof navigator.share === "function") {
      return Promise.resolve()
        .then(function () {
          return navigator.share(shareData);
        })
        .then(function () {
          if (button) {
            button.textContent = "Shared";
            button.setAttribute("data-share-state", "shared");
          }
          return true;
        })
        .catch(function () {
          return false;
        });
    }

    var fallbackText = url || text(payload.uri) || title;
    if (
      typeof navigator !== "undefined" &&
      navigator.clipboard &&
      typeof navigator.clipboard.writeText === "function"
    ) {
      return Promise.resolve()
        .then(function () {
          return navigator.clipboard.writeText(fallbackText);
        })
        .then(function () {
          if (button) {
            button.textContent = "Copied link";
            button.setAttribute("data-share-state", "copied");
          }
          return true;
        })
        .catch(function () {
          return false;
        });
    }
    return Promise.resolve(false);
  }

  /**
   * Mount the card for *payload* into *mount* (a bubble or a slot inside one).
   *
   * @param {object} payload The ``playlist`` event's parsed content.
   * @param {Element} mount Where to append it; defaults to the transcript.
   * @returns {Element|null} The card, or ``null`` for a payload that is not a
   *   playlist (the caller then renders nothing and the answer stands alone).
   */
  function render(payload, mount) {
    if (!payload || typeof payload !== "object") return null;
    if (payload.type && payload.type !== "playlist") return null;
    if (!mount || !mount.appendChild) mount = document.querySelector(".chat-messages");
    if (!mount) return null;

    var card = skeleton();
    if (!card) return null;
    card.classList.add("chat-playlist-card-mounted");
    fillCard(card, payload);
    mount.appendChild(card);
    syncPlayerState(card);
    var ids = (payload.tracks || []).map(extractTrackId).filter(Boolean);
    if (ids.length && window.HermesPlayer && typeof window.HermesPlayer.checkSaved === "function") {
      window.HermesPlayer.checkSaved(ids);
    }
    return card;
  }

  function renderTracks(payload, mount) {
    if (!payload || !Array.isArray(payload.tracks) || !payload.tracks.length) return null;
    var first = payload.tracks[0] || {};
    return render(
      {
        type: "playlist",
        ok: true,
        id: "tracks-" + Date.now(),
        name: payload.title || "Recommended Tracks",
        description: "Tap play to listen (or audition preview), heart to save, or + to add to a playlist.",
        track_count: payload.tracks.length,
        cover_urls: payload.tracks.map(function (t) { return t && (t.image_url || t.cover_url); }).filter(Boolean).slice(0, 4),
        uri: first.uri || "",
        tracks: payload.tracks,
      },
      mount
    );
  }

  // ── P2.3 · compact URI track cards & ⋯ action sheet ──────────────────

  function closeTrackSheet() {
    var open = document.querySelector(".chat-track-sheet");
    if (open) open.remove();
  }

  function openTrackActionSheet(track, anchor) {
    closeTrackSheet();
    if (!track) return null;
    var sheet = node("div", "chat-track-sheet");
    sheet.setAttribute("role", "dialog");
    sheet.setAttribute("aria-label", "Track actions for " + (text(track.name) || "track"));
    var title = node("p", "chat-track-sheet-title", text(track.name) || "Track options");
    sheet.appendChild(title);
    var actions = node("div", "chat-track-sheet-actions");
    function addButton(label, action) {
      var btn = node("button", "ui-btn ui-btn-secondary chat-track-sheet-btn", label);
      btn.type = "button";
      btn.setAttribute("data-track-action", "more");
      btn.setAttribute("data-sheet-action", action);
      actions.appendChild(btn);
      return btn;
    }
    var queueBtn = addButton("Queue", "queue");
    queueBtn.addEventListener("click", function () {
      if (track.uri) playerCommand("queue", { uri: track.uri });
      closeTrackSheet();
    });
    var existingBtn = addButton("Add to Existing Playlist", "add-existing");
    var newBtn = addButton("Add to New Playlist", "add-new");
    function pickPlaylist() {
      var api = player();
      if (api && typeof api.openPlaylistPicker === "function") {
        api.openPlaylistPicker(track);
      }
      closeTrackSheet();
    }
    existingBtn.addEventListener("click", pickPlaylist);
    newBtn.addEventListener("click", pickPlaylist);
    var cancel = node("button", "ui-btn ui-btn-ghost", "Cancel");
    cancel.type = "button";
    cancel.addEventListener("click", closeTrackSheet);
    actions.appendChild(cancel);
    sheet.appendChild(actions);
    sheet.addEventListener("click", function (event) {
      if (event.target === sheet) closeTrackSheet();
    });
    if (anchor && anchor.parentNode) anchor.parentNode.insertBefore(sheet, anchor.nextSibling);
    else document.body.appendChild(sheet);
    return sheet;
  }

  function renderUriCards(uris, mount) {
    if (!mount || !Array.isArray(uris)) return null;
    var rendered = [];
    uris.forEach(function (raw) {
      var uri = text(raw);
      var tid = extractTrackId({ uri: uri });
      if (!tid) return;
      var card = node("article", "chat-track-uri-card");
      card.setAttribute("data-testid", "chat-track-card");
      card.setAttribute("data-track-uri", "spotify:track:" + tid);
      card.setAttribute("data-track-id", tid);
      var art = node("span", "chat-track-uri-art", "♪");
      var img = document.createElement("img");
      img.alt = "";
      img.hidden = true;
      img.referrerPolicy = "no-referrer";
      art.appendChild(img);
      card.appendChild(art);
      var meta = node("span", "chat-track-uri-meta");
      var name = node("span", "chat-track-uri-name", "Loading track…");
      var artist = node("span", "chat-track-uri-artist", "");
      meta.appendChild(name);
      meta.appendChild(artist);
      card.appendChild(meta);
      var actions = node("span", "chat-track-uri-actions");
      var trackObj = { uri: "spotify:track:" + tid, spotify_id: tid, name: "", artist: "" };
      var play = node("button", "ui-btn ui-btn-ghost chat-playlist-track-btn", "\u25B6");
      play.type = "button";
      play.setAttribute("data-track-action", "play");
      play.setAttribute("aria-label", "Play track");
      actions.appendChild(play);
      var like = node("button", "ui-btn ui-btn-ghost chat-playlist-track-btn", "\u2661");
      like.type = "button";
      like.setAttribute("data-track-action", "like");
      like.setAttribute("data-testid", "track-like-btn");
      like.setAttribute("aria-label", "Save track to Liked Songs");
      actions.appendChild(like);
      var thumbUp = node("button", "ui-btn ui-btn-ghost chat-playlist-track-btn chat-track-thumb-btn", "\uD83D\uDC4D");
      thumbUp.type = "button";
      thumbUp.setAttribute("data-track-action", "thumb_up");
      thumbUp.setAttribute("aria-label", "More like this track");
      thumbUp.setAttribute("aria-pressed", "false");
      actions.appendChild(thumbUp);
      var thumbDown = node("button", "ui-btn ui-btn-ghost chat-playlist-track-btn chat-track-thumb-btn", "\uD83D\uDC4E");
      thumbDown.type = "button";
      thumbDown.setAttribute("data-track-action", "thumb_down");
      thumbDown.setAttribute("aria-label", "Less like this track");
      thumbDown.setAttribute("aria-pressed", "false");
      actions.appendChild(thumbDown);
      var more = node("button", "ui-btn ui-btn-ghost chat-playlist-track-btn", "\u22EF");
      more.type = "button";
      more.setAttribute("data-track-action", "more");
      more.setAttribute("aria-label", "More track actions");
      actions.appendChild(more);
      card.appendChild(actions);

      card.addEventListener("click", function (event) {
        var target = event.target;
        if (!target || !target.closest) return;
        var btn = target.closest("[data-track-action]");
        if (!btn) return;
        event.preventDefault();
        var verb = btn.getAttribute("data-track-action");
        var api = player();
        if (verb === "more") {
          openTrackActionSheet(trackObj, card);
          return;
        }
        if (verb === "thumb_up" || verb === "thumb_down") {
          var isUp = verb === "thumb_up";
          thumbUp.setAttribute("aria-pressed", isUp ? "true" : "false");
          thumbDown.setAttribute("aria-pressed", isUp ? "false" : "true");
          var label = (trackObj.name || ("Track " + tid)) + (trackObj.artist ? " by " + trackObj.artist : "");
          fetch("/api/chat/suggestions/feedback", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            credentials: "same-origin",
            body: JSON.stringify({
              query: (isUp ? "More tracks like " : "Fewer tracks like ") + label,
              action: isUp ? "tap" : "dismiss",
              kind: isUp ? "recommendation_like" : "recommendation_dislike",
              track_uri: trackObj.uri,
            }),
          }).catch(function () {});
          return;
        }
        if (verb === "like") {
          if (api && typeof api.toggleLike === "function") {
            api.toggleLike(trackObj);
            return;
          }
          fetch("/api/spotify/player/like", {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            credentials: "same-origin",
            body: JSON.stringify(trackObj),
          }).catch(function () {});
          return;
        }
        if (verb === "play" && !playerCommand("play_uri", trackObj)) {
          if (trackObj.preview_url) togglePreview(btn, trackObj.preview_url);
          else btn.setAttribute("title", PLAYER_MISSING);
        }
      });

      mount.appendChild(card);
      rendered.push(card);
      if (typeof fetch === "function") {
        fetch("/api/ui/oembed?url=" + encodeURIComponent("spotify:track:" + tid))
          .then(function (response) { return response.ok ? response.json() : null; })
          .then(function (data) {
            if (!data) return;
            var titleText = text(data.title) || ("Track " + tid);
            name.textContent = titleText;
            artist.textContent = text(data.author_name);
            trackObj.name = titleText;
            trackObj.artist = text(data.author_name);
            if (data.thumbnail_url) {
              img.src = data.thumbnail_url;
              img.hidden = false;
            }
          })
          .catch(function () {
            name.textContent = "Track " + tid;
          });
      }
    });
    return rendered.length ? rendered : null;
  }

  // ── v7 P1.2 · Live Inline DJ Now Playing & Queue Card ────────────────

  function renderDjMix(payload, mount) {
    if (!payload || typeof payload !== "object") return null;
    var tracks = Array.isArray(payload.tracks) ? payload.tracks : [];
    if (!tracks.length) return null;
    if (!mount || !mount.appendChild) mount = document.querySelector(".chat-messages");
    if (!mount) return null;

    var card = node("article", "chat-dj-card");
    card.setAttribute("data-testid", "chat-dj-card");
    card.setAttribute("data-chat-role", "dj-mix-card");

    var head = node("div", "chat-dj-head");
    var kicker = node("p", "chat-playlist-diff-kicker", payload.started ? "Live Spotify DJ" : "Instant DJ Mix");
    head.appendChild(kicker);
    if (payload.device && payload.device.name) {
      head.appendChild(node("span", "chat-dj-device", "Playing on " + text(payload.device.name)));
    }
    card.appendChild(head);

    card.appendChild(node("h3", "chat-playlist-diff-title", text(payload.title || payload.prompt) || "Your instant mix"));
    if (payload.detail) {
      card.appendChild(node("p", "chat-playlist-diff-summary", text(payload.detail)));
    }

    var trackMount = node("div", "chat-dj-tracks");
    var uris = tracks.map(function (t) { return text(t && t.uri); }).filter(Boolean);
    if (uris.length) {
      renderUriCards(uris, trackMount);
    }
    card.appendChild(trackMount);

    var footer = node("div", "chat-playlist-diff-actions");
    var playFirst = node("button", "ui-btn ui-btn-primary", payload.started ? "Skip next" : "Play mix");
    playFirst.type = "button";
    playFirst.setAttribute("data-dj-action", payload.started ? "next" : "play");
    playFirst.addEventListener("click", function () {
      if (payload.started) {
        playerCommand("next", {});
      } else if (uris[0]) {
        playerCommand("play_uri", { uri: uris[0] });
      }
    });
    footer.appendChild(playFirst);

    var saveBtn = node("button", "ui-btn ui-btn-secondary", "Save as Playlist");
    saveBtn.type = "button";
    saveBtn.setAttribute("data-dj-action", "save-playlist");
    saveBtn.addEventListener("click", function () {
      saveBtn.disabled = true;
      saveBtn.textContent = "Saving…";
      fetch("/api/spotify/playlists/create", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({
          name: text(payload.title || payload.prompt || "SpotRecap DJ Mix").slice(0, 80),
          description: "Curated live by SpotRecap Instant DJ",
          uris: uris,
          public: false,
        }),
      })
        .then(function (r) { return r.json(); })
        .then(function (body) {
          saveBtn.textContent = body && body.ok ? "Saved to Spotify" : "Save failed";
          if (!body || !body.ok) saveBtn.disabled = false;
        })
        .catch(function () {
          saveBtn.textContent = "Save failed";
          saveBtn.disabled = false;
        });
    });
    footer.appendChild(saveBtn);
    card.appendChild(footer);

    mount.appendChild(card);
    return card;
  }

  // ── P2.4 / v7 P1.3 · preview-first NL playlist diff card ─────────────

  function renderPlaylistDiff(payload, mount) {
    if (!payload || typeof payload !== "object") return null;
    var diff = payload.diff && typeof payload.diff === "object" ? payload.diff : null;
    if (!diff) return null;
    if (!mount || !mount.appendChild) mount = document.querySelector(".chat-messages");
    if (!mount) return null;
    var playlistId = text(payload.playlist_id || payload.id);
    var alternatives = Array.isArray(payload.alternatives) ? payload.alternatives.slice() : [];
    var card = node("article", "chat-playlist-diff");
    card.setAttribute("data-testid", "chat-playlist-diff");
    card.setAttribute("data-chat-role", "playlist-diff-card");
    card.appendChild(node("p", "chat-playlist-diff-kicker", playlistId ? "Playlist edit preview" : "New playlist preview"));
    card.appendChild(node("h3", "chat-playlist-diff-title", text(payload.name) || "Proposed playlist changes"));
    var summary = node(
      "p",
      "chat-playlist-diff-summary",
      "+" + (diff.add_count || (diff.adds || []).length) +
        " add · " + (diff.remove_count || (diff.removes || []).length) + " remove · " +
        (diff.keep_count || (diff.kept || []).length) + " keep"
    );
    card.appendChild(summary);
    var status = node("p", "chat-playlist-diff-status");
    status.setAttribute("role", "status");
    card.appendChild(status);

    var accepted = {};
    var removed = {};
    var currentAdds = (diff.adds || []).map(function (t) { return Object.assign({}, t || {}); });
    var lists = node("div", "chat-playlist-diff-lists");

    function renderGroup(label, rows, change) {
      if (!rows || !rows.length) return;
      var group = node("div", "chat-playlist-diff-group");
      group.appendChild(node("p", "chat-playlist-diff-group-title", label));
      var list = node("ul", "chat-playlist-diff-tracks");
      rows.forEach(function (track, idx) {
        var item = node("li", "chat-playlist-diff-track");
        var uri = text(track && track.uri);
        var key = uri || (text(track.name) + "::" + text(track.artist)).toLowerCase();
        if (change === "add") accepted[key] = true;
        item.setAttribute("data-uri", uri);
        var meta = node("span", "chat-playlist-diff-track-meta");
        var nameEl = node("span", "chat-playlist-diff-track-name", text(track.name) || "Track");
        var artistEl = node("span", "chat-playlist-diff-track-artist", text(track.artist) || "");
        meta.appendChild(nameEl);
        meta.appendChild(artistEl);
        item.appendChild(meta);
        var buttons = node("span", "chat-playlist-diff-track-actions");
        var previewBtn = node("button", "ui-btn ui-btn-ghost", "\u25B6");
        previewBtn.type = "button";
        previewBtn.setAttribute("data-diff-action", "play");
        previewBtn.setAttribute("aria-label", "Preview track");
        previewBtn.addEventListener("click", function () {
          var liveTrack = change === "add" ? currentAdds[idx] : track;
          if (liveTrack && liveTrack.uri) {
            playerCommand("play_uri", liveTrack);
          }
        });
        buttons.appendChild(previewBtn);

        if (change === "add") {
          function mark(btn, state) {
            Array.prototype.forEach.call(buttons.querySelectorAll("button"), function (b) {
              if (b !== previewBtn) b.setAttribute("aria-pressed", b === btn ? "true" : "false");
            });
            var cur = currentAdds[idx];
            var curKey = text(cur && cur.uri) || (text(cur && cur.name) + "::" + text(cur && cur.artist)).toLowerCase();
            accepted[curKey] = state !== "reject";
            item.setAttribute("data-decision", state);
          }
          var accept = node("button", "ui-btn ui-btn-secondary", "Accept");
          accept.type = "button";
          accept.setAttribute("data-diff-action", "accept");
          accept.addEventListener("click", function () { mark(accept, "accept"); });
          var swap = node("button", "ui-btn ui-btn-ghost", "Swap");
          swap.type = "button";
          swap.setAttribute("data-diff-action", "swap");
          swap.addEventListener("click", function () {
            mark(swap, "swap");
            var applySwap = function (replacement) {
              if (!replacement || !replacement.uri) return;
              var oldCur = currentAdds[idx];
              var oldKey = text(oldCur && oldCur.uri) || (text(oldCur && oldCur.name) + "::" + text(oldCur && oldCur.artist)).toLowerCase();
              delete accepted[oldKey];
              currentAdds[idx] = replacement;
              var newKey = text(replacement.uri);
              accepted[newKey] = true;
              item.setAttribute("data-uri", newKey);
              nameEl.textContent = text(replacement.name) || "Track";
              artistEl.textContent = text(replacement.artist) || "";
              status.textContent = "Swapped in " + (text(replacement.name) || "a fresh track") + ".";
            };
            if (alternatives.length) {
              applySwap(alternatives.shift());
              return;
            }
            swap.disabled = true;
            var excludeUris = currentAdds.map(function (t) { return text(t && t.uri); }).filter(Boolean);
            fetch("/api/spotify/playlists/swap-track", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              credentials: "same-origin",
              body: JSON.stringify({
                prompt: text(payload.prompt || payload.name || ""),
                exclude_uris: excludeUris,
                artist: text(currentAdds[idx] && currentAdds[idx].artist),
              }),
            })
              .then(function (r) { return r.ok ? r.json() : null; })
              .then(function (body) {
                if (body && body.ok && body.track) applySwap(body.track);
                else status.textContent = "No alternate track found — marked for swap.";
              })
              .catch(function () { status.textContent = "Could not fetch swap candidate."; })
              .finally(function () { swap.disabled = false; });
          });
          var reject = node("button", "ui-btn ui-btn-ghost", "Reject");
          reject.type = "button";
          reject.setAttribute("data-diff-action", "reject");
          reject.addEventListener("click", function () { mark(reject, "reject"); });
          buttons.appendChild(accept);
          buttons.appendChild(swap);
          buttons.appendChild(reject);
        } else if (change === "remove") {
          removed[key] = true;
          var keep = node("button", "ui-btn ui-btn-ghost", "Keep");
          keep.type = "button";
          keep.setAttribute("data-diff-action", "keep");
          keep.setAttribute("aria-pressed", "false");
          keep.addEventListener("click", function () {
            removed[key] = keep.getAttribute("aria-pressed") !== "true";
            keep.setAttribute("aria-pressed", removed[key] ? "true" : "false");
            keep.textContent = removed[key] ? "Removing" : "Keep";
          });
          buttons.appendChild(keep);
        }
        item.appendChild(buttons);
        list.appendChild(item);
      });
      group.appendChild(list);
      lists.appendChild(group);
    }
    renderGroup("Proposed additions", currentAdds, "add");
    renderGroup("Proposed removals", diff.removes || [], "remove");
    card.appendChild(lists);

    var footer = node("div", "chat-playlist-diff-actions");
    var confirm = node("button", "ui-btn ui-btn-primary chat-playlist-diff-confirm", playlistId ? "Confirm changes" : "Save playlist to Spotify");
    confirm.type = "button";
    confirm.setAttribute("data-diff-action", "confirm");
    confirm.addEventListener("click", function () {
      confirm.disabled = true;
      status.textContent = playlistId ? "Applying changes…" : "Creating playlist on Spotify…";
      var acceptedUris = [];
      (diff.kept || []).forEach(function (t) { if (t && t.uri) acceptedUris.push(t.uri); });
      currentAdds.forEach(function (t) {
        var key = text(t.uri) || (text(t.name) + "::" + text(t.artist)).toLowerCase();
        if (accepted[key] !== false && t.uri) acceptedUris.push(t.uri);
      });
      var rejectedUris = currentAdds.filter(function (t) {
        var key = text(t.uri) || (text(t.name) + "::" + text(t.artist)).toLowerCase();
        return accepted[key] === false && t.uri;
      }).map(function (t) { return t.uri; });

      if (!playlistId) {
        fetch("/api/spotify/playlists/create", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          credentials: "same-origin",
          body: JSON.stringify({
            name: text(payload.name || "SpotRecap Mix"),
            description: text(payload.description || "Built via SpotRecap Chat"),
            uris: acceptedUris,
            public: false,
          }),
        })
          .then(function (response) { return response.json(); })
          .then(function (body) {
            if (!body || body.ok === false) {
              status.textContent = (body && body.detail) || "Could not create playlist.";
              confirm.disabled = false;
              return;
            }
            status.textContent = "Playlist saved to Spotify (" + acceptedUris.length + " tracks).";
            card.setAttribute("data-applied", "true");
          })
          .catch(function () {
            status.textContent = "Could not create playlist.";
            confirm.disabled = false;
          });
        return;
      }

      fetch("/api/spotify/playlists/" + encodeURIComponent(playlistId) + "/refine", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({
          prompt: text(payload.prompt || payload.name || "Refine playlist"),
          instruction: text(payload.instruction || "Apply these proposed changes"),
          preview: false,
          accepted_uris: acceptedUris,
          rejected_uris: rejectedUris,
        }),
      })
        .then(function (response) { return response.json(); })
        .then(function (body) {
          if (!body || body.ok === false) {
            status.textContent = (body && body.update_error && body.update_error.detail) || "Could not apply changes.";
            confirm.disabled = false;
            return;
          }
          status.textContent = body.verified
            ? "Applied and verified on Spotify."
            : "Applied — read-back verification did not match.";
          confirm.disabled = true;
          card.setAttribute("data-applied", "true");
          if (body.undo_token) card.setAttribute("data-undo-token", String(body.undo_token));
          undo.hidden = false;
        })
        .catch(function () {
          status.textContent = "Could not apply changes.";
          confirm.disabled = false;
        });
    });
    footer.appendChild(confirm);
    var undo = node("button", "ui-btn ui-btn-secondary chat-playlist-diff-undo", "Undo");
    undo.type = "button";
    undo.hidden = true;
    undo.setAttribute("data-diff-action", "undo");
    undo.addEventListener("click", function () {
      if (!playlistId) return;
      undo.disabled = true;
      status.textContent = "Restoring previous tracks…";
      fetch("/api/spotify/playlists/" + encodeURIComponent(playlistId) + "/undo", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: "{}",
      })
        .then(function (response) { return response.json(); })
        .then(function (body) {
          status.textContent = body && body.ok
            ? "Restored " + (body.restored_count || 0) + " track(s)."
            : (body && body.detail) || "Undo unavailable.";
        })
        .catch(function () { status.textContent = "Undo unavailable."; });
    });
    footer.appendChild(undo);
    card.appendChild(footer);

    mount.appendChild(card);
    return card;
  }

  // ── The viewer ─────────────────────────────────────────────────────────

  function closeViewer() {
    if (!lastViewer) return;
    var restore = lastViewer.restore;
    lastViewer.root.remove();
    lastViewer = null;
    if (restore && typeof restore.focus === "function") {
      try {
        restore.focus();
      } catch (err) {
        /* the element may be gone; focus loss is not worth an error */
      }
    }
  }

  function openViewer(payload) {
    if (!payload || typeof payload !== "object") return null;
    closeViewer();

    var root = node("div", "chat-playlist-viewer");
    root.setAttribute("role", "dialog");
    root.setAttribute("aria-modal", "true");
    root.setAttribute("aria-label", text(payload.name) || "Playlist");

    var panel = node("div", "chat-playlist-viewer-panel");

    var head = node("div", "chat-playlist-viewer-head");
    head.appendChild(node("h2", "chat-playlist-viewer-title", text(payload.name) || "Untitled playlist"));
    var tracks = Array.isArray(payload.tracks) ? payload.tracks : [];
    var total = typeof payload.track_count === "number" ? payload.track_count : tracks.length;
    var duration = formatDuration(payload.duration_ms);
    head.appendChild(
      node(
        "p",
        "chat-playlist-viewer-meta",
        total + " " + plural(total, "track", "tracks") + (duration ? " · " + duration : "")
      )
    );
    var close = node("button", "ui-btn ui-btn-secondary chat-playlist-viewer-close", "Close");
    close.type = "button";
    close.addEventListener("click", closeViewer);
    head.appendChild(close);
    panel.appendChild(head);

    var list = node("ol", "chat-playlist-viewer-tracks");
    tracks.forEach(function (track, index) {
      list.appendChild(renderTrackRow(track || {}, index));
    });
    panel.appendChild(list);

    var footer = node("div", "chat-playlist-viewer-actions");
    if (typeof payload.uri === "string" && payload.uri.indexOf("spotify:") === 0) {
      var playAll = node("button", "ui-btn ui-btn-primary", "Play entire playlist here");
      playAll.type = "button";
      playAll.setAttribute("data-needs-player", "true");
      playAll.addEventListener("click", function () {
        if (!playerCommand("play_uri", { context_uri: payload.uri })) {
          playAll.setAttribute("title", PLAYER_MISSING);
        }
      });
      footer.appendChild(playAll);
    }
    if (payload.url) {
      var link = node("a", "ui-btn ui-btn-secondary", "Open in Spotify");
      link.href = payload.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      footer.appendChild(link);
    }
    panel.appendChild(footer);

    root.appendChild(panel);
    root.addEventListener("click", function (event) {
      if (event.target === root) closeViewer();
    });
    document.addEventListener("keydown", onViewerKeydown);

    var restore = document.activeElement;
    document.body.appendChild(root);
    lastViewer = { root: root, restore: restore };
    syncPlayerState(root);
    close.focus();
    return root;
  }

  function onViewerKeydown(event) {
    if (!lastViewer) {
      document.removeEventListener("keydown", onViewerKeydown);
      return;
    }
    if (event.key === "Escape") {
      event.preventDefault();
      closeViewer();
    }
  }

  // A player that boots after the card was drawn must still be reachable: the
  // card asks once more a moment later rather than staying disabled forever.
  if (typeof window.addEventListener === "function") {
    window.addEventListener("hermes:player-ready", refreshPlayerState);
    window.addEventListener("load", refreshPlayerState);
    window.addEventListener("hermes:saved-updated", function () { syncSavedHearts(document); });
    setTimeout(refreshPlayerState, 1500);
  }

  window.ChatPlaylistCard = {
    render: render,
    renderTracks: renderTracks,
    renderUriCards: renderUriCards,
    renderDjMix: renderDjMix,
    renderPlaylistDiff: renderPlaylistDiff,
    openTrackActionSheet: openTrackActionSheet,
    closeTrackSheet: closeTrackSheet,
    openViewer: openViewer,
    closeViewer: closeViewer,
    share: sharePlaylist,
    sharePlaylist: sharePlaylist,
    refreshPlayerState: refreshPlayerState,
    formatDuration: formatDuration,
    PLAYER_MISSING: PLAYER_MISSING,
  };
})();
