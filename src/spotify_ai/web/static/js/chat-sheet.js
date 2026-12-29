/**
 * F-1 · the chat sheet's chrome.
 *
 * ``chat.js`` owns the conversation; this file owns the layer's *behaviour as a
 * layer*, and nothing else:
 *
 * * the **trigger** — a real button on every page, the Ctrl/Cmd+K shortcut, and
 *   a swipe up on the pill, all three through one function;
 * * the **gesture on a track row** — a swipe opens the sheet pre-seeded with
 *   that track's context (name, artist, id), the same act as the row's own
 *   "Ask about this track" button;
 * * the **scroll it restores** — the layer does not lock the page, and closing
 *   it puts the page back exactly where it was.  A sheet that leaves the page
 *   scrolled to the top is the bug this is here to not have: the position is
 *   taken before the sheet opens and handed back on close, whatever happened
 *   inside the sheet's own transcript.
 * * **Escape** closes it, and the caret goes back to whatever had it.
 *
 * State the tests read: ``data-chat-sheet="open"`` on ``<body>``,
 * ``data-chat-scroll-at-open`` / ``data-chat-scroll-restored`` on the sheet,
 * and ``data-chat-seed*`` when a row seeded it.  The chat sheet is *not* modal
 * (``aria-modal="false"``): the page behind it stays alive, which is the whole
 * point of the assistant being a layer rather than a page.
 */

(function () {
  "use strict";

  /** A swipe has to travel this far before it counts as a gesture, not a tap. */
  var SWIPE_MIN = 40;

  var sheet = null;
  var trigger = null;
  var savedScrollY = 0;
  var savedFocus = null;
  var drag = null;

  function surface() {
    if (!window.SpotifyChat) return null;
    return window.SpotifyChat.sheet() || window.SpotifyChat.page();
  }

  function isOpen() {
    return !!sheet && sheet.hidden === false;
  }

  /** One gesture: open it, or put it away. */
  function toggle() {
    if (isOpen()) close();
    else open();
  }

  /**
   * Open the layer.
   *
   * @param {object} [options]
   * @param {string} [options.question] — pre-fill the composer and ask it
   * @param {object} [options.track] — ``{id, name, artist}``: the context the
   *   seed came from, kept on the sheet so it is readable without a browser
   */
  function open(options) {
    var opts = options || {};
    if (!sheet) return null;

    if (!isOpen()) {
      savedScrollY = window.scrollY || window.pageYOffset || 0;
      savedFocus = document.activeElement;
      sheet.hidden = false;
      sheet.setAttribute("data-chat-scroll-at-open", String(savedScrollY));
      document.body.setAttribute("data-chat-sheet", "open");
      if (trigger) trigger.setAttribute("aria-expanded", "true");
      // history.replaceState would make the sheet a URL; it is a layer, not a
      // destination, so the address bar is left alone.
    }

    var chat = surface();
    if (!chat) return null;
    if (opts.context && opts.context.label && sheet) {
      var ctxEl = sheet.querySelector('[data-chat-role="context"]');
      var ctxName = sheet.querySelector('[data-chat-role="context-name"]');
      if (ctxEl && ctxName) {
        ctxEl.setAttribute("data-chat-context-kind", opts.context.kind || "surface");
        ctxEl.setAttribute("data-chat-context-label", opts.context.label);
        ctxEl.hidden = false;
        ctxName.textContent = opts.context.label;
      }
    }
    var fullLink = sheet && sheet.querySelector('[data-chat-role="open-fullscreen"]');
    if (fullLink) {
      var syncFullHref = function () {
        var liveTid =
          (chat && typeof chat.threadId === "function" && chat.threadId()) ||
          sheet.getAttribute("data-chat-thread-id") ||
          "";
        var liveInput = chat && chat.root && chat.root.querySelector('[data-chat-role="input"]');
        var livePrompt =
          (liveInput && liveInput.value ? liveInput.value.trim() : "") ||
          (sheet.getAttribute("data-chat-seed") || "").trim();
        var params = new URLSearchParams();
        if (liveTid) params.set("thread", liveTid);
        if (livePrompt && !(chat && chat.state && chat.state.turns && chat.state.turns.length)) {
          params.set("q", livePrompt);
        }
        var qs = params.toString();
        fullLink.setAttribute("href", qs ? "/?" + qs : "/");
      };
      syncFullHref();
      if (!fullLink.getAttribute("data-v7-handoff-bound")) {
        fullLink.setAttribute("data-v7-handoff-bound", "1");
        fullLink.addEventListener("click", syncFullHref);
      }
    }
    if (opts.question) {
      seed(chat, opts.question, opts.track);
    } else {
      chat.activate();
    }
    return chat;
  }

  /** Pre-seed the composer from a row and ask it. */
  function seed(chat, question, track) {
    var input = chat.root.querySelector('[data-chat-role="input"]');
    if (input) {
      var prevDraft = (input.value || "").trim();
      if (prevDraft && prevDraft !== String(question || "").trim()) {
        try {
          window.sessionStorage.setItem("spotify_chat_stashed_draft", prevDraft);
        } catch (_) {
          /* ignore storage quota errors */
        }
      }
      input.value = question;
      input.dispatchEvent(new Event("input", { bubbles: true }));
    }
    if (sheet) {
      sheet.setAttribute("data-chat-seed", question);
      if (track) {
        sheet.setAttribute("data-chat-seed-id", track.trackId || track.id || "");
        sheet.setAttribute("data-chat-seed-artist-id", track.artistId || "");
        sheet.setAttribute("data-chat-seed-name", track.trackName || track.name || "");
        sheet.setAttribute("data-chat-seed-artist", track.artistName || track.artist || "");
      }
    }
    if (chat && typeof chat.setTrackContext === "function" && track) {
      chat.setTrackContext(track);
    }
    chat.ask(question, track);
  }

  /** Close the layer and give the page back the scroll position it had. */
  function close() {
    if (!sheet || !isOpen()) return;
    sheet.hidden = true;
    document.body.removeAttribute("data-chat-sheet");
    if (trigger) trigger.setAttribute("aria-expanded", "false");
    window.scrollTo(0, savedScrollY);
    sheet.setAttribute("data-chat-scroll-restored", String(savedScrollY));
    // The caret goes back where it was — and when it *was* nowhere (the sheet
    // was opened with the keyboard shortcut from the body), it goes to the
    // trigger, so closing never leaves the caret on nothing at all.
    var target = savedFocus;
    if (!target || target === document.body || typeof target.focus !== "function") {
      target = trigger;
    }
    if (target && typeof target.focus === "function") target.focus();
  }

  // ── Gestures ───────────────────────────────────────────────────────────

  /** The question a track row asks on the owner's behalf. */
  function trackQuestion(name, artist) {
    if (name && artist) {
      return (
        'Tell me about "' +
        name +
        '" by ' +
        artist +
        " — when did I listen to it, and how much?"
      );
    }
    if (name) return 'Tell me about "' + name + '".';
    return "";
  }

  /** Open the sheet from a track row — the swipe and the button both land here. */
  function seedFrom(values) {
    var name = values.trackName || values.name || "";
    var artist = values.artistName || values.artist || "";
    var question = trackQuestion(name, artist);
    if (!question) return;
    open({ question: question, track: values });
  }

  function seedFromRow(row) {
    var trackId = row.getAttribute("data-track-seed-id") || row.getAttribute("data-track-id") || "";
    var artistId = row.getAttribute("data-track-seed-artist-id") || row.getAttribute("data-artist-id") || "";
    var trackName = row.getAttribute("data-track-seed-name") || row.getAttribute("data-track-name") || "";
    var artistName = row.getAttribute("data-track-seed-artist") || row.getAttribute("data-track-artist") || "";
    seedFrom({
      trackId: trackId,
      artistId: artistId,
      trackName: trackName,
      artistName: artistName,
      id: trackId,
      name: trackName,
      artist: artistName,
    });
  }

  function seedFromAsk(button) {
    var trackId = button.getAttribute("data-track-id") || "";
    var artistId = button.getAttribute("data-artist-id") || "";
    var trackName = button.getAttribute("data-track-name") || "";
    var artistName = button.getAttribute("data-track-artist") || "";
    seedFrom({
      trackId: trackId,
      artistId: artistId,
      trackName: trackName,
      artistName: artistName,
      id: trackId,
      name: trackName,
      artist: artistName,
    });
  }

  function onPointerDown(event) {
    if (event.button && event.button !== 0) return;
    var target = event.target;
    if (!target || typeof target.closest !== "function") return;
    var row = target.closest("[data-track-actions]");
    if (row) {
      drag = { kind: "row", x: event.clientX, y: event.clientY, node: row };
      return;
    }
    var pill = target.closest("[data-chat-open]");
    if (pill) drag = { kind: "trigger", x: event.clientX, y: event.clientY, node: pill };
  }

  function onPointerUp(event) {
    if (!drag) return;
    var dx = event.clientX - drag.x;
    var dy = event.clientY - drag.y;
    var gesture = drag;
    drag = null;
    if (gesture.kind === "row") {
      // A mostly-horizontal swipe along the row.  Vertical swipes belong to
      // the page's own scrolling, and a tap is a tap: only a deliberate
      // movement counts.
      if (Math.abs(dx) >= SWIPE_MIN && Math.abs(dx) > Math.abs(dy)) {
        seedFromRow(gesture.node);
      }
      return;
    }
    // Swiping the pill upwards opens the layer — the phone gesture, no reach.
    if (dy <= -SWIPE_MIN) open();
  }

  function questionFromAskLink(link) {
    var q = link.getAttribute("data-ask-question");
    if (q) return q;
    var href = link.getAttribute("href") || "";
    try {
      var parsed = new URL(href, window.location.origin);
      return parsed.searchParams.get("q") || "";
    } catch (_err) {
      return "";
    }
  }

  function onClick(event) {
    var target = event.target;
    if (!target || typeof target.closest !== "function") return;
    var ask = target.closest("[data-track-ask]");
    if (ask) {
      seedFromAsk(ask);
      return;
    }
    var askLink = target.closest("[data-ask-chat]");
    if (askLink && sheet) {
      var question = questionFromAskLink(askLink);
      if (question) {
        event.preventDefault();
        var ctxKind = askLink.getAttribute("data-ask-context-kind") || "";
        var ctxLabel = askLink.getAttribute("data-ask-context-label") || "";
        open({
          question: question,
          context: ctxLabel ? { kind: ctxKind || "surface", label: ctxLabel } : null,
        });
        return;
      }
    }
    var exploreBtn = target.closest("[data-chat-explore]");
    if (exploreBtn && sheet) {
      event.preventDefault();
      var exKind = exploreBtn.getAttribute("data-chat-explore-kind") || "insight";
      var exLabel = exploreBtn.getAttribute("data-chat-explore-label") || "";
      var exRef = exploreBtn.getAttribute("data-chat-explore-reference") || "";
      var exPrompt = exploreBtn.getAttribute("data-chat-explore-prompt") || "";
      open({
        question: exPrompt || undefined,
        context: exLabel
          ? { kind: exKind, label: exLabel, reference: exRef || exLabel }
          : null,
      });
      return;
    }
    if (target.closest("[data-chat-open]")) toggle();
  }

  function onKeyDown(event) {
    if (event.defaultPrevented) return;
    if ((event.metaKey || event.ctrlKey) && event.key && event.key.toLowerCase() === "k") {
      event.preventDefault();
      toggle();
      return;
    }
    if (event.key === "Escape" && isOpen()) close();
  }

  /**
   * L2 · keep the composer above the on-screen keyboard.
   *
   * A phone keyboard does not resize the layout viewport, only
   * ``visualViewport`` — so ``100dvh`` and ``bottom: 0`` leave the field behind
   * the keys.  The measured difference becomes one custom property the sheet's
   * CSS consumes, and the transcript is scrolled to its end so the caret's
   * line is visible rather than hidden under the keyboard.
   *
   * Silent when there is no ``visualViewport`` (older engines keep the CSS
   * fallback, which is simply the unshifted layout).
   */
  function watchViewport() {
    var vv = window.visualViewport;
    if (!vv || !sheet) return;
    var lastInset = -1;
    var vpRaf = 0;
    function apply() {
      vpRaf = 0;
      if (!isOpen() && lastInset === 0) return;
      var inset = Math.max(
        0,
        Math.round(window.innerHeight - vv.height - vv.offsetTop)
      );
      if (inset === lastInset) return;
      lastInset = inset;
      // Below a small inset the difference is a URL bar, not a keyboard: do not lift
      // the sheet for chrome the browser already accounts for.
      var keyboard = inset > 80;
      sheet.style.setProperty("--chat-sheet-keyboard-inset", inset + "px");
      sheet.setAttribute("data-chat-keyboard", keyboard ? "open" : "closed");
      if (keyboard && isOpen()) {
        var messages = sheet.querySelector('[data-chat-role="messages"]');
        if (messages) messages.scrollTop = messages.scrollHeight;
      }
    }
    function scheduleApply() {
      if (vpRaf) return;
      vpRaf = window.requestAnimationFrame(apply);
    }
    vv.addEventListener("resize", scheduleApply, { passive: true });
    vv.addEventListener("scroll", scheduleApply, { passive: true });
    apply();
  }

  function bind() {
    sheet = document.querySelector('[data-chat-surface="sheet"]');
    trigger = document.querySelector("[data-chat-open]");
    watchViewport();

    // The listeners are attached even on a page with no sheet (``/chat`` is a
    // chat surface itself): the row gestures and the shortcut then land on
    // whatever surface exists, and ``open()`` is a no-op when there is none.
    document.addEventListener("click", onClick);
    document.addEventListener("keydown", onKeyDown);
    document.addEventListener("pointerdown", onPointerDown, { passive: true });
    document.addEventListener("pointerup", onPointerUp, { passive: true });

    if (!sheet) return;
    var closeBtn = sheet.querySelector('[data-chat-role="close"]');
    if (closeBtn) closeBtn.addEventListener("click", close);
  }

  /** The layer's public handle — also what a test (or a page) drives it with. */
  window.SpotifyChatSheet = {
    open: open,
    close: close,
    toggle: toggle,
    isOpen: isOpen,
    seedFromRow: seedFromRow,
    trackQuestion: trackQuestion,
    surface: surface,
    scrollAtOpen: function () {
      return savedScrollY;
    },
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bind);
  } else {
    bind();
  }
})();
