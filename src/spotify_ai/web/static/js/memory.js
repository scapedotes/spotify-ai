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

  var CATEGORIES = {
    behavioral_pattern: { label: 'Behavioral pattern', kind: 'behavioral-pattern' },
    observation: { label: 'Observation', kind: 'observation' },
    preference: { label: 'Preference', kind: 'preference' },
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
    category: category,
    esc: esc,
    menu: menu,
    states: states,
  };
})();
