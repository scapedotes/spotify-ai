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
  const IDLE_MS = 260;
  let lastY = window.scrollY;
  let ticking = false;
  let idleTimer = 0;
  let typing = false;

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

  document.addEventListener(
    "scroll",
    (event) => {
      const target = event.target;
      if (target instanceof HTMLElement && target.matches(STRIP_SELECTOR)) {
        markStrip(target);
      }
    },
    true,
  );

  window.addEventListener("resize", markAll, { passive: true });
  if (document.readyState !== "loading") {
    markAll();
  } else {
    document.addEventListener("DOMContentLoaded", markAll);
  }
  // Fragments (HTMX) replace the strips on some pages.
  document.addEventListener("htmx:afterSwap", markAll);
})();
