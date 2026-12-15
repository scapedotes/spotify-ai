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
  if (messages && input) {
    messages.addEventListener(
      "click",
      function (event) {
        var chip = event.target.closest(".suggestion-chip");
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

  if (messages) {
    new MutationObserver(function () {
      stampBubbles();
      syncStreamingState();
    }).observe(messages, { childList: true, subtree: true });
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
      tab.setAttribute(
        "aria-pressed",
        tab.classList.contains("is-active") ? "true" : "false"
      );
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
      chip.setAttribute("aria-pressed", on ? "true" : "false");
      var dot = chip.querySelector('[data-chat-role="rail-dot"]');
      var state = dot ? dot.getAttribute("data-state") : "unknown";
      var label = chip.querySelector(".chat-rail-label");
      var name = label ? label.textContent.trim() : chip.getAttribute("data-rail");
      chip.title = name + " — " + (RAIL_STATE_TEXT[state] || state);
    });
  }

  new MutationObserver(syncTabs).observe(root, {
    attributes: true,
    subtree: true,
    attributeFilter: ["class"],
    childList: false,
  });

  new MutationObserver(syncRails).observe(root, {
    attributes: true,
    subtree: true,
    attributeFilter: ["data-state", "class", "data-chat-model"],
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

  // ── 6 · Hindsight 3-mode Inspector (Vault CRUD + Live Log + 60fps Graph) ─
  var memPanel = root.querySelector("#chat-memory-panel");
  var graphInstance = null;
  var selectedMergeIds = new Set();
  var liveLogEntries = [];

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
    });
  }

  if (memPanel) {
    var subtabs = memPanel.querySelectorAll("[data-hindsight-tab]");
    var panes = memPanel.querySelectorAll("[data-hindsight-pane]");
    Array.prototype.forEach.call(subtabs, function (btn) {
      btn.addEventListener("click", function () {
        var target = btn.getAttribute("data-hindsight-tab");
        Array.prototype.forEach.call(subtabs, function (b) {
          var active = b === btn;
          b.classList.toggle("is-active", active);
          b.setAttribute("aria-selected", active ? "true" : "false");
        });
        Array.prototype.forEach.call(panes, function (p) {
          p.hidden = p.getAttribute("data-hindsight-pane") !== target;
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
      });
    });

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

  // Track turns for context usage pill & Hindsight memory citations
  function updateContextPill() {
    var ctxPill = document.getElementById("chat-ctx-pill");
    if (!ctxPill || !messages) return;
    var msgNodes = messages.querySelectorAll(".chat-msg");
    var turns = Math.floor(msgNodes.length / 2);
    var estChars = 0;
    Array.prototype.forEach.call(msgNodes, function (el) {
      estChars += (el.innerText || "").length;
    });
    var pct = msgNodes.length ? Math.min(100, Math.round((estChars / 24000) * 100)) : 0;
    ctxPill.textContent = "Context: " + pct + "% (" + turns + "t)" + (turns > 8 ? " · Auto-compact" : "");
    // Capture any memory pills rendered in assistant bubbles into Live Log
    var pills = messages.querySelectorAll('[data-memory-used-item], .memory-pill-item');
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

  if (messages) {
    new MutationObserver(updateContextPill).observe(messages, { childList: true, subtree: true });
  }
})();
