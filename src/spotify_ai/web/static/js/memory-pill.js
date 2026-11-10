/* memory-pill.js — the Hindsight recall pill under a chat reply (S4-B / A11).
 *
 * The injector knows which memories shaped a turn; the stream carries them; this
 * file is the only thing that turns that record into something a reader can
 * check.  base.html loads it on every page, so it installs `window.HermesMemory`
 * unconditionally and refuses to install twice — a page that also includes the
 * file itself must not get a second set of document listeners, and a working
 * earlier definition must never be replaced.
 *
 * Contract the chat lane consumes (exactly these two functions):
 *
 *   window.HermesMemory.renderPill(bubbleEl, payload)   -> HTMLElement | null
 *   window.HermesMemory.renderPopover(anchorEl, payload) -> HTMLElement | null
 *
 *   payload = {
 *     count: int,                    // how many memories the injector used
 *     memories: [{id, text, category, confidence}]
 *   }
 *
 * Nothing renders without a payload or without memories: an answer that no
 * memory shaped gets no pill.  ``count: 0`` is not a badge, and a pill over an
 * empty popover would be the same unverifiable claim this file exists to end.
 */
(function () {
  "use strict";

  var POPOVER_ID = "hindsight-popover";
  var MAX_TEXT = 160;
  var GAP = 10;
  var MARGIN = 8;

  var state = { anchor: null, popover: null, open: false, payload: null };

  function el(tag, className) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    return node;
  }

  function truncate(text, limit) {
    var value = String(text == null ? "" : text);
    if (value.length <= limit) return value;
    return value.slice(0, limit - 1).replace(/\s+$/, "") + "\u2026";
  }

  /* The payload, normalised once: a missing count falls back to the list it
     arrived with, and a list that is not a list is no list. */
  function normalise(payload) {
    if (!payload || typeof payload !== "object") return null;
    var memories = Array.isArray(payload.memories) ? payload.memories.filter(Boolean) : [];
    var count = Number(payload.count);
    var memoryCount = Number(payload.memory_count !== undefined ? payload.memory_count : (payload.memoryCount !== undefined ? payload.memoryCount : 0));
    var hindsightCount = Number(payload.hindsight_count !== undefined ? payload.hindsight_count : (payload.hindsightCount !== undefined ? payload.hindsightCount : 0));
    if (!isFinite(count) || count < 0) {
      count = (memoryCount + hindsightCount) || memories.length;
    }
    if ((!memories.length && count <= 0 && memoryCount <= 0 && hindsightCount <= 0) || count <= 0) {
      return null;
    }
    return {
      count: count,
      memories: memories,
      memoryCount: memoryCount,
      hindsightCount: hindsightCount,
    };
  }

  function label(count, payload) {
    if (payload && (payload.hindsightCount > 0 || payload.memoryCount > 0)) {
      var parts = [];
      if (payload.hindsightCount > 0) {
        parts.push(payload.hindsightCount + " " + (payload.hindsightCount === 1 ? "insight" : "insights"));
      }
      if (payload.memoryCount > 0) {
        parts.push(payload.memoryCount + " " + (payload.memoryCount === 1 ? "memory" : "memories"));
      }
      return "\uD83E\uDDE0 Memory + Hindsight (" + parts.join(" \u00B7 ") + " used)";
    }
    return "\uD83E\uDDE0 Memory + Hindsight (" + count + " " +
      (count === 1 ? "memory" : "memories") + " used)";
  }

  function pillFor(bubbleEl) {
    if (!bubbleEl || bubbleEl.nodeType !== 1) return null;
    var children = bubbleEl.children;
    for (var i = 0; i < children.length; i++) {
      if (children[i].classList && children[i].classList.contains("hindsight-pill-wrap")) {
        return children[i];
      }
    }
    return null;
  }

  /* ── The popover ─────────────────────────────────────────────────────────
     One popover for the whole page: two open popovers (from two replies) would
     stack over each other, and the second is always the one the reader wanted. */
  function popoverEl() {
    var existing = document.getElementById(POPOVER_ID);
    if (existing) return existing;
    var node = el("div", "hindsight-popover");
    node.id = POPOVER_ID;
    node.setAttribute("data-testid", "hindsight-popover");
    node.setAttribute("role", "dialog");
    node.setAttribute("aria-label", "Memories that shaped this answer");
    node.hidden = true;

    var head = el("p", "hindsight-popover-head");
    var mark = el("span");
    mark.setAttribute("aria-hidden", "true");
    mark.textContent = "\uD83E\uDDE0";
    head.appendChild(mark);
    head.appendChild(document.createTextNode(" Memory + Hindsight"));
    node.appendChild(head);

    var list = el("ul", "hindsight-list");
    list.id = "hindsight-list";
    node.appendChild(list);

    var all = el("a", "hindsight-all");
    all.href = "/memory";
    all.textContent = "See all in /memory";
    node.appendChild(all);

    document.body.appendChild(node);
    return node;
  }

  function fill(popover, payload) {
    var list = popover.querySelector(".hindsight-list");
    if (!list) return;
    while (list.firstChild) list.removeChild(list.firstChild);
    payload.memories.forEach(function (memory) {
      var item = el("li", "hindsight-item");

      var text = el("p", "hindsight-text");
      text.textContent = truncate(memory.text, MAX_TEXT);
      if (!text.textContent) text.textContent = "(this memory has no text)";
      item.appendChild(text);

      var meta = el("p", "hindsight-meta");
      if (memory.category) {
        var chip = el("span", "hindsight-chip");
        chip.textContent = String(memory.category);
        meta.appendChild(chip);
      }
      var conf = el("span", "hindsight-conf");
      var value = Number(memory.confidence);
      conf.textContent = memory.confidence === null || memory.confidence === undefined || !isFinite(value)
        ? "confidence unknown"
        : "confidence " + value.toFixed(2);
      meta.appendChild(conf);
      item.appendChild(meta);

      list.appendChild(item);
    });
  }

  /* Above the pill when there is room — the same rule the memory page's menu
     uses — because a reply sits near the bottom of the viewport while it is
     being written, and a popover that opens downward would be clipped. */
  function place(popover, anchor) {
    var rect = anchor.getBoundingClientRect();
    popover.hidden = false;
    popover.style.visibility = "hidden";
    popover.style.top = "0px";
    popover.style.left = "0px";
    var box = popover.getBoundingClientRect();
    var above = rect.top > box.height + GAP + MARGIN;
    var top = above ? rect.top - box.height - GAP : rect.bottom + GAP;
    var left = rect.left + rect.width / 2 - box.width / 2;
    var maxLeft = window.innerWidth - box.width - MARGIN;
    var maxTop = window.innerHeight - box.height - MARGIN;
    left = Math.max(MARGIN, Math.min(left, Math.max(MARGIN, maxLeft)));
    top = Math.max(MARGIN, Math.min(top, Math.max(MARGIN, maxTop)));
    popover.setAttribute("data-placement", above ? "above" : "below");
    popover.style.top = Math.round(top) + "px";
    popover.style.left = Math.round(left) + "px";
    popover.style.visibility = "";
  }

  function close(returnFocus) {
    if (!state.open) return;
    var anchor = state.anchor;
    var popover = state.popover;
    state.open = false;
    state.anchor = null;
    if (popover) popover.hidden = true;
    if (anchor) {
      anchor.setAttribute("aria-expanded", "false");
      if (returnFocus) anchor.focus({ preventScroll: true });
    }
  }

  function open(anchor, payload) {
    var popover = popoverEl();
    fill(popover, payload);
    state.anchor = anchor;
    state.popover = popover;
    state.payload = payload;
    state.open = true;
    anchor.setAttribute("aria-expanded", "true");
    place(popover, anchor);
    var link = popover.querySelector(".hindsight-all");
    if (link) link.focus({ preventScroll: true });
  }

  /* ── The public surface ──────────────────────────────────────────────── */

  function renderPill(bubbleEl, rawPayload) {
    var payload = normalise(rawPayload);
    var existing = pillFor(bubbleEl);
    if (!payload) {
      // An empty answer is not a pill: clear what an earlier render left rather
      // than leaving a badge that says "0 memories used".
      if (existing) existing.remove();
      if (state.open && state.anchor && existing && existing.contains(state.anchor)) close(false);
      return null;
    }
    if (!bubbleEl || bubbleEl.nodeType !== 1) return null;

    var wrap = existing || el("span", "hindsight-pill-wrap");
    var button = wrap.querySelector(".hindsight-pill");
    if (!button) {
      button = el("button", "hindsight-pill");
      button.type = "button";
      button.setAttribute("data-testid", "hindsight-pill");
      button.setAttribute("aria-haspopup", "dialog");
      button.setAttribute("aria-controls", POPOVER_ID);
      button.setAttribute("aria-expanded", "false");
      wrap.appendChild(button);
    }
    button.textContent = label(payload.count, payload);
    button.setAttribute("title", "Which memories and insights shaped this answer");
    button.setAttribute("data-count", String(payload.count));
    if (payload.memoryCount) button.setAttribute("data-memory-count", String(payload.memoryCount));
    if (payload.hindsightCount) button.setAttribute("data-hindsight-count", String(payload.hindsightCount));

    if (!existing) bubbleEl.appendChild(wrap);

    if (!button.dataset.bound) {
      button.dataset.bound = "1";
      button.addEventListener("click", function (event) {
        event.preventDefault();
        if (state.open && state.anchor === button) {
          close(true);
          return;
        }
        if (state.open) close(false);
        open(button, payload);
      });
      // Enter and Space are the button's own activation, which raises the click
      // above; the explicit key handler exists for a browser that swallows it.
      button.addEventListener("keydown", function (event) {
        if (event.key === "Enter" || event.key === " " || event.key === "Spacebar") {
          event.preventDefault();
          button.click();
        }
      });
    }
    return wrap;
  }

  function renderPopover(anchorEl, rawPayload) {
    var payload = normalise(rawPayload);
    if (!payload || !anchorEl || anchorEl.nodeType !== 1) return null;
    if (state.open && state.anchor !== anchorEl) close(false);
    open(anchorEl, payload);
    return state.popover;
  }

  function onKeydown(event) {
    if (event.key === "Escape" && state.open) {
      event.preventDefault();
      close(true);
    }
  }

  function onPointerDown(event) {
    if (!state.open) return;
    var target = event.target;
    if (state.popover && state.popover.contains(target)) return;
    if (state.anchor && (target === state.anchor || state.anchor.contains(target))) return;
    close(false);
  }

  function onViewportChange() {
    if (state.open && state.anchor) place(state.popover, state.anchor);
  }

  if (!window.HermesMemory) window.HermesMemory = {};
  if (typeof window.HermesMemory.renderPill === "function") {
    // Already installed (a page that loads this file a second time): keep the
    // first definition and its listeners rather than doubling both.
    return;
  }
  window.HermesMemory = Object.assign(window.HermesMemory, {
    renderPill: renderPill,
    renderPopover: renderPopover,
    close: close,
    version: "2.0",
    __hermesMemoryPill: true,
  });

  document.addEventListener("keydown", onKeydown);
  document.addEventListener("pointerdown", onPointerDown, true);
  window.addEventListener("resize", onViewportChange);
  window.addEventListener("scroll", onViewportChange, true);
})();
