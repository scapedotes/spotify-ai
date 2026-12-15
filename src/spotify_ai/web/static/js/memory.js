/* memory.js — presentation module for /memory, the You tab (lane S3).
 *
 * Loaded synchronously from memory.html before the page's own script, which
 * calls into `window.Mem`.  Three things live here because they are the parts
 * the page kept getting wrong rather than the parts that fetch data:
 *
 *   Mem.abs / Mem.rel   — one place that turns an ISO timestamp into the two
 *                         things a reader wants: "Nov 9, 2026 • 23:57" and
 *                         "3 days ago".  Nothing in this file ever joins two
 *                         values without a separator between them.
 *   Mem.category        — the badge vocabulary (label + colour kind) for a raw
 *                         `behavioral_pattern`, so a card never shows the
 *                         database's name for it.
 *   Mem.menu / Mem.states — the `⋯` controller (aria-expanded, focus, Escape,
 *                         outside click) and the loading/empty/error markup.
 *
 * No data is invented here; every string comes from the API or the page.
 */
(function () {
  'use strict';

  var DATE_FMT = new Intl.DateTimeFormat('en-US', {
    month: 'short',
    day: 'numeric',
    year: 'numeric',
  });

  /* The API sends microsecond precision ("…23:58:23.912917Z").  `Date` only
     promises milliseconds, so trim the extra digits before parsing — otherwise
     the sub-second part is at the parser's discretion. */
  function asDate(iso) {
    if (!iso) return null;
    var parsed = new Date(String(iso).replace(/(\.\d{3})\d+/, '$1'));
    return isNaN(parsed.getTime()) ? null : parsed;
  }

  function pad(value) {
    return (value < 10 ? '0' : '') + value;
  }

  /* "Nov 9, 2026 • 23:57" — the absolute stamp, with the bullet the brief asks
     for so it can never fuse with the value beside it. */
  function fmtAbsolute(iso) {
    var when = asDate(iso);
    if (!when) return '';
    return (
      DATE_FMT.format(when) +
      ' \u2022 ' +
      pad(when.getHours()) +
      ':' +
      pad(when.getMinutes())
    );
  }

  /* "just now" / "12 min ago" / "3 days ago" — the coarse reading. */
  function fmtRelative(iso, now) {
    var when = asDate(iso);
    if (!when) return '';
    var seconds = Math.round(((now || Date.now()) - when.getTime()) / 1000);
    if (seconds < 45) return 'just now';
    var minutes = Math.round(seconds / 60);
    if (minutes < 60) return minutes + ' min ago';
    var hours = Math.round(minutes / 60);
    if (hours < 24) return hours + (hours === 1 ? ' hour ago' : ' hours ago');
    var days = Math.round(hours / 24);
    if (days < 7) return days + (days === 1 ? ' day ago' : ' days ago');
    var weeks = Math.round(days / 7);
    if (days < 30) return weeks + (weeks === 1 ? ' week ago' : ' weeks ago');
    var months = Math.round(days / 30);
    if (days < 365) return months + (months === 1 ? ' month ago' : ' months ago');
    var years = Math.round(days / 365);
    return years + (years === 1 ? ' year ago' : ' years ago');
  }

  /* "2 d ago" — the compact relative reading a badge can hold.  The long form
     (Mem.rel, "2 days ago") still reads as a sentence and stays for prose; this
     one is a label, and the absolute stamp sits in its `title`. */
  function fmtAgo(iso, now) {
    var when = asDate(iso);
    if (!when) return '';
    var seconds = Math.round(((now || Date.now()) - when.getTime()) / 1000);
    if (seconds < 60) return 'just now';
    var minutes = Math.round(seconds / 60);
    if (minutes < 60) return minutes + ' m ago';
    var hours = Math.round(minutes / 60);
    if (hours < 24) return hours + ' h ago';
    var days = Math.round(hours / 24);
    if (days < 7) return days + ' d ago';
    var weeks = Math.round(days / 7);
    if (days < 30) return weeks + ' w ago';
    var months = Math.round(days / 30);
    if (days < 365) return months + ' mo ago';
    var years = Math.round(days / 365);
    return years + ' y ago';
  }

  /* ── The two rings ───────────────────────────────────────────────────────
     One arc mechanic, two readings: a full circle for confidence and a half
     circle for sentiment, both on the same radius so they line up in the card's
     head.  The geometry is fixed (r=28) — the arc length is a constant, not a
     measurement — and the drawn length is a CSS custom property, so the
     stylesheet can animate the draw-in and reduce it for prefers-reduced-motion
     without this file knowing either. */
  var RING_R = 28;
  var RING_C = 2 * Math.PI * RING_R; /* 175.93 — the full circle's length */
  var HALF_C = Math.PI * RING_R; /* 87.96 — the half circle's length */

  /* A value as a clamped [0, 1] ratio, or null when it is not a number. */
  function ratio(value) {
    if (value === null || value === undefined || value === '') return null;
    var number = Number(value);
    if (!isFinite(number)) return null;
    return Math.max(0, Math.min(1, number));
  }

  function ring(value) {
    var v = ratio(value);
    var known = v !== null;
    var pct = known ? Math.round(v * 100) : null;
    var aria = known ? 'Confidence ' + pct + ' percent' : 'Confidence unknown';
    return (
      '<svg class="mem-ring' + (known ? '' : ' is-unknown') + '"' +
      ' data-testid="hindsight-ring" viewBox="0 0 64 64" role="img"' +
      ' aria-label="' + esc(aria) + '">' +
      '<circle class="mem-ring-track" cx="32" cy="32" r="' + RING_R + '"' +
        ' stroke-width="5"/>' +
      (known
        ? '<circle class="mem-ring-arc" cx="32" cy="32" r="' + RING_R + '"' +
          ' stroke-width="5" stroke-linecap="round"' +
          ' style="--dash-shell:' + RING_C.toFixed(2) +
          ';--dash-offset:' + (RING_C * (1 - v)).toFixed(2) + '"' +
          ' transform="rotate(-90 32 32)"/>'
        : '') +
      '<text class="mem-ring-label" x="32" y="32" text-anchor="middle"' +
      ' dominant-baseline="central">' + esc(known ? pct + '%' : '\u2014') + '</text>' +
      '</svg>'
    );
  }

  function halfRing(value) {
    var v = ratio(value);
    var known = v !== null;
    var aria = known
      ? 'Sentiment ' + Math.round(v * 100) + ' percent'
      : 'Sentiment unknown';
    // The half ring reads at a glance only if its colour is one: positive is
    // the accent's success green, a downbeat session is the danger red, and the
    // middle band stays neutral so a 0.5 does not claim a feeling it lacks.
    var tone = !known ? ' is-unknown' : v >= 0.65 ? ' is-high' : v <= 0.35 ? ' is-low' : ' is-mid';
    return (
      '<svg class="mem-sentiment' + tone + '"' +
      ' viewBox="0 0 64 34" role="img" aria-label="' + esc(aria) + '">' +
      '<path class="mem-sentiment-track" d="M4 30A28 28 0 0 1 60 30"' +
        ' stroke-width="5" stroke-linecap="round"/>' +
      (known
        ? '<path class="mem-sentiment-arc" d="M4 30A28 28 0 0 1 60 30"' +
          ' stroke-width="5" stroke-linecap="round"' +
          ' style="--dash-shell:' + HALF_C.toFixed(2) +
          ';--dash-offset:' + (HALF_C * (1 - v)).toFixed(2) + '"/>'
        : '') +
      '</svg>'
    );
  }

  var CATEGORIES = {
    behavioral_pattern: { label: 'Behavioral pattern', kind: 'behavioral-pattern' },
    observation: { label: 'Observation', kind: 'observation' },
    preference: { label: 'Preference', kind: 'preference' },
    sentimental: { label: 'Sentimental', kind: 'sentimental' },
  };

  /* A type this page has never heard of is still readable: the raw name is
     humanised, and it wears the neutral badge rather than a wrong colour. */
  function category(raw) {
    var key = String(raw == null ? '' : raw).trim().toLowerCase();
    if (CATEGORIES[key]) return CATEGORIES[key];
    var label = key
      ? key.replace(/[_-]+/g, ' ').replace(/^./, function (c) { return c.toUpperCase(); })
      : 'Memory';
    return { label: label, kind: 'neutral' };
  }

  function esc(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  /* ── The ⋯ menu ──────────────────────────────────────────────────────────
     One open at a time.  Opening moves focus to the first item, Escape closes
     and returns focus to the button that opened it, and any click that is
     neither on the trigger nor inside an open menu closes it. */
  var menu = {
    _trigger: null,

    init: function () {
      document.addEventListener('click', function (event) {
        var trigger = event.target.closest('.mem-menu-btn');
        if (trigger) {
          event.preventDefault();
          menu.toggle(trigger);
          return;
        }
        if (event.target.closest('.mem-menu')) return;
        menu.close();
      });
      document.addEventListener('keydown', function (event) {
        if (event.key === 'Escape' && document.querySelector('.mem-menu.is-open')) {
          event.preventDefault();
          menu.close(true);
        }
      });
    },

    toggle: function (trigger) {
      var open = trigger.getAttribute('aria-expanded') === 'true';
      menu.close();
      if (!open) menu.open(trigger);
    },

    open: function (trigger) {
      var panel = document.getElementById(trigger.getAttribute('aria-controls'));
      if (!panel) return;
      trigger.setAttribute('aria-expanded', 'true');
      panel.hidden = false;
      panel.classList.add('is-open');
      menu._trigger = trigger;
      // Belt for engines without :has(): the host card joins the flag, so the
      // lifted stacking context can be done without a sibling card hazing over
      // the part of the menu that hangs past it.
      var host = panel.closest('.mem-card');
      if (host) host.classList.add('has-open-menu');
      // A card near the bottom of the viewport put the menu's last item under the
      // tab bar ("Delete" sat 3px past the fold at 390x844), so measure where the
      // panel actually landed and hang it upwards when it does not fit below.
      panel.classList.remove('is-open-up');
      var rect = panel.getBoundingClientRect();
      var fitsBelow = rect.bottom <= window.innerHeight - 8;
      var onScreen = rect.top >= 0;
      if (onScreen && !fitsBelow) panel.classList.add('is-open-up');
      var first = panel.querySelector('[role="menuitem"]');
      if (first) first.focus({ preventScroll: true });
    },

    close: function (returnFocus) {
      var panels = document.querySelectorAll('.mem-menu.is-open');
      for (var i = 0; i < panels.length; i++) {
        panels[i].classList.remove('is-open');
        panels[i].classList.remove('is-open-up');
        panels[i].hidden = true;
      }
      var triggers = document.querySelectorAll('.mem-menu-btn[aria-expanded="true"]');
      for (var j = 0; j < triggers.length; j++) {
        triggers[j].setAttribute('aria-expanded', 'false');
      }
      var openCards = document.querySelectorAll('.mem-card.has-open-menu');
      for (var k = 0; k < openCards.length; k++) {
        openCards[k].classList.remove('has-open-menu');
      }
      if (returnFocus && menu._trigger) menu._trigger.focus({ preventScroll: true });
      menu._trigger = null;
    },
  };

  /* ── Loading / empty / error ───────────────────────────────────────────── */
  var states = {
    skeleton: function (count) {
      var cards = [];
      for (var i = 0; i < count; i++) {
        cards.push(
          '<div class="mem-card mem-card--skeleton" aria-hidden="true">' +
            '<div class="skeleton mem-sk mem-sk--badges"></div>' +
            '<div class="skeleton mem-sk mem-sk--line"></div>' +
            '<div class="skeleton mem-sk mem-sk--line-short"></div>' +
            '<div class="skeleton mem-sk mem-sk--meta"></div>' +
            '</div>'
        );
      }
      return cards.join('');
    },

    empty: function (title, body, actionHtml) {
      return (
        '<div class="empty-state mem-empty">' +
        '<h2>' + esc(title) + '</h2>' +
        '<p>' + esc(body) + '</p>' +
        (actionHtml || '') +
        '</div>'
      );
    },

    error: function (message) {
      return (
        '<div class="empty-state mem-empty mem-empty--error" role="alert">' +
        '<h2>The memories did not load</h2>' +
        '<p>' + esc(message || 'The memory API did not answer.') + '</p>' +
        '<button class="ui-btn ui-btn-secondary mem-retry" type="button" id="mem-retry">Try again</button>' +
        '</div>'
      );
    },
  };

  window.Mem = {
    abs: fmtAbsolute,
    rel: fmtRelative,
    ago: fmtAgo,
    ratio: ratio,
    ring: ring,
    halfRing: halfRing,
    category: category,
    esc: esc,
    menu: menu,
    states: states,
  };
})();
