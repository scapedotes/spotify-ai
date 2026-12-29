/* chat-page.js — page-scoped polish for the /chat surface (owner: S4).
 *
 * ``chat.js`` is the engine and it is loaded on every page (the sheet uses the
 * same code), so nothing here changes what that file binds to: this module only
 * adds the three things the *page* needs on top of it, and it is inert when
 * ``/chat`` is not the document.
 *
 *   1. Starter chips **fill** the composer instead of firing a turn.  The
 *      engine's own handler sends on click (the sheet is meant to answer in one
 *      tap); here the click is intercepted in the capture phase, so the sheet's
 *      behaviour is untouched.
 *   2. A relative timestamp on every turn this page creates — ``just now``,
 *      ``2 min ago`` — with the exact instant in the ``title``.
 *   3. A typing indicator inside the assistant bubble while a turn streams,
 *      driven by the engine's own ``data-chat-streaming`` state.
 *
 * It also mirrors the rail selection onto the chips' ``aria-pressed`` and keeps
 * each chip's ``title`` naming its reachability, because those are presentation
 * facts the engine (correctly) does not own.
 */
(function () {
  "use strict";

  var root = document.querySelector('.chat-layout[data-chat-surface="page"]');
  if (!root) return;

  var messages = root.querySelector('[data-chat-role="messages"]');
  var input = root.querySelector("#chat-input");
  var railbar = root.querySelector('[data-chat-role="railbar"]');

  // ── 1 · starter chips fill, they do not send ────────────────────────────
  if (root && input) {
    root.addEventListener(
      "click",
      function (event) {
        var chip = event.target.closest(".suggestion-chip, .chat-followup-chip");
        if (!chip) return;
        var query = (chip.getAttribute("data-query") || chip.textContent || "").trim();
        if (!query) return;
        // Capture phase: this runs before the engine's bubble-phase handler on
        // the same element, and stops it — the sheet keeps its one-tap answer.
        event.preventDefault();
        event.stopPropagation();
        input.value = query;
        input.dispatchEvent(new Event("input", { bubbles: true }));
        input.focus();
        try {
          input.setSelectionRange(query.length, query.length);
        } catch (err) {
          /* type="search" hosts throw; the caret is a nicety, not a contract */
        }
      },
      true
    );
  }

  // ── 2 · relative timestamps on the turns this page creates ──────────────
  var RELATIVE_STEPS = [
    [60, "just now", 1],
    [3600, "min ago", 60],
    [86400, "hr ago", 3600],
    [604800, "day ago", 86400],
  ];

  function relativeLabel(seconds) {
    for (var i = 0; i < RELATIVE_STEPS.length; i++) {
      var limit = RELATIVE_STEPS[i][0];
      if (seconds < limit) {
        var unit = RELATIVE_STEPS[i][2];
        var count = Math.floor(seconds / unit);
        return RELATIVE_STEPS[i][1] === "just now"
          ? "just now"
          : count + " " + RELATIVE_STEPS[i][1];
      }
    }
    return Math.floor(seconds / 604800) + " wk ago";
  }

  function paintTime(el) {
    var stamp = Number(el.getAttribute("data-created-at") || 0);
    if (!stamp) return;
    var seconds = Math.max(0, (Date.now() - stamp) / 1000);
    el.textContent = relativeLabel(seconds);
  }

  function stampBubbles() {
    if (!messages) return;
    var bubbles = messages.querySelectorAll(".chat-msg");
    Array.prototype.forEach.call(bubbles, function (bubble) {
      if (bubble.getAttribute("data-created-at")) return;
      // Stored turns come from the thread with no client-side clock behind
      // them: stamping them "just now" would be a made-up time.
      if (bubble.getAttribute("data-chat-stored") === "true") return;
      var role = bubble.querySelector(".chat-msg-role");
      if (!role) return;
      bubble.setAttribute("data-created-at", String(Date.now()));
      var time = document.createElement("time");
      time.className = "chat-msg-time";
      var iso = new Date().toISOString();
      time.setAttribute("datetime", iso);
      time.title = new Date().toLocaleString();
      time.textContent = "just now";
      role.appendChild(time);
    });
  }

  window.setInterval(function () {
    if (!messages) return;
    var stamps = messages.querySelectorAll(".chat-msg-time");
    Array.prototype.forEach.call(stamps, paintTime);
  }, 30000);

  // ── 3 · the streaming indicator lives inside the assistant bubble ──────
  function lastAssistantBubble() {
    if (!messages) return null;
    var bubbles = messages.querySelectorAll('.chat-msg[data-chat-msg-role="assistant"]');
    return bubbles.length ? bubbles[bubbles.length - 1] : null;
  }

  function showTyping() {
    var bubble = lastAssistantBubble();
    if (!bubble || bubble.querySelector(".chat-typing")) return;
    var typing = document.createElement("span");
    typing.className = "chat-typing";
    typing.setAttribute("aria-hidden", "true");
    typing.innerHTML =
      '<span class="chat-typing-dot"></span>' +
      '<span class="chat-typing-dot"></span>' +
      '<span class="chat-typing-dot"></span>';
    // Above the Copy/Retry row and directly under the bubble: the bubble's
    // content element is rewritten on every chunk, so the tail cannot live
    // inside it.
    var actions = bubble.querySelector(".ui-chat-msg-actions");
    bubble.insertBefore(typing, actions || null);
  }

  function hideTyping() {
    if (!messages) return;
    var typing = messages.querySelectorAll(".chat-typing");
    Array.prototype.forEach.call(typing, function (el) {
      el.remove();
    });
  }

  function syncStreamingState() {
    if (root.getAttribute("data-chat-streaming") === "true") showTyping();
    else hideTyping();
  }

  var messagesSyncRaf = 0;
  function scheduleMessagesSync() {
    if (messagesSyncRaf) return;
    messagesSyncRaf = window.requestAnimationFrame(function () {
      messagesSyncRaf = 0;
      stampBubbles();
      syncStreamingState();
    });
  }

  if (messages) {
    new MutationObserver(scheduleMessagesSync).observe(messages, { childList: true });
  }

  new MutationObserver(syncStreamingState).observe(root, {
    attributes: true,
    attributeFilter: ["data-chat-streaming"],
  });

  // ── 4 · rail chips: pressed state + a titled dot ───────────────────────
  var RAIL_STATE_TEXT = {
    ok: "reachable",
    auth: "needs a key",
    unreachable: "unreachable",
    error: "error",
    unknown: "checking reachability",
  };

  function syncTabs() {
    var tabs = root.querySelectorAll(".chat-tab");
    Array.prototype.forEach.call(tabs, function (tab) {
      var next = tab.classList.contains("is-active") ? "true" : "false";
      if (tab.getAttribute("aria-pressed") !== next) {
        tab.setAttribute("aria-pressed", next);
      }
    });
  }

  function syncRails() {
    var chips = root.querySelectorAll('[data-chat-role="rail-chip"]');
    if (!chips.length) return;
    var activeChip = null;
    Array.prototype.forEach.call(chips, function (chip) {
      if (chip.classList.contains("is-active")) activeChip = chip;
    });
    var provider = root.getAttribute("data-chat-model") || "";
    Array.prototype.forEach.call(chips, function (chip) {
      var on = activeChip
        ? chip === activeChip
        : Boolean(provider) && chip.getAttribute("data-rail") === provider;
      var pressed = on ? "true" : "false";
      if (chip.getAttribute("aria-pressed") !== pressed) {
        chip.setAttribute("aria-pressed", pressed);
      }
      var dot = chip.querySelector('[data-chat-role="rail-dot"]');
      var state = dot ? dot.getAttribute("data-state") : "unknown";
      var label = chip.querySelector(".chat-rail-label");
      var name = label ? label.textContent.trim() : chip.getAttribute("data-rail");
      var nextTitle = name + " — " + (RAIL_STATE_TEXT[state] || state);
      if (chip.title !== nextTitle) chip.title = nextTitle;
    });
  }

  var tabsRaf = 0;
  function scheduleTabsSync() {
    if (tabsRaf) return;
    tabsRaf = window.requestAnimationFrame(function () {
      tabsRaf = 0;
      syncTabs();
    });
  }

  var railsRaf = 0;
  function scheduleRailsSync() {
    if (railsRaf) return;
    railsRaf = window.requestAnimationFrame(function () {
      railsRaf = 0;
      syncRails();
    });
  }

  var tabBar = root.querySelector(".chat-tabs, .chat-tab-bar") || root.querySelector(".chat-header");
  if (tabBar) {
    new MutationObserver(scheduleTabsSync).observe(tabBar, {
      attributes: true,
      subtree: true,
      attributeFilter: ["class"],
    });
  }

  if (railbar) {
    new MutationObserver(scheduleRailsSync).observe(railbar, {
      attributes: true,
      subtree: true,
      attributeFilter: ["data-state", "class"],
    });
  }
  new MutationObserver(scheduleRailsSync).observe(root, {
    attributes: true,
    attributeFilter: ["data-chat-model"],
  });

  // The caption says "loading…" until /api/system/llm answers.  If it still
  // says that after the page has settled, the selection was never verified —
  // say so rather than inventing a rail.
  window.setTimeout(function () {
    var caption = root.querySelector('[data-chat-role="model-current"]');
    var text = caption ? caption.textContent.trim() : "";
    if (!text || text === "loading…") {
      if (railbar) {
        railbar.setAttribute("title", "Provider selection unverified — /api/system/llm did not answer");
        railbar.setAttribute("data-rail-unverified", "true");
      }
    }
    syncRails();
    stampBubbles();
    syncStreamingState();
  }, 2500);

  // ── 5 · ?q= deep-link pre-fill (e.g. "Ask chat about this node") ────────
  try {
    var qs = new URLSearchParams(window.location.search);
    var prefill = (qs.get("q") || "").trim();
    if (prefill && input) {
      input.value = prefill;
      input.dispatchEvent(new Event("input", { bubbles: true }));
      input.focus();
    }
  } catch (e) { /* ignore */ }

  // ── 6 · Hindsight 3-mode Inspector (Vault + Stats/Charts + Live Log + Graph) ─
  var memPanel = root.querySelector("#chat-memory-panel");
  var graphInstance = null;
  var selectedMergeIds = new Set();
  var liveLogEntries = [];
  var cachedMemories = [];

  var CAT_META = {
    preference: { label: "Preferences", color: "#10b981" },
    observation: { label: "Observations", color: "#38bdf8" },
    behavioral_pattern: { label: "Behavioral", color: "#a855f7" },
    sentimental: { label: "Sentimental", color: "#f472b6" },
    insight: { label: "Insights", color: "#f59e0b" },
    other: { label: "Other", color: "#94a3b8" },
  };

  function normCat(raw) {
    var k = String(raw || "").toLowerCase();
    if (k.indexOf("pref") !== -1) return "preference";
    if (k.indexOf("obs") !== -1) return "observation";
    if (k.indexOf("behav") !== -1 || k.indexOf("pattern") !== -1) return "behavioral_pattern";
    if (k.indexOf("sent") !== -1) return "sentimental";
    if (k.indexOf("insight") !== -1 || k.indexOf("synth") !== -1) return "insight";
    return "other";
  }

  function renderMemoryDashboard(items, totalCount, serverCatCounts, serverConfBuckets) {
    cachedMemories = Array.isArray(items) ? items : [];
    var total =
      typeof totalCount === "number" && isFinite(totalCount) && totalCount >= cachedMemories.length
        ? totalCount
        : cachedMemories.length;
    var pinned = 0;
    var confSum = 0;
    var confCount = 0;
    var catCounts = { preference: 0, observation: 0, behavioral_pattern: 0, sentimental: 0, insight: 0, other: 0 };
    var confBuckets = { high: 0, mid: 0, low: 0 };
    var dayCounts = {};
    var kwCounts = {};
    var stop = {
      the: 1, and: 1, for: 1, with: 1, that: 1, this: 1, from: 1, your: 1, have: 1,
      music: 1, song: 1, songs: 1, track: 1, tracks: 1, listen: 1, listening: 1,
      user: 1, likes: 1, prefers: 1, enjoys: 1, artist: 1, artists: 1, playlist: 1,
      often: 1, very: 1, more: 1, most: 1, when: 1, been: 1, about: 1, into: 1,
    };

    var today = new Date();
    var days = [];
    for (var d = 13; d >= 0; d--) {
      var dt = new Date(today.getTime() - d * 86400000);
      var key = dt.toISOString().slice(0, 10);
      days.push({ key: key, label: dt.toLocaleDateString(undefined, { month: "short", day: "numeric" }), count: 0 });
      dayCounts[key] = 0;
    }

    var latestTs = 0;
    cachedMemories.forEach(function (m) {
      if (m.pinned) pinned++;
      var c = normCat(m.memory_type || m.category);
      catCounts[c] = (catCounts[c] || 0) + 1;
      var conf = Number(m.confidence != null ? m.confidence : 0.78);
      if (isFinite(conf)) {
        confSum += conf;
        confCount++;
        if (conf >= 0.8) confBuckets.high++;
        else if (conf >= 0.5) confBuckets.mid++;
        else confBuckets.low++;
      }
      if (m.created_at) {
        var isoDay = String(m.created_at).slice(0, 10);
        if (dayCounts[isoDay] !== undefined) dayCounts[isoDay]++;
        var t = new Date(m.created_at).getTime();
        if (isFinite(t) && t > latestTs) latestTs = t;
      }
      var text = String(m.content || m.memory_text || m.text || "").toLowerCase();
      text.replace(/[^a-z0-9\s-]/g, " ").split(/\s+/).forEach(function (w) {
        if (w.length >= 4 && !stop[w]) kwCounts[w] = (kwCounts[w] || 0) + 1;
      });
    });

    // Prefer full-table server aggregates when available so totals match 100%.
    if (serverCatCounts && typeof serverCatCounts === "object" && Object.keys(serverCatCounts).length) {
      catCounts = { preference: 0, observation: 0, behavioral_pattern: 0, sentimental: 0, insight: 0, other: 0 };
      Object.keys(serverCatCounts).forEach(function (rawKey) {
        var nk = normCat(rawKey);
        catCounts[nk] = (catCounts[nk] || 0) + Number(serverCatCounts[rawKey] || 0);
      });
    }
    if (serverConfBuckets && typeof serverConfBuckets === "object" && Object.keys(serverConfBuckets).length) {
      confBuckets = {
        high: Number(serverConfBuckets.high || 0),
        mid: Number(serverConfBuckets.medium != null ? serverConfBuckets.medium : serverConfBuckets.mid || 0),
        low: Number(serverConfBuckets.low || 0),
      };
    }

    var setKpi = function (k, val) {
      var el = document.querySelector('#chat-memory-kpis [data-kpi="' + k + '"]');
      if (el) el.textContent = String(val);
    };
    var setKpiSub = function (k, val) {
      var el = document.querySelector('#chat-memory-kpis [data-kpi-sub="' + k + '"]');
      if (el) el.textContent = String(val);
    };

    setKpi("total", total);
    setKpiSub("total", latestTs ? "last " + new Date(latestTs).toLocaleDateString() : "ready");
    setKpi("pinned", pinned);
    setKpi("confidence", confCount ? Math.round((confSum / confCount) * 100) + "%" : "—");
    setKpiSub("confidence", confBuckets.high + " high-signal");
    setKpi("insights", catCounts.insight + catCounts.behavioral_pattern);

    // 1. Category breakdown bar + clickable legend
    var catBar = document.getElementById("chat-mem-cat-bar");
    var catLegend = document.getElementById("chat-mem-cat-legend");
    var filterSel = document.getElementById("chat-memory-filter");
    if (catBar && catLegend) {
      catBar.innerHTML = "";
      catLegend.innerHTML = "";
      ["preference", "observation", "behavioral_pattern", "sentimental", "insight", "other"].forEach(function (key) {
        var cnt = catCounts[key] || 0;
        if (!cnt) return;
        var pct = total ? (cnt / total) * 100 : 0;
        var seg = document.createElement("button");
        seg.type = "button";
        seg.className = "mem-cat-seg";
        seg.style.width = Math.max(4, pct).toFixed(1) + "%";
        seg.style.background = CAT_META[key].color;
        seg.title = CAT_META[key].label + ": " + cnt + " (" + Math.round(pct) + "%)";
        seg.addEventListener("click", function () {
          if (filterSel && key !== "other") {
            filterSel.value = filterSel.value === key ? "" : key;
            filterSel.dispatchEvent(new Event("change", { bubbles: true }));
          }
        });
        catBar.appendChild(seg);

        var leg = document.createElement("button");
        leg.type = "button";
        leg.className = "mem-cat-leg-btn";
        leg.innerHTML = '<i style="background:' + CAT_META[key].color + '"></i>' + CAT_META[key].label + " <strong>" + cnt + "</strong>";
        leg.addEventListener("click", function () {
          if (filterSel && key !== "other") {
            filterSel.value = filterSel.value === key ? "" : key;
            filterSel.dispatchEvent(new Event("change", { bubbles: true }));
          }
        });
        catLegend.appendChild(leg);
      });
    }

    // 2. 14-day activity sparkline
    var spark = document.getElementById("chat-mem-sparkline");
    var trendMeta = document.getElementById("chat-mem-trend-meta");
    if (spark) {
      spark.innerHTML = "";
      var maxDay = 1;
      var sum14 = 0;
      days.forEach(function (dObj) {
        dObj.count = dayCounts[dObj.key] || 0;
        sum14 += dObj.count;
        if (dObj.count > maxDay) maxDay = dObj.count;
      });
      if (trendMeta) trendMeta.textContent = sum14 + " added";
      days.forEach(function (dObj) {
        var col = document.createElement("div");
        col.className = "mem-spark-col";
        var h = dObj.count ? Math.max(14, Math.round((dObj.count / maxDay) * 100)) : 6;
        col.innerHTML = '<span class="mem-spark-bar' + (dObj.count ? " is-nonzero" : "") + '" style="height:' + h + '%"></span>';
        col.title = dObj.label + ": " + dObj.count + " memor" + (dObj.count === 1 ? "y" : "ies");
        spark.appendChild(col);
      });
    }

    // 3. Confidence distribution gauges
    var confEl = document.getElementById("chat-mem-conf-bars");
    if (confEl) {
      var rows = [
        { label: "High (80%+)", cnt: confBuckets.high, color: "#10b981" },
        { label: "Medium (50–79%)", cnt: confBuckets.mid, color: "#38bdf8" },
        { label: "Low (<50%)", cnt: confBuckets.low, color: "#f59e0b" },
      ];
      confEl.innerHTML = rows.map(function (r) {
        var pct = total ? Math.round((r.cnt / total) * 100) : 0;
        return (
          '<div class="mem-conf-row">' +
            '<span class="mem-conf-lbl">' + r.label + "</span>" +
            '<div class="mem-conf-track"><div class="mem-conf-fill" style="width:' + pct + "%;background:" + r.color + '"></div></div>' +
            '<span class="mem-conf-val">' + r.cnt + "</span>" +
          "</div>"
        );
      }).join("");
    }

    // 4. Top Topics / Entities cloud
    var topicsRow = document.getElementById("chat-mem-topics");
    var topicsChips = document.getElementById("chat-mem-topics-chips");
    var searchBox = document.getElementById("chat-memory-search");
    if (topicsRow && topicsChips) {
      var topKws = Object.keys(kwCounts)
        .filter(function (k) { return kwCounts[k] >= 2; })
        .sort(function (a, b) { return kwCounts[b] - kwCounts[a]; })
        .slice(0, 12);
      if (topKws.length) {
        topicsRow.hidden = false;
        topicsChips.innerHTML = "";
        topKws.forEach(function (kw) {
          var btn = document.createElement("button");
          btn.type = "button";
          btn.className = "mem-topic-chip";
          btn.textContent = "#" + kw + " (" + kwCounts[kw] + ")";
          btn.addEventListener("click", function () {
            if (searchBox) {
              searchBox.value = searchBox.value.trim().toLowerCase() === kw ? "" : kw;
              searchBox.dispatchEvent(new Event("input", { bubbles: true }));
            }
          });
          topicsChips.appendChild(btn);
        });
      } else {
        topicsRow.hidden = true;
      }
    }
  }

  function loadMemoryDashboardStats() {
    fetch("/api/memory?limit=200&include_stats=1", {
      credentials: "same-origin",
      headers: { Accept: "application/json" }
    })
      .then(function (r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      })
      .then(function (payload) {
        if (!payload) return;
        renderMemoryDashboard(
          payload.items || payload.memories || [],
          payload.total,
          payload.category_counts,
          payload.confidence_buckets
        );
      })
      .catch(function (err) {
        var totalEl = document.getElementById("chat-mem-total");
        if (totalEl && /loading/i.test(totalEl.textContent || "")) {
          totalEl.textContent = "—";
        }
        var pill = document.getElementById("chat-hindsight-engine-pill");
        if (pill && /checking/i.test(pill.textContent || "")) {
          pill.textContent = err && /401/.test(String(err)) ? "Memory: sign in required" : "Memory: unavailable";
          pill.setAttribute("data-state", "warn");
        }
      });

    fetch("/api/hindsight/status", {
      credentials: "same-origin",
      headers: { Accept: "application/json" }
    })
      .then(function (r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      })
      .then(function (st) {
        var pill = document.getElementById("chat-hindsight-engine-pill");
        if (!pill || !st) return;
        var ok = Boolean(st.reachable || st.healthy || st.available || st.status === "ok");
        pill.textContent = ok ? "Hindsight: online" : "Hindsight: local store";
        pill.setAttribute("data-state", ok ? "ok" : "warn");
      })
      .catch(function (err) {
        var pill = document.getElementById("chat-hindsight-engine-pill");
        if (!pill) return;
        pill.textContent = err && /401/.test(String(err)) ? "Hindsight: sign in required" : "Hindsight: local store";
        pill.setAttribute("data-state", "warn");
      });
  }

  function applyMemorySort() {
    var sortEl = document.getElementById("chat-memory-sort");
    var list = memPanel && memPanel.querySelector('[data-chat-role="memory-list"]');
    if (!sortEl || !list) return;
    var mode = sortEl.value || "newest";
    var items = Array.prototype.slice.call(list.children);
    if (items.length < 2) return;
    var byId = {};
    cachedMemories.forEach(function (m) { if (m.id != null) byId[String(m.id)] = m; });
    items.sort(function (a, b) {
      var ma = byId[a.getAttribute("data-memory-id") || ""] || {};
      var mb = byId[b.getAttribute("data-memory-id") || ""] || {};
      if (mode === "pinned") {
        var pa = ma.pinned ? 1 : 0;
        var pb = mb.pinned ? 1 : 0;
        if (pa !== pb) return pb - pa;
      }
      if (mode === "confidence") {
        return Number(mb.confidence || 0) - Number(ma.confidence || 0);
      }
      var ta = ma.created_at ? new Date(ma.created_at).getTime() : 0;
      var tb = mb.created_at ? new Date(mb.created_at).getTime() : 0;
      return tb - ta;
    });
    items.forEach(function (el) { list.appendChild(el); });
  }

  function switchToChatWithPrompt(promptText) {
    var chatTab = root.querySelector('[data-chat-role="tab-chat"]');
    if (chatTab) chatTab.click();
    if (input) {
      input.value = promptText;
      input.dispatchEvent(new Event("input", { bubbles: true }));
      input.focus();
    }
  }

  function updateMergeBtn() {
    var btn = document.getElementById("chat-memory-merge-btn");
    if (!btn) return;
    btn.textContent = "Merge selected (" + selectedMergeIds.size + ")";
    btn.hidden = selectedMergeIds.size < 2;
  }

  function renderLiveLog() {
    var ul = document.getElementById("chat-hindsight-log-list");
    var badge = document.getElementById("hindsight-log-count");
    if (badge) badge.textContent = String(liveLogEntries.length);
    if (!ul) return;
    if (!liveLogEntries.length) {
      ul.innerHTML = '<li class="chat-log-empty">Send a chat message to see which Hindsight memories fire in real time.</li>';
      return;
    }
    ul.innerHTML = "";
    liveLogEntries.slice(0, 30).forEach(function (entry) {
      var li = document.createElement("li");
      li.className = "chat-log-item";
      li.innerHTML =
        '<div class="chat-log-meta"><span class="ui-badge">' +
        (entry.category || "memory") +
        '</span><span>' +
        (entry.confidence != null ? Math.round(Number(entry.confidence) * 100) + "% rel" : "") +
        "</span><span>" +
        entry.time +
        '</span></div><p class="chat-log-text"></p>';
      li.querySelector(".chat-log-text").textContent = entry.text;
      ul.appendChild(li);
    });
  }

  function enhanceMemoryRows() {
    if (!memPanel) return;
    var rows = memPanel.querySelectorAll(".chat-memory-list > li");
    Array.prototype.forEach.call(rows, function (li) {
      if (li.getAttribute("data-crud-enhanced") === "1") return;
      var delBtn = li.querySelector("[data-memory-delete], button");
      var memId = li.getAttribute("data-memory-id") || (delBtn && delBtn.getAttribute("data-memory-id"));
      if (!memId) return;
      li.setAttribute("data-crud-enhanced", "1");

      var bar = document.createElement("div");
      bar.className = "chat-mem-crud-bar";

      var chk = document.createElement("input");
      chk.type = "checkbox";
      chk.className = "chat-mem-merge-chk";
      chk.setAttribute("aria-label", "Select memory " + memId + " to merge");
      chk.title = "Select to merge";
      chk.checked = selectedMergeIds.has(Number(memId));
      chk.addEventListener("change", function () {
        if (chk.checked) selectedMergeIds.add(Number(memId));
        else selectedMergeIds.delete(Number(memId));
        updateMergeBtn();
      });

      bar.appendChild(chk);
      li.insertBefore(bar, li.firstChild);

      // Add quick "Ask chat" button to each memory row
      var textNode = li.querySelector(".chat-memory-text, p, span");
      var memText = (textNode && textNode.textContent || "").trim();
      if (memText) {
        var askBtn = document.createElement("button");
        askBtn.type = "button";
        askBtn.className = "ui-btn ui-btn-ghost chat-mem-action-btn chat-mem-ask-btn";
        askBtn.textContent = "Ask";
        askBtn.title = "Ask chat about this memory";
        askBtn.addEventListener("click", function () {
          switchToChatWithPrompt('Tell me more about this memory and how it connects to my taste: "' + memText.slice(0, 140) + '"');
        });
        li.appendChild(askBtn);
      }
    });
  }

  if (memPanel) {
    var memHeaderBar = memPanel.querySelector("[data-mem-header-bar]");
    var memHeaderToggle = memPanel.querySelector("[data-mem-header-toggle]");
    var memHeaderToggleLabel = memPanel.querySelector("[data-mem-header-toggle-label]");
    var memActiveLabel = document.getElementById("chat-memory-active-label");

    function setMemHeaderMinimized(minimized) {
      if (!memHeaderBar) return;
      memHeaderBar.classList.toggle("is-minimized", !!minimized);
      if (memHeaderToggle) {
        memHeaderToggle.setAttribute("aria-expanded", minimized ? "false" : "true");
        memHeaderToggle.setAttribute(
          "aria-label",
          minimized ? "Show Memory tabs" : "Minimize Memory tabs"
        );
      }
      if (memHeaderToggleLabel) {
        memHeaderToggleLabel.textContent = minimized ? "\u25BE Show tabs" : "\u25B4 Hide tabs";
      }
      try {
        window.sessionStorage.setItem("spotrecap_mem_header_min", minimized ? "1" : "0");
      } catch (_) {
        /* ignore */
      }
    }

    if (memHeaderToggle && memHeaderBar) {
      try {
        if (window.sessionStorage.getItem("spotrecap_mem_header_min") === "1") {
          setMemHeaderMinimized(true);
        }
      } catch (_) {
        /* ignore */
      }
    }

    document.addEventListener("click", function (ev) {
      var toggleHit =
        ev.target && ev.target.closest ? ev.target.closest("[data-mem-header-toggle]") : null;
      if (toggleHit && memHeaderBar) {
        ev.preventDefault();
        setMemHeaderMinimized(!memHeaderBar.classList.contains("is-minimized"));
        return;
      }
      var threadToggle =
        ev.target && ev.target.closest ? ev.target.closest("#chat-threads-toggle") : null;
      if (threadToggle) {
        var drawer = document.getElementById("chat-threads-drawer");
        if (drawer && !threadToggle.dataset.v7DrawerHandled) {
          var opening = drawer.hidden;
          drawer.hidden = !opening;
          threadToggle.setAttribute("aria-expanded", opening ? "true" : "false");
        }
      }
    });

    var subtabs = memPanel.querySelectorAll("[data-hindsight-tab]");
    var panes = memPanel.querySelectorAll("[data-hindsight-pane]");
    Array.prototype.forEach.call(subtabs, function (btn) {
      btn.addEventListener("click", function () {
        var target = btn.getAttribute("data-hindsight-tab");
        if (memActiveLabel) {
          memActiveLabel.textContent = (btn.textContent || "").replace(/\s+\d+$/, "").trim() || "Memory";
        }
        Array.prototype.forEach.call(subtabs, function (b) {
          var active = b === btn;
          b.classList.toggle("is-active", active);
          b.setAttribute("aria-selected", active ? "true" : "false");
        });
        Array.prototype.forEach.call(panes, function (p) {
          var isTarget = p.getAttribute("data-hindsight-pane") === target;
          p.hidden = !isTarget;
          if (isTarget) p.scrollTop = 0;
        });
        if (target === "graph" && window.HindsightFluidGraph) {
          var mountEl = document.getElementById("chat-hindsight-graph-mount");
          if (mountEl && !graphInstance) {
            graphInstance = window.HindsightFluidGraph.mount(mountEl, {
              onAskNode: function (promptText) {
                switchToChatWithPrompt(promptText);
              },
            });
          } else if (graphInstance) {
            graphInstance.reload();
          }
        }
        if (target === "settings") loadMemoryExamples();
      });
    });

    // Raw examples for the Memory/Hindsight settings pane.
    function loadMemoryExamples() {
      var list = document.querySelector('[data-chat-role="memory-examples"]');
      if (!list) return;
      list.innerHTML = "<li>Loading raw memory examples…</li>";
      fetch("/api/memory?limit=3&offset=0", {
        headers: { Accept: "application/json" },
        cache: "no-store",
      })
        .then(function (r) {
          return r.ok ? r.json() : null;
        })
        .then(function (body) {
          var items = Array.isArray(body)
            ? body
            : (body && (body.items || body.memories || [])) || [];
          if (!items.length) {
            list.innerHTML =
              "<li>No saved memories yet — chat a little and examples will appear here.</li>";
            return;
          }
          list.innerHTML = items
            .slice(0, 3)
            .map(function (m) {
              var text = String(
                (m && (m.content || m.memory_text || m.text)) || ""
              ).trim();
              var type = String((m && (m.memory_type || m.category)) || "memory");
              return (
                "<li><b>" +
                type.replace(/[^a-z0-9_]/gi, "") +
                "</b> · " +
                text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").slice(0, 140) +
                "</li>"
              );
            })
            .join("");
        })
        .catch(function () {
          list.innerHTML =
            "<li>Raw memory examples are unavailable right now — open the Memory Vault tab or /memory.</li>";
        });
    }

    // Add memory form
    var addForm = document.getElementById("chat-memory-add-form");
    if (addForm) {
      addForm.addEventListener("submit", function (ev) {
        ev.preventDefault();
        var txtEl = document.getElementById("chat-memory-add-input");
        var typeEl = document.getElementById("chat-memory-add-type");
        var content = (txtEl && txtEl.value || "").trim();
        if (!content) return;
        fetch("/api/memory", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            content: content,
            category: (typeEl && typeEl.value) || "preference",
            session_id: (root && root.getAttribute("data-chat-thread-id")) || "manual",
          }),
        })
          .then(function (r) { return r.ok ? r.json() : null; })
          .then(function (created) {
            if (!created) return;
            if (txtEl) txtEl.value = "";
            var refBtn = document.getElementById("chat-memory-refresh");
            if (refBtn) refBtn.click();
            if (graphInstance) graphInstance.reload();
          });
      });
    }

    // Merge selected memories
    var mergeBtn = document.getElementById("chat-memory-merge-btn");
    if (mergeBtn) {
      mergeBtn.addEventListener("click", function () {
        var ids = Array.from(selectedMergeIds);
        if (ids.length < 2) return;
        fetch("/api/memory/merge", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ memory_ids: ids }),
        })
          .then(function (r) { return r.ok ? r.json() : null; })
          .then(function (merged) {
            if (!merged) return;
            selectedMergeIds.clear();
            updateMergeBtn();
            var refBtn = document.getElementById("chat-memory-refresh");
            if (refBtn) refBtn.click();
            if (graphInstance) graphInstance.reload();
          });
      });
    }

    var memList = memPanel.querySelector('[data-chat-role="memory-list"]');
    if (memList) {
      new MutationObserver(enhanceMemoryRows).observe(memList, { childList: true });
    }

    // Load dashboard stats whenever Memory tab opens or Refresh is clicked,
    // and preserve the Chat transcript scroll position across Chat <-> Memory switches.
    var savedChatScrollTop = null;
    var memTabBtn = root.querySelector('[data-chat-role="tab-memory"]');
    var chatTabBtn = root.querySelector('[data-chat-role="tab-chat"]');
    if (memTabBtn) {
      memTabBtn.addEventListener("click", function () {
        if (messages) savedChatScrollTop = messages.scrollTop;
        loadMemoryDashboardStats();
      });
    }
    if (chatTabBtn) {
      chatTabBtn.addEventListener("click", function () {
        if (messages && savedChatScrollTop !== null) {
          var targetY = savedChatScrollTop;
          window.requestAnimationFrame(function () {
            messages.scrollTop = targetY;
          });
        }
      });
    }
    var refreshBtn = document.getElementById("chat-memory-refresh");
    if (refreshBtn) {
      refreshBtn.addEventListener("click", function () {
        window.setTimeout(loadMemoryDashboardStats, 250);
      });
    }
    var sortSel = document.getElementById("chat-memory-sort");
    if (sortSel) {
      sortSel.addEventListener("change", applyMemorySort);
    }
    function runReflectSynthesis(btn, statusEl) {
      if (!btn) return;
      btn.disabled = true;
      var prev = btn.textContent;
      btn.textContent = "Reflecting…";
      if (statusEl) statusEl.textContent = "Consolidating memories into Hindsight insights…";
      fetch("/api/hindsight/synthesize", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({ force: true }),
      })
        .then(function (r) { return r.json().catch(function () { return {}; }); })
        .then(function (res) {
          var created = Number((res && res.insights_created) || 0);
          btn.textContent = created > 0 ? "✓ " + created + " insights" : "✓ Up to date";
          if (statusEl) {
            statusEl.textContent =
              created > 0
                ? "Consolidated " + created + " new Hindsight insights."
                : "Consolidation complete — memories are up to date.";
          }
          loadMemoryDashboardStats();
          if (refreshBtn) refreshBtn.click();
          if (graphInstance) graphInstance.reload();
          window.setTimeout(function () {
            btn.textContent = prev;
            btn.disabled = false;
          }, 2400);
        })
        .catch(function () {
          if (statusEl) statusEl.textContent = "Consolidation failed — try again shortly.";
          btn.textContent = prev;
          btn.disabled = false;
        });
    }
    var synthBtn = document.getElementById("chat-memory-synthesize-btn");
    if (synthBtn) {
      synthBtn.addEventListener("click", function () {
        runReflectSynthesis(synthBtn, null);
      });
    }
    var reflectNowBtn = memPanel.querySelector('[data-chat-role="memory-reflect-now"]');
    var memSettingsStatus = memPanel.querySelector('[data-chat-role="memory-settings-status"]');
    if (reflectNowBtn) {
      reflectNowBtn.addEventListener("click", function () {
        runReflectSynthesis(reflectNowBtn, memSettingsStatus);
      });
    }
    var resetSettingsBtn = memPanel.querySelector('[data-chat-role="memory-settings-reset"]');
    if (resetSettingsBtn) {
      resetSettingsBtn.addEventListener("click", function () {
        if (!window.confirm("Reset all Memory & Hindsight settings back to defaults?")) return;
        resetSettingsBtn.disabled = true;
        fetch("/api/chat/settings", { method: "DELETE", credentials: "same-origin" })
          .then(function (r) { return r.ok ? r.json() : null; })
          .then(function (defaults) {
            if (defaults && typeof defaults === "object") {
              Array.prototype.forEach.call(
                memPanel.querySelectorAll("[data-memory-setting]"),
                function (el) {
                  var key = el.getAttribute("data-memory-setting");
                  if (!key || !(key in defaults)) return;
                  if (el.type === "checkbox") el.checked = Boolean(defaults[key]);
                  else el.value = String(defaults[key]);
                }
              );
            }
            if (memSettingsStatus) memSettingsStatus.textContent = "Reset to defaults.";
          })
          .catch(function () {
            if (memSettingsStatus) memSettingsStatus.textContent = "Could not reset settings.";
          })
          .finally(function () {
            resetSettingsBtn.disabled = false;
          });
      });
    }
  }

  // Telemetry strip shortcut -> opens Hindsight Live Log
  var hindsightPill = document.getElementById("chat-hindsight-pill");
  if (hindsightPill) {
    hindsightPill.addEventListener("click", function () {
      var memTab = root.querySelector('[data-chat-role="tab-memory"]');
      if (memTab) memTab.click();
      var logTab = root.querySelector('[data-hindsight-tab="log"]');
      if (logTab) logTab.click();
    });
  }

  // Real-time Hindsight Live Log listener from chat.js SSE memory_used events
  window.addEventListener("spotify:memory-recalled", function (ev) {
    var detail = (ev && ev.detail) || {};
    var rows = Array.isArray(detail.memories) ? detail.memories : [];
    var srcLabel = detail.source || "hindsight";
    var nowStr = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    var added = false;
    rows.forEach(function (m) {
      var txt = String((m && (m.text || m.content || m.memory_text)) || "").trim();
      if (!txt) return;
      if (!liveLogEntries.some(function (e) { return e.text === txt; })) {
        liveLogEntries.unshift({
          text: txt,
          category: (m && (m.category || m.memory_type || m.type)) || srcLabel,
          confidence: m && m.confidence != null ? m.confidence : 0.85,
          time: nowStr,
        });
        added = true;
      }
    });
    if (added) renderLiveLog();
  });

  // Track turns for context usage pill & Hindsight memory citations
  var lastCtxText = "";
  function updateContextPill() {
    var ctxPill = document.getElementById("chat-ctx-pill");
    if (!ctxPill || !messages) return;
    var msgNodes = messages.querySelectorAll(".chat-msg");
    var turns = Math.floor(msgNodes.length / 2);
    var estChars = 0;
    Array.prototype.forEach.call(msgNodes, function (el) {
      estChars += (el.textContent || "").length;
    });
    var pct = msgNodes.length ? Math.min(100, Math.round((estChars / 24000) * 100)) : 0;
    var nextText = "Context: " + pct + "% (" + turns + "t)" + (turns > 8 ? " · Auto-compact" : "");
    if (nextText !== lastCtxText) {
      lastCtxText = nextText;
      ctxPill.textContent = nextText;
    }
    // Capture any memory pills rendered in assistant bubbles into Live Log
    var pills = messages.querySelectorAll(
      '[data-memory-used-item], .memory-pill-item, [data-chat-role="memory-used-chip"], .memory-popover-item'
    );
    if (pills.length && pills.length !== liveLogEntries.length) {
      Array.prototype.forEach.call(pills, function (p) {
        var txt = (p.textContent || "").trim();
        if (txt && !liveLogEntries.some(function (e) { return e.text === txt; })) {
          liveLogEntries.unshift({
            text: txt,
            category: p.getAttribute("data-category") || "memory",
            confidence: p.getAttribute("data-confidence") || 0.85,
            time: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
          });
        }
      });
      renderLiveLog();
    }
  }

  var ctxPillTimer = 0;
  function scheduleContextPill() {
    if (ctxPillTimer) return;
    ctxPillTimer = window.setTimeout(function () {
      ctxPillTimer = 0;
      updateContextPill();
    }, 250);
  }

  if (messages) {
    new MutationObserver(scheduleContextPill).observe(messages, {
      childList: true,
      subtree: true,
    });
    updateContextPill();
  }
})();
/* 2026-12-15 AI Lab: live Memory / Learning / Prediction / Pipeline dashboard */
(function () {
  "use strict";
  var root = document.querySelector(".chat-layout[data-chat-surface=\"page\"]");
  if (!root) return;
  var lab = document.getElementById("chat-ai-lab");
  var grid = document.getElementById("chat-ai-lab-grid");
  var refreshBtn = document.getElementById("chat-ai-lab-refresh");
  var input = root.querySelector("#chat-input");
  if (!lab || !grid) return;
  function esc(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/\"/g, "&quot;");
  }
  function fillInput(text) {
    if (!input) return;
    input.value = text;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.focus();
  }
  function topPairs(value) {
    if (!value) return [];
    if (Array.isArray(value)) {
      return value.map(function (item) {
        if (typeof item === "string") return item;
        if (item && typeof item === "object") {
          var k = item.name || item.label || item.genre || item.mood || Object.keys(item)[0];
          var v = item.score != null ? item.score : item.value != null ? item.value : "";
          return String(k || "") + (v !== "" ? ": " + v : "");
        }
        return String(item);
      }).filter(Boolean).slice(0, 5);
    }
    if (typeof value === "object") {
      return Object.keys(value).sort(function (a, b) { return Number(value[b] || 0) - Number(value[a] || 0); })
        .slice(0, 5).map(function (k) {
          var v = value[k];
          return String(k) + (typeof v === "number" ? ": " + v.toFixed(2) : v != null ? ": " + v : "");
        });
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
    };
    return Object.keys(value)
      .filter(function (key) {
        if (ignored[key] || key.indexOf("avg_") === 0) return false;
        var num = Number(value[key]);
        return isFinite(num) && num > 0;
      })
      .sort(function (a, b) { return Number(value[b] || 0) - Number(value[a] || 0); })
      .slice(0, 3);
  }
  function render(data) {
    var mem = data.mem || {};
    var memories = Array.isArray(mem.memories) ? mem.memories : Array.isArray(mem.items) ? mem.items : [];
    var total = Number(mem.total != null ? mem.total : memories.length) || memories.length;
    var retiredCount = Number(mem.retired || 0) || memories.filter(function (m) { return m && m.retired; }).length;
    var active = Math.max(0, total - retiredCount);
    var counts = {};
    memories.forEach(function (m) {
      var t = String((m && (m.memory_type || m.category)) || "observation").toLowerCase();
      counts[t] = (counts[t] || 0) + 1;
    });
    var typeHtml = Object.keys(counts).sort(function (a, b) { return counts[b] - counts[a]; }).slice(0, 6)
      .map(function (k) { return "<span class=\"chat-ai-type chat-ai-type--" + esc(k) + "\">" + esc(k.replace(/_/g, " ")) + " · " + counts[k] + "</span>"; }).join("");
    var recent = memories.slice(0, 3).map(function (m) {
      var text = String((m && (m.content || m.memory_text || m.text)) || "").trim();
      return text ? "<li>" + esc(text.slice(0, 150)) + "</li>" : "";
    }).join("");
    var taste = (data.taste && data.taste.profile) || null;
    var narrative = taste && taste.narrative ? String(taste.narrative) : "";
    var confidence = taste && taste.confidence != null ? Number(taste.confidence).toFixed(2) : "—";
    var samplePlays = taste && taste.sample_plays != null ? String(taste.sample_plays) : "—";
    var genres = topPairs(taste && taste.genre_affinity).join(" · ") || "building with every play";
    var moods = topMoods(taste && taste.mood_mix).join(" · ") || "not enough mood data yet";
    var suggestions = (data.sugg && Array.isArray(data.sugg.suggestions)) ? data.sugg.suggestions : [];
    var chips = suggestions.map(function (s) {
      var q = String((s && s.query) || ""); var label = String((s && s.label) || q);
      if (!q) return "";
      return "<button type=\"button\" class=\"ui-btn ui-btn-secondary chat-ai-chip\" data-ai-ask=\"" + esc(q) + "\" title=\"" + esc(s.why || "") + "\">" + esc(label.slice(0, 48)) + "</button>";
    }).join("");
    if (!chips) {
      chips = ["Predict what I want to listen to next from my taste profile and memories", "What patterns connect my recent plays, saved songs and moods?", "Which artists should I rediscover from my listening history?"].map(function (q) {
        return "<button type=\"button\" class=\"ui-btn ui-btn-secondary chat-ai-chip\" data-ai-ask=\"" + esc(q) + "\">" + esc(q.slice(0, 48)) + "</button>";
      }).join("");
    }
    grid.innerHTML =
      "<section class=\"chat-ai-card chat-ai-card--memory\"><h4>Memory</h4>" +
      "<div class=\"chat-ai-kpis\"><div class=\"chat-ai-kpi\"><strong>" + esc(total) + "</strong><span>total memories</span></div>" +
      "<div class=\"chat-ai-kpi\"><strong>" + esc(active) + "</strong><span>active in recall</span></div>" +
      "<div class=\"chat-ai-kpi\"><strong>" + esc(retiredCount) + "</strong><span>retired / pruned</span></div></div>" +
      "<div class=\"chat-ai-types\">" + (typeHtml || "<span class=\"chat-ai-type\">No typed memories yet</span>") + "</div>" +
      "<ul class=\"chat-ai-memory-list\">" + (recent || "<li>Chat, save songs and play music to start building memory.</li>") + "</ul>" +
      "<div class=\"chat-ai-actions\"><a class=\"ui-btn ui-btn-secondary\" href=\"/memory?view=insights\">Open Memory Vault</a>" +
      "<button type=\"button\" class=\"ui-btn ui-btn-ghost chat-ai-chip\" data-ai-ask=\"Teach me what you remember about my taste and how I can improve my memory.\">Explain my memory engine</button></div></section>" +
      "<section class=\"chat-ai-card chat-ai-card--learning\"><h4>Learning &amp; Prediction</h4>" +
      "<div class=\"chat-ai-kpis\"><div class=\"chat-ai-kpi\"><strong>" + esc(confidence) + "</strong><span>taste confidence</span></div>" +
      "<div class=\"chat-ai-kpi\"><strong>" + esc(samplePlays) + "</strong><span>plays in profile</span></div>" +
      "<div class=\"chat-ai-kpi\"><strong>" + esc(taste && taste.version != null ? taste.version : "—") + "</strong><span>profile version</span></div></div>" +
      "<p class=\"chat-ai-narrative" + (narrative ? "" : " chat-ai-narrative--muted") + "\">" + esc(narrative ? narrative.slice(0, 360) : "No taste narrative yet — play, save and chat so the learner can build one.") + "</p>" +
      "<p class=\"chat-ai-narrative chat-ai-narrative--muted\"><b>Top genres:</b> " + esc(genres) + "<br><b>Mood mix:</b> " + esc(moods) + "</p>" +
      "<div class=\"chat-ai-actions\">" + chips + "</div></section>" +
      "<section class=\"chat-ai-card chat-ai-card--pipeline\"><h4>How your AI connects everything</h4>" +
      "<ol class=\"chat-ai-steps\"><li class=\"chat-ai-step\"><b>1 · Usage signals</b><span>Spotify plays, saved tracks, playlists, live playback and chat messages feed the app.</span></li>" +
      "<li class=\"chat-ai-step\"><b>2 · Audio &amp; habits</b><span>Audio features, vibe vectors, listening stats and taste profile learn what you enjoy and when.</span></li>" +
      "<li class=\"chat-ai-step\"><b>3 · Memory &amp; Hindsight</b><span>Facts, patterns, moods and long-term synthesis become durable Postgres + Hindsight memories recalled automatically.</span></li>" +
      "<li class=\"chat-ai-step\"><b>4 · LLM prediction &amp; action</b><span>Your assistant combines memory, data and reasoning to predict, recommend, explain, play or create playlists.</span></li></ol>" +
      "<div class=\"chat-ai-actions\"><button type=\"button\" class=\"ui-btn ui-btn-ghost chat-ai-chip\" data-ai-ask=\"Show me how my recent listening, saved songs, memories and taste profile connect, and predict what I will enjoy next.\">Connect my data &amp; predict</button>" +
      "<button type=\"button\" class=\"ui-btn ui-btn-ghost chat-ai-chip\" data-ai-ask=\"Analyze my listening trends and suggest new music based on my long-term memory.\">Find my next discovery</button></div></section>";
  }
  function load() {
    grid.innerHTML = "<p class=\"chat-ai-lab-empty\">Loading your memory, learning and prediction graph…</p>";
    var sid = root.getAttribute("data-chat-thread-id") || "";
    Promise.all([
      fetch("/api/memory?limit=200&offset=0", { headers: { Accept: "application/json" }, cache: "no-store" }).then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; }),
      fetch("/api/taste/profile", { headers: { Accept: "application/json" }, cache: "no-store" }).then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; }),
      fetch("/api/chat/suggestions?surface=context&limit=4&session_id=" + encodeURIComponent(sid), { headers: { Accept: "application/json" }, cache: "no-store" }).then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; })
    ]).then(function (results) {
      render({ mem: results[0], taste: results[1], sugg: results[2] });
    }).catch(function () {
      grid.innerHTML = "<p class=\"chat-ai-lab-empty\">AI Lab data is unavailable right now. Try Refresh.</p>";
    });
  }
  lab.addEventListener("click", function (event) {
    var btn = event.target.closest ? event.target.closest("[data-ai-ask]") : null;
    if (btn) {
      event.preventDefault();
      fillInput(btn.getAttribute("data-ai-ask") || "");
      return;
    }
    if (event.target.closest && event.target.closest("#chat-ai-lab-refresh")) load();
  });
  var tabBtn = root.querySelector("[data-hindsight-tab=\"insights\"]");
  if (tabBtn) tabBtn.addEventListener("click", load);
  if (refreshBtn) refreshBtn.addEventListener("click", load);
  window.__loadChatAiLab = load;
})();
