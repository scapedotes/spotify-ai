(function () {
  "use strict";
  var root = document.getElementById("discover-personal");
  if (!root) return;
  var picksEl = root.querySelector("[data-discover-picks]");
  var narrativeEl = root.querySelector("[data-discover-taste]");
  var metaEl = root.querySelector("[data-discover-taste-meta]");
  function esc(v) {
    return String(v == null ? "" : v).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }
  function topPairs(value) {
    if (!value) return [];
    if (Array.isArray(value)) return value.map(function (x) { return typeof x === "string" ? x : (x && (x.name || x.label || x.genre || x.mood)) || ""; }).filter(Boolean).slice(0, 3);
    if (typeof value === "object") return Object.keys(value).sort(function (a, b) { return Number(value[b] || 0) - Number(value[a] || 0); }).slice(0, 3);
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
      .sort(function (a, b) { return Number(value[b] || 0) - Number(value[a] || 0); })
      .slice(0, 3);
  }
  function render(data) {
    var profile = data.profile || {};
    var forYou = data.forYou || {};
    if (narrativeEl) narrativeEl.textContent = forYou.narrative || profile.narrative || "Discovery learns from your listening, saved songs, audio features and memory.";
    if (metaEl) {
      var chips = [];
      if (profile.version != null) chips.push(`<span class="discover-taste-chip">Taste profile</span>`);
      if (profile.confidence != null) chips.push(`<span class="discover-taste-chip">Confidence ${esc(Math.round(Number(profile.confidence) * 100))}%</span>`);
      var genres = topPairs(profile.genre_affinity).join(" · ");
      if (genres) chips.push(`<span class="discover-taste-chip">Top genres: ${esc(genres)}</span>`);
      var moods = topMoods(profile.mood_mix).join(" · ");
      if (moods) chips.push(`<span class="discover-taste-chip">Mood: ${esc(moods)}</span>`);
      metaEl.innerHTML = chips.join("");
    }
    var items = Array.isArray(forYou.items) ? forYou.items : [];
    if (!picksEl) return;
    if (!items.length) {
      picksEl.innerHTML = `<p class="discover-personal-empty">No picks yet. Play and save a few songs so your personal discoverer can learn your taste.</p>`;
      return;
    }
    picksEl.innerHTML = items.slice(0, 8).map(function (it) {
      var laneLabel = it.lane === "new_ground" ? "New ground" : "Familiar favourite";
      var reasons = Array.isArray(it.reasons) ? it.reasons.slice(0, 2).join(" · ") : "";
      var match = it.similarity != null ? Math.round(Number(it.similarity) * 100) + "% match" : "";
      var href = it.track_id != null ? "/track/" + encodeURIComponent(it.track_id) : "/discover";
      var uri = String(it.spotify_uri || "");
      var trackName = esc(it.track || "Untitled");
      var artistName = esc(it.artist || "");
      var spotifyId = uri.indexOf("spotify:track:") === 0 ? uri.slice("spotify:track:".length) : "";
      var playBtn = uri ? `<button type="button" class="ui-btn ui-btn-secondary discover-pick-action" data-play-uri="${esc(uri)}" data-track-uri="${esc(uri)}" data-track-name="${trackName}" data-track-artist="${artistName}">&#9654; Play</button>` : "";
      var saveBtn = uri ? `<button type="button" class="ui-btn ui-btn-ghost discover-pick-action" data-track-save data-spotify-uri="${esc(uri)}" data-spotify-id="${esc(spotifyId)}" data-track-name="${trackName}" data-track-artist="${artistName}" aria-pressed="false">&#9829; Save</button>` : "";
      return `<article class="discover-pick-card" data-track-uri="${esc(uri)}" data-track-actions>` +
        `<a class="discover-pick-link" href="${esc(href)}">` +
        `<div class="discover-pick-top"><span class="discover-pick-lane discover-pick-lane--${esc(it.lane || "familiar")}">${esc(laneLabel)}</span><span class="discover-pick-match">${esc(match)}</span></div>` +
        `<strong class="discover-pick-track">${trackName}</strong>` +
        `<span class="discover-pick-artist">${artistName}</span>` +
        `<p class="discover-pick-reason">${esc(reasons)}</p></a>` +
        `<div class="discover-pick-actions">${playBtn}${saveBtn}<a class="ui-btn ui-btn-ghost discover-pick-action" href="${esc(href)}">Details</a></div>` +
        `</article>`;
    }).join("");
  }
  function load() {
    if (picksEl) picksEl.innerHTML = `<p class="discover-personal-empty">Personalising your pick of the day…</p>`;
    Promise.all([
      fetch("/api/taste/profile", { headers: { Accept: "application/json" }, cache: "no-store" }).then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; }),
      fetch("/api/recommend/for-you?limit=8&session_id=discover", { headers: { Accept: "application/json" }, cache: "no-store" }).then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; })
    ]).then(function (res) {
      var profile = res[0] && res[0].profile ? res[0].profile : null;
      if (!res[1]) throw new Error("no picks");
      render({ profile: profile, forYou: res[1] });
    }).catch(function () {
      if (picksEl) picksEl.innerHTML = `<p class="discover-personal-empty">Personal picks are unavailable right now. <button type="button" class="ui-btn ui-btn-secondary" data-discover-retry>Retry</button></p>`;
    });
  }
  root.addEventListener("click", function (event) {
    var retry = event.target.closest ? event.target.closest("[data-discover-retry]") : null;
    if (retry) { event.preventDefault(); load(); }
  });
  load();
})();
