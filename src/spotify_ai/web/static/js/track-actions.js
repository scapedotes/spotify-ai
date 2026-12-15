/* v4 · one-tap and bulk save-to-Liked-Songs on track rows/cards.
 *
 * Hydrates the ♥ state from GET /api/spotify/player/saved, saves a single
 * track through PUT/DELETE /api/spotify/like and a selection through
 * POST /api/spotify/like/bulk.  Every request is same-origin page JS, which
 * the API security layer already allows for /api/spotify/like and /saved.
 */
(() => {
  "use strict";

  let toastTimer = 0;

  function toast(message, tone) {
    let el = document.querySelector(".track-action-toast");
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
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => el.classList.remove("is-visible"), 3200);
  }

  function setId(btn, saved) {
    btn.setAttribute("aria-pressed", saved ? "true" : "false");
    btn.classList.toggle("is-saved", !!saved);
    const heart = btn.querySelector(".ui-track-save-heart");
    const label = btn.querySelector(".ui-track-save-label");
    if (heart) heart.textContent = saved ? "\u2665" : "\u2661";
    if (label) label.textContent = saved ? "Saved" : "Save";
    btn.title = saved ? "Saved in Liked Songs" : "Save to Liked Songs";
  }

  function trackRef(btn) {
    return (
      btn.getAttribute("data-spotify-id") ||
      btn.getAttribute("data-spotify-uri") ||
      ""
    ).trim();
  }

  const hydratedState = new Map();
  const inFlightIds = new Set();
  let hydrateTimer = 0;

  function hydrate() {
    const buttons = Array.from(document.querySelectorAll("[data-track-save]"));
    if (!buttons.length) return;
    const idsToFetch = [];
    buttons.forEach((btn) => {
      const ref = trackRef(btn);
      if (!ref) return;
      if (hydratedState.has(ref)) {
        setId(btn, hydratedState.get(ref));
        return;
      }
      if (!inFlightIds.has(ref) && !idsToFetch.includes(ref)) {
        idsToFetch.push(ref);
      }
    });
    if (!idsToFetch.length) return;
    const chunks = [];
    for (let i = 0; i < idsToFetch.length; i += 50) chunks.push(idsToFetch.slice(i, i + 50));
    chunks.forEach((chunk) => {
      chunk.forEach((id) => inFlightIds.add(id));
      fetch("/api/spotify/player/saved?ids=" + encodeURIComponent(chunk.join(",")), {
        headers: { Accept: "application/json" },
      })
        .then((res) => (res.ok ? res.json() : null))
        .then((data) => {
          chunk.forEach((id) => inFlightIds.delete(id));
          const saved = (data && data.saved) || {};
          Object.keys(saved).forEach((k) => hydratedState.set(k, !!saved[k]));
          document.querySelectorAll("[data-track-save]").forEach((btn) => {
            const ref = trackRef(btn);
            if (ref in saved) setId(btn, !!saved[ref]);
          });
        })
        .catch(() => {
          chunk.forEach((id) => inFlightIds.delete(id));
          /* not connected / no token: keep the neutral save state */
        });
    });
  }

  function scheduleHydrate() {
    window.clearTimeout(hydrateTimer);
    hydrateTimer = window.setTimeout(hydrate, 60);
  }

  function saveOne(btn) {
    const ref = trackRef(btn);
    if (!ref) {
      toast("This track has no Spotify id to save", "error");
      return;
    }
    const wantSaved = btn.getAttribute("aria-pressed") !== "true";
    if (btn.disabled) return;
    btn.disabled = true;
    fetch("/api/spotify/player/like", {
      method: wantSaved ? "PUT" : "DELETE",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        spotify_id: ref,
        name: btn.getAttribute("data-track-name") || "",
        artist: btn.getAttribute("data-track-artist") || "",
      }),
    })
      .then((res) =>
        res
          .json()
          .catch(() => ({}))
          .then((body) => ({ ok: res.ok, body })),
      )
      .then(({ ok, body }) => {
        btn.disabled = false;
        if (!ok) {
          toast((body && body.detail) || "Could not save track", "error");
          return;
        }
        setId(btn, wantSaved);
        toast(wantSaved ? "Saved to Liked Songs" : "Removed from Liked Songs", "ok");
      })
      .catch(() => {
        btn.disabled = false;
        toast("Could not reach Spotify", "error");
      });
  }

  function saveAll(btn) {
    const scope = btn.getAttribute("data-save-scope") || "body";
    const root = document.querySelector(scope) || document;
    const targets = Array.from(root.querySelectorAll("[data-track-save]"));
    const refs = [];
    targets.forEach((t) => {
      const ref = trackRef(t);
      if (ref && t.getAttribute("aria-pressed") !== "true" && !refs.includes(ref)) {
        refs.push(ref);
      }
    });
    if (!refs.length) {
      toast("All shown tracks are already saved", "ok");
      return;
    }
    btn.disabled = true;
    fetch("/api/spotify/like/bulk", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ spotify_ids: refs, liked: true }),
    })
      .then((res) =>
        res
          .json()
          .catch(() => ({}))
          .then((body) => ({ ok: res.ok, body })),
      )
      .then(({ ok, body }) => {
        btn.disabled = false;
        if (!ok) {
          toast((body && body.detail) || "Could not save tracks", "error");
          return;
        }
        const succeeded = new Set(
          ((body && body.results) || [])
            .filter((r) => r && r.ok)
            .map((r) => r.spotify_id),
        );
        targets.forEach((t) => {
          if (succeeded.has(trackRef(t))) setId(t, true);
        });
        const n = body.succeeded || succeeded.size;
        const failed = body.failed || 0;
        toast(
          failed
            ? "Saved " + n + " tracks · " + failed + " failed"
            : "Saved " + n + " tracks to Liked Songs",
          failed ? "error" : "ok",
        );
      })
      .catch(() => {
        btn.disabled = false;
        toast("Could not reach Spotify", "error");
      });
  }

  function createPlaylist(btn) {
    const scope = btn.getAttribute("data-playlist-scope") || "body";
    const root = document.querySelector(scope) || document;
    const uris = [];
    root.querySelectorAll("[data-track-save]").forEach((row) => {
      const uri = (row.getAttribute("data-spotify-uri") || "").trim();
      if (uri.startsWith("spotify:track:") && !uris.includes(uri)) uris.push(uri);
    });
    if (!uris.length) {
      toast("No Spotify track URIs on this list to build a playlist", "error");
      return;
    }
    const stamp = new Date().toLocaleDateString(undefined, {
      day: "numeric",
      month: "short",
    });
    const name = window.prompt("Playlist name", "SpotRecap mix · " + stamp);
    if (!name || !name.trim()) return;
    if (uris.length > 25 && !window.confirm("Create a playlist with " + uris.length + " tracks?")) {
      return;
    }
    btn.disabled = true;
    fetch("/api/spotify/playlists/create", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: name.trim().slice(0, 120),
        description: "Created from SpotRecap",
        uris: uris.slice(0, 100),
      }),
    })
      .then((res) =>
        res
          .json()
          .catch(() => ({}))
          .then((body) => ({ ok: res.ok, body })),
      )
      .then(({ ok, body }) => {
        btn.disabled = false;
        if (!ok || body.ok === false) {
          toast((body && (body.detail || body.error)) || "Could not create playlist", "error");
          return;
        }
        toast(
          "Playlist created: " + (body.name || name.trim()) + " · " + uris.length + " tracks",
          "ok",
        );
      })
      .catch(() => {
        btn.disabled = false;
        toast("Could not reach Spotify", "error");
      });
  }

  document.addEventListener("click", (event) => {
    const target = event.target;
    if (!target || typeof target.closest !== "function") return;
    const saveBtn = target.closest("[data-track-save]");
    if (saveBtn) {
      event.preventDefault();
      saveOne(saveBtn);
      return;
    }
    const allBtn = target.closest("[data-save-all]");
    if (allBtn) {
      event.preventDefault();
      saveAll(allBtn);
      return;
    }
    const playlistBtn = target.closest("[data-create-playlist]");
    if (playlistBtn) {
      event.preventDefault();
      createPlaylist(playlistBtn);
    }
  });

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", scheduleHydrate);
  } else {
    scheduleHydrate();
  }
  document.addEventListener("htmx:afterSwap", scheduleHydrate);
})();
