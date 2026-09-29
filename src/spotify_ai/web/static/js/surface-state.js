/* =========================================================================
   Spotify AI Analytics — the four-state contract, client half (B-4)
   =========================================================================
   Every data surface renders ``data-surface`` and ``data-surface-state``
   (``templates/_macros.html``, ``web/surfaces.py``).  The server can resolve
   ``ready``, ``empty`` and — when its startup probe already failed — ``error``.
   It cannot resolve two of the four:

     ``loading``  a fragment request is in flight
     ``error``    the request failed (radio dropped, server 500, timeout)

   Both are this script's job, and it is the only place either can happen: by
   the time the browser knows a request failed, the response that would have
   carried the state has already been rendered.

   The rule it enforces is the one the surfaces' templates state:
   ``loading`` while a request is in flight, and — when the request fails — an
   ``error`` block that says the region could not be read rather than leaving
   the previous content looking current.  A failed fragment is exactly the
   "unexplained blank" roadmap B-4 exists to remove.

   It does NOT invent an empty state on failure: "we could not read it" and
   "there is nothing" are different answers, and only the server knows the
   second one.
   ========================================================================= */

(function () {
  if (!window.htmx) return;

  var ERROR_TITLE = 'Could not load';

  function surfaceOf(element) {
    if (!element) return null;
    if (element.hasAttribute && element.hasAttribute('data-surface')) {
      return element;
    }
    return element.closest ? element.closest('[data-surface]') : null;
  }

  function setState(surface, state) {
    if (surface) {
      surface.setAttribute('data-surface-state', state);
    }
  }

  function errorBlock(surface) {
    var name = surface ? surface.getAttribute('data-surface-label') : null;
    var box = document.createElement('div');
    box.className = 'ui-surface-state ui-surface-state--error';
    box.setAttribute('data-surface-state', 'error');
    box.setAttribute('role', 'alert');
    var title = document.createElement('span');
    title.className = 'ui-surface-state-title';
    title.textContent = name ? ERROR_TITLE + ' — ' + name : ERROR_TITLE;
    var message = document.createElement('p');
    message.className = 'ui-surface-state-message';
    message.textContent =
      'The server did not answer, so this region could not be read. ' +
      'Reload once you are back online.';
    box.appendChild(title);
    box.appendChild(message);
    return box;
  }

  document.addEventListener('htmx:beforeRequest', function (event) {
    setState(surfaceOf(event.detail.target || event.detail.elt), 'loading');
  });

  function fail(event) {
    var target = event.detail.target || event.detail.elt;
    var surface = surfaceOf(target) || target;
    if (!surface) return;
    setState(surface, 'error');
    /* Replace the region rather than leaving the previous numbers underneath an
       error attribute: a stale figure beside an error message still reads as
       data. */
    while (surface.firstChild) {
      surface.removeChild(surface.firstChild);
    }
    surface.appendChild(errorBlock(surface));
  }

  document.addEventListener('htmx:responseError', fail);
  document.addEventListener('htmx:sendError', fail);
  document.addEventListener('htmx:timeout', fail);

  /* A successful swap brings the surface's own state with it; drop the
     `loading` mark the beforeRequest put there in case the response carried
     none (an endpoint that swapped plain content). */
  document.addEventListener('htmx:afterRequest', function (event) {
    var surface = surfaceOf(event.detail.target || event.detail.elt);
    if (surface && surface.getAttribute('data-surface-state') === 'loading') {
      setState(surface, 'ready');
    }
  });
})();
