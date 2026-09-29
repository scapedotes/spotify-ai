/* =========================================================================
   Spotify AI Analytics — the connection state (roadmap item B-4)
   =========================================================================
   Roadmap B-4 asks for "a visible connection state".  The server renders that
   state on every page (``templates/partials/_connection_status.html``) and, by
   the time this script runs, the answer it rendered — "online" — is only a
   statement about the past.  This is the half that can notice it changed.

   What it does, and nothing more:

     · ``navigator.onLine`` plus the ``online``/``offline`` events decide the
       state.  There is no polling and no heartbeat: a request that is not made
       cannot be missed, and a heartbeat is a request the phone pays for.
     · the state is written to ``<html data-connection-state>`` and to the
       status element, so CSS and a test can both read it.
     · while offline, EVERY ``[data-surface]`` element is marked
       ``data-stale="true"``.  The numbers on screen are the numbers from before
       the connection dropped; marking them is what keeps the page honest
       instead of letting a stale figure pass for a live one.  The mark is the
       machine-readable half, the status line is the readable one.
     · ``connection:change`` is dispatched on ``document`` so a later feature can
       react without re-reading ``navigator.onLine`` itself.

   It never hides, empties or rewrites a surface's data: losing the network does
   not mean the last reading was wrong, it means it is old, and saying so is the
   whole job.
   ========================================================================= */

(function () {
  var OFFLINE_LABEL = 'You are offline';
  var OFFLINE_DETAIL =
    'Showing what was loaded before the connection dropped; nothing here is live.';
  var ONLINE_LABEL = 'Connected — live data';

  var root = document.documentElement;
  var status = document.getElementById('connection-status');
  var label = status && status.querySelector('[data-connection-label]');
  var detail = status && status.querySelector('[data-connection-detail]');

  function markSurfaces(stale) {
    var surfaces = document.querySelectorAll('[data-surface]');
    for (var i = 0; i < surfaces.length; i += 1) {
      if (stale) {
        surfaces[i].setAttribute('data-stale', 'true');
      } else {
        surfaces[i].removeAttribute('data-stale');
      }
    }
  }

  function applyState(state) {
    var offline = state === 'offline';
    root.setAttribute('data-connection-state', state);
    if (status) {
      status.setAttribute('data-connection-state', state);
    }
    if (label) {
      label.textContent = offline ? OFFLINE_LABEL : ONLINE_LABEL;
    }
    if (detail) {
      detail.textContent = offline ? OFFLINE_DETAIL : '';
    }
    markSurfaces(offline);
    document.dispatchEvent(
      new CustomEvent('connection:change', { detail: { state: state } })
    );
  }

  function currentState() {
    return navigator.onLine === false ? 'offline' : 'online';
  }

  window.addEventListener('online', function () {
    applyState(currentState());
  });
  window.addEventListener('offline', function () {
    applyState(currentState());
  });

  /* One pass on load: a page that was opened while the radio was already down
     arrives with the server's "online" in its markup, and this corrects it
     without waiting for an event that will never fire. */
  applyState(currentState());

  /* A surface swapped in by HTMX while offline is stale too, so re-mark after
     every swap rather than only at load. */
  document.addEventListener('htmx:afterSwap', function () {
    if (currentState() === 'offline') {
      markSurfaces(true);
    }
  });
})();
