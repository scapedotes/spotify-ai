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
    devices: "/api/spotify/player/devices",
    token: "/api/spotify/player/token",
    command: "/api/spotify/player/command",
    features: "/api/spotify/player/features"
  };

  var POLL_MS = 30 * 1000; // the roadmap's interval; the server enforces its own budget

  var REASONS = {
    no_token: "No Spotify token on this server yet — connect Spotify in Settings to control playback.",
    scopes_unmeasured: "The token's scopes have not been measured yet, so playback stays hidden until they are.",
    missing_scope: null, // filled from the response's missing_scopes
    no_device: "No active Spotify device. Open Spotify somewhere (phone, desktop, web), start or ready it, then transfer here.",
    read_failed: null,
    command_failed: null,
    unknown_action: null,
    bad_parameters: null,
    db_unavailable: "This library's feature table could not be read, so the radar is empty.",
    no_audio_features: "Audio features unavailable — this library holds no features for the playing track.",
    sdk_failed: "The Spotify Web Playback SDK failed to load, so this tab cannot become a device."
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
  var mediaSessionBound = false; // M2 · Android OS lock-screen / shade controls
  var optimistic = null;      // a press's prediction, until the read-back lands
  var drawerOpen = false;
  var sdkStarted = false;
  var sdkTried = false;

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
    if (reason === "read_failed" || reason === "command_failed") return payload.detail || "Spotify did not answer.";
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

    setText($("mp-title"), hasTrack ? track.name : (state && state.available ? "Nothing playing" : "Player unavailable"));
    setText($("mp-artist"), hasTrack ? (track.artist || "") : (state && state.error ? String(state.error) : "No active Spotify device"));

    var art = $("mp-art");
    if (art) {
      if (hasTrack && track.cover_url) { art.src = track.cover_url; show(art); hide($("mp-art-fallback")); }
      else { art.removeAttribute("src"); hide(art); show($("mp-art-fallback")); }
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

    if (drawerOpen) paintDrawer(state);
    paintPlayButtons(state);
    show(bar);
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
      else { art.removeAttribute("src"); hide(art); show($("pd-art-fallback")); }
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

    if (state && !state.available && state.error) {
      showReason(state.error);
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
    } else if (drawerOpen && !lastTrackUri && id) {
      lastTrackUri = uri;
      refreshFeatures(id);
    }
  }

  function poll() {
    if (inFlightPoll) return inFlightPoll;
    var headers = {};
    if (lastStateEtag && lastState) headers["If-None-Match"] = lastStateEtag;
    inFlightPoll = fetchJSON(API.state, { headers: headers }).then(function (result) {
      inFlightPoll = null;
      if (result.notModified && lastState) {
        hide($("pd-reason"));
        if (drawerOpen) refreshDevices();
        log("poll", { status: 304 });
        return { ok: true, notModified: true, status: 304, data: lastState };
      }
      if (result.ok) {
        if (result.etag) lastStateEtag = result.etag;
        applyState(result.data, "poll");
        hide($("pd-reason"));
        if (drawerOpen) refreshDevices();
      } else {
        lastStateEtag = null;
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
    if (document.visibilityState === "visible") poll();
  }

  // ── commands ─────────────────────────────────────────────────────────────
  function command(action, params) {
    params = params || {};
    var body = Object.assign({ action: action }, params);
    lastStateEtag = null;
    lastDevicesEtag = null;

    // Optimistic, for the two the UI can predict; everything else waits for
    // the read-back (a skip's next track is the device's to say).
    if (action === "play" || action === "pause") {
      optimistic = { is_playing: action === "play" };
      paint(Object.assign({}, lastState || {}, optimistic));
    }
    if (action === "play_uri" || action === "queue") {
      showReason("Sent: " + (action === "queue" ? "adding to the queue" : "asking the device to play") + "…");
    }

    return fetchJSON(API.command, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(body)
    }).then(function (result) {
      var data = result.data || {};
      if (result.ok) {
        optimistic = null;
        applyState(data.state, "command");
        if (data.agrees === false) {
          showReason("The device did not follow the " + action + " command: " + (data.detail || "it reports a different state."));
        } else if (data.agrees === null && action !== "next" && action !== "previous" && action !== "queue") {
          showReason("Sent, but the device reports nothing comparable: " + (data.detail || ""));
        } else {
          hide($("pd-reason"));
        }
        log("command", { action: action, ok: data.ok, agrees: data.agrees });
      } else {
        optimistic = null;
        paint(lastState || { available: false, controls: [] });
        showReason(reasonText(data));
        log("command refused", { action: action, status: result.status, data: data });
      }
      return { ok: result.ok, data: data };
    });
  }

  // ── the Web Playback SDK (only when the token may stream) ────────────────
  function maybeStartSDK() {
    if (sdkTried) return;
    sdkTried = true;
    fetchJSON(API.token).then(function (result) {
      var data = result.data || {};
      if (!result.ok) {
        // no_token (503) and friends: the SDK must never be loaded.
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
      sdkStarted = true;
      if (note) { setText(note, "This tab can play audio as “Hermes Web Player”."); show(note); }
      loadSDK(data);
    });
  }

  function loadSDK(tokenDocument) {
    window.onSpotifyWebPlaybackSDKReady = function () {
      try {
        var player = new window.Spotify.Player({
          name: "Hermes Web Player",
          getOAuthToken: function (done) {
            fetchJSON(API.token).then(function (result) {
              if (result.ok && result.data && result.data.token) done(result.data.token);
              else log("token refused for SDK", result.data);
            });
          },
          volume: 0.5
        });

        player.addListener("ready", function (_event) {
          log("sdk ready", { device: "Hermes Web Player" });
          if (drawerOpen) refreshDevices();
        });
        player.addListener("not_ready", function () { log("sdk not ready", {}); });
        player.addListener("initialization_error", function (event) { showReason("Web Player init failed: " + event.message); });
        player.addListener("authentication_error", function (event) { showReason("Web Player auth failed: " + event.message); });
        player.addListener("account_error", function (event) { showReason("Web Player account error: " + event.message); });
        player.addListener("playback_error", function (event) { log("sdk playback error", { message: event.message }); });

        player.addListener("player_state_changed", function (sdkState) {
          if (!sdkState) return; // a pause without a device reports null
          applyState({
            available: true,
            is_playing: !sdkState.paused,
            progress_ms: sdkState.position,
            duration_ms: sdkState.duration,
            shuffle: sdkState.shuffle,
            repeat: sdkState.repeat_mode === 0 ? "off" : sdkState.repeat_mode === 1 ? "context" : "track",
            device: lastState && lastState.device ? lastState.device : { id: null, name: "Hermes Web Player", type: "Computer", is_active: true, volume_percent: null, is_restricted: false },
            devices: (lastState && lastState.devices) || [],
            track: sdkState.track_window && sdkState.track_window.current_track ? {
              spotify_id: sdkState.track_window.current_track.id,
              uri: sdkState.track_window.current_track.uri,
              name: sdkState.track_window.current_track.name,
              artist: sdkState.track_window.current_track.artists.map(function (a) { return a.name; }).join(", "),
              album: sdkState.track_window.current_track.album ? sdkState.track_window.current_track.album.name : null,
              cover_url: sdkState.track_window.current_track.album && sdkState.track_window.current_track.album.images && sdkState.track_window.current_track.album.images[0] ? sdkState.track_window.current_track.album.images[0].url : null,
              duration_ms: sdkState.duration
            } : null,
            progress_percent: sdkState.duration ? Math.round((sdkState.position / sdkState.duration) * 100) : 0,
            controls: (lastState && lastState.controls) || [],
            read_at: new Date().toISOString(),
            error: null,
            source: "web-sdk"
          }, "sdk");
        });

        player.connect();
        window.__hermesSpotifyPlayer = player; // the drawer's own handles live here
      } catch (err) {
        showReason(REASONS.sdk_failed);
        log("sdk failed", { message: String(err) });
      }
    };

    var script = document.createElement("script");
    script.src = "https://sdk.scdn.co/spotify-player.js";
    script.async = true;
    script.onerror = function () { showReason(REASONS.sdk_failed); };
    document.head.appendChild(script);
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

  // ── binding ──────────────────────────────────────────────────────────────
  function bind() {
    var on = function (id, event, handler) {
      var el = $(id);
      if (el) el.addEventListener(event, handler);
    };

    on("mp-open", "click", openDrawer);
    on("mp-expand", "click", toggleDrawer);
    on("pd-collapse", "click", closeDrawer);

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
        var uri = play.getAttribute("data-play-uri") || play.getAttribute("data-track-uri");
        if (!uri) {
          var row = play.closest("[data-track-actions]");
          uri = row ? (row.getAttribute("data-track-uri") || row.getAttribute("data-track-seed-id")) : "";
        }
        var mine = lastState && lastState.track && lastState.track.uri === uri;
        var playing = lastState && lastState.is_playing;
        if (mine && playing) command("pause");
        else if (uri) command("play_uri", { uri: uri });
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
    window.setInterval(pollIfVisible, adaptivePollMs());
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
    /** M5 · Adaptive poll interval in ms (doubles on Save-Data / 2G). */
    pollIntervalMs: adaptivePollMs,
    /** M2 · Sync navigator.mediaSession metadata & playback state. */
    syncMediaSession: syncMediaSession,
    /** The drawer, for tools that want to show it. */
    open: openDrawer,
    close: closeDrawer
  };
})();
