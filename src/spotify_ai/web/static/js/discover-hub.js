(function () {
  "use strict";
  var root = document.getElementById("discover-personal");
  if (!root) return;
  var picksEl = root.querySelector("[data-discover-picks]");
  var narrativeEl = root.querySelector("[data-discover-taste]");
  var metaEl = root.querySelector("[data-discover-taste-meta]");
  var aiForm = document.getElementById("discover-ai-form");
  var aiInput = document.getElementById("discover-ai-prompt");
  var aiBtn = root.querySelector("[data-discover-ai-btn]");

  var activeWindow = "recent";
  var activeMood = "";
  var refreshNonce = 0;
  var lastUris = [];
  var currentItems = [];
  var cachedProfile = null;

  function esc(v) {
    return String(v == null ? "" : v)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function topPairs(value) {
    if (!value) return [];
    if (Array.isArray(value)) {
      return value
        .map(function (x) {
          return typeof x === "string" ? x : (x && (x.name || x.label || x.genre || x.mood)) || "";
        })
        .filter(Boolean)
        .slice(0, 3);
    }
    if (typeof value === "object") {
      return Object.keys(value)
        .sort(function (a, b) {
          return Number(value[b] || 0) - Number(value[a] || 0);
        })
        .slice(0, 3);
    }
    return [String(value)];
  }

  function topMoods(value) {
    if (!value || typeof value !== "object" || Array.isArray(value)) return [];
    var ignored = {
      dominant: true,
      confidence: true,
      total: true,
      count: true,
      tracks: true,
      plays: true,
      avg_tempo: true,
      tempo: true,
      bpm: true,
    };
    return Object.keys(value)
      .filter(function (key) {
        if (ignored[key]) return false;
        var num = Number(value[key]);
        return isFinite(num) && num > 0;
      })
      .sort(function (a, b) {
        return Number(value[b] || 0) - Number(value[a] || 0);
      })
      .slice(0, 3);
  }

  function render(data) {
    var profile = data.profile || cachedProfile || {};
    var forYou = data.forYou || {};
    if (narrativeEl) {
      narrativeEl.textContent =
        forYou.narration ||
        forYou.narrative ||
        profile.narrative ||
        "Discovery learns from your recent listening, saved songs, audio features and Hindsight memory.";
    }
    if (metaEl) {
      var chips = [];
      if (forYou.effective_window) {
        chips.push('<span class="discover-taste-chip">Horizon: ' + esc(forYou.effective_window) + "</span>");
      }
      if (activeMood) {
        chips.push('<span class="discover-taste-chip">Vibe: ' + esc(activeMood) + "</span>");
      }
      if (Array.isArray(forYou.memories_applied) && forYou.memories_applied.length) {
        chips.push(
          '<span class="discover-taste-chip">✦ ' +
            esc(forYou.memories_applied.length) +
            " Hindsight " +
            (forYou.memories_applied.length === 1 ? "memory" : "memories") +
            " applied</span>"
        );
      }
      if (profile.confidence != null) {
        chips.push(
          '<span class="discover-taste-chip">Confidence ' +
            esc(Math.round(Number(profile.confidence) * 100)) +
            "%</span>"
        );
      }
      var genres = topPairs(profile.genre_affinity).join(" · ");
      if (genres) chips.push('<span class="discover-taste-chip">Top genres: ' + esc(genres) + "</span>");
      var moods = topMoods(profile.mood_mix).join(" · ");
      if (moods) chips.push('<span class="discover-taste-chip">Mood: ' + esc(moods) + "</span>");
      metaEl.innerHTML = chips.join("");
    }
    var items = Array.isArray(forYou.items) ? forYou.items : [];
    currentItems = items;
    lastUris = items
      .map(function (it) {
        return it.spotify_uri || "";
      })
      .filter(Boolean);
    if (!picksEl) return;
    if (!items.length) {
      picksEl.innerHTML =
        '<p class="discover-personal-empty">No picks yet. Play and save a few songs so your personal discoverer can learn your taste.</p>';
      return;
    }
    picksEl.innerHTML = items
      .slice(0, 8)
      .map(function (it) {
        var laneLabel = it.lane === "new_ground" ? "New ground" : "Familiar favourite";
        var reasons = Array.isArray(it.reasons) && it.reasons.length
          ? it.reasons.slice(0, 2).join(" · ")
          : (it.explanation && it.explanation.why) || "";
        var matchVal = it.affinity_score != null ? it.affinity_score : it.similarity;
        var match = matchVal != null ? Math.round(Number(matchVal) * 100) + "% match" : "";
        var href = it.track_id != null ? "/track/" + encodeURIComponent(it.track_id) : "/discover";
        var uri = String(it.spotify_uri || "");
        var trackName = esc(it.track || it.name || "Untitled");
        var artistName = esc(it.artist || "");
        var spotifyId = uri.indexOf("spotify:track:") === 0 ? uri.slice("spotify:track:".length) : "";
        var chatHref =
          "/chat?q=" +
          encodeURIComponent("Recommend more songs like " + (it.track || it.name || "") + " by " + (it.artist || ""));
        var playBtn = uri
          ? '<button type="button" class="ui-btn ui-btn-secondary discover-pick-action" data-play-uri="' +
            esc(uri) +
            '" data-track-uri="' +
            esc(uri) +
            '" data-track-name="' +
            trackName +
            '" data-track-artist="' +
            artistName +
            '">&#9654; Play</button>'
          : "";
        var saveBtn = uri
          ? '<button type="button" class="ui-btn ui-btn-ghost discover-pick-action" data-track-save data-spotify-uri="' +
            esc(uri) +
            '" data-spotify-id="' +
            esc(spotifyId) +
            '" data-track-name="' +
            trackName +
            '" data-track-artist="' +
            artistName +
            '" aria-pressed="false">&#9829; Save</button>'
          : "";
        var dismissBtn = uri
          ? '<button type="button" class="ui-btn ui-btn-ghost discover-pick-action" data-discover-dismiss="' +
            esc(uri) +
            '" title="Hide this track">&#10005;</button>'
          : "";
        return (
          '<article class="discover-pick-card" data-track-uri="' +
          esc(uri) +
          '" data-track-actions>' +
          '<a class="discover-pick-link" href="' +
          esc(href) +
          '">' +
          '<div class="discover-pick-top"><span class="discover-pick-lane discover-pick-lane--' +
          esc(it.lane || "familiar") +
          '">' +
          esc(laneLabel) +
          '</span><span class="discover-pick-match">' +
          esc(match) +
          "</span></div>" +
          '<strong class="discover-pick-track">' +
          trackName +
          "</strong>" +
          '<span class="discover-pick-artist">' +
          artistName +
          "</span>" +
          '<p class="discover-pick-reason">' +
          esc(reasons) +
          "</p></a>" +
          '<div class="discover-pick-actions">' +
          playBtn +
          saveBtn +
          '<a class="ui-btn ui-btn-ghost discover-pick-action" href="' +
          esc(chatHref) +
          '">💬 Chat</a>' +
          dismissBtn +
          "</div></article>"
        );
      })
      .join("");
  }

  function load(rotate) {
    if (picksEl) {
      picksEl.style.opacity = "0.7";
    }
    var params = new URLSearchParams();
    params.set("limit", "8");
    params.set("session_id", "discover");
    params.set("window", activeWindow);
    params.set("use_hindsight", "true");
    if (activeMood) params.set("mood", activeMood);
    if (refreshNonce > 0) params.set("refresh_nonce", String(refreshNonce));
    if (rotate && lastUris.length) {
      params.set("exclude_uris", lastUris.slice(0, 16).join(","));
    }

    var profilePromise = cachedProfile
      ? Promise.resolve({ profile: cachedProfile })
      : fetch("/api/taste/profile", {
          headers: { Accept: "application/json" },
          credentials: "same-origin",
          cache: "no-store",
        })
          .then(function (r) {
            return r.ok ? r.json() : null;
          })
          .catch(function () {
            return null;
          });

    Promise.all([
      profilePromise,
      fetch("/api/recommend/for-you?" + params.toString(), {
        headers: { Accept: "application/json" },
        credentials: "same-origin",
        cache: "no-store",
      })
        .then(function (r) {
          return r.ok ? r.json() : null;
        })
        .catch(function () {
          return null;
        }),
    ])
      .then(function (res) {
        if (picksEl) picksEl.style.opacity = "";
        var profile = res[0] && res[0].profile ? res[0].profile : cachedProfile;
        if (profile) cachedProfile = profile;
        if (!res[1]) throw new Error("no picks");
        render({ profile: profile, forYou: res[1] });
      })
      .catch(function () {
        if (picksEl) {
          picksEl.style.opacity = "";
          picksEl.innerHTML =
            '<p class="discover-personal-empty">Personal picks are unavailable right now. <button type="button" class="ui-btn ui-btn-secondary" data-discover-retry>Retry</button></p>';
        }
      });
  }

  function runAiCurate() {
    var promptText = aiInput ? aiInput.value.trim() : "";
    if (aiBtn) {
      aiBtn.disabled = true;
      aiBtn.textContent = "Curating…";
    }
    if (picksEl) picksEl.style.opacity = "0.7";
    var excludeNames = currentItems
      .map(function (i) {
        return (i.track || i.name || "") + " - " + (i.artist || "");
      })
      .filter(function (s) {
        return s.trim() !== "-";
      });
    fetch("/api/recommend/ai-curate", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        prompt: promptText,
        window: activeWindow,
        mood: activeMood || null,
        novelty: 0.65,
        diversity: 0.75,
        use_hindsight: true,
        exclude_tracks: excludeNames,
        limit: 8,
      }),
    })
      .then(function (r) {
        return r.ok ? r.json() : null;
      })
      .then(function (data) {
        if (picksEl) picksEl.style.opacity = "";
        if (!data || !Array.isArray(data.tracks) || !data.tracks.length) {
          refreshNonce += 1;
          load(true);
          return;
        }
        render({
          profile: cachedProfile,
          forYou: {
            narration: data.reasoning_summary,
            effective_window: data.window || activeWindow,
            memories_applied: data.memories_used || [],
            items: data.tracks.map(function (t) {
              return {
                track: t.name,
                artist: t.artist,
                spotify_uri: t.spotify_uri || "",
                lane: t.lane === "familiar" ? "familiar" : "new_ground",
                affinity_score: Math.min(0.99, Math.max(0.5, (Number(t.match_score) || 90) / 100)),
                reasons: ["✦ AI + Hindsight curated", t.reason || ""].filter(Boolean),
              };
            }),
          },
        });
      })
      .catch(function () {
        if (picksEl) picksEl.style.opacity = "";
        refreshNonce += 1;
        load(true);
      })
      .finally(function () {
        if (aiBtn) {
          aiBtn.disabled = false;
          aiBtn.textContent = "✦ AI Curate";
        }
      });
  }

  if (aiForm) {
    aiForm.addEventListener("submit", function (e) {
      e.preventDefault();
      runAiCurate();
    });
  }

  root.addEventListener("click", function (event) {
    var retry = event.target.closest ? event.target.closest("[data-discover-retry]") : null;
    if (retry) {
      event.preventDefault();
      load(false);
      return;
    }

    var refresh = event.target.closest ? event.target.closest("[data-discover-refresh]") : null;
    if (refresh) {
      event.preventDefault();
      refreshNonce += 1;
      load(true);
      return;
    }

    var playMix = event.target.closest ? event.target.closest("[data-discover-play-mix]") : null;
    if (playMix) {
      event.preventDefault();
      var uris = currentItems
        .map(function (i) {
          return i.spotify_uri;
        })
        .filter(Boolean);
      var first = currentItems.find(function (i) {
        return i.spotify_uri;
      });
      if (first && window.HermesPlayer && typeof window.HermesPlayer.command === "function") {
        window.HermesPlayer.command("play_uri", {
          uri: first.spotify_uri,
          track: {
            uri: first.spotify_uri,
            name: first.track || first.name || "",
            artist: first.artist || "",
          },
        });
        uris.slice(1, 6).forEach(function (u) {
          fetch("/api/spotify/player/queue", {
            method: "POST",
            credentials: "same-origin",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ uri: u }),
          }).catch(function () {});
        });
      }
      return;
    }

    var winBtn = event.target.closest ? event.target.closest("[data-discover-window]") : null;
    if (winBtn) {
      event.preventDefault();
      activeWindow = winBtn.getAttribute("data-discover-window") || "recent";
      root.querySelectorAll("[data-discover-window]").forEach(function (b) {
        var active = b === winBtn;
        b.classList.toggle("is-active", active);
        b.setAttribute("aria-selected", active ? "true" : "false");
      });
      load(false);
      return;
    }

    var moodBtn = event.target.closest ? event.target.closest("[data-discover-mood]") : null;
    if (moodBtn) {
      event.preventDefault();
      activeMood = moodBtn.getAttribute("data-discover-mood") || "";
      root.querySelectorAll("[data-discover-mood]").forEach(function (b) {
        b.classList.toggle("is-active", b === moodBtn);
      });
      load(false);
      return;
    }

    var dismissBtn = event.target.closest ? event.target.closest("[data-discover-dismiss]") : null;
    if (dismissBtn) {
      event.preventDefault();
      var uri = dismissBtn.getAttribute("data-discover-dismiss") || "";
      var card = dismissBtn.closest(".discover-pick-card");
      dismissBtn.disabled = true;
      fetch("/api/recommend/dismiss", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ track_uri: uri, session_id: "discover" }),
      })
        .then(function () {
          if (card) card.remove();
          if (!root.querySelectorAll(".discover-pick-card").length) {
            refreshNonce += 1;
            load(true);
          }
        })
        .catch(function () {
          dismissBtn.disabled = false;
        });
    }
  });

  load(false);
})();
