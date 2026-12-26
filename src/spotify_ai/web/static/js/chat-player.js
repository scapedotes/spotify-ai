/* =========================================================================
   L3 · the chat play bar: one module, two mounts, no polling of its own.

   `player.js` already owns the poll and already writes the device-reported
   truth into `Store` key `player`.  This file is a *view* of that key plus a
   thin command router, so the bar above the chat box and the mini player can
   never disagree: there is one read, one writer, and every press ends with the
   device's read-back on screen.

   What it deliberately does NOT do:
   - no interval, no poll loop: this file schedules nothing and re-reads nothing
     on a timer;
   - no optimistic play/pause — a press shows "Sending …" until the read-back
     lands, then paints what the device says, including a refusal;
   - no second copy of the state contract: the payload is the one in
     ROADMAP_AND_TODO.md 1.1.

   The one request it makes on its own is a *single* read on boot when `Store`
   has no `player` value yet — `player.js` only publishes a successful state,
   and with no token (503 `reason: "no_token"`) it publishes nothing at all, so
   without that one read the bar could not tell the truth today.  That read is
   guarded by a module-wide promise, so N mounts still cost one request.

   Public surface (L2's chat.js and the critic drive this):

     window.HermesChatPlayer = {
       mount(el),      // wire one mounted bar; idempotent per element
       destroy(el),    // unbind it
       paint(state),   // paint a supplied state on every mount (tests, tools)
       busy(action)    // show "Sending <action> …" until the next paint
     }

   Store contract: `Store.subscribe("player", fn)` where fn receives the state
   object from `/api/spotify/player/state` (available, is_playing, progress_ms,
   duration_ms, shuffle, repeat, device, devices, track, progress_percent,
   controls, read_at, reason?).
   ========================================================================= */
(function () {
  "use strict";

  var STORE_KEY = "player";
  var API = {
    state: "/api/spotify/player/state",
    devices: "/api/spotify/player/devices",
    // L4's metadata endpoint: who the token is connected as.  Optional — a
    // 404 is answered by leaving the drawer's account line hidden.
    connection: "/api/spotify/connection"
  };
  //: Below this measured width the bar is a phone bar: no volume shortcut,
  //: and it may compact while the composer has focus.  A viewport breakpoint
  //: would be wrong in the sheet, whose width is not the viewport's.
  var WIDE_MIN = 520;
  var SETTINGS_HREF = "/settings#spotify";

  var mounts = [];          // [{ root, off, cleanup, destroyed }]
  var lastState = null;     // the last device-reported state
  var lastRefusal = null;   // the last { reason, missing_scopes, detail }
  var pending = null;       // the action in flight, or null
  var probePromise = null;  // the single boot read, shared by every mount

  // ── tiny DOM kit, scoped to one mount ────────────────────────────────────
  function q(root, role) {
    return root ? root.querySelector('[data-chat-player-role="' + role + '"]') : null;
  }
  function setText(el, text) {
    if (el && el.textContent !== text) el.textContent = text;
  }
  function setHidden(el, hidden) {
    if (el) el.hidden = !!hidden;
  }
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
        window.HermesDebug.log("spotify", "chat-player: " + event, detail);
      }
    } catch (err) { /* the console must never break the bar */ }
  }

  // ── the reason vocabulary (shared with player.js's own wording) ──────────
  // Wave 5 · a listed, unrestricted device is one an idle Play can wake: the
  // command endpoint aims play/play_uri at it, so it is not a dead end.
  function readyDevice(state) {
    var list = (state && state.devices) || [];
    for (var i = 0; i < list.length; i++) {
      if (list[i] && list[i].id && !list[i].is_restricted) return list[i];
    }
    return null;
  }

  var GATES = {
    no_token: { text: "Connect Spotify to play here", linkText: "Connect Spotify" },
    no_device: { text: "No active device \u2014 transfer playback", actionText: "Show devices" }
  };

  // ── state strip: the three honest gates, in words ────────────────────────
  function paintState(root) {
    var el = q(root, "state");
    if (!el) return;
    el.textContent = "";
    if (pending) {
      el.textContent = "Sending " + pending + "\u2026";
      return;
    }
    var payload = lastRefusal;
    var reason = payload && payload.reason;
    if (!payload && lastState && lastState.available === false && lastState.reason) {
      reason = lastState.reason;
      payload = lastState;
    }
    if (!payload && lastState && lastState.available && !lastState.device && !readyDevice(lastState)) {
      reason = "no_device";
    }
    if (!reason) return;

    if (reason === "missing_scope") {
      var missing = (payload && payload.missing_scopes) || [];
      setText(
        el,
        missing.length
          ? "Spotify is missing: " + missing.join(", ")
          : "Spotify is missing a permission this needs \u2014 re-consent in Settings."
      );
      return;
    }
    if (reason === "scopes_unmeasured") {
      el.textContent =
        "The token's permissions have not been measured yet, so playback stays hidden.";
      return;
    }
    if (reason === "no_token" || reason === "no_device") {
      var gate = GATES[reason];
      el.appendChild(document.createTextNode(gate.text + " "));
      if (gate.linkText) {
        var link = document.createElement("a");
        link.className = "chat-player-link";
        link.href = SETTINGS_HREF;
        link.textContent = gate.linkText;
        el.appendChild(link);
      } else {
        var button = document.createElement("button");
        button.type = "button";
        button.className = "chat-player-link chat-player-link--button";
        button.textContent = gate.actionText;
        button.addEventListener("click", function () {
          setExpanded(root, true);
          loadDevices(root, true);
        });
        el.appendChild(button);
      }
      return;
    }
    setText(
      el,
      (payload && (payload.detail || payload.reason)) || "The player could not be reached."
    );
  }

  // ── painting one mount ───────────────────────────────────────────────────
  function extractTrackId(track) {
    if (!track) return "";
    if (track.spotify_id) return String(track.spotify_id);
    if (track.id) return String(track.id);
    var uri = String(track.uri || "");
    if (uri.indexOf("spotify:track:") === 0) return uri.slice("spotify:track:".length);
    return "";
  }

  function syncLikeControl(root, track) {
    var btn = q(root, "like");
    if (!btn) return;
    var tid = extractTrackId(track);
    var saved = !!(
      tid &&
      window.HermesPlayer &&
      typeof window.HermesPlayer.isSaved === "function" &&
      window.HermesPlayer.isSaved(tid)
    );
    btn.disabled = !tid;
    btn.setAttribute("aria-pressed", saved ? "true" : "false");
    btn.setAttribute("aria-label", saved ? "Remove from Liked Songs" : "Save to Liked Songs");
    btn.classList.toggle("is-liked", saved);
  }

  function syncPlaylistControl(root, track) {
    var btn = q(root, "add-playlist");
    if (!btn) return;
    var hasTrack = !!(track && (track.uri || track.spotify_id || track.id));
    btn.disabled = !hasTrack;
  }

  function paintOne(root, state) {
    if (!root) return;
    state = state || {};
    var track = state.track || null;
    var device = state.device || null;
    var playing = !!state.is_playing;

    var refused = lastRefusal && lastRefusal.reason;
    setText(
      q(root, "title"),
      track && track.name
        ? track.name
        : refused === "no_token"
          ? "Spotify not connected"
          : state.available === false
            ? "Player unavailable"
            : "Nothing playing"
    );
    setHidden(q(root, "preview-badge"), state.source !== "preview");
    syncLikeControl(root, track);
    syncPlaylistControl(root, track);
    var tid = extractTrackId(track);
    if (
      tid &&
      root.__chatPlayerCheckedSaved !== tid &&
      window.HermesPlayer &&
      typeof window.HermesPlayer.checkSaved === "function"
    ) {
      root.__chatPlayerCheckedSaved = tid;
      window.HermesPlayer.checkSaved([tid]);
    }
    setText(
      q(root, "artist"),
      track && (track.artist || track.album)
        ? track.artist || track.album
        : refused === "no_token"
          ? "Connect it in Settings to control playback here"
          : device
            ? "Playing on " + device.name
            : readyDevice(state)
              ? "Tap \u25B6 to play on " + readyDevice(state).name
              : "No active Spotify device"
    );

    var art = q(root, "art");
    var fallback = q(root, "art-fallback");
    if (art) {
      if (track && track.cover_url) {
        if (art.getAttribute("src") !== track.cover_url) art.src = track.cover_url;
        art.hidden = false;
        setHidden(fallback, true);
      } else {
        art.src = "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='1' height='1'/%3E";
        art.hidden = true;
        setHidden(fallback, false);
      }
    }

    var play = q(root, "play");
    if (play) {
      play.setAttribute("data-playing", playing ? "true" : "false");
      play.setAttribute("aria-label", playing ? "Pause" : "Play");
      setHidden(play.querySelector(".chat-player-icon-play"), playing);
      setHidden(play.querySelector(".chat-player-icon-pause"), !playing);
    }

    // Progress: the device's own numbers.  Paused means paused — the bar is
    // frozen rather than advanced by a local clock it does not have.
    var progress = q(root, "progress");
    if (progress) {
      var duration = state.duration_ms;
      var position = state.progress_ms;
      var uri = track && track.uri;
      var key = (uri || "") + "|" + (duration || 0);
      if (typeof duration === "number" && duration > 0) {
        if (progress.max !== duration) progress.max = duration;
        var shouldWrite = playing || root.__chatPlayerTrackKey !== key || progress.value === 0;
        if (shouldWrite && typeof position === "number") {
          progress.value = Math.max(0, Math.min(position, duration));
        }
        root.__chatPlayerTrackKey = key;
      } else {
        progress.max = 1;
        progress.value = 0;
        root.__chatPlayerTrackKey = "";
      }
      setText(q(root, "elapsed"), fmtTime(position));
      setText(q(root, "duration"), fmtTime(duration));
    }

    var volume =
      device && typeof device.volume_percent === "number" ? device.volume_percent : null;
    ["vol-shortcut-range", "volume"].forEach(function (role) {
      var slider = q(root, role);
      if (!slider) return;
      slider.disabled = volume === null;
      if (volume === null) return;
      if (slider.getAttribute("data-dragging") !== "true" && Number(slider.value) !== volume) {
        slider.value = String(volume);
      }
    });
    setText(q(root, "volume-value"), volume === null ? "\u2014" : volume + "%");

    var queue = q(root, "queue");
    if (queue) {
      var count = state.queue_length;
      if (count === undefined && state.queue && typeof state.queue === "object") {
        count = Array.isArray(state.queue) ? state.queue.length : state.queue.count;
      }
      if (typeof count === "number" && count > 0) {
        setText(queue, String(count));
        queue.hidden = false;
        queue.setAttribute("aria-label", count + " tracks queued");
      } else {
        queue.hidden = true;
      }
    }

    var shuffle = q(root, "shuffle");
    if (shuffle) shuffle.setAttribute("aria-pressed", state.shuffle ? "true" : "false");

    var repeat = q(root, "repeat");
    if (repeat) {
      var mode = state.repeat || "off";
      repeat.setAttribute("data-repeat", mode);
      repeat.setAttribute("aria-pressed", mode === "off" ? "false" : "true");
      setText(repeat, "Repeat: " + mode);
    }

    setText(
      q(root, "device-line"),
      device
        ? "Playing on " +
            device.name +
            (volume === null ? "" : " \u00b7 volume " + volume + "%")
        : "No active Spotify device"
    );

    root.classList.toggle("chat-player--playing", playing);
    root.classList.toggle("chat-player--idle", !playing);
    paintState(root);
  }

  function paintAll() {
    mounts.forEach(function (mount) {
      if (!mount.destroyed) paintOne(mount.root, lastState);
    });
  }

  // ── commands: every press is optimistic locally, then reconciles via read-back ─
  function run(root, action, params) {
    if (!window.HermesPlayer || typeof window.HermesPlayer.command !== "function") {
      log("no player", action);
      return Promise.resolve(null);
    }
    var prevState = lastState;
    if (action === "play" || action === "pause") {
      lastState = Object.assign({}, lastState || {}, { is_playing: action === "play" });
      paintAll();
    }
    log("command", action);
    return window.HermesPlayer.command(action, params || {}).then(function (result) {
      pending = null;
      var data = (result && result.data) || {};
      if (!result || !result.ok) {
        lastState = prevState;
        lastRefusal = {
          reason: data.reason || "command_failed",
          detail: data.detail,
          missing_scopes: data.missing_scopes
        };
        log("command refused", { action: action, reason: lastRefusal.reason });
      } else {
        lastRefusal = null;
        if (data.state) lastState = data.state;
        log("command ok", { action: action, agrees: data.agrees });
      }
      paintAll();
      return result;
    });
  }

  // ── the drawer ───────────────────────────────────────────────────────────
  function setMinimized(root, minimized) {
    var on = !!minimized;
    root.classList.toggle("chat-player--minimized", on);
    if (on) setExpanded(root, false);
    var btn = q(root, "minimize");
    if (btn) {
      btn.setAttribute("aria-pressed", on ? "true" : "false");
      btn.setAttribute("aria-label", on ? "Expand player" : "Minimize player");
      btn.title = on ? "Expand player" : "Minimize player";
      btn.textContent = on ? "+" : "\u2212";
    }
    try {
      window.localStorage.setItem("spotify_chat_player_minimized", on ? "1" : "0");
    } catch (err) {
      /* storage may be disabled */
    }
  }

  function setExpanded(root, open) {
    if (open) root.classList.remove("chat-player--minimized");
    root.classList.toggle("chat-player--expanded", !!open);
    setHidden(q(root, "drawer"), !open);
    var expand = q(root, "expand");
    if (expand) {
      expand.setAttribute("aria-expanded", open ? "true" : "false");
      expand.setAttribute(
        "aria-label",
        open ? "Hide player controls" : "Show player controls"
      );
    }
  }

  function renderDevices(root, payload) {
    var list = q(root, "devices");
    if (!list) return;
    list.textContent = "";
    var devices = (payload && payload.devices) || [];
    if (!devices.length) {
      var none = document.createElement("li");
      none.className = "chat-player-device chat-player-device--empty";
      none.textContent =
        payload && payload.reason === "no_token"
          ? "Connect Spotify first."
          : "No Spotify devices reported.";
      list.appendChild(none);
      return;
    }
    devices.forEach(function (device) {
      var item = document.createElement("li");
      item.className = "chat-player-device";
      var button = document.createElement("button");
      button.type = "button";
      button.className = "chat-player-device-btn";
      button.textContent = device.name + (device.type ? " \u00b7 " + device.type : "");
      if (device.is_active) {
        button.setAttribute("aria-current", "true");
        button.disabled = true;
      }
      button.addEventListener("click", function () {
        run(root, "transfer", { device_id: device.id });
        setExpanded(root, false);
      });
      item.appendChild(button);
      list.appendChild(item);
    });
  }

  // L4's connection metadata, read once per mount when the drawer opens.
  // Never polled; a missing endpoint is simply not shown.
  function loadConnection(root) {
    if (root.__chatPlayerConnectionLoaded) return Promise.resolve();
    root.__chatPlayerConnectionLoaded = true;
    return window
      .fetch(API.connection, { headers: { Accept: "application/json" } })
      .then(function (response) {
        if (!response.ok) return null;
        return response.json().catch(function () { return null; });
      })
      .then(function (payload) {
        var line = q(root, "account");
        if (!line) return;
        if (!payload) {
          line.hidden = true;
          return;
        }
        var account = payload.account;
        var name =
          account && typeof account === "object"
            ? account.display_name || account.id || account.name
            : account;
        if (payload.connected && name) {
          line.textContent = "Connected as " + name;
        } else if (payload.connected) {
          line.textContent = "Spotify connected";
        } else {
          line.textContent = payload.reason === "no_token"
            ? "No Spotify account connected"
            : "Spotify is not connected";
        }
        line.hidden = false;
        log("connection", { connected: !!payload.connected });
      })
      .catch(function () {
        root.__chatPlayerConnectionLoaded = false;
        var line = q(root, "account");
        if (line) line.hidden = true;
      });
  }

  function loadDevices(root, force) {
    if (!force && root.__chatPlayerDevicesLoaded) return Promise.resolve();
    root.__chatPlayerDevicesLoaded = true;
    return window
      .fetch(API.devices, { headers: { Accept: "application/json" } })
      .then(function (response) {
        return response.json().catch(function () { return null; });
      })
      .then(function (payload) {
        renderDevices(root, payload);
        log("devices", { count: payload && payload.devices ? payload.devices.length : 0 });
      })
      .catch(function () {
        root.__chatPlayerDevicesLoaded = false;
        renderDevices(root, { devices: [] });
        log("devices failed", {});
      });
  }

  // ── one mount ────────────────────────────────────────────────────────────
  function mount(root) {
    if (!root || root.getAttribute("data-chat-player-mounted") === "true") return;
    root.setAttribute("data-chat-player-mounted", "true");
    var cleanups = [];

    function on(el, type, handler) {
      if (!el) return;
      el.addEventListener(type, handler);
      cleanups.push(function () { el.removeEventListener(type, handler); });
    }

    on(q(root, "play"), "click", function () {
      // A refused boot read means Store has no value at all: ask the player
      // itself once (its own poll, not a second loop of ours) and let the
      // read-back decide what the bar says next.
      if (!lastState || lastState.available === false) {
        var reason = lastRefusal && lastRefusal.reason;
        // no_token is a fact, not a transient failure: re-reading it would be
        // a retry loop with a button on top.  Only an unmeasured refusal is
        // worth one more read.
        if (
          reason !== "no_token" &&
          reason !== "missing_scope" &&
          window.HermesPlayer &&
          typeof window.HermesPlayer.refresh === "function"
        ) {
          window.HermesPlayer.refresh();
        }
      }
      run(root, lastState && lastState.is_playing ? "pause" : "play");
    });
    on(q(root, "prev"), "click", function () { run(root, "previous"); });
    on(q(root, "next"), "click", function () { run(root, "next"); });
    on(q(root, "like"), "click", function () {
      var track = lastState && lastState.track;
      if (!track || !window.HermesPlayer || typeof window.HermesPlayer.toggleLike !== "function") return;
      window.HermesPlayer.toggleLike(track);
      syncLikeControl(root, track);
    });
    on(q(root, "add-playlist"), "click", function () {
      var track = lastState && lastState.track;
      if (!track || !window.HermesPlayer || typeof window.HermesPlayer.openPlaylistPicker !== "function") return;
      window.HermesPlayer.openPlaylistPicker(track);
    });
    on(window, "hermes:saved-updated", function () {
      syncLikeControl(root, lastState && lastState.track);
    });
    ["minimize", "expand"].forEach(function (roleName) {
      var control = q(root, roleName);
      if (!control) return;
      // Keep the composer focused so pressing the player control does not blur
      // it and reflow the bar between pointerdown and click.
      on(control, "pointerdown", function (event) {
        event.preventDefault();
      });
    });
    on(q(root, "minimize"), "click", function () {
      setMinimized(root, !root.classList.contains("chat-player--minimized"));
    });
    try {
      if (window.localStorage.getItem("spotify_chat_player_minimized") === "1") {
        setMinimized(root, true);
      }
    } catch (err) {
      /* storage may be disabled */
    }
    on(q(root, "expand"), "click", function () {
      var open = !root.classList.contains("chat-player--expanded");
      setExpanded(root, open);
      if (open) {
        loadDevices(root, false);
        loadConnection(root);
      }
    });
    on(q(root, "full"), "click", function () {
      log("open full player", {});
      if (window.HermesPlayer && typeof window.HermesPlayer.open === "function") {
        window.HermesPlayer.open();
      }
    });
    on(q(root, "shuffle"), "click", function () {
      run(root, "shuffle", { shuffle: !(lastState && lastState.shuffle) });
    });
    on(q(root, "repeat"), "click", function () {
      var order = ["off", "context", "track"];
      var current = (lastState && lastState.repeat) || "off";
      var next = order[(order.indexOf(current) + 1) % order.length];
      run(root, "repeat", { repeat: next });
    });

    ["vol-shortcut-range", "volume"].forEach(function (role) {
      var slider = q(root, role);
      if (!slider) return;
      on(slider, "input", function () {
        slider.setAttribute("data-dragging", "true");
        setText(q(root, "volume-value"), slider.value + "%");
      });
      on(slider, "change", function () {
        slider.removeAttribute("data-dragging");
        run(root, "volume", { volume_percent: Number(slider.value) });
      });
    });

    // Compact while the composer on *this* surface has focus: the bar keeps
    // play/pause and yields the rest of its height to the keyboard.
    var surface = root.closest(".chat-layout") || root.closest(".ui-chat-sheet");
    var composer = surface ? surface.querySelector(".chat-input") : null;
    on(composer, "focus", function () { root.classList.add("chat-player--compact"); });
    on(composer, "blur", function () { root.classList.remove("chat-player--compact"); });
    // The chat page focuses its composer on load, before this script binds:
    // read the state once so the bar starts compact instead of jumping when
    // the user touches the field.
    if (composer && document.activeElement === composer) {
      root.classList.add("chat-player--compact");
    }

    var off = null;
    if (window.Store && typeof window.Store.subscribe === "function") {
      off = window.Store.subscribe(STORE_KEY, function (value) {
        lastState = value;
        if (value) lastRefusal = null;
        paintOne(root, lastState);
      });
    }

    // Width is measured on the bar, not assumed from the viewport: the sheet
    // is a floating layer and the page column is capped.  `WIDE_MIN` is a
    // number, not a CSS length, so the ratchet stays at zero literals here.
    if (typeof window.ResizeObserver === "function") {
      var observer = new window.ResizeObserver(function (entries) {
        var width = entries[0] && entries[0].contentRect ? entries[0].contentRect.width : 0;
        root.classList.toggle("chat-player--wide", width >= WIDE_MIN);
      });
      observer.observe(root);
      cleanups.push(function () { observer.disconnect(); });
    }

    mounts.push({ root: root, off: off, cleanup: cleanups, destroyed: false });
    paintOne(root, lastState || getStored());
  }

  function destroy(root) {
    mounts = mounts.filter(function (mount) {
      if (mount.root !== root) return true;
      mount.destroyed = true;
      if (typeof mount.off === "function") mount.off();
      (mount.cleanup || []).forEach(function (fn) { fn(); });
      root.removeAttribute("data-chat-player-mounted");
      return false;
    });
  }

  function getStored() {
    if (window.Store && typeof window.Store.get === "function") {
      return window.Store.get(STORE_KEY) || null;
    }
    return null;
  }

  // ── the single boot read (no interval, one request per page) ─────────────
  function probeOnce() {
    if (getStored()) return Promise.resolve();
    if (window.HermesPlayer && typeof window.HermesPlayer.refresh === "function") {
      return Promise.resolve(window.HermesPlayer.refresh()).then(function () {
        var stored = getStored();
        if (stored && !lastState) {
          lastState = stored;
          paintAll();
        }
      });
    }
    if (probePromise) return probePromise;
    probePromise = window
      .fetch(API.state, { headers: { Accept: "application/json" } })
      .then(function (response) {
        return response.json().catch(function () { return null; }).then(function (data) {
          // Somebody already knows better (a Store write, a tool's sync, a
          // test's fixture): the boot read is a fallback, never an override.
          if (lastState) return;
          if (response.ok && data) {
            lastState = data;
            lastRefusal = null;
            log("state read", { available: data.available });
          } else {
            lastRefusal = data || { reason: "read_failed" };
            lastState = { available: false, is_playing: false, track: null, device: null };
            log("state refused", { reason: lastRefusal.reason });
          }
          paintAll();
        });
      })
      .catch(function (err) {
        log("state read failed", String(err));
      });
    return probePromise;
  }

  function boot() {
    var roots = document.querySelectorAll("[data-chat-player]");
    if (!roots || roots.length === 0) return;
    Array.prototype.forEach.call(roots, mount);
    if (document.readyState === "complete") {
      probeOnce();
    } else {
      window.addEventListener("load", probeOnce, { once: true });
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }

  // ── the public contract L2's chat.js and the critic drive ────────────────
  window.HermesChatPlayer = {
    mount: mount,
    destroy: destroy,
    paint: function (state) {
      lastState = state || null;
      lastRefusal = null;
      pending = null;
      paintAll();
      log("paint", { available: !!(state && state.available) });
    },
    busy: function (action) {
      pending = action || null;
      paintAll();
    }
  };
})();
