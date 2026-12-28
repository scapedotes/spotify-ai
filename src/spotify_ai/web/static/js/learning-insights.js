/* Roadmap v6 P3.4 + Insights Upgrade · Interactive "What SpotRecap Learned" with
 * deduplicated Hindsight/Chat memories, category filters, and 1-tap Chat / Playlist actions. */
(function () {
  "use strict";
  var root = document.querySelector("[data-testid='insights-learned']");
  if (!root) return;
  var list = root.querySelector("[data-learned-items]");
  var narrative = root.querySelector("[data-learned-narrative]");
  var badge = root.querySelector("[data-learned-provenance]");

  var allItems = [];
  var activeFilter = "all";
  var globalProvenance = "Local Memory (pgvector)";

  function esc(value) {
    var div = document.createElement("div");
    div.appendChild(document.createTextNode(value == null ? "" : String(value)));
    return div.innerHTML;
  }

  function ensureFilterBar() {
    if (root.querySelector("[data-learned-filters]")) return;
    var bar = document.createElement("div");
    bar.setAttribute("data-learned-filters", "true");
    bar.style.cssText =
      "display:flex;flex-wrap:wrap;gap:6px;margin:0 0 10px;align-items:center;";
    bar.innerHTML =
      '<button type="button" class="ui-btn ui-btn-ghost is-active" data-learned-filter="all">All insights</button>' +
      '<button type="button" class="ui-btn ui-btn-ghost" data-learned-filter="taste">Taste &amp; Chat</button>' +
      '<button type="button" class="ui-btn ui-btn-ghost" data-learned-filter="activity">Likes &amp; Playlists</button>';
    if (list && list.parentNode) {
      list.parentNode.insertBefore(bar, list);
    }
    bar.addEventListener("click", function (ev) {
      var btn = ev.target && ev.target.closest ? ev.target.closest("[data-learned-filter]") : null;
      if (!btn) return;
      activeFilter = btn.getAttribute("data-learned-filter") || "all";
      bar.querySelectorAll("[data-learned-filter]").forEach(function (b) {
        b.classList.toggle("is-active", b === btn);
      });
      renderItems();
    });
  }

  function matchesFilter(item) {
    if (activeFilter === "all") return true;
    var bucket = item.bucket || "taste";
    return bucket === activeFilter;
  }

  function renderItems() {
    if (!list) return;
    list.innerHTML = "";
    var visible = allItems.filter(matchesFilter);
    if (!visible.length) {
      var emptyLi = document.createElement("li");
      emptyLi.className = "learned-item";
      emptyLi.innerHTML =
        '<span class="learned-item-text">No learned memories in this category yet.</span>';
      list.appendChild(emptyLi);
      return;
    }
    visible.forEach(function (item) {
      var li = document.createElement("li");
      li.className = "learned-item";
      li.setAttribute("data-learned-id", item.id);
      var cleanText = String(item.text || "");
      var chatUrl =
        "/chat?q=" +
        encodeURIComponent(
          "Explore this learned taste insight and recommend 8 similar songs: " + cleanText
        );
      var playlistUrl =
        "/chat?q=" +
        encodeURIComponent(
          "Build a 15-track Spotify playlist inspired by this memory: " + cleanText
        );
      var countBadge =
        item.count && item.count > 1
          ? ' <span class="badge" title="Collapsed duplicate events">&times;' +
            esc(item.count) +
            "</span>"
          : "";
      li.innerHTML =
        '<div class="learned-item-main" style="display:flex;flex-direction:column;gap:4px;">' +
        '<span class="learned-item-text">' +
        esc(cleanText) +
        countBadge +
        "</span>" +
        '<div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px;">' +
        '<span class="learned-item-meta">' +
        esc((item.type || "memory").replace(/_/g, " ")) +
        (item.pinned ? " · pinned" : "") +
        " · " +
        esc(item.provenance || globalProvenance) +
        "</span>" +
        '<span style="display:inline-flex;gap:6px;flex-wrap:wrap;">' +
        '<a class="ui-btn ui-btn-ghost" style="min-height:30px;padding:2px 8px;font-size:12px;" href="' +
        esc(chatUrl) +
        '">💬 Explore</a>' +
        '<a class="ui-btn ui-btn-ghost" style="min-height:30px;padding:2px 8px;font-size:12px;" href="' +
        esc(playlistUrl) +
        '">＋ Playlist</a>' +
        "</span>" +
        "</div></div>";
      list.appendChild(li);
    });
  }

  fetch("/api/learning/narrative", {
    headers: { Accept: "application/json" },
    credentials: "same-origin",
  })
    .then(function (r) {
      return r.ok ? r.json() : null;
    })
    .then(function (data) {
      if (!data) throw new Error("unavailable");
      globalProvenance = data.provenance || "Local Memory (pgvector)";
      if (badge) badge.textContent = globalProvenance;
      if (narrative) narrative.textContent = data.narrative || "";
      allItems = Array.isArray(data.items) ? data.items : [];
      ensureFilterBar();
      renderItems();
    })
    .catch(function () {
      if (narrative) narrative.textContent = "What SpotRecap learned is unavailable right now.";
    });
})();
