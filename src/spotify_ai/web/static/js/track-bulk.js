/* Roadmap v6 P4.2 · thumb-zone multi-select bulk toolbar + manual Sync Liked. */
(function () {
  "use strict";

  function toolbar() {
    return document.querySelector("[data-bulk-toolbar]");
  }

  function selectedBoxes() {
    return Array.prototype.slice.call(document.querySelectorAll("[data-bulk-track]:checked"));
  }

  function selectedUris() {
    return selectedBoxes()
      .map(function (box) { return (box.getAttribute("data-uri") || "").trim(); })
      .filter(Boolean);
  }

  function toast(message, tone) {
    var el = document.querySelector(".track-action-toast");
    if (!el) {
      el = document.createElement("div");
      el.className = "track-action-toast";
      el.setAttribute("role", "status");
      el.setAttribute("aria-live", "polite");
      document.body.appendChild(el);
    }
    el.textContent = message;
    el.setAttribute("data-tone", tone || "ok");
    el.classList.add("is-visible");
    window.setTimeout(function () { el.classList.remove("is-visible"); }, 2800);
  }

  function refresh() {
    var bar = toolbar();
    if (!bar) return;
    var boxes = selectedBoxes();
    bar.hidden = boxes.length === 0;
    var count = bar.querySelector("[data-bulk-count]");
    if (count) count.textContent = boxes.length + " selected";
  }

  function queueSelected() {
    var player = window.HermesPlayer;
    var uris = selectedUris();
    if (!uris.length) return;
    if (!player || typeof player.command !== "function") {
      toast("No player on this page", "error");
      return;
    }
    Promise.all(uris.map(function (uri) { return player.command("queue", { uri: uri }); }))
      .then(function () { toast("Queued " + uris.length + " track(s)", "ok"); })
      .catch(function () { toast("Could not queue tracks", "error"); });
  }

  function saveSelected() {
    var boxes = selectedBoxes();
    var ids = boxes.map(function (box) {
      var uri = box.getAttribute("data-uri") || "";
      return uri.indexOf("spotify:track:") === 0 ? uri.slice("spotify:track:".length) : uri;
    }).filter(Boolean);
    if (!ids.length) return;
    fetch("/api/spotify/like/bulk", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ spotify_ids: ids, liked: true }),
    })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (body) {
        toast(body ? "Saved " + ids.length + " track(s)" : "Could not save tracks", body ? "ok" : "error");
      })
      .catch(function () { toast("Could not save tracks", "error"); });
  }

  function addSelectedToPlaylist() {
    var uris = selectedUris();
    if (!uris.length) return;
    var player = window.HermesPlayer;
    if (player && typeof player.openPlaylistPicker === "function") {
      player.openPlaylistPicker({ uri: uris[0], spotify_id: uris[0].split(":").pop() });
      toast("Choose a playlist, then add the remaining " + Math.max(0, uris.length - 1) + " from selection", "ok");
    } else {
      toast("Playlist picker unavailable", "error");
    }
  }

  document.addEventListener("change", function (event) {
    if (event.target && event.target.matches && event.target.matches("[data-bulk-track]")) {
      refresh();
    }
  });

  document.addEventListener("click", function (event) {
    var target = event.target;
    if (!target || typeof target.closest !== "function") return;
    var actionBtn = target.closest("[data-bulk-action]");
    if (actionBtn) {
      var action = actionBtn.getAttribute("data-bulk-action");
      if (action === "queue") queueSelected();
      else if (action === "save") saveSelected();
      else if (action === "add-playlist") addSelectedToPlaylist();
      else if (action === "clear") {
        document.querySelectorAll("[data-bulk-track]:checked").forEach(function (box) { box.checked = false; });
        refresh();
      }
      return;
    }
    var syncBtn = target.closest("[data-sync-liked]");
    if (syncBtn) {
      syncBtn.disabled = true;
      syncBtn.textContent = "Syncing…";
      fetch("/api/spotify/player/sync-liked", { method: "POST" })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (body) {
          syncBtn.textContent = "Sync Liked";
          syncBtn.disabled = false;
          if (body && body.ok) {
            toast("Synced " + (body.count || 0) + " new like(s)", "ok");
            if ((body.count || 0) > 0) window.location.reload();
          } else {
            toast(body ? (body.detail || body.reason || "Sync unavailable") : "Sync unavailable", "error");
          }
        })
        .catch(function () {
          syncBtn.textContent = "Sync Liked";
          syncBtn.disabled = false;
          toast("Sync failed", "error");
        });
    }
  });

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", refresh);
  else refresh();
  document.addEventListener("htmx:afterSwap", refresh);
})();
