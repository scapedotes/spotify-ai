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
})();
