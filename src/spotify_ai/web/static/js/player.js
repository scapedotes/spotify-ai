/* =========================================================================
   S2 · the live player: poll Connect, draw it, send commands, reconcile.

   One script, every page (base.html loads it).  It owns three things:

   * the mini bar and the drawer rendered by `partials/_mini_player.html`;
   * the per-card transport (`data-play-uri` / `data-queue-uri` hooks, rendered
     by `partials/_play_button.html`);
   * `window.HermesPlayer = { sync, command, refresh }` — the same contract the
     chat layer's tools call, so a tool and a button cannot disagree.

   Honesty rules the file follows:
   - `/api/spotify/player/state` is polled every 30s **only while the page is
     visible** (a hidden tab neither polls nor lies about progress);
   - a press is optimistic, then reconciled against the read-back the endpoint
     answers with — a device that ignored the command is drawn as ignored, with
     the reason it gave;
   - every refusal (`no_token`, `missing_scope`, `no_device`, …) is printed word
     for word in the drawer, never folded into a generic "error";
   - the Web Playback SDK is loaded **only** when `/token` says the token carries
     `streaming`; a 503/`no_token` never loads it.
   ========================================================================= */

(function () {
  "use strict";

  var API = {
    state: "/api/spotify/player/state",
    stream: "/api/spotify/player/stream",
    devices: "/api/spotify/player/devices",
    tokenUrl: "/api/spotify/player/token",
    command: "/api/spotify/player/command",
    features: "/api/spotify/player/features",
    saved: "/api/spotify/player/saved",
    like: "/api/spotify/player/like",
    playlistsMine: "/api/spotify/playlists/mine",
    playlistCreate: "/api/spotify/playlists/create",
    playlistTracks: "/api/spotify/playlists/"
  };

  var POLL_MS = 20 * 1000; // 20s polling fallback; SSE pushes state faster when available

  var EMPTY_ART_SRC = "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='1' height='1'/%3E";

  var REASONS = {
    no_token: "No Spotify token on this server yet — connect Spotify in Settings to control playback.",
    scopes_unmeasured: "The token's scopes have not been measured yet, so playback stays hidden until they are.",
    missing_scope: null, // filled from the response's missing_scopes
    no_device: "No active Spotify device. Open Spotify somewhere (phone, desktop, web), start or ready it, then transfer here.",
    rate_limited: "Spotify playback is temporarily paused by a rate limit. Backing off automatically.",
    read_failed: null,
    command_failed: null,
    unknown_action: null,
    bad_parameters: null,
    db_unavailable: "This library's feature table could not be read, so the radar is empty.",
    no_audio_features: "Audio features unavailable — this library holds no features for the playing track.",
    sdk_failed: "The Spotify Web Playback SDK failed to load, so this tab cannot become a device.",
    sdk_no_eme: "Browser audio playback is unavailable in this browser (DRM/EME unsupported); use Spotify Connect devices."
  };

  // ── the tiny DOM kit ─────────────────────────────────────────────────────
  function $(id) { return document.getElementById(id); }
  function setText(el, text) { if (el && el.textContent !== text) el.textContent = text; }
  function setHidden(el, hidden) { if (el) el.hidden = !!hidden; }
  function show(el) { setHidden(el, false); }
  function hide(el) { setHidden(el, true); }

  function fmtTime(ms) {
    if (typeof ms !== "number" || ms < 0 || !isFinite(ms)) return "0:00";
    var total = Math.floor(ms / 1000);
    var minutes = Math.floor(total / 60);
    var seconds = total % 60;
    return minutes + ":" + (seconds < 10 ? "0" : "") + seconds;
  }

  function log(event, detail) {
    try {
      if (window.HermesDebug && typeof window.HermesDebug.log === "function") {
        window.HermesDebug.log("spotify", event, detail);
      }
    } catch (err) { /* the console must never break the player */ }
  }

  // ── module state ─────────────────────────────────────────────────────────
  var lastState = null;       // the last device-reported state (the truth)
  var lastTrackUri = null;    // to know when the track (and so the radar) changed
  var lastStateEtag = null;   // M5 · weak ETag for 304 Not Modified state polls
  var lastDevicesEtag = null; // M5 · weak ETag for 304 Not Modified device polls
  var inFlightPoll = null;    // M5 · deduplicate concurrent mobile state polls
  var rateLimitedUntil = 0;   // Track B · epoch ms until which polls pause after 429/rate_limited
  var rateLimitStreak = 0;    // Track B · consecutive rate-limit responses for exponential backoff
  var emeSupported = null;    // Track B · cached EME probe result (null = unchecked)
  var mediaSessionBound = false; // M2 · Android OS lock-screen / shade controls
  var optimistic = null;      // a press's prediction, until the read-back lands
  var drawerOpen = false;
  var sdkStarted = false;
  var sdkTried = false;
  var sdkDeviceId = null;     // Web Playback SDK device_id when ready
  var sdkPlayer = null;       // window.Spotify.Player instance
  var sdkActivated = false;   // autoplay audio element unlocked by user gesture
  var tickTimer = null;       // smooth 1s progress interpolation while playing
  var savedCache = {};        // track_id -> bool
  var previewAudio = null;
  var previewState = null;
  var pickerSheet = null;
  var pickerTrack = null;
  var streamSource = null;    // EventSource for /api/spotify/player/stream
  var pendingWake = false;    // idle mini-player connect tapped before SDK ready

  function extractTrackId(trackOrUri) {
    if (!trackOrUri) return "";
    if (typeof trackOrUri === "object") {
      if (trackOrUri.spotify_id) return String(trackOrUri.spotify_id);
      if (trackOrUri.id) return String(trackOrUri.id);
      trackOrUri = trackOrUri.uri || "";
    }
    var raw = String(trackOrUri || "").trim();
    if (raw.indexOf("spotify:track:") === 0) return raw.slice("spotify:track:".length);
    var idx = raw.indexOf("open.spotify.com/track/");
    if (idx !== -1) {
      return raw.slice(idx + "open.spotify.com/track/".length).split("?")[0];
    }
    return raw;
  }

  function showToast(msg, isError) {
    var existing = document.getElementById("hermes-player-toast");
    if (existing) existing.remove();
    var node = document.createElement("div");
    node.id = "hermes-player-toast";
    node.className = "chat-toast" + (isError ? " chat-toast--error" : " chat-toast--ok");
    node.setAttribute("role", "status");
    node.textContent = msg;
    document.body.appendChild(node);
    window.setTimeout(function () { if (node.parentNode) node.remove(); }, 3200);
  }

  function stopPreview() {
    if (previewAudio) {
      try { previewAudio.pause(); } catch (_) { /* ignore */ }
      previewAudio.src = "";
      previewAudio = null;
    }
    previewState = null;
  }

  function playPreview(track) {
    if (!track || !track.preview_url) return false;
    stopPreview();
    var audio = new Audio(track.preview_url);
    previewAudio = audio;
    var tid = extractTrackId(track);
    var stateObj = {
      available: true,
      is_playing: true,
      source: "preview",
      progress_ms: 0,
      duration_ms: 30000,
      progress_percent: 0,
      device: {
        id: "browser-preview",
        name: "Browser Preview",
        type: "Computer",
        is_active: true,
        is_restricted: false
      },
      devices: (lastState && lastState.devices) || [],
      controls: ["play", "pause"],
      track: {
        id: tid,
        spotify_id: tid,
        uri: track.uri || (tid ? "spotify:track:" + tid : null),
        name: track.name || "Track Preview",
        artist: track.artist || "",
        album: track.album || null,
        cover_url: track.cover_url || track.image_url || null,
        duration_ms: 30000,
        preview_url: track.preview_url
      }
    };
    previewState = stateObj;
    audio.addEventListener("ended", function () {
      if (previewState) {
        previewState = Object.assign({}, previewState, { is_playing: false });
        applyState(previewState, "preview");
      }
    });
    audio.play().catch(function () {
      showToast("Preview audio blocked by browser autoplay policy.", true);
    });
    applyState(stateObj, "preview");
    return true;
  }

  function togglePreview(wantPlay) {
    if (!previewAudio || !previewState) return false;
    var playNow = wantPlay !== undefined ? !!wantPlay : previewAudio.paused;
    if (playNow) previewAudio.play().catch(function () { /* ignore */ });
    else previewAudio.pause();
    previewState = Object.assign({}, previewState, { is_playing: playNow });
    applyState(previewState, "preview");
    return true;
  }

  function emitSaved() {
    try {
      window.dispatchEvent(new CustomEvent("hermes:saved-updated", { detail: savedCache }));
    } catch (_) { /* ignore */ }
  }

  function isSaved(idOrTrack) {
    var tid = extractTrackId(idOrTrack);
    return !!(tid && savedCache[tid]);
  }

  function checkSaved(ids) {
    var clean = [];
    (ids || []).forEach(function (raw) {
      var tid = extractTrackId(raw);
      if (tid && clean.indexOf(tid) === -1) clean.push(tid);
    });
    clean = clean.slice(0, 50);
    if (!clean.length) return Promise.resolve({});
    return fetchJSON(API.saved + "?ids=" + encodeURIComponent(clean.join(","))).then(function (res) {
      if (res.ok && res.data && res.data.saved) {
        Object.keys(res.data.saved).forEach(function (k) {
          savedCache[k] = !!res.data.saved[k];
        });
        emitSaved();
        return res.data.saved;
      }
      return {};
    });
  }

  function toggleLike(track) {
    var tid = extractTrackId(track);
    if (!tid) return Promise.resolve({ ok: false });
    var wantLike = !savedCache[tid];
    var prev = !!savedCache[tid];
    savedCache[tid] = wantLike;
    emitSaved();
    var reqOpts = wantLike
      ? {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            spotify_id: tid,
            uri: track && track.uri ? track.uri : "spotify:track:" + tid,
            name: (track && track.name) || "",
            artist: (track && track.artist) || ""
          })
        }
      : { method: "DELETE" };
    var url = wantLike ? API.like : API.like + "?spotify_id=" + encodeURIComponent(tid);
    return fetchJSON(url, reqOpts).then(function (res) {
      if (res.ok && res.data && res.data.ok) {
        savedCache[tid] = !!res.data.liked;
        emitSaved();
        showToast(wantLike ? "Saved to Liked Songs" : "Removed from Liked Songs", false);
        return res;
      }
      savedCache[tid] = prev;
      emitSaved();
      var errText = reasonText(res.data);
      showReason(errText);
      showToast(errText, true);
      return res;
    });
  }

  function ensurePickerSheet() {
    if (pickerSheet && document.body.contains(pickerSheet)) return pickerSheet;
    var existing = document.getElementById("playlist-picker-sheet");
    if (existing) {
      pickerSheet = existing;
      return existing;
    }
    var sheet = document.createElement("div");
    sheet.id = "playlist-picker-sheet";
    sheet.className = "pl-picker-backdrop";
    sheet.setAttribute("data-testid", "playlist-picker-sheet");
    sheet.setAttribute("role", "dialog");
    sheet.setAttribute("aria-modal", "true");
    sheet.setAttribute("aria-label", "Add track to playlist");
    sheet.hidden = true;
    sheet.innerHTML =
      '<div class="pl-picker-panel">' +
      '<span class="pl-picker-grip" aria-hidden="true"></span>' +
      '<div class="pl-picker-head">' +
      '<div><h3 class="pl-picker-title">Add to Playlist</h3>' +
      '<p class="pl-picker-track" data-role="track-label"></p></div>' +
      '<button type="button" class="ui-btn ui-btn-ghost pl-picker-close" data-role="close" aria-label="Close playlist picker">&times;</button>' +
      '</div>' +
      '<form class="pl-picker-create" data-role="create-form">' +
      '<input class="ui-input pl-picker-input" type="text" data-role="create-input" placeholder="New playlist name..." aria-label="New playlist name" required>' +
      '<button type="submit" class="ui-btn ui-btn-primary pl-picker-create-btn" data-role="create-submit">Create</button>' +
      '</form>' +
      '<p class="pl-picker-status" data-role="status" role="status" aria-live="polite" hidden></p>' +
      '<ul class="pl-picker-list" data-role="list"></ul>' +
      '</div>';

    function closePicker() {
      sheet.classList.remove("is-open");
      sheet.hidden = true;
    }

    sheet.addEventListener("click", function (ev) {
      if (ev.target === sheet) closePicker();
    });
    sheet.querySelector('[data-role="close"]').addEventListener("click", closePicker);
    var statusEl = sheet.querySelector('[data-role="status"]');
    var createInput = sheet.querySelector('[data-role="create-input"]');
    var createForm = sheet.querySelector('[data-role="create-form"]');

    function setPickerStatus(text, isErr) {
      statusEl.textContent = text || "";
      statusEl.hidden = !text;
      statusEl.classList.toggle("is-error", !!isErr);
    }

    createForm.addEventListener("submit", function (ev) {
      ev.preventDefault();
      var name = (createInput.value || "").trim();
      if (!name || !pickerTrack) return;
      var uri = pickerTrack.uri || (pickerTrack.spotify_id ? "spotify:track:" + pickerTrack.spotify_id : "");
      setPickerStatus("Creating \"" + name + "\"...", false);
      fetchJSON(API.playlistCreate, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: name, uris: uri ? [uri] : [] })
      }).then(function (res) {
        if (res.ok && res.data && res.data.ok) {
          createInput.value = "";
          showToast("Added to \"" + name + "\"", false);
          closePicker();
        } else {
          setPickerStatus(reasonText(res.data), true);
        }
      });
    });

    document.body.appendChild(sheet);
    pickerSheet = sheet;
    return sheet;
  }

  function openPlaylistPicker(track) {
    if (!track) return null;
    pickerTrack = track;
    var sheet = ensurePickerSheet();
    var trackLabel = sheet.querySelector('[data-role="track-label"]');
    var statusEl = sheet.querySelector('[data-role="status"]');
    var listEl = sheet.querySelector('[data-role="list"]');
    setText(trackLabel, (track.name || "Selected track") + (track.artist ? " \u2014 " + track.artist : ""));
    statusEl.textContent = "Loading playlists...";
    statusEl.hidden = false;
    statusEl.classList.remove("is-error");
    listEl.innerHTML = "";
    sheet.hidden = false;
    sheet.classList.add("is-open");

    fetchJSON(API.playlistsMine).then(function (res) {
      if (!res.ok) {
        statusEl.textContent = reasonText(res.data);
        statusEl.classList.add("is-error");
        return;
      }
      var items = (res.data && res.data.playlists) || [];
      statusEl.hidden = true;
      if (!items.length) {
        statusEl.textContent = "No playlists yet \u2014 create one above.";
        statusEl.hidden = false;
        return;
      }
      var uri = track.uri || (track.spotify_id ? "spotify:track:" + track.spotify_id : "");
      items.forEach(function (pl) {
        var li = document.createElement("li");
        var btn = document.createElement("button");
        btn.type = "button";
        btn.className = "pl-picker-item";
        btn.textContent = pl.name + " (" + (pl.track_count || 0) + " tracks)";
        btn.addEventListener("click", function () {
          if (!uri) return;
          btn.disabled = true;
          fetchJSON(API.playlistTracks + encodeURIComponent(pl.id) + "/tracks", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ uri: uri, name: track.name || "", artist: track.artist || "" })
          }).then(function (addRes) {
            btn.disabled = false;
            if (addRes.ok && addRes.data && addRes.data.ok) {
              showToast("Added to " + pl.name, false);
              sheet.classList.remove("is-open");
              sheet.hidden = true;
            } else {
              statusEl.textContent = reasonText(addRes.data);
              statusEl.classList.add("is-error");
              statusEl.hidden = false;
            }
          });
        });
        li.appendChild(btn);
        listEl.appendChild(li);
      });
    });
    return sheet;
  }

  function adaptivePollMs() {
    var conn =
      typeof navigator !== "undefined" &&
      (navigator.connection || navigator.mozConnection || navigator.webkitConnection);
    if (conn) {
      if (conn.saveData) return POLL_MS * 2;
      var eff = String(conn.effectiveType || "").toLowerCase();
      if (eff === "slow-2g" || eff === "2g") return POLL_MS * 2;
    }
    return POLL_MS;
  }

  // ── the fetch, and the reasons ───────────────────────────────────────────
  function reasonText(payload) {
    if (!payload) return "The player could not be reached.";
    var reason = payload.reason;
    if (reason === "missing_scope" && payload.missing_scopes && payload.missing_scopes.length) {
      return "The Spotify token is missing " + payload.missing_scopes.join(", ") +
        " — re-consent in Settings to enable this.";
    }
    if (reason === "unknown_action" || reason === "bad_parameters") return payload.detail || "The command was not valid.";
    if (reason === "read_failed" || reason === "command_failed" || reason === "rate_limited") return payload.detail || "Spotify did not answer.";
    return (REASONS[reason] || payload.detail) || "The player could not be reached.";
  }

  function fetchJSON(url, options) {
    var opts = Object.assign({}, options || {});
    opts.headers = Object.assign({ Accept: "application/json" }, opts.headers || {});
    return window.fetch(url, opts)
      .then(function (response) {
        var etag =
          response.headers && typeof response.headers.get === "function"
            ? response.headers.get("etag")
            : null;
        if (response.status === 304) {
          return { ok: true, notModified: true, status: 304, etag: etag, data: null };
        }
        return response.json().catch(function () { return null; }).then(function (data) {
          return { ok: response.ok, notModified: false, status: response.status, etag: etag, data: data };
        });
      })
      .catch(function (err) {
        return { ok: false, notModified: false, status: 0, etag: null, data: { reason: "read_failed", detail: String(err) } };
      });
  }

  // ── painting ─────────────────────────────────────────────────────────────
  // Wave 5 · the device an idle Play will wake (the server picks the same one:
  // the active device, else the first unrestricted device Spotify lists).
  function firstDevice(state) {
    if (state && state.device) return state.device;
    var list = (state && state.devices) || [];
    for (var i = 0; i < list.length; i++) {
      if (list[i] && list[i].id && !list[i].is_restricted) return list[i];
    }
    return null;
  }

  function paintPlayButtons(state) {
    var playing = state && state.is_playing;
    var uri = state && state.track && state.track.uri;
    var buttons = document.querySelectorAll("[data-play-uri]");
    Array.prototype.forEach.call(buttons, function (button) {
      var mine = uri && button.getAttribute("data-play-uri") === uri;
      button.classList.toggle("is-playing", !!mine);
      button.setAttribute("aria-pressed", mine && playing ? "true" : "false");
      var label = mine && playing ? "Pause" : "Play";
      var play = button.querySelector(".play-btn-icon--play");
      var pause = button.querySelector(".play-btn-icon--pause");
      setHidden(play, !!(mine && playing));
      setHidden(pause, !(mine && playing));
      var text = button.querySelector(".play-btn-label");
      if (text) setText(text, label);
      button.setAttribute("aria-label", label + " " + (button.getAttribute("data-play-name") || "this track"));
    });
  }

  function paint(state) {
    var bar = $("mini-player");
    if (!bar) return;
    var track = state && state.track;
    var hasTrack = !!(track && track.name);
    var connected = !!(state && (state.available || state.connected));
    var idleDevice = !hasTrack && connected ? firstDevice(state) : null;

    var isChatPage =
      document.body && document.body.getAttribute("data-chat-page") === "true";
    var isDesktop = window.matchMedia && window.matchMedia("(min-width: 768px)").matches;
    setText(
      $("mp-title"),
      hasTrack
        ? track.name
        : connected
          ? (isDesktop ? "Connect / resume playback" : "Tap to connect / resume")
          : "Nothing playing"
    );
    setText($("mp-artist"), hasTrack
      ? (track.artist || "")
      : (state && state.error
        ? String(state.error)
        : (idleDevice
          ? idleDevice.name + (isDesktop ? " · click to connect" : " · tap to connect")
          : (connected ? "Choose a Spotify device" : "No active Spotify device"))));

    var art = $("mp-art");
    if (art) {
      if (hasTrack && track.cover_url) { art.src = track.cover_url; show(art); hide($("mp-art-fallback")); }
      else { art.src = EMPTY_ART_SRC; hide(art); show($("mp-art-fallback")); }
    }

    var pct = state ? (state.progress_percent || 0) : 0;
    var fill = $("mp-progress-fill");
    if (fill) fill.style.width = pct + "%";

    var playing = !!(state && state.is_playing);
    [["mp-play", playing], ["pd-play", playing]].forEach(function (pair) {
      var button = $(pair[0]);
      if (!button) return;
      button.setAttribute("data-playing", pair[1] ? "true" : "false");
      button.setAttribute("aria-label", pair[1] ? "Pause" : "Play");
      var playIcon = button.querySelector(".icon-play");
      var pauseIcon = button.querySelector(".icon-pause");
      setHidden(playIcon, pair[1]);
      setHidden(pauseIcon, !pair[1]);
    });

    var mpLike = $("mp-like");
    if (mpLike) {
      var trackId = track && track.spotify_id;
      var isTrackLiked = !!(trackId && savedCache[trackId]);
      mpLike.disabled = !trackId;
      mpLike.setAttribute("aria-pressed", isTrackLiked ? "true" : "false");
      mpLike.classList.toggle("is-liked", isTrackLiked);
      mpLike.setAttribute("aria-label", isTrackLiked ? "Remove from Liked Songs" : "Save to Liked Songs");
      mpLike.innerHTML = '<span aria-hidden="true">' + (isTrackLiked ? "&#9829;" : "&#9825;") + "</span>";
    }

    var npPill = $("chat-np-pill");
    if (npPill) {
      var npLabel = $("chat-np-pill-label");
      if (hasTrack) {
        if (npLabel) npLabel.textContent = track.name + (track.artist ? " · " + track.artist : "");
        show(npPill);
      } else if (connected) {
        if (npLabel) npLabel.textContent = "Player";
        show(npPill);
      } else {
        hide(npPill);
      }
    }

    if (drawerOpen) paintDrawer(state);
    paintPlayButtons(state);
    if (isChatPage) {
      hide(bar);
    } else if (hasTrack || playing || connected) {
      show(bar);
    } else {
      hide(bar);
    }
  }

  function paintDrawer(state) {
    var track = state && state.track;
    var hasTrack = !!(track && track.name);

    setText($("pd-title"), hasTrack ? track.name : "Nothing playing");
    setText($("pd-artist"), hasTrack ? (track.artist || "") : "—");
    setText($("pd-album"), hasTrack && track.album ? track.album : "");
    setText($("pd-device"), state && state.device
      ? "Playing on " + state.device.name + (state.device.volume_percent !== null && state.device.volume_percent !== undefined ? " · volume " + state.device.volume_percent + "%" : "")
      : "No active Spotify device — transfer to one below.");

    var art = $("pd-art");
    if (art) {
      if (hasTrack && track.cover_url) { art.src = track.cover_url; show(art); hide($("pd-art-fallback")); }
      else { art.src = EMPTY_ART_SRC; hide(art); show($("pd-art-fallback")); }
    }

    var seek = $("pd-seek");
    if (seek) {
      if (!seekMatchesDrag(seek)) {
        seek.value = String(Math.round((state.progress_percent || 0) * 10));
        seek.disabled = !(state && state.device);
      }
      setText($("pd-elapsed"), fmtTime(state.progress_ms));
      setText($("pd-duration"), fmtTime(state.duration_ms));
    }

    var volume = $("pd-volume");
    if (volume) {
      var vol = state && state.device ? state.device.volume_percent : null;
      volume.disabled = vol === null || vol === undefined;
      if (vol !== null && vol !== undefined && !volumeMatchesDrag(volume)) volume.value = String(vol);
      setText($("pd-volume-value"), vol === null || vol === undefined ? "—" : vol + "%");
    }

    var shuffle = $("pd-shuffle");
    if (shuffle) shuffle.setAttribute("aria-pressed", state && state.shuffle ? "true" : "false");

    var repeat = $("pd-repeat");
    if (repeat) {
      var mode = (state && state.repeat) || "off";
      repeat.setAttribute("data-repeat", mode);
      repeat.setAttribute("aria-pressed", mode === "off" ? "false" : "true");
      setText(repeat, "Repeat: " + mode);
    }

    var likeBtn = $("pd-like");
    var likeId = track && track.spotify_id;
    var liked = !!(likeId && savedCache[likeId]);
    if (likeBtn) {
      likeBtn.disabled = !likeId;
      likeBtn.setAttribute("aria-pressed", liked ? "true" : "false");
      likeBtn.setAttribute("aria-label", liked ? "Remove from Liked Songs" : "Save to Liked Songs");
    }
    var askBtn = $("pd-ask");
    if (askBtn) askBtn.disabled = !hasTrack;

    if (state && !state.available && (state.error || state.detail)) {
      showReason(state.error || state.detail);
    } else if (state && state.available && !state.device) {
      showReason(REASONS.no_device);
    } else {
      hide($("pd-reason"));
    }
  }

  // A slider the user is dragging must not be repainted under their finger.
  function seekMatchesDrag(seek) { return seek.getAttribute("data-dragging") === "true"; }
  function volumeMatchesDrag(volume) { return volume.getAttribute("data-dragging") === "true"; }

  function showReason(text) {
    var el = $("pd-reason");
    if (!el) return;
    setText(el, text);
    show(el);
  }

  // ── the devices list ─────────────────────────────────────────────────────
  function paintDevices(payload) {
    var list = $("pd-devices");
    if (!list) return;
    list.textContent = "";
    var devices = (payload && payload.devices) || [];
    if (!devices.length) {
      var empty = document.createElement("li");
      empty.className = "player-note";
      setText(empty, (payload && payload.reason) || REASONS.no_device);
      list.appendChild(empty);
      return;
    }
    devices.forEach(function (device) {
      var li = document.createElement("li");
      var button = document.createElement("button");
      button.type = "button";
      button.className = "player-device";
      button.setAttribute("data-device-id", device.id);
      button.setAttribute("aria-pressed", device.is_active ? "true" : "false");
      setText(button, device.name + " · " + device.type + (device.is_active ? " · active" : ""));
      button.addEventListener("click", function () {
        command("transfer", { device_id: device.id, start_playing: true });
      });
      li.appendChild(button);
      list.appendChild(li);
    });
  }

  function refreshDevices() {
    var headers = {};
    if (lastDevicesEtag) headers["If-None-Match"] = lastDevicesEtag;
    return fetchJSON(API.devices, { headers: headers }).then(function (result) {
      if (result.notModified) return;
      if (result.ok) {
        if (result.etag) lastDevicesEtag = result.etag;
        paintDevices(result.data);
        return;
      }
      lastDevicesEtag = null;
      paintDevices({ devices: [], reason: reasonText(result.data) });
      log("devices refused", result.data);
    });
  }

  // ── the radar ────────────────────────────────────────────────────────────
  var RADAR_ORDER = ["energy", "valence", "danceability", "acousticness", "tempo"];

  function radarPoints(radar, tempoCeiling) {
    // Five spokes, clockwise from the top: energy, valence, danceability,
    // acousticness, tempo — the same order the labels are printed in.
    var angles = [-90, -18, 54, 126, 198];
    return RADAR_ORDER.map(function (name, index) {
      var value = radar ? radar[name] : null;
      if (typeof value !== "number" || !isFinite(value)) return null;
      var norm = name === "tempo"
        ? Math.max(0, Math.min(1, value / (tempoCeiling || 200)))
        : Math.max(0, Math.min(1, value));
      var angle = (angles[index] * Math.PI) / 180;
      var radius = 6 + norm * 38;
      return (50 + radius * Math.cos(angle)).toFixed(2) + "," + (50 + radius * Math.sin(angle)).toFixed(2);
    }).filter(Boolean).join(" ");
  }

  function paintFeatures(payload) {
    var shape = $("pd-radar-shape");
    var note = $("pd-radar-note");
    if (!shape || !note) return;
    if (!payload || !payload.available) {
      shape.setAttribute("points", "");
      setText(note, "Audio features unavailable — this library holds no features for the playing track.");
      return;
    }
    var points = radarPoints(payload.radar, payload.tempo_ceiling);
    if (!points) {
      shape.setAttribute("points", "");
      setText(note, "Audio features unavailable — the stored row is incomplete.");
      return;
    }
    shape.setAttribute("points", points);
    setText(note, "From this library's own feature table — energy, valence, danceability, acousticness, tempo (0–" +
      Math.round(payload.tempo_ceiling || 200) + " BPM).");
  }

  function refreshFeatures(spotifyId) {
    if (!spotifyId) { paintFeatures(null); return Promise.resolve(); }
    return fetchJSON(API.features + "?spotify_id=" + encodeURIComponent(spotifyId))
      .then(function (result) {
        paintFeatures(result.ok ? result.data : null);
        if (!result.ok) log("features refused", result.data);
      });
  }

  // ── M2 · Android OS MediaSession lock-screen & notification shade ─────────
  function bindMediaSession() {
    if (mediaSessionBound) return;
    if (typeof navigator === "undefined" || !("mediaSession" in navigator) || !navigator.mediaSession) return;
    mediaSessionBound = true;
    var ms = navigator.mediaSession;
    [
      ["play", function () { command("play"); }],
      ["pause", function () { command("pause"); }],
      ["previoustrack", function () { command("previous"); }],
      ["nexttrack", function () { command("next"); }],
      ["seekto", function (details) {
        if (details && typeof details.seekTime === "number" && isFinite(details.seekTime)) {
          command("seek", { position_ms: Math.max(0, Math.round(details.seekTime * 1000)) });
        }
      }]
    ].forEach(function (pair) {
      try { ms.setActionHandler(pair[0], pair[1]); } catch (_err) { /* unsupported action */ }
    });
  }

  function syncMediaSession(state) {
    if (typeof navigator === "undefined" || !("mediaSession" in navigator) || !navigator.mediaSession) return;
    bindMediaSession();
    var ms = navigator.mediaSession;
    var track = state && state.track;
    var hasTrack = !!(track && track.name);
    try {
      if (hasTrack && typeof window.MediaMetadata === "function") {
        ms.metadata = new window.MediaMetadata({
          title: track.name || "",
          artist: track.artist || "",
          album: track.album || "",
          artwork: track.cover_url ? [{ src: track.cover_url }] : []
        });
      } else if (!hasTrack) {
        ms.metadata = null;
      }
    } catch (_err) { /* MediaMetadata unsupported */ }
    try {
      ms.playbackState = state && state.available
        ? (state.is_playing ? "playing" : "paused")
        : "none";
    } catch (_err) { /* ignore */ }
    if (
      hasTrack &&
      typeof ms.setPositionState === "function" &&
      typeof state.duration_ms === "number" &&
      state.duration_ms > 0
    ) {
      try {
        var durSec = state.duration_ms / 1000;
        var posSec = Math.max(0, Math.min(durSec, (state.progress_ms || 0) / 1000));
        ms.setPositionState({ duration: durSec, playbackRate: 1, position: posSec });
      } catch (_err) { /* ignore */ }
    }
  }

  // ── the poll, and the reconciliation ─────────────────────────────────────
  function applyState(state, source) {
    if (!state) return;
    lastState = state;
    if (optimistic && source === "poll") {
      // A press is still in flight: keep the optimistic drawing, but keep the
      // read for when it lands.
      optimistic = null;
    }
    paint(state);
    syncMediaSession(state);
    try { if (window.Store) window.Store.set("player", state); } catch (err) { /* storage off */ }

    var uri = state.track && state.track.uri;
    var id = state.track && state.track.spotify_id;
    if (drawerOpen && uri !== lastTrackUri) {
      lastTrackUri = uri;
      refreshFeatures(id);
      if (id) checkSaved([id]);
    } else if (drawerOpen && !lastTrackUri && id) {
      lastTrackUri = uri;
      refreshFeatures(id);
      checkSaved([id]);
    }
  }

  function applyRateLimitBackoff(payload) {
    rateLimitStreak += 1;
    var serverWait =
      payload && typeof payload.retry_after_seconds === "number" && payload.retry_after_seconds > 0
        ? payload.retry_after_seconds
        : 0;
    var expWait = Math.min(300, 30 * Math.pow(2, Math.min(rateLimitStreak - 1, 3)));
    var waitSec = Math.max(serverWait, expWait);
    rateLimitedUntil = Date.now() + waitSec * 1000;
    log("rate-limit backoff", { waitSec: waitSec, streak: rateLimitStreak });
    return waitSec;
  }

  function poll(force) {
    if (inFlightPoll) return inFlightPoll;
    if (!force && Date.now() < rateLimitedUntil) {
      return Promise.resolve({
        ok: true,
        skipped: true,
        rateLimited: true,
        status: 200,
        data: lastState
      });
    }
    var headers = {};
    if (lastStateEtag && lastState) headers["If-None-Match"] = lastStateEtag;
    inFlightPoll = fetchJSON(API.state, { headers: headers }).then(function (result) {
      inFlightPoll = null;
      if (result.notModified && lastState) {
        rateLimitStreak = 0;
        rateLimitedUntil = 0;
        hide($("pd-reason"));
        if (drawerOpen) refreshDevices();
        log("poll", { status: 304 });
        return { ok: true, notModified: true, status: 304, data: lastState };
      }
      if (result.ok) {
        if (result.etag) lastStateEtag = result.etag;
        var payload = result.data;
        if (payload && payload.reason === "rate_limited") {
          applyRateLimitBackoff(payload);
        } else {
          rateLimitStreak = 0;
          rateLimitedUntil = 0;
        }
        if (payload && payload.available === false) {
          var notice = payload.detail || payload.error || reasonText(payload);
          var localActive = Boolean(
            lastState &&
            (lastState.source === "preview" || isSdkActiveDevice())
          );
          if (!localActive) {
            applyState(payload, "poll");
          }
          if (drawerOpen && notice) showReason(notice);
          log("state unavailable", payload);
        } else {
          applyState(payload, "poll");
          hide($("pd-reason"));
          if (drawerOpen) refreshDevices();
        }
      } else {
        lastStateEtag = null;
        if (result.status === 429 || (result.data && result.data.reason === "rate_limited")) {
          applyRateLimitBackoff(result.data);
        }
        var unavailable = { available: false, is_playing: false, controls: [], track: null, device: null };
        paint(unavailable);
        syncMediaSession(unavailable);
        if (drawerOpen) showReason(reasonText(result.data));
        log("state refused", result.data);
      }
      log("poll", { status: result.status });
      return result;
    });
    return inFlightPoll;
  }

  function pollIfVisible() {
    if (document.visibilityState === "visible") poll(false);
  }

  function stopStream() {
    if (!streamSource) return;
    try { streamSource.close(); } catch (_) { /* ignore */ }
    streamSource = null;
  }

  // P2.1 · SSE push with the 20s poll above as automatic fallback.  Any
  // proxy/browser failure closes the EventSource; polling is never stopped and
  // reconnects the stream on the next online event.
  function startStream() {
    if (streamSource || typeof EventSource === "undefined") return;
    try {
      streamSource = new EventSource(API.stream);
    } catch (_) {
      streamSource = null;
      return;
    }
    streamSource.addEventListener("state", function (event) {
      var payload = null;
      try { payload = JSON.parse(event.data || "{}"); } catch (_) { return; }
      if (!payload) return;
      if (payload.reason === "rate_limited") {
        applyRateLimitBackoff(payload);
      } else {
        rateLimitStreak = 0;
        rateLimitedUntil = 0;
      }
      if (payload.available === false) {
        var notice = payload.detail || payload.error || reasonText(payload);
        var localActive = Boolean(
          lastState &&
          (lastState.source === "preview" || isSdkActiveDevice())
        );
        if (!localActive) applyState(payload, "stream");
        if (drawerOpen && notice) showReason(notice);
      } else {
        applyState(payload, "stream");
        hide($("pd-reason"));
      }
      log("stream", { available: payload.available, playing: payload.is_playing });
    });
    streamSource.onerror = function () {
      log("stream disconnected; polling fallback remains active");
      stopStream();
    };
  }

  // ── commands (instant optimistic UX + Web SDK + preview fallback) ────────
  function activateSdkOnGesture() {
    if (sdkPlayer && !sdkActivated && typeof sdkPlayer.activateElement === "function") {
      try {
        sdkPlayer.activateElement();
        sdkActivated = true;
      } catch (_) { /* ignore */ }
    }
  }

  function isSdkActiveDevice() {
    return Boolean(
      sdkPlayer &&
      sdkDeviceId &&
      lastState &&
      (lastState.source === "web-sdk" ||
        (lastState.device && lastState.device.id === sdkDeviceId))
    );
  }

  function command(action, params) {
    params = params || {};
    activateSdkOnGesture();
    var previewCandidate = params.track || null;
    if ((action === "play" || action === "pause") && lastState && lastState.source === "preview" && previewAudio) {
      togglePreview(action === "play");
      return Promise.resolve({ ok: true, preview: true, data: { state: previewState } });
    }
    // Instant local Web Playback SDK transport when this browser tab is the active device
    if (isSdkActiveDevice()) {
      if (action === "pause" && typeof sdkPlayer.pause === "function") {
        sdkPlayer.pause().catch(function () { /* fallback handled by poll */ });
        applyState(Object.assign({}, lastState || {}, { is_playing: false }), "sdk-local");
        return Promise.resolve({ ok: true, local: true, data: { ok: true, state: lastState } });
      }
      if (action === "play" && !params.uri && typeof sdkPlayer.resume === "function") {
        sdkPlayer.resume().catch(function () { /* fallback handled by poll */ });
        applyState(Object.assign({}, lastState || {}, { is_playing: true }), "sdk-local");
        return Promise.resolve({ ok: true, local: true, data: { ok: true, state: lastState } });
      }
      if (action === "next" && typeof sdkPlayer.nextTrack === "function") {
        sdkPlayer.nextTrack().catch(function () { /* ignore */ });
        return Promise.resolve({ ok: true, local: true, data: { ok: true, state: lastState } });
      }
      if (action === "previous" && typeof sdkPlayer.previousTrack === "function") {
        sdkPlayer.previousTrack().catch(function () { /* ignore */ });
        return Promise.resolve({ ok: true, local: true, data: { ok: true, state: lastState } });
      }
      if (action === "seek" && typeof params.position_ms === "number" && typeof sdkPlayer.seek === "function") {
        sdkPlayer.seek(params.position_ms).catch(function () { /* ignore */ });
        applyState(Object.assign({}, lastState || {}, { progress_ms: params.position_ms }), "sdk-local");
        return Promise.resolve({ ok: true, local: true, data: { ok: true, state: lastState } });
      }
      if (action === "volume" && typeof params.volume_percent === "number" && typeof sdkPlayer.setVolume === "function") {
        sdkPlayer.setVolume(Math.max(0, Math.min(1, params.volume_percent / 100))).catch(function () { /* ignore */ });
        return Promise.resolve({ ok: true, local: true, data: { ok: true, state: lastState } });
      }
    }
    var body = Object.assign({ action: action }, params);
    delete body.track;
    // Auto-target this tab's Web Playback SDK device when no active device exists
    if (
      sdkDeviceId &&
      !body.device_id &&
      (action === "play" || action === "play_uri" || action === "queue") &&
      (!lastState || !lastState.device || !lastState.device.id)
    ) {
      body.device_id = sdkDeviceId;
    }
    lastStateEtag = null;
    lastDevicesEtag = null;
    var prevSnapshot = lastState;

    if (action === "play" || action === "pause") {
      stopPreview();
      optimistic = { is_playing: action === "play" };
      applyState(Object.assign({}, lastState || {}, optimistic), "optimistic");
    } else if (action === "play_uri" && previewCandidate) {
      stopPreview();
      applyState(
        Object.assign({}, lastState || {}, {
          available: true,
          is_playing: true,
          source: "optimistic",
          track: Object.assign({}, (lastState && lastState.track) || {}, {
            spotify_id: extractTrackId(previewCandidate),
            uri: params.uri || previewCandidate.uri,
            name: previewCandidate.name || "Playing...",
            artist: previewCandidate.artist || "",
            cover_url: previewCandidate.image_url || previewCandidate.cover_url || null,
            preview_url: previewCandidate.preview_url || null
          })
        }),
        "optimistic"
      );
    }

    return fetchJSON(API.command, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(body)
    }).then(function (result) {
      var data = result.data || {};
      if (result.ok) {
        stopPreview();
        optimistic = null;
        applyState(data.state, "command");
        if (data.agrees === false) {
          showReason("The device did not follow the " + action + " command: " + (data.detail || "it reports a different state."));
        } else {
          hide($("pd-reason"));
        }
        log("command", { action: action, ok: data.ok, agrees: data.agrees });
      } else {
        optimistic = null;
        if (
          action === "play_uri" &&
          (data.reason === "no_device" || data.reason === "no_token") &&
          previewCandidate &&
          previewCandidate.preview_url &&
          playPreview(previewCandidate)
        ) {
          return { ok: true, preview: true, data: { state: previewState } };
        }
        lastState = prevSnapshot;
        paint(lastState || { available: false, controls: [] });
        if (lastState) {
          try { if (window.Store) window.Store.set("player", lastState); } catch (_) { /* ignore */ }
        }
        var msg = reasonText(data);
        showReason(msg);
        showToast(msg, true);
        log("command refused", { action: action, status: result.status, data: data });
      }
      return { ok: result.ok, data: data };
    });
  }

  // ── the Web Playback SDK (only when the token may stream and EME works) ──
  function checkEmeSupport() {
    if (emeSupported !== null) return Promise.resolve(emeSupported);
    if (
      typeof navigator === "undefined" ||
      typeof navigator.requestMediaKeySystemAccess !== "function"
    ) {
      emeSupported = false;
      return Promise.resolve(false);
    }
    var configs = [{
      initDataTypes: ["cenc"],
      audioCapabilities: [{ contentType: 'audio/mp4; codecs="mp4a.40.2"' }]
    }];
    var systems = [
      "com.widevine.alpha",
      "com.apple.fps.1_0",
      "com.microsoft.playready"
    ];
    function trySystem(index) {
      if (index >= systems.length) {
        emeSupported = false;
        return Promise.resolve(false);
      }
      try {
        return navigator.requestMediaKeySystemAccess(systems[index], configs)
          .then(function () {
            emeSupported = true;
            return true;
          })
          .catch(function () {
            return trySystem(index + 1);
          });
      } catch (_) {
        return trySystem(index + 1);
      }
    }
    return trySystem(0);
  }

  function maybeStartSDK() {
    if (sdkTried) return;
    sdkTried = true;
    fetchJSON(API.tokenUrl).then(function (result) {
      var data = result.data || {};
      if (!result.ok) {
        // no_token (503) and friends: the SDK must never be loaded.
        sdkTried = false; // allow retry later if user connects Spotify
        log("token refused", data);
        return;
      }
      var sdk = data.sdk || {};
      var note = $("pd-sdk");
      if (!sdk.enabled) {
        if (note) { setText(note, sdk.reason || "This page cannot become a Spotify device."); show(note); }
        log("sdk skipped", sdk);
        return;
      }
      if (sdkStarted) return;
      checkEmeSupport().then(function (supported) {
        if (!supported) {
          if (note) { setText(note, REASONS.sdk_no_eme); show(note); }
          log("sdk skipped (no EME)", { reason: "unsupported_keysystem" });
          return;
        }
        if (sdkStarted) return;
        sdkStarted = true;
        if (note) { setText(note, "Connecting browser audio as “Hermes Web Player”…"); show(note); }
        loadSDK(data);
      });
    });
  }

  var ALL_SDK_CONTROLS = ["play", "pause", "next", "previous", "seek", "volume", "shuffle", "repeat"];

  function initSDKPlayer() {
    try {
      var player = new window.Spotify.Player({
        name: "Hermes Web Player",
        getOAuthToken: function (done) {
          fetchJSON(API.tokenUrl).then(function (result) {
            if (result.ok && result.data && result.data.token) done(result.data.token);
            else log("token refused for SDK", result.data);
          });
        },
        volume: 0.7
      });

      player.addListener("ready", function (event) {
        sdkDeviceId = (event && event.device_id) || null;
        log("sdk ready", { device: "Hermes Web Player", device_id: sdkDeviceId });
        var note = $("pd-sdk");
        if (note) {
          setText(note, "Browser player ready (“Hermes Web Player”).");
          show(note);
        }
        // Inject our browser device into lastState.devices so the bar knows a device is ready
        if (sdkDeviceId && lastState) {
          var devs = Array.isArray(lastState.devices) ? lastState.devices.slice() : [];
          devs = devs.filter(function (d) {
            return d && d.id !== sdkDeviceId && (d.name || "").toLowerCase() !== "hermes web player";
          });
          devs.unshift({
            id: sdkDeviceId,
            name: "Hermes Web Player",
            type: "Computer",
            is_active: !lastState.device,
            is_restricted: false,
            volume_percent: 70
          });
          applyState(Object.assign({}, lastState, { devices: devs }), "sdk-ready");
        }
        if (drawerOpen) refreshDevices();
        if (pendingWake && sdkDeviceId) {
          pendingWake = false;
          command("transfer", { device_id: sdkDeviceId, start_playing: true });
        }
      });
      player.addListener("not_ready", function (event) {
        log("sdk not ready", { device_id: event && event.device_id });
        if (event && event.device_id === sdkDeviceId) sdkDeviceId = null;
        var note = $("pd-sdk");
        if (note) { setText(note, "Browser player offline — reconnecting…"); show(note); }
        window.setTimeout(function () {
          if (sdkPlayer && !sdkDeviceId) sdkPlayer.connect().catch(function () {});
        }, 4000);
      });
      player.addListener("initialization_error", function (event) { showReason("Web Player init failed: " + event.message); });
      player.addListener("authentication_error", function (event) { showReason("Web Player auth failed: " + event.message); });
      player.addListener("account_error", function (event) { showReason("Web Player requires Spotify Premium: " + event.message); });
      player.addListener("playback_error", function (event) {
        log("sdk playback error", { message: event.message });
        showToast("Playback error: " + event.message, true);
      });

      player.addListener("player_state_changed", function (sdkState) {
        if (!sdkState) return; // a pause without a device reports null
        var activeDevice = {
          id: sdkDeviceId || (lastState && lastState.device && lastState.device.id) || null,
          name: "Hermes Web Player",
          type: "Computer",
          is_active: true,
          volume_percent: (lastState && lastState.device && lastState.device.volume_percent != null) ? lastState.device.volume_percent : 70,
          is_restricted: false
        };
        var curTrack = sdkState.track_window && sdkState.track_window.current_track;
        applyState({
          available: true,
          is_playing: !sdkState.paused,
          progress_ms: sdkState.position,
          duration_ms: sdkState.duration,
          shuffle: sdkState.shuffle,
          repeat: sdkState.repeat_mode === 0 ? "off" : sdkState.repeat_mode === 1 ? "context" : "track",
          device: activeDevice,
          devices: (lastState && lastState.devices && lastState.devices.length) ? lastState.devices : [activeDevice],
          track: curTrack ? {
            spotify_id: curTrack.id,
            uri: curTrack.uri,
            name: curTrack.name,
            artist: curTrack.artists.map(function (a) { return a.name; }).join(", "),
            album: curTrack.album ? curTrack.album.name : null,
            cover_url: curTrack.album && curTrack.album.images && curTrack.album.images[0] ? curTrack.album.images[0].url : null,
            duration_ms: sdkState.duration
          } : null,
          progress_percent: sdkState.duration ? Math.round((sdkState.position / sdkState.duration) * 100) : 0,
          controls: (lastState && lastState.controls && lastState.controls.length) ? lastState.controls : ALL_SDK_CONTROLS,
          read_at: new Date().toISOString(),
          error: null,
          source: "web-sdk"
        }, "sdk");
      });

      var connectResult = player.connect();
      if (connectResult && typeof connectResult.catch === "function") {
        connectResult.catch(function (err) {
          log("sdk connect failed", { message: String(err) });
          var note = $("pd-sdk");
          if (note) { setText(note, REASONS.sdk_no_eme); show(note); }
        });
      }
      sdkPlayer = player;
      window.__hermesSpotifyPlayer = player; // the drawer's own handles live here
    } catch (err) {
      showReason(REASONS.sdk_failed);
      log("sdk failed", { message: String(err) });
    }
  }

  function loadSDK(_tokenDocument) {
    if (window.Spotify && typeof window.Spotify.Player === "function") {
      initSDKPlayer();
      return;
    }
    window.onSpotifyWebPlaybackSDKReady = initSDKPlayer;

    var existing = document.querySelector('script[src="https://sdk.scdn.co/spotify-player.js"]');
    if (existing) return;
    var script = document.createElement("script");
    script.src = "https://sdk.scdn.co/spotify-player.js";
    script.async = true;
    script.onerror = function () { showReason(REASONS.sdk_failed); };
    document.head.appendChild(script);
  }

  function startProgressTicker() {
    if (tickTimer) return;
    tickTimer = window.setInterval(function () {
      if (document.visibilityState !== "visible") return;
      if (!lastState || !lastState.is_playing || !lastState.duration_ms) return;
      var seek = $("pd-seek");
      if (seek && seek.getAttribute("data-dragging") === "true") return;
      var nextPos = Math.min(lastState.duration_ms, (lastState.progress_ms || 0) + 1000);
      var pct = Math.round((nextPos / lastState.duration_ms) * 100);
      lastState = Object.assign({}, lastState, { progress_ms: nextPos, progress_percent: pct });
      var mpFill = $("mp-progress-fill");
      if (mpFill) mpFill.style.width = pct + "%";
      if (drawerOpen) {
        if (seek) seek.value = String(Math.round((nextPos / lastState.duration_ms) * 1000));
        setText($("pd-elapsed"), fmtTime(nextPos));
      }
      try { if (window.Store) window.Store.set("player", lastState); } catch (_) { /* ignore */ }
    }, 1000);
  }

  // ── the drawer ───────────────────────────────────────────────────────────
  function openDrawer() {
    drawerOpen = true;
    show($("player-drawer"));
    document.body.classList.add("player-drawer-is-open");
    setExpanded(true);
    lastTrackUri = null; // the drawer's radar draws for the current track
    paint(lastState || { available: false, controls: [] });
    refreshDevices();
    poll();
    maybeStartSDK();
  }

  function closeDrawer() {
    drawerOpen = false;
    hide($("player-drawer"));
    document.body.classList.remove("player-drawer-is-open");
    setExpanded(false);
  }

  function setExpanded(open) {
    ["mp-open", "mp-expand", "pd-collapse"].forEach(function (id) {
      var el = $(id);
      if (el) el.setAttribute("aria-expanded", open ? "true" : "false");
    });
  }

  function toggleDrawer() {
    if (drawerOpen) closeDrawer();
    else openDrawer();
  }

  // P2.2 · one tap from the idle bar: wake the browser player (Hermes Web
  // Player) or transfer to the best available Connect device and start playing.
  function wakePlayback() {
    if (sdkDeviceId) {
      command("transfer", { device_id: sdkDeviceId, start_playing: true });
      return;
    }
    var device = firstDevice(lastState);
    maybeStartSDK();
    if (device && device.id) {
      command("transfer", { device_id: device.id, start_playing: true });
      return;
    }
    pendingWake = true;
    var note = $("pd-sdk");
    if (note) {
      setText(note, "Waking browser audio as “Hermes Web Player”…");
      show(note);
    }
  }

  // ── binding ──────────────────────────────────────────────────────────────
  function bind() {
    var on = function (id, event, handler) {
      var el = $(id);
      if (el) el.addEventListener(event, handler);
    };

    on("mp-open", "click", openDrawer);
    on("mp-expand", "click", toggleDrawer);
    on("chat-np-pill", "click", openDrawer);
    on("pd-collapse", "click", closeDrawer);
    on("pd-wake", "click", wakePlayback);
    function handleLike() {
      if (!lastState || !lastState.track) return;
      toggleLike(lastState.track).then(function () {
        paint(lastState);
      });
    }
    on("pd-like", "click", handleLike);
    on("mp-like", "click", handleLike);
    on("pd-ask", "click", function () {
      var track = lastState && lastState.track;
      if (!track || !track.name) return;
      var label = track.name + (track.artist ? " — " + track.artist : "");
      if (window.SpotifyChatSheet && typeof window.SpotifyChatSheet.open === "function") {
        window.SpotifyChatSheet.open({
          question: "Tell me about this track",
          context: { kind: "track", label: label }
        });
        closeDrawer();
      }
    });
    window.addEventListener("hermes:saved-updated", function () {
      paint(lastState || { available: false, controls: [] });
    });

    ["mp-prev", "pd-prev"].forEach(function (id) { on(id, "click", function () { command("previous"); }); });
    ["mp-next", "pd-next"].forEach(function (id) { on(id, "click", function () { command("next"); }); });
    on("mp-queue", "click", function () {
      var uri = lastState && lastState.track && lastState.track.uri;
      if (uri) {
        command("queue", { uri: uri });
      } else {
        openDrawer();
      }
    });
    ["mp-play", "pd-play"].forEach(function (id) {
      on(id, "click", function () {
        var playing = lastState && lastState.is_playing;
        command(playing && !optimistic ? "pause" : "play");
      });
    });

    on("pd-shuffle", "click", function () {
      var wanted = !(lastState && lastState.shuffle);
      command("shuffle", { shuffle: wanted });
    });
    on("pd-repeat", "click", function () {
      var mode = (lastState && lastState.repeat) || "off";
      var nextMode = mode === "off" ? "context" : mode === "context" ? "track" : "off";
      command("repeat", { repeat: nextMode });
    });

    var seek = $("pd-seek");
    if (seek) {
      seek.addEventListener("input", function () { seek.setAttribute("data-dragging", "true"); });
      seek.addEventListener("change", function () {
        seek.removeAttribute("data-dragging");
        var duration = lastState && lastState.duration_ms;
        if (!duration) return;
        command("seek", { position_ms: Math.round((Number(seek.value) / 1000) * duration) });
      });
    }

    var volume = $("pd-volume");
    if (volume) {
      volume.addEventListener("input", function () {
        volume.setAttribute("data-dragging", "true");
        setText($("pd-volume-value"), volume.value + "%");
      });
      volume.addEventListener("change", function () {
        volume.removeAttribute("data-dragging");
        command("volume", { volume_percent: Number(volume.value) });
      });
    }

    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && drawerOpen) closeDrawer();
    });

    // The per-card transport: one delegated listener, so HTMX-swapped rows and
    // chat-rendered cards work without rebinding.
    document.addEventListener("click", function (event) {
      var play = event.target.closest("[data-play-uri], [data-track-action='play']");
      if (play && !play.disabled) {
        var row = play.closest("[data-track-actions], .chat-playlist-track, [data-track-uri]");
        var uri = play.getAttribute("data-play-uri") || play.getAttribute("data-track-uri");
        if (!uri && row) {
          uri = row.getAttribute("data-track-uri") || row.getAttribute("data-track-seed-id") || "";
        }
        var mine = lastState && lastState.track && lastState.track.uri === uri;
        var playing = lastState && lastState.is_playing;
        if (mine && playing) {
          command("pause");
        } else if (uri) {
          var trackMeta = {
            uri: uri,
            spotify_id: extractTrackId(uri),
            name: play.getAttribute("data-play-name") || (row && row.getAttribute("data-track-name")) || "",
            artist: play.getAttribute("data-play-artist") || (row && row.getAttribute("data-track-artist")) || "",
            preview_url: play.getAttribute("data-track-preview") || (row && row.getAttribute("data-track-preview")) || "",
            image_url: (row && row.getAttribute("data-track-image")) || ""
          };
          command("play_uri", { uri: uri, track: trackMeta });
        }
        return;
      }
      var queue = event.target.closest("[data-queue-uri], [data-track-action='queue']");
      if (queue && !queue.disabled) {
        var qUri = queue.getAttribute("data-queue-uri") || queue.getAttribute("data-track-uri");
        if (qUri) command("queue", { uri: qUri });
        return;
      }
      var skip = event.target.closest("[data-track-action='skip'], [data-player-skip]");
      if (skip) {
        command("next");
        return;
      }
    });

    document.addEventListener("visibilitychange", pollIfVisible);
    window.addEventListener("online", pollIfVisible);

    // M4 · Mobile touch swipe gestures: swipe-up on #mini-player opens the
    // Now Playing drawer; swipe-down on #player-drawer closes it.
    var mini = $("mini-player");
    if (mini) {
      var mpStartX = null;
      var mpStartY = null;
      mini.addEventListener("touchstart", function (ev) {
        var t = ev.touches && ev.touches[0];
        if (!t) return;
        mpStartX = t.clientX;
        mpStartY = t.clientY;
      }, { passive: true });
      mini.addEventListener("touchend", function (ev) {
        if (mpStartY === null) return;
        var t = ev.changedTouches && ev.changedTouches[0];
        var sx = mpStartX;
        var sy = mpStartY;
        mpStartX = null;
        mpStartY = null;
        if (!t) return;
        var dx = t.clientX - sx;
        var dy = t.clientY - sy;
        if (dy <= -36 && Math.abs(dy) > Math.abs(dx)) {
          openDrawer();
        }
      }, { passive: true });
    }

    var drawer = $("player-drawer");
    if (drawer) {
      var pdStartX = null;
      var pdStartY = null;
      drawer.addEventListener("touchstart", function (ev) {
        var t = ev.touches && ev.touches[0];
        if (!t) return;
        pdStartX = t.clientX;
        pdStartY = t.clientY;
      }, { passive: true });
      drawer.addEventListener("touchend", function (ev) {
        if (pdStartY === null || !drawerOpen) return;
        var t = ev.changedTouches && ev.changedTouches[0];
        var sx = pdStartX;
        var sy = pdStartY;
        pdStartX = null;
        pdStartY = null;
        if (!t) return;
        var panel = drawer.querySelector(".player-drawer-panel");
        if (panel && panel.scrollTop > 4) return;
        var dx = t.clientX - sx;
        var dy = t.clientY - sy;
        if (dy >= 48 && Math.abs(dy) > Math.abs(dx)) {
          closeDrawer();
        }
      }, { passive: true });
    }
  }

  function start() {
    if (!$("mini-player")) return; // a page without the partial (none today)
    bind();
    poll();
    startStream();
    maybeStartSDK();
    startProgressTicker();
    window.setInterval(pollIfVisible, adaptivePollMs());
    window.addEventListener("online", startStream);
    window.addEventListener("pagehide", stopStream);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start);
  } else {
    start();
  }

  // ── the public contract ──────────────────────────────────────────────────
  window.HermesPlayer = {
    /** Paint an externally supplied state (a tool's read, a test's fixture). */
    sync: function (state) { applyState(state, "external"); },
    /** Send one transport action; resolves {ok, data} with the read-back. */
    command: command,
    /** Read the device now. */
    refresh: poll,
    /** The last device-reported state, or null before the first poll. */
    state: function () { return lastState; },
    /** Track B · True while polling is paused by Spotify 429 backoff. */
    isRateLimited: function () { return Date.now() < rateLimitedUntil; },
    /** Track B · Probe browser EME/DRM support before loading Web Playback SDK. */
    checkEmeSupport: checkEmeSupport,
    /** M5 · Adaptive poll interval in ms (doubles on Save-Data / 2G). */
    pollIntervalMs: adaptivePollMs,
    /** M2 · Sync navigator.mediaSession metadata & playback state. */
    syncMediaSession: syncMediaSession,
    /** The drawer, for tools that want to show it. */
    open: openDrawer,
    close: closeDrawer,
    /** Liked Songs & Playlist Picker + Preview Audio helpers */
    isSaved: isSaved,
    checkSaved: checkSaved,
    toggleLike: toggleLike,
    openPlaylistPicker: openPlaylistPicker,
    playPreview: playPreview,
    togglePreview: togglePreview
  };
})();
