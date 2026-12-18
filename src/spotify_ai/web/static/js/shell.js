/* Shell behaviours the studio layer needs, and nothing else.
 *
 * 1. The Ask FAB tucks away while the page scrolls down and comes back on the
 *    way up, so it stops sitting on top of a ranked row the owner is reading.
 *    It is a class on <body>; the CSS owns the transition, so with the script
 *    absent the button simply stays visible.
 * 2. A soft "is this rail reachable" mark on the settings link: the pill in the
 *    header already states the ingest rail, and this keeps the gear from
 *    pretending the app is healthy while a fetch is in flight.
 *
 * The class must never outlive the gesture: the tuck state also drops
 * pointer-events, so leaving it on after the scroll stops would make the one
 * "ask about my music" control untappable on every page.  A short idle timer
 * puts the button back the moment the finger lifts.
 */
(() => {
  "use strict";

  const body = document.body;
  const SCROLL_DELTA = 12;
  const SCROLL_HEADER_THRESHOLD = 8;
  const SCROLL_TOP_THRESHOLD = 600;
  const IDLE_MS = 260;
  let lastY = window.scrollY;
  let ticking = false;
  let idleTimer = 0;
  let typing = false;
  let scrollTopBtn = null;
  let cachedHeader = null;
  let lastScrolled = null;
  let lastTopVisible = null;

  const getHeader = () => {
    if (cachedHeader && document.body.contains(cachedHeader)) {
      return cachedHeader;
    }
    cachedHeader = document.querySelector(".app-header");
    return cachedHeader;
  };

  const syncHeaderScrolled = (y) => {
    const scrolled = y > SCROLL_HEADER_THRESHOLD;
    const header = getHeader();
    if (header && scrolled !== lastScrolled) {
      lastScrolled = scrolled;
      header.classList.toggle("is-scrolled", scrolled);
    }
    if (scrollTopBtn) {
      const show = y > SCROLL_TOP_THRESHOLD;
      if (show !== lastTopVisible) {
        lastTopVisible = show;
        scrollTopBtn.classList.toggle("is-visible", show);
        scrollTopBtn.tabIndex = show ? 0 : -1;
        scrollTopBtn.setAttribute("aria-hidden", show ? "false" : "true");
      }
    }
  };

  const ensureScrollTopButton = () => {
    if (document.body.getAttribute("data-chat-page") === "true" || document.querySelector(".chat-layout")) {
      return;
    }
    if (scrollTopBtn && document.body.contains(scrollTopBtn)) {
      return;
    }
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "scroll-top-btn";
    btn.setAttribute("aria-label", "Back to top");
    btn.setAttribute("aria-hidden", "true");
    btn.tabIndex = -1;
    btn.innerHTML = '<span aria-hidden="true">&#8593;</span><span>Top</span>';
    btn.addEventListener("click", () => {
      const reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      window.scrollTo({ top: 0, behavior: reduced ? "auto" : "smooth" });
    });
    document.body.appendChild(btn);
    scrollTopBtn = btn;
    syncHeaderScrolled(window.scrollY);
  };

  const settle = () => {
    if (!typing) {
      body.classList.remove("is-scrolling-down");
    }
  };

  const tuck = (away) => {
    window.clearTimeout(idleTimer);
    body.classList.toggle("is-scrolling-down", away);
    if (away) {
      idleTimer = window.setTimeout(settle, IDLE_MS);
    }
  };

  const onScroll = () => {
    const y = window.scrollY;
    const moved = y - lastY;
    ticking = false;
    syncHeaderScrolled(y);
    if (Math.abs(moved) < SCROLL_DELTA) {
      return;
    }
    lastY = y;
    tuck(moved > 0 && y > 120);
  };

  window.addEventListener(
    "scroll",
    () => {
      if (ticking) {
        return;
      }
      ticking = true;
      window.requestAnimationFrame(onScroll);
    },
    { passive: true },
  );

  // A form control being focused means the owner is typing: get the button out
  // of the way while the keyboard is up, and put it back when they leave.
  const isField = (node) =>
    node instanceof HTMLElement &&
    ["INPUT", "TEXTAREA", "SELECT"].includes(node.tagName);

  document.addEventListener("focusin", (event) => {
    if (!isField(event.target)) {
      return;
    }
    typing = true;
    tuck(true);
  });

  document.addEventListener("focusout", (event) => {
    if (!isField(event.target)) {
      return;
    }
    typing = false;
    settle();
  });

  // A single-row tab strip that scrolls sideways looks clipped, and a reader who
  // does not try a swipe never finds "Settings" or "Time machine". Mark the
  // strips that overflow so the stylesheet can fade their right edge, and drop
  // the mark once they are scrolled to the end.
  const STRIP_SELECTOR = ".section-bar, .subnav, .page-tabs, .mem-filters";
  const strips = () => document.querySelectorAll(STRIP_SELECTOR);

  const markStrip = (strip) => {
    const overflows = strip.scrollWidth - strip.clientWidth > 4;
    const atEnd = strip.scrollLeft + strip.clientWidth >= strip.scrollWidth - 4;
    strip.classList.toggle("is-scrollable", overflows);
    strip.classList.toggle("is-scrolled-end", atEnd);
  };

  const markAll = () => strips().forEach(markStrip);

  const pendingStrips = new Set();
  let stripRaf = 0;
  document.addEventListener(
    "scroll",
    (event) => {
      const target = event.target;
      if (target instanceof HTMLElement && target.matches(STRIP_SELECTOR)) {
        pendingStrips.add(target);
        if (!stripRaf) {
          stripRaf = window.requestAnimationFrame(() => {
            stripRaf = 0;
            pendingStrips.forEach(markStrip);
            pendingStrips.clear();
          });
        }
      }
    },
    { capture: true, passive: true },
  );

  let resizeRaf = 0;
  window.addEventListener(
    "resize",
    () => {
      if (resizeRaf) return;
      resizeRaf = window.requestAnimationFrame(() => {
        resizeRaf = 0;
        markAll();
        syncSegmentedPills();
      });
    },
    { passive: true },
  );

  // ── Mini-player bottom clearance & sheet state observer ─────────────────
  let lastPlayerActive = null;
  const syncPlayerClearance = () => {
    const player = document.getElementById("mini-player");
    const active = !!(player && !player.hidden && player.offsetParent !== null);
    if (active === lastPlayerActive) return;
    lastPlayerActive = active;
    body.classList.toggle("has-mini-player", active);
    body.classList.toggle("has-active-player", active);
  };

  let lastSheetOpen = null;
  const syncSheetState = () => {
    const isSheetOpen = body.getAttribute("data-chat-sheet") === "open";
    if (isSheetOpen === lastSheetOpen) return;
    lastSheetOpen = isSheetOpen;
    body.classList.toggle("is-chat-sheet-open", isSheetOpen);
  };

  let stateSyncRaf = 0;
  const scheduleStateSync = () => {
    if (stateSyncRaf) return;
    stateSyncRaf = window.requestAnimationFrame(() => {
      stateSyncRaf = 0;
      syncPlayerClearance();
      syncSheetState();
    });
  };

  const bodyObserver = new MutationObserver(scheduleStateSync);
  bodyObserver.observe(body, {
    attributes: true,
    attributeFilter: ["data-chat-sheet", "data-chat-page"],
  });

  let observedPlayer = null;
  const playerObserver = new MutationObserver(scheduleStateSync);
  const attachPlayerObserver = () => {
    const player = document.getElementById("mini-player");
    if (!player || player === observedPlayer) return;
    playerObserver.disconnect();
    observedPlayer = player;
    playerObserver.observe(player, {
      attributes: true,
      attributeFilter: ["hidden", "class", "style"],
    });
  };

  // ── Animated pill segmented control (layoutId sliding indicator) ────────
  const syncSegmentedPills = () => {
    const controls = document.querySelectorAll(".segmented, .period-selector");
    const measurements = [];
    controls.forEach((control) => {
      let indicator = control.querySelector(".segmented-indicator");
      const active = control.querySelector(".segment.is-active, .period-btn.active");
      if (!active) {
        if (indicator) measurements.push({ control, indicator, active: null });
        return;
      }
      if (!indicator) {
        indicator = document.createElement("span");
        indicator.className = "segmented-indicator";
        indicator.setAttribute("aria-hidden", "true");
        control.prepend(indicator);
      }
      measurements.push({
        control,
        indicator,
        active,
        left: active.offsetLeft,
        width: active.offsetWidth,
      });
    });
    measurements.forEach((m) => {
      if (!m.active) {
        m.indicator.style.opacity = "0";
        return;
      }
      m.control.classList.add("has-indicator");
      m.indicator.style.opacity = "1";
      m.indicator.style.transform = "translate3d(" + m.left + "px, 0, 0)";
      m.indicator.style.width = m.width + "px";
    });
  };

  document.addEventListener("click", (event) => {
    const target = event.target;
    if (!(target instanceof HTMLElement)) return;
    const btn = target.closest(".segment, .period-btn");
    if (!btn) return;
    const control = btn.closest(".segmented, .period-selector");
    if (!control) return;
    const siblings = control.querySelectorAll(".segment, .period-btn");
    siblings.forEach((s) => {
      s.classList.remove("is-active", "active");
    });
    btn.classList.add(btn.classList.contains("period-btn") ? "active" : "is-active");
    syncSegmentedPills();
  });

  // ── Staggered list entrances using CSS custom property --i ───────────────
  const syncStaggerIndices = () => {
    const groups = document.querySelectorAll("[data-stagger], .bento-grid, .ranked-list");
    groups.forEach((group) => {
      const items = Array.from(group.children);
      items.forEach((item, index) => {
        if (item instanceof HTMLElement && !item.style.getPropertyValue("--i")) {
          item.style.setProperty("--i", String(Math.min(index, 12)));
        }
      });
    });
  };

  // ── Smooth swipeable mobile bottom sheets ───────────────────────────────
  let sheetTouchStartY = 0;
  let activeSheet = null;
  const SWIPE_DISMISS_THRESHOLD = 40;

  document.addEventListener(
    "touchstart",
    (event) => {
      const target = event.target;
      if (!(target instanceof HTMLElement)) return;
      const grip = target.closest(".ui-chat-sheet-grip, .ui-chat-sheet-head, .player-drawer-head");
      if (!grip) return;
      activeSheet = target.closest(".ui-chat-sheet, .player-drawer");
      sheetTouchStartY = event.touches[0].clientY;
    },
    { passive: true },
  );

  document.addEventListener(
    "touchend",
    (event) => {
      if (!activeSheet) return;
      const touchEndY = event.changedTouches[0].clientY;
      const dy = touchEndY - sheetTouchStartY;
      if (dy >= SWIPE_DISMISS_THRESHOLD) {
        if (activeSheet.classList.contains("ui-chat-sheet")) {
          const closeBtn = activeSheet.querySelector('[data-chat-close], .chat-sheet-close, [aria-label*="Close"]');
          if (closeBtn instanceof HTMLElement) {
            closeBtn.click();
          } else {
            activeSheet.hidden = true;
            body.removeAttribute("data-chat-sheet");
          }
        } else if (activeSheet.classList.contains("player-drawer")) {
          const collapseBtn = document.getElementById("pd-collapse");
          if (collapseBtn) collapseBtn.click();
        }
      }
      activeSheet = null;
      sheetTouchStartY = 0;
    },
    { passive: true },
  );

  /* v0.2 · Desktop collapsible sidebar (240px ↔ 64px icon rail).  The choice
   * is remembered across navigations; on phones the sidebar is hidden anyway. */
  const SIDEBAR_KEY = "spotify_sidebar_collapsed";
  const applySidebar = (collapsed) => {
    const sidebar = document.querySelector(".sidebar");
    const btn = document.getElementById("sidebar-collapse");
    if (!sidebar) return;
    sidebar.classList.toggle("is-collapsed", collapsed);
    document.body.classList.toggle("sidebar-collapsed", collapsed);
    if (btn) {
      btn.setAttribute("aria-pressed", collapsed ? "true" : "false");
      btn.setAttribute("aria-label", collapsed ? "Expand sidebar" : "Collapse sidebar");
      btn.title = collapsed ? "Expand sidebar" : "Collapse sidebar";
    }
  };
  const initSidebarCollapse = () => {
    const btn = document.getElementById("sidebar-collapse");
    if (!btn) return;
    let stored = false;
    try {
      stored = localStorage.getItem(SIDEBAR_KEY) === "1";
    } catch (err) {
      stored = false;
    }
    applySidebar(stored);
    if (btn.dataset.bound === "1") return;
    btn.dataset.bound = "1";
    btn.addEventListener("click", () => {
      const next = !document.body.classList.contains("sidebar-collapsed");
      try {
        localStorage.setItem(SIDEBAR_KEY, next ? "1" : "0");
      } catch (err) {
        /* storage may be disabled */
      }
      applySidebar(next);
    });
  };

  /* Query-info popovers open on hover (desktop) and on click/tap; clicking
   * outside or pressing Escape closes the pinned state. */
  const setQueryInfoOpen = (wrap, open) => {
    const popover = wrap.querySelector(".query-info-popover");
    const badge = wrap.querySelector(".query-info-badge");
    if (!popover) return;
    popover.hidden = !open;
    wrap.classList.toggle("is-open", open);
    if (badge) badge.setAttribute("aria-expanded", open ? "true" : "false");
  };
  const initQueryInfoHover = () => {
    document.querySelectorAll(".chart-provenance .query-info").forEach((wrap) => {
      if (wrap.dataset.hoverBound === "1") return;
      wrap.dataset.hoverBound = "1";
      const badge = wrap.querySelector(".query-info-badge");
      let hoverTimer = 0;
      let pinned = false;
      if (badge) {
        badge.addEventListener("click", (event) => {
          event.stopPropagation();
          pinned = !wrap.classList.contains("is-open");
          setQueryInfoOpen(wrap, pinned);
        });
      }
      wrap.addEventListener("mouseenter", () => {
        if (window.matchMedia && !window.matchMedia("(hover: hover)").matches) return;
        window.clearTimeout(hoverTimer);
        setQueryInfoOpen(wrap, true);
      });
      wrap.addEventListener("mouseleave", () => {
        if (window.matchMedia && !window.matchMedia("(hover: hover)").matches) return;
        hoverTimer = window.setTimeout(() => {
          if (!pinned && !wrap.contains(document.activeElement)) setQueryInfoOpen(wrap, false);
        }, 140);
      });
      document.addEventListener("click", (event) => {
        if (wrap.contains(event.target)) return;
        pinned = false;
        setQueryInfoOpen(wrap, false);
      });
      document.addEventListener("keydown", (event) => {
        if (event.key === "Escape") {
          pinned = false;
          setQueryInfoOpen(wrap, false);
        }
      });
    });
  };

  // ── Developer Mode gating (Build Info + Debug Console) ──────────────────
  const DEV_MODE_KEY = "spotify_ai_dev_mode";
  const applyDevMode = (enabled) => {
    if (enabled) {
      body.setAttribute("data-dev-mode", "true");
    } else {
      body.removeAttribute("data-dev-mode");
    }
    try {
      window.localStorage.setItem(DEV_MODE_KEY, enabled ? "true" : "false");
    } catch {
      /* ignore */
    }
    document.querySelectorAll("[data-dev-mode-toggle]").forEach((el) => {
      if (el instanceof HTMLInputElement && el.type === "checkbox") {
        el.checked = enabled;
      } else {
        el.setAttribute("aria-pressed", enabled ? "true" : "false");
        el.setAttribute("aria-checked", enabled ? "true" : "false");
        el.setAttribute("data-state", enabled ? "on" : "off");
        const label = el.querySelector("[data-dev-mode-state]");
        if (label) label.textContent = enabled ? "On" : "Off";
      }
    });
  };

  let devModeBound = false;
  const initDevMode = () => {
    let enabled = false;
    try {
      enabled =
        window.localStorage.getItem(DEV_MODE_KEY) === "true" ||
        window.localStorage.getItem("spotify_ai.debug_open") === "1";
    } catch {
      enabled = false;
    }
    applyDevMode(enabled);
    if (!devModeBound) {
      devModeBound = true;
      window.SpotifyAIDevMode = {
        isEnabled: () => body.getAttribute("data-dev-mode") === "true",
        setEnabled: (val) => applyDevMode(Boolean(val)),
        toggle: () => applyDevMode(body.getAttribute("data-dev-mode") !== "true"),
      };
      document.addEventListener("keydown", (ev) => {
        if ((ev.ctrlKey || ev.metaKey) && ev.shiftKey && ev.key.toLowerCase() === "d") {
          ev.preventDefault();
          window.SpotifyAIDevMode.toggle();
        }
      });
      document.addEventListener("click", (ev) => {
        const target = ev.target instanceof Element ? ev.target : null;
        const toggle = target ? target.closest("[data-dev-mode-toggle]") : null;
        if (!toggle) return;
        ev.preventDefault();
        window.SpotifyAIDevMode.toggle();
      });
    }
  };

  const scrollActiveSectionIntoView = () => {
    const active = document.querySelector(".section-bar .section-link.is-current");
    if (active && typeof active.scrollIntoView === "function") {
      try {
        active.scrollIntoView({ inline: "center", block: "nearest", behavior: "instant" });
      } catch {
        active.scrollIntoView({ inline: "center", block: "nearest" });
      }
    }
  };

  const attachPageAwareChatContext = () => {
    const sheet = document.getElementById("chat-sheet");
    if (!sheet) return;
    const chip = sheet.querySelector('[data-chat-role="context"]');
    const nameEl = sheet.querySelector('[data-chat-role="context-name"]');
    if (!chip || !nameEl) return;
    // Do not overwrite an entity context the server already attached (e.g. track/playlist page)
    if (chip.getAttribute("data-chat-context-kind")) return;
    const path = window.location.pathname || "/";
    const labels = {
      "/": "Dashboard overview",
      "/dashboard": "Dashboard overview",
      "/insights": "Insights & listening analytics",
      "/recommend": "Recommendations & sliders",
      "/history": "Playback history",
      "/library": "Library & playlists",
      "/memory": "Hindsight memory vault",
      "/explore": "Explore listening trends",
      "/visualizer": "Audio visualizer",
      "/compatibility": "Taste Blend",
    };
    const label = labels[path];
    if (!label) return;
    let detail = label;
    if (path === "/recommend") {
      const nov = document.getElementById("fy-novelty");
      const div = document.getElementById("fy-diversity");
      if (nov && div) {
        detail = `Recommend (Novelty ${nov.value}%, Diversity ${div.value}%)`;
      }
    }
    chip.setAttribute("data-chat-context-kind", "page");
    chip.setAttribute("data-chat-context-label", detail);
    chip.setAttribute("data-chat-context-reference", path);
    nameEl.textContent = detail;
    chip.hidden = false;
  };

  const initShell = () => {
    initDevMode();
    initSidebarCollapse();
    initQueryInfoHover();
    ensureScrollTopButton();
    syncHeaderScrolled(window.scrollY);
    markAll();
    scrollActiveSectionIntoView();
    attachPageAwareChatContext();
    attachPlayerObserver();
    syncPlayerClearance();
    syncSheetState();
    syncSegmentedPills();
    syncStaggerIndices();
  };

  if (document.readyState !== "loading") {
    initShell();
  } else {
    document.addEventListener("DOMContentLoaded", initShell);
  }
  // Fragments (HTMX) replace the strips on some pages.
  document.addEventListener("htmx:afterSwap", initShell);
})();
