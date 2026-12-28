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
    if (!memories.length || count <= 0) return null;
    return {
      count: count,
      memories: memories,
      memoryCount: memoryCount,
      hindsightCount: hindsightCount,
    };
  }

  function label(count, payload, source) {
    var effectiveSource = source || (payload && payload.source) || "hindsight";
    var prefix =
      effectiveSource === "hindsight"
        ? "\uD83E\uDDE0 Hindsight Active ("
        : "\uD83D\uDCC2 Local Memory (";
    if (payload && (payload.hindsightCount > 0 || payload.memoryCount > 0)) {
      var parts = [];
      if (payload.hindsightCount > 0) {
        parts.push(payload.hindsightCount + " " + (payload.hindsightCount === 1 ? "insight" : "insights"));
      }
      if (payload.memoryCount > 0) {
        parts.push(payload.memoryCount + " " + (payload.memoryCount === 1 ? "memory" : "memories"));
      }
      return prefix + parts.join(" \u00B7 ") + " used)";
    }
    return prefix + count + " " +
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
      item.setAttribute("role", "button");
      item.setAttribute("tabindex", "0");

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
      if (memory.id) {
        var editHint = el("span", "hindsight-item-action");
        editHint.textContent = "Tap to inspect";
        meta.appendChild(editHint);
      }
      item.appendChild(meta);

      function activateItem() {
        close(false);
        openSheet(memory);
      }
      item.addEventListener("click", activateItem);
      item.addEventListener("keydown", function (ev) {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          activateItem();
        }
      });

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

  /* ── Interactive Memory Bottom Sheet (Inspect / Edit / Pin / Forget) ───── */

  var sheetState = { root: null, memory: null, onUpdate: null };

  function ensureSheet() {
    if (sheetState.root && document.body.contains(sheetState.root)) return sheetState.root;
    var existing = document.getElementById("memory-inspect-sheet");
    if (existing) {
      sheetState.root = existing;
      return existing;
    }
    var sheet = el("div", "mem-chat-sheet-backdrop");
    sheet.id = "memory-inspect-sheet";
    sheet.setAttribute("data-testid", "memory-inspect-sheet");
    sheet.setAttribute("role", "dialog");
    sheet.setAttribute("aria-modal", "true");
    sheet.setAttribute("aria-label", "Inspect or update memory");
    sheet.hidden = true;

    var panel = el("div", "mem-chat-sheet-panel");
    var grip = el("span", "mem-chat-sheet-grip");
    grip.setAttribute("aria-hidden", "true");
    panel.appendChild(grip);

    var head = el("div", "mem-chat-sheet-head");
    var title = el("h3", "mem-chat-sheet-title");
    title.textContent = "Recalled Hindsight Memory";
    var closeBtn = el("button", "ui-btn ui-btn-ghost mem-chat-sheet-close");
    closeBtn.type = "button";
    closeBtn.setAttribute("data-testid", "memory-sheet-close");
    closeBtn.setAttribute("aria-label", "Close memory inspector");
    closeBtn.textContent = "\u00D7";
    closeBtn.addEventListener("click", closeSheet);
    head.appendChild(title);
    head.appendChild(closeBtn);
    panel.appendChild(head);

    var metaRow = el("div", "mem-chat-sheet-meta");
    metaRow.setAttribute("data-role", "sheet-meta");
    panel.appendChild(metaRow);

    var labelEl = el("label", "ui-label");
    labelEl.textContent = "Memory text";
    labelEl.setAttribute("for", "memory-chat-sheet-input");
    panel.appendChild(labelEl);

    var textarea = el("textarea", "ui-textarea mem-chat-sheet-textarea");
    textarea.id = "memory-chat-sheet-input";
    textarea.rows = 3;
    textarea.setAttribute("data-testid", "memory-sheet-input");
    panel.appendChild(textarea);

    var statusEl = el("p", "mem-chat-sheet-status");
    statusEl.setAttribute("role", "status");
    statusEl.setAttribute("aria-live", "polite");
    statusEl.hidden = true;
    panel.appendChild(statusEl);

    var actions = el("div", "mem-chat-sheet-actions");
    var saveBtn = el("button", "ui-btn ui-btn-primary");
    saveBtn.type = "button";
    saveBtn.textContent = "Save";
    saveBtn.setAttribute("data-testid", "memory-sheet-save");

    var pinBtn = el("button", "ui-btn ui-btn-secondary");
    pinBtn.type = "button";
    pinBtn.textContent = "Pin";
    pinBtn.setAttribute("data-testid", "memory-sheet-pin");

    var forgetBtn = el("button", "ui-btn ui-btn-danger");
    forgetBtn.type = "button";
    forgetBtn.textContent = "Forget";
    forgetBtn.setAttribute("data-testid", "memory-sheet-forget");

    actions.appendChild(saveBtn);
    actions.appendChild(pinBtn);
    actions.appendChild(forgetBtn);
    panel.appendChild(actions);

    var viewAll = el("a", "hindsight-all mem-chat-sheet-link");
    viewAll.href = "/memory";
    viewAll.textContent = "Manage all in /memory";
    panel.appendChild(viewAll);

    sheet.appendChild(panel);
    sheet.addEventListener("click", function (ev) {
      if (ev.target === sheet) closeSheet();
    });

    function setSheetStatus(msg, isErr) {
      statusEl.textContent = msg || "";
      statusEl.hidden = !msg;
      statusEl.classList.toggle("is-error", !!isErr);
    }

    function refreshMeta(mem) {
      metaRow.innerHTML = "";
      if (mem.category) {
        var catChip = el("span", "hindsight-chip");
        catChip.textContent = String(mem.category);
        metaRow.appendChild(catChip);
      }
      var c = Number(mem.confidence);
      var cBadge = el("span", "hindsight-conf");
      cBadge.textContent = mem.confidence == null || !isFinite(c) ? "confidence n/a" : "confidence " + c.toFixed(2);
      metaRow.appendChild(cBadge);
      if (mem.pinned) {
        var pChip = el("span", "hindsight-chip hindsight-chip--pinned");
        pChip.textContent = "Pinned";
        metaRow.appendChild(pChip);
      }
      pinBtn.textContent = mem.pinned ? "Unpin" : "Pin";
    }

    saveBtn.addEventListener("click", function () {
      var mem = sheetState.memory;
      if (!mem || !mem.id) {
        setSheetStatus("Only saved Postgres/Hindsight memories with an ID can be edited here.", true);
        return;
      }
      var nextText = (textarea.value || "").trim();
      if (!nextText) {
        setSheetStatus("Memory text cannot be empty.", true);
        return;
      }
      saveBtn.disabled = true;
      setSheetStatus("Saving...", false);
      fetch("/api/memory/" + encodeURIComponent(mem.id), {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ content: nextText }),
      })
        .then(function (r) {
          if (!r.ok) throw new Error("HTTP " + r.status);
          return r.json();
        })
        .then(function (updated) {
          mem.text = updated.content || nextText;
          if (typeof sheetState.onUpdate === "function") sheetState.onUpdate("updated", mem);
          setSheetStatus("Updated in Postgres & Hindsight.", false);
        })
        .catch(function (err) {
          setSheetStatus("Save failed: " + err.message, true);
        })
        .finally(function () {
          saveBtn.disabled = false;
        });
    });

    pinBtn.addEventListener("click", function () {
      var mem = sheetState.memory;
      if (!mem || !mem.id) {
        setSheetStatus("Only persisted memories with an ID can be pinned.", true);
        return;
      }
      var wantPin = !mem.pinned;
      pinBtn.disabled = true;
      setSheetStatus(wantPin ? "Pinning..." : "Unpinning...", false);
      fetch("/api/memory/" + encodeURIComponent(mem.id) + (wantPin ? "/pin" : "/unpin"), {
        method: "POST",
      })
        .then(function (r) {
          if (!r.ok) throw new Error("HTTP " + r.status);
          return r.json();
        })
        .then(function (updated) {
          mem.pinned = !!updated.pinned;
          refreshMeta(mem);
          if (typeof sheetState.onUpdate === "function") sheetState.onUpdate("pinned", mem);
          setSheetStatus(mem.pinned ? "Pinned for priority recall." : "Unpinned.", false);
        })
        .catch(function (err) {
          setSheetStatus("Pin failed: " + err.message, true);
        })
        .finally(function () {
          pinBtn.disabled = false;
        });
    });

    forgetBtn.addEventListener("click", function () {
      var mem = sheetState.memory;
      if (!mem || !mem.id) {
        setSheetStatus("Only persisted memories with an ID can be forgotten.", true);
        return;
      }
      forgetBtn.disabled = true;
      setSheetStatus("Forgetting...", false);
      fetch("/api/memory/" + encodeURIComponent(mem.id) + "/retire", { method: "POST" })
        .then(function (r) {
          if (!r.ok) throw new Error("HTTP " + r.status);
          return r.json();
        })
        .then(function () {
          mem._retired = true;
          if (typeof sheetState.onUpdate === "function") sheetState.onUpdate("retired", mem);
          closeSheet();
        })
        .catch(function (err) {
          setSheetStatus("Forget failed: " + err.message, true);
        })
        .finally(function () {
          forgetBtn.disabled = false;
        });
    });

    sheet._hydrate = function (mem, onUpdate) {
      sheetState.memory = mem;
      sheetState.onUpdate = onUpdate || null;
      textarea.value = mem && (mem.text || mem.memory_text) ? String(mem.text || mem.memory_text) : "";
      var hasId = !!(mem && mem.id);
      saveBtn.disabled = !hasId;
      pinBtn.disabled = !hasId;
      forgetBtn.disabled = !hasId;
      setSheetStatus(hasId ? "" : "Derived insight (manage full clusters on /memory).", false);
      refreshMeta(mem || {});
    };

    document.body.appendChild(sheet);
    sheetState.root = sheet;
    return sheet;
  }

  function closeSheet() {
    if (sheetState.root) {
      sheetState.root.classList.remove("is-open");
      sheetState.root.hidden = true;
    }
  }

  function openSheet(memory, onUpdate) {
    if (!memory || typeof memory !== "object") return null;
    var sheet = ensureSheet();
    sheet._hydrate(memory, onUpdate);
    sheet.hidden = false;
    sheet.classList.add("is-open");
    var ta = document.getElementById("memory-chat-sheet-input");
    if (ta) ta.focus({ preventScroll: true });
    return sheet;
  }

  function renderMemoryChips(wrap, payload) {
    var chipsRow = wrap.querySelector(".hindsight-chips");
    if (!chipsRow) {
      chipsRow = el("div", "hindsight-chips");
      chipsRow.setAttribute("data-chat-role", "memory-chips");
      wrap.appendChild(chipsRow);
    }
    chipsRow.innerHTML = "";
    var visible = (payload.memories || []).filter(function (m) { return !m._retired; });
    visible.slice(0, 4).forEach(function (memory) {
      var chipBtn = el("button", "hindsight-mem-chip");
      chipBtn.type = "button";
      chipBtn.setAttribute("data-testid", "memory-chip");
      if (memory.id != null) chipBtn.setAttribute("data-memory-id", String(memory.id));
      chipBtn.title = String(memory.text || "");
      var snippet = truncate(memory.text || "", 42);
      chipBtn.textContent = (memory.pinned ? "\uD83D\uDCCC " : "") + snippet;
      chipBtn.addEventListener("click", function (ev) {
        ev.preventDefault();
        openSheet(memory, function (kind) {
          if (kind === "retired" || kind === "updated" || kind === "pinned") {
            renderMemoryChips(wrap, payload);
          }
        });
      });
      chipsRow.appendChild(chipBtn);
    });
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

    var wrap = existing || el("div", "hindsight-pill-wrap");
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
    renderMemoryChips(wrap, payload);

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
    if (event.key === "Escape") {
      if (sheetState.root && !sheetState.root.hidden) {
        event.preventDefault();
        closeSheet();
        return;
      }
      if (state.open) {
        event.preventDefault();
        close(true);
      }
    }
  }

  function onPointerDown(event) {
    if (!state.open) return;
    var target = event.target;
    if (state.popover && state.popover.contains(target)) return;
    if (state.anchor && (target === state.anchor || state.anchor.contains(target))) return;
    close(false);
  }

  var vpRaf = 0;
  function onViewportChange() {
    if (!state.open || !state.anchor || vpRaf) return;
    vpRaf = window.requestAnimationFrame(function () {
      vpRaf = 0;
      if (state.open && state.anchor) place(state.popover, state.anchor);
    });
  }

  function updateSource(bubbleEl, source) {
    var wrap = pillFor(bubbleEl);
    if (!wrap) return;
    var btn = wrap.querySelector(".hindsight-pill");
    if (!btn) return;
    var nextSource = String(source || "hindsight");
    btn.setAttribute("data-memory-source", nextSource);
    var text = btn.textContent || "";
    if (nextSource !== "hindsight" && text.indexOf("Hindsight Active") !== -1) {
      btn.textContent = text.replace("\uD83E\uDDE0 Hindsight Active", "\uD83D\uDCC2 Local Memory");
    } else if (nextSource === "hindsight" && text.indexOf("Local Memory") !== -1) {
      btn.textContent = text.replace("\uD83D\uDCC2 Local Memory", "\uD83E\uDDE0 Hindsight Active");
    }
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
    updateSource: updateSource,
    openSheet: openSheet,
    closeSheet: closeSheet,
    close: close,
    version: "2.2",
    __hermesMemoryPill: true,
  });

  document.addEventListener("keydown", onKeydown);
  document.addEventListener("pointerdown", onPointerDown, true);
  window.addEventListener("resize", onViewportChange, { passive: true });
  window.addEventListener("scroll", onViewportChange, { capture: true, passive: true });
})();
