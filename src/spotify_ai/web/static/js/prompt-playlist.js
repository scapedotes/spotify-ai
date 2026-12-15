/* v5 · Prompted Playlist studio.
 *
 * Heavy-reasoning playlist creation:
 *   prompt → LLM plan + track reasoning → catalogue/Spotify URI resolution →
 *   Spotify playlist creation → Hindsight memory write.
 * "Refine playlist" sends the current plan + instruction back through the
 * same reasoning rail and replaces the playlist's tracks in place.
 */
(() => {
  "use strict";

  const EXAMPLES_URL = "/api/spotify/playlists/prompt/examples";
  const PROMPT_URL = "/api/spotify/playlists/prompt";
  const panels = new Set();

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function setStatus(panel, text, tone) {
    const status = panel.querySelector("[data-prompt-playlist-status]");
    if (!status) return;
    status.textContent = text || "";
    status.setAttribute("data-tone", tone || "");
  }

  function panelState(panel) {
    if (!panel._ppState) {
      panel._ppState = {
        examplesLoaded: false,
        playlistId: "",
        playlistUrl: "",
        prompt: "",
        plan: null,
      };
    }
    return panel._ppState;
  }

  function renderExamples(panel, examples) {
    const wrap = panel.querySelector("[data-prompt-playlist-chips]");
    if (!wrap) return;
    wrap.innerHTML = "";
    (examples || []).slice(0, 8).forEach((text) => {
      const chip = el("button", "prompt-playlist-chip", text);
      chip.type = "button";
      chip.addEventListener("click", () => {
        const input = panel.querySelector("[data-prompt-playlist-input]");
        if (!input) return;
        input.value = text;
        input.dispatchEvent(new Event("input", { bubbles: true }));
        input.focus();
      });
      wrap.appendChild(chip);
    });
  }

  function loadExamples(panel, refresh) {
    const state = panelState(panel);
    if (state.examplesLoaded && !refresh) return;
    const wrap = panel.querySelector("[data-prompt-playlist-chips]");
    if (wrap && !wrap.children.length) {
      wrap.appendChild(el("span", "prompt-playlist-chips-loading", "Loading ideas…"));
    }
    const refreshBtn = panel.querySelector("[data-prompt-playlist-suggest-refresh]");
    if (refreshBtn) refreshBtn.disabled = true;
    fetch(EXAMPLES_URL, { headers: { Accept: "application/json" }, cache: "no-store" })
      .then((res) => (res.ok ? res.json() : {}))
      .then((data) => {
        state.examplesLoaded = true;
        renderExamples(panel, data.examples || []);
      })
      .catch(() => {
        if (wrap && !wrap.children.length) {
          wrap.appendChild(el("span", "prompt-playlist-chips-loading", "Ideas unavailable"));
        }
      })
      .finally(() => {
        if (refreshBtn) refreshBtn.disabled = false;
      });
  }

  function renderPlan(panel, plan, result) {
    const state = panelState(panel);
    const resultEl = panel.querySelector("[data-prompt-playlist-result]");
    if (!resultEl || !plan) return;
    resultEl.hidden = false;
    state.plan = plan;
    const nameEl = panel.querySelector("[data-prompt-playlist-name]");
    if (nameEl) nameEl.textContent = plan.name || "Prompted playlist";
    const linkEl = panel.querySelector("[data-prompt-playlist-link]");
    const url =
      (result && result.playlist && result.playlist.url) ||
      (result && result.url) ||
      state.playlistUrl ||
      "";
    if (url) state.playlistUrl = url;
    if (linkEl) {
      if (state.playlistUrl) {
        linkEl.href = state.playlistUrl;
        linkEl.hidden = false;
      } else {
        linkEl.hidden = true;
      }
    }
    const strategy = panel.querySelector("[data-prompt-playlist-strategy]");
    if (strategy) strategy.textContent = plan.strategy || "";
    const reasoning = panel.querySelector("[data-prompt-playlist-reasoning]");
    if (reasoning) reasoning.textContent = plan.reasoning || "";
    const changes = panel.querySelector("[data-prompt-playlist-changes]");
    if (changes) {
      changes.textContent = plan.changes ? "Changes: " + plan.changes : "";
      changes.hidden = !plan.changes;
    }
    const list = panel.querySelector("[data-prompt-playlist-tracks]");
    if (list) {
      list.innerHTML = "";
      (plan.tracks || []).forEach((track) => {
        const li = el("li", "prompt-playlist-track");
        if (!track.resolved) li.classList.add("is-unresolved");
        const row = el("div", "prompt-playlist-track-row");
        if (track.uri) {
          const play = el("button", "prompt-playlist-track-play", "\u25b6");
          play.type = "button";
          play.setAttribute("data-prompt-track-uri", track.uri);
          play.setAttribute(
            "aria-label",
            "Play " + (track.name || "track") + " in app",
          );
          row.appendChild(play);
        }
        const title = el("span", "prompt-playlist-track-title");
        title.textContent =
          (track.name || "") + (track.artist ? " — " + track.artist : "");
        if (!track.resolved) {
          const badge = el("span", "prompt-playlist-track-badge", "unmatched");
          title.appendChild(badge);
        }
        row.appendChild(title);
        li.appendChild(row);
        if (track.reason) {
          li.appendChild(el("span", "prompt-playlist-track-reason", track.reason));
        }
        list.appendChild(li);
      });
    }
    const saveBtn = panel.querySelector("[data-prompt-playlist-save]");
    if (saveBtn) {
      saveBtn.hidden = Boolean(state.playlistId || state.playlistUrl);
      saveBtn.disabled = false;
    }
    const playBtn = panel.querySelector("[data-prompt-playlist-play]");
    if (playBtn) {
      const hasResolved = (plan.tracks || []).some((t) => t && t.uri);
      playBtn.hidden = !hasResolved;
      playBtn.disabled = !hasResolved;
    }
    const renameForm = panel.querySelector("[data-prompt-playlist-rename-form]");
    const renameInput = panel.querySelector("[data-prompt-playlist-rename-input]");
    if (renameForm) renameForm.hidden = !state.playlistId;
    if (renameInput && state.playlistId) renameInput.value = plan.name || "";
    const note = panel.querySelector("[data-prompt-playlist-note]");
    if (note) {
      const error =
        (result && result.create_error) || (result && result.update_error) || null;
      if (error) {
        note.textContent =
          "Saved as a plan here — Spotify write did not complete: " +
          (error.detail || error.reason || "unknown error");
        note.hidden = false;
      } else if (plan.unresolved_count) {
        note.textContent =
          plan.resolved_count +
          " tracks matched Spotify · " +
          plan.unresolved_count +
          " suggestions could not be matched.";
        note.hidden = false;
      } else {
        note.hidden = true;
      }
    }
    const refineForm = panel.querySelector("[data-prompt-playlist-refine-form]");
    if (refineForm) {
      const canRefine = Boolean(state.playlistId || state.playlistUrl);
      refineForm.hidden = !canRefine;
    }
  }

  function playInApp(panel, uri, label) {
    if (!uri) return;
    const player = window.HermesPlayer;
    if (!player || typeof player.command !== "function") {
      setStatus(panel, "The Spotify player is not available on this page.", "error");
      return;
    }
    setStatus(panel, "Starting playback in app…", "loading");
    Promise.resolve(player.command("play_uri", { uri: uri }))
      .then((result) => {
        if (result && result.ok === false) {
          setStatus(
            panel,
            (result.data && result.data.detail) || "Spotify refused playback.",
            "error",
          );
          return;
        }
        setStatus(panel, "Playing in app: " + (label || "track"), "ok");
      })
      .catch(() => setStatus(panel, "Could not start playback.", "error"));
  }

  function saveToSpotify(panel) {
    const state = panelState(panel);
    const plan = state.plan;
    if (!plan) return;
    const uris = (plan.tracks || [])
      .map((t) => t && t.uri)
      .filter(Boolean);
    if (!uris.length) {
      setStatus(panel, "No resolved Spotify tracks to save.", "error");
      return;
    }
    const btn = panel.querySelector("[data-prompt-playlist-save]");
    if (btn) btn.disabled = true;
    setStatus(panel, "Saving playlist to Spotify…", "loading");
    fetch("/api/spotify/playlists/create", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: plan.name || "Prompted playlist",
        description: plan.description || "",
        uris: uris,
      }),
    })
      .then((res) =>
        res
          .json()
          .catch(() => ({}))
          .then((body) => ({ ok: res.ok, body })),
      )
      .then(({ ok, body }) => {
        if (btn) btn.disabled = false;
        if (!ok || !body.ok) {
          const err = (body && body.error) || body || {};
          setStatus(
            panel,
            err.detail || body.detail || "Could not save the playlist to Spotify.",
            "error",
          );
          return;
        }
        const playlist = body.playlist || {};
        state.playlistId = playlist.id || playlist.playlist_id || "";
        state.playlistUrl = playlist.url || "";
        plan.name = playlist.name || plan.name;
        renderPlan(panel, plan, { ok: true, playlist: playlist });
        setStatus(panel, "Saved to Spotify: " + (playlist.name || plan.name), "ok");
      })
      .catch(() => {
        if (btn) btn.disabled = false;
        setStatus(panel, "Could not reach Spotify.", "error");
      });
  }

  function renamePlaylist(panel, event) {
    if (event) event.preventDefault();
    const state = panelState(panel);
    const input = panel.querySelector("[data-prompt-playlist-rename-input]");
    const name = input ? input.value.trim() : "";
    if (!state.playlistId) return;
    if (!name) {
      setStatus(panel, "Enter a playlist name first.", "error");
      return;
    }
    const btn = panel.querySelector("[data-prompt-playlist-rename-btn]");
    if (btn) btn.disabled = true;
    setStatus(panel, "Renaming playlist…", "loading");
    fetch(
      "/api/spotify/playlists/" + encodeURIComponent(state.playlistId) + "/rename",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: name,
          description: (state.plan && state.plan.description) || "",
        }),
      },
    )
      .then((res) =>
        res
          .json()
          .catch(() => ({}))
          .then((body) => ({ ok: res.ok, body })),
      )
      .then(({ ok, body }) => {
        if (btn) btn.disabled = false;
        if (!ok || !body.ok) {
          setStatus(
            panel,
            (body && (body.detail || (body.error && body.error.detail))) ||
              "Could not rename the playlist.",
            "error",
          );
          return;
        }
        if (state.plan) state.plan.name = body.name || name;
        renderPlan(panel, state.plan, { ok: true });
        setStatus(panel, "Playlist renamed to " + (body.name || name), "ok");
      })
      .catch(() => {
        if (btn) btn.disabled = false;
        setStatus(panel, "Could not reach Spotify.", "error");
      });
  }

  function createPlaylist(panel) {
    const input = panel.querySelector("[data-prompt-playlist-input]");
    const prompt = input ? input.value.trim() : "";
    if (prompt.length < 5) {
      setStatus(panel, "Describe the playlist you want first (at least a few words).", "error");
      if (input) input.focus();
      return;
    }
    const state = panelState(panel);
    state.prompt = prompt;
    const createBtn = panel.querySelector("[data-prompt-playlist-create]");
    if (createBtn) createBtn.disabled = true;
    setStatus(panel, "Reasoning deeply about your request, history and memories…", "loading");
    fetch(PROMPT_URL, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ prompt: prompt, create: true }),
    })
      .then((res) =>
        res
          .json()
          .catch(() => ({}))
          .then((body) => ({ ok: res.ok, body })),
      )
      .then(({ ok, body }) => {
        if (createBtn) createBtn.disabled = false;
        if (!ok || !body.ok) {
          const detail =
            (body && body.error && (body.error.detail || body.error.reason)) ||
            (body && body.detail) ||
            "Could not generate the playlist";
          if (body && body.plan) renderPlan(panel, body.plan, body);
          setStatus(panel, detail, "error");
          return;
        }
        state.playlistId =
          (body.playlist && (body.playlist.id || body.playlist.playlist_id)) || "";
        state.playlistUrl = (body.playlist && body.playlist.url) || "";
        renderPlan(panel, body.plan, body);
        setStatus(
          panel,
          "Playlist created: " +
            ((body.playlist && body.playlist.name) || body.plan.name) +
            " · " +
            (body.plan.resolved_count || 0) +
            " tracks. Refine it below any time.",
          "ok",
        );
      })
      .catch(() => {
        if (createBtn) createBtn.disabled = false;
        setStatus(panel, "Could not reach the playlist service.", "error");
      });
  }

  function refinePlaylist(panel, event) {
    if (event) event.preventDefault();
    const state = panelState(panel);
    const input = panel.querySelector("[data-prompt-playlist-refine-input]");
    const instruction = input ? input.value.trim() : "";
    if (!state.playlistId) {
      setStatus(panel, "Create the playlist first, then refine it.", "error");
      return;
    }
    if (instruction.length < 2) {
      setStatus(panel, "Tell me how to refine the playlist.", "error");
      return;
    }
    const btn = panel.querySelector("[data-prompt-playlist-refine-btn]");
    if (btn) btn.disabled = true;
    setStatus(panel, "Refining with heavy reasoning and updating Spotify…", "loading");
    fetch(
      "/api/spotify/playlists/" + encodeURIComponent(state.playlistId) + "/refine",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          prompt: state.prompt,
          instruction: instruction,
          previous_tracks: (state.plan && state.plan.tracks) || [],
        }),
      },
    )
      .then((res) =>
        res
          .json()
          .catch(() => ({}))
          .then((body) => ({ ok: res.ok, body })),
      )
      .then(({ ok, body }) => {
        if (btn) btn.disabled = false;
        if (!ok || !body.ok) {
          const detail =
            (body && body.error && (body.error.detail || body.error.reason)) ||
            (body && body.update_error && (body.update_error.detail || body.update_error.reason)) ||
            "Could not refine the playlist";
          if (body && body.plan) renderPlan(panel, body.plan, body);
          setStatus(panel, detail, "error");
          return;
        }
        renderPlan(panel, body.plan, body);
        if (input) input.value = "";
        setStatus(
          panel,
          "Playlist refined and updated · " + (body.plan.resolved_count || 0) + " tracks.",
          "ok",
        );
      })
      .catch(() => {
        if (btn) btn.disabled = false;
        setStatus(panel, "Could not reach the playlist service.", "error");
      });
  }

  function openPanel(panel) {
    if (!panel) return;
    panel.hidden = false;
    document.body.classList.add("prompt-playlist-open");
    loadExamples(panel, false);
    const input = panel.querySelector("[data-prompt-playlist-input]");
    if (input) input.focus();
  }

  function closePanel(panel) {
    if (!panel) return;
    panel.hidden = true;
    document.body.classList.remove("prompt-playlist-open");
  }

  function bind(panel) {
    if (!panel || panel._ppBound) return;
    panel._ppBound = true;
    panels.add(panel);
    panel.addEventListener("click", (event) => {
      const target = event.target;
      if (!target || typeof target.closest !== "function") return;
      if (target.closest("[data-prompt-playlist-close]")) {
        closePanel(panel);
        return;
      }
      if (target.closest("[data-prompt-playlist-suggest-refresh]")) {
        loadExamples(panel, true);
        return;
      }
      if (target.closest("[data-prompt-playlist-create]")) {
        createPlaylist(panel);
        return;
      }
      if (target.closest("[data-prompt-playlist-save]")) {
        saveToSpotify(panel);
        return;
      }
      if (target.closest("[data-prompt-playlist-play]")) {
        const plan = panelState(panel).plan;
        const first = plan && (plan.tracks || []).find((t) => t && t.uri);
        if (first) {
          playInApp(
            panel,
            first.uri,
            (first.name || "") + (first.artist ? " — " + first.artist : ""),
          );
        }
        return;
      }
      const trackPlay = target.closest("[data-prompt-track-uri]");
      if (trackPlay) {
        playInApp(
          panel,
          trackPlay.getAttribute("data-prompt-track-uri"),
          trackPlay.closest(".prompt-playlist-track")?.querySelector(".prompt-playlist-track-title")?.textContent || "track",
        );
      }
    });
    const form = panel.querySelector("[data-prompt-playlist-refine-form]");
    if (form) form.addEventListener("submit", (event) => refinePlaylist(panel, event));
    const renameForm = panel.querySelector("[data-prompt-playlist-rename-form]");
    if (renameForm) {
      renameForm.addEventListener("submit", (event) => renamePlaylist(panel, event));
    }
    const textarea = panel.querySelector("[data-prompt-playlist-input]");
    if (textarea) {
      textarea.addEventListener("keydown", (event) => {
        if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
          event.preventDefault();
          createPlaylist(panel);
        }
      });
    }
  }

  function init() {
    document
      .querySelectorAll('[data-chat-role="prompt-playlist-panel"]')
      .forEach(bind);
  }

  function panelFor(target) {
    const surface =
      target && typeof target.closest === "function"
        ? target.closest("[data-chat-surface]")
        : null;
    if (surface) {
      const local = surface.querySelector(
        '[data-chat-role="prompt-playlist-panel"]',
      );
      if (local) return local;
    }
    return document.querySelector('[data-chat-role="prompt-playlist-panel"]');
  }

  document.addEventListener("click", (event) => {
    const target = event.target;
    if (!target || typeof target.closest !== "function") return;
    if (target.closest("[data-prompt-playlist-open]")) {
      event.preventDefault();
      openPanel(panelFor(target));
    }
  });

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    panels.forEach((panel) => {
      if (!panel.hidden) closePanel(panel);
    });
  });

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();


/* 2026-12-15 Enhance-your-prompt chips: append structured guidance to the prompt. */
(function () {
  "use strict";
  document.addEventListener("click", function (event) {
    var chip = event.target.closest ? event.target.closest("[data-prompt-append]") : null;
    if (!chip) return;
    var panel = chip.closest(".prompt-playlist-panel") || document;
    var input = panel.querySelector("[data-prompt-playlist-input]");
    if (!input) return;
    var add = chip.getAttribute("data-prompt-append") || chip.textContent || "";
    var cur = String(input.value || "").trim();
    input.value = cur ? cur + " " + add : add;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.focus();
  });
})();
