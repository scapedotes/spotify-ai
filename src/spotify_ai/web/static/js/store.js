/* =========================================================================
   Hermes store — the one piece of client state the whole shell shares.

   Why this file exists: a persisted debug console needs a *root* mount, and a
   root mount needs state that no page script owns.  Before this, each script
   kept its own flags in its own closure, so a toggle in Settings could not
   reach the header, and the header could not reach the console.  This is the
   smallest thing that fixes that: get / set / subscribe, with an optional
   ``localStorage`` key so a choice survives a reload.

   Deliberately not a framework.  No virtual DOM, no reactivity beyond
   "call the listeners with the new value", because every consumer here is a
   few dozen lines of vanilla JS that already knows how to paint itself.

     Store.get('debugEnabled')          → false by default
     Store.set('debugEnabled', true)    → persists, notifies
     Store.subscribe('debugEnabled', fn) → fn(value, previous) now and later
     Store.toggle('debugEnabled')

   Keys in use: debugEnabled, debugFilter, player, model, surface, threadId.
   ========================================================================= */
(function () {
  "use strict";

  var PREFIX = "hermes:";
  //: Keys that are user *choices* and live on disk.  ``player`` does not: it is
  //: a cache of what Spotify last reported, and a stale one after a reload is
  //: worse than none — the player re-reads /api/spotify/player/state on boot.
  var PERSISTED = {
    debugEnabled: true,
    debugFilter: true,
    debugPosition: true,
    model: true,
    surface: true,
    threadId: true
  };

  var state = Object.create(null);
  var listeners = Object.create(null);

  function read(key) {
    if (key in state) return state[key];
    var fallback;
    if (PERSISTED[key]) {
      try {
        var raw = window.localStorage.getItem(PREFIX + key);
        if (raw !== null) fallback = JSON.parse(raw);
      } catch (err) {
        /* storage disabled or corrupt: the in-memory default stands */
      }
    }
    state[key] = fallback;
    return fallback;
  }

  function write(key, value) {
    state[key] = value;
    if (PERSISTED[key]) {
      try {
        window.localStorage.setItem(PREFIX + key, JSON.stringify(value));
      } catch (err) {
        /* quota or private mode: the value still lives for this page */
      }
    }
  }

  function notify(key, value, previous) {
    var subs = listeners[key];
    if (!subs) return;
    // Copy first: a listener that unsubscribes itself must not skip its peers.
    subs.slice().forEach(function (fn) {
      try {
        fn(value, previous);
      } catch (err) {
        if (window.console && console.error) {
          console.error("[store] listener for " + key + " threw", err);
        }
      }
    });
  }

  var Store = {
    get: function (key, fallback) {
      var value = read(key);
      return value === undefined ? fallback : value;
    },

    set: function (key, value) {
      var previous = read(key);
      if (previous === value) return value;
      write(key, value);
      notify(key, value, previous);
      return value;
    },

    toggle: function (key) {
      return Store.set(key, !Store.get(key, false));
    },

    subscribe: function (key, fn) {
      if (typeof fn !== "function") return function () {};
      (listeners[key] || (listeners[key] = [])).push(fn);
      var current = read(key);
      if (current !== undefined) {
        try {
          fn(current, undefined);
        } catch (err) {
          /* a listener that throws on the initial call must not stop the rest */
        }
      }
      return function unsubscribe() {
        var subs = listeners[key] || [];
        var index = subs.indexOf(fn);
        if (index !== -1) subs.splice(index, 1);
      };
    },

    /** Everything currently known, for the debug console's own dumps. */
    snapshot: function () {
      var out = {};
      Object.keys(state).forEach(function (key) {
        out[key] = state[key];
      });
      return out;
    }
  };

  window.Store = Store;

  // A page script may seed state before this file runs; merge rather than
  // clobber, so ``window.__hermesState`` is additive and never a source of
  // truth that contradicts localStorage.
  if (window.__hermesState && typeof window.__hermesState === "object") {
    Object.keys(window.__hermesState).forEach(function (key) {
      if (!(key in state)) state[key] = window.__hermesState[key];
    });
  }
})();
