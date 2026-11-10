/* =========================================================================
   Spotify AI Analytics — PWA install layer (lane L1)
   =========================================================================
   Three jobs, and no fourth:

     1. hold the browser's own install offer.  `beforeinstallprompt` is fired
        only when the browser has decided the app is installable; we capture it,
        keep the event, and draw a card so the offer is reachable from inside
        the app rather than buried in a browser menu.  The card is drawn *only*
        from that event — there is no timer, no heuristic and no fake prompt.
     2. tell an iOS Safari owner what to do instead.  iOS fires no
        `beforeinstallprompt` at all, so a card there would be a lie; a
        one-line "Share → Add to Home Screen" hint is the honest equivalent.
     3. keep the service worker healthy: register it, look for a new version on
        load, and hand a waiting worker the `SKIP_WAITING` message.

   Everything is guarded: no `window.HermesDebug`, no `localStorage`, no
   `serviceWorker` in this browser, and this file still must not throw — it is
   deferred on every page, and a PWA is an enhancement to a working app.

   Public surface: ``window.HermesPWA = { register, installPromptAvailable,
   install, refresh }``.  Defined once; a second load of this script is a no-op.
   ========================================================================= */

(function () {
  'use strict';

  if (window.HermesPWA) return;

  var DISMISS_KEY = 'hermes:pwaInstallDismissed';
  var APP_NAME = 'Spotify AI';
  var deferredPrompt = null;
  var registration = null;
  var card = null;

  /* ── logging: the debug console, when it is there ───────────────────── */

  function log(message, detail) {
    try {
      if (window.HermesDebug && typeof window.HermesDebug.log === 'function') {
        window.HermesDebug.log('api', 'pwa: ' + message, detail);
      }
    } catch (error) {
      /* the console is an enhancement too */
    }
  }

  /* ── storage: private mode throws on setItem ────────────────────────── */

  function wasDismissed() {
    try {
      return window.localStorage.getItem(DISMISS_KEY) === '1';
    } catch (error) {
      return false;
    }
  }

  function rememberDismissal() {
    try {
      window.localStorage.setItem(DISMISS_KEY, '1');
    } catch (error) {
      /* not remembering is better than throwing */
    }
  }

  function forgetDismissal() {
    try {
      window.localStorage.removeItem(DISMISS_KEY);
    } catch (error) {
      /* nothing to forget */
    }
  }

  /* ── where the card goes ────────────────────────────────────────────────
     `partials/_pwa_head.html` ships the slot inside a <template>, because that
     partial is injected into <head> and a live <div> there would end <head>
     early.  Mount it once, at the end of <body>, and reuse it afterwards. */

  function mountSlot() {
    var slot = document.getElementById('pwa-install-slot');
    if (slot) {
      slot.classList.add('pwa-install-slot');
      return slot;
    }

    var template = document.getElementById('pwa-install-slot-template');
    if (template && template.content && document.body) {
      var fragment = document.importNode(template.content, true);
      document.body.appendChild(fragment);
      slot = document.getElementById('pwa-install-slot');
      if (slot) {
        slot.classList.add('pwa-install-slot');
        log('install slot mounted from template');
        return slot;
      }
    }

    if (!document.body) return null;
    slot = document.createElement('div');
    slot.id = 'pwa-install-slot';
    slot.className = 'pwa-install-slot';
    slot.setAttribute('data-testid', 'pwa-install-slot');
    document.body.appendChild(slot);
    log('install slot created (template missing)');
    return slot;
  }

  /* ── is this a home-screen launch already? ──────────────────────────── */

  function isStandalone() {
    try {
      if (window.matchMedia && window.matchMedia('(display-mode: standalone)').matches) {
        return true;
      }
    } catch (error) {
      /* matchMedia unsupported: fall through */
    }
    return navigator.standalone === true;
  }

  /* iOS Safari: no `beforeinstallprompt`, and the only route is the Share
     sheet.  Chrome/Firefox on iOS are excluded on purpose — their share sheet
     has no "Add to Home Screen", so the hint would be wrong there. */
  function isIosSafari() {
    var ua = navigator.userAgent || '';
    var isIos = /iPad|iPhone|iPod/.test(ua) ||
      (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
    if (!isIos) return false;
    return /Safari/.test(ua) && !/CriOS|FxiOS|EdgiOS|OPiOS|GSA/.test(ua);
  }

  /* ── the install card ───────────────────────────────────────────────── */

  function removeCard() {
    if (card && card.parentNode) card.parentNode.removeChild(card);
    card = null;
  }

  function buildCard(slot) {
    var element = document.createElement('div');
    element.className = 'pwa-install-card';
    element.setAttribute('role', 'region');
    element.setAttribute('aria-label', 'Install ' + APP_NAME);
    element.setAttribute('data-testid', 'pwa-install-card');

    var text = document.createElement('div');
    text.className = 'pwa-install-text';

    var title = document.createElement('p');
    title.className = 'pwa-install-title';
    title.textContent = 'Install ' + APP_NAME;
    text.appendChild(title);

    var body = document.createElement('p');
    body.className = 'pwa-install-body';
    body.textContent =
      'Opens full screen from your home screen, and keeps the shell when you are offline.';
    text.appendChild(body);

    var actions = document.createElement('div');
    actions.className = 'pwa-install-actions';

    var accept = document.createElement('button');
    accept.type = 'button';
    accept.className = 'ui-btn ui-btn-primary pwa-install-accept';
    accept.textContent = 'Install';
    accept.addEventListener('click', function () {
      api.install();
    });

    var dismiss = document.createElement('button');
    dismiss.type = 'button';
    dismiss.className = 'ui-btn ui-btn-ghost pwa-install-dismiss';
    dismiss.textContent = 'Not now';
    dismiss.addEventListener('click', function () {
      rememberDismissal();
      removeCard();
      log('install card dismissed by owner');
    });

    actions.appendChild(accept);
    actions.appendChild(dismiss);
    element.appendChild(text);
    element.appendChild(actions);
    slot.appendChild(element);
    card = element;
    log('install card rendered');
    return element;
  }

  function renderInstallCard() {
    if (isStandalone() || wasDismissed()) return;
    var slot = mountSlot();
    if (!slot || card) return;
    buildCard(slot);
  }

  /* iOS gets a hint, not a card: there is no prompt to call. */
  function renderIosHint() {
    if (isStandalone() || wasDismissed()) return;
    var slot = mountSlot();
    if (!slot || card) return;

    var element = document.createElement('div');
    element.className = 'pwa-install-hint';
    element.setAttribute('data-testid', 'pwa-ios-install-hint');

    var text = document.createElement('p');
    text.className = 'pwa-install-hint-text';
    text.textContent = 'Add to Home Screen: tap Share, then "Add to Home Screen".';
    element.appendChild(text);

    var dismiss = document.createElement('button');
    dismiss.type = 'button';
    dismiss.className = 'ui-btn ui-btn-ghost pwa-install-dismiss';
    dismiss.textContent = 'Dismiss';
    dismiss.setAttribute('aria-label', 'Dismiss the Add to Home Screen hint');
    dismiss.addEventListener('click', function () {
      rememberDismissal();
      removeCard();
      log('iOS hint dismissed by owner');
    });
    element.appendChild(dismiss);

    slot.appendChild(element);
    card = element;
    log('iOS add-to-home-screen hint rendered');
  }

  /* ── service worker ─────────────────────────────────────────────────── */

  function register() {
    if (!('serviceWorker' in navigator) || !window.isSecureContext) {
      log('service worker unavailable (no API or insecure context)');
      return Promise.resolve(null);
    }
    return navigator.serviceWorker
      .register('/sw.js', { updateViaCache: 'none' })
      .then(function (registered) {
        registration = registered;
        log('service worker registered', { scope: registered.scope });
        watchForUpdate(registered);
        return registered;
      })
      .catch(function (error) {
        log('service worker registration failed', String(error));
        return null;
      });
  }

  function watchForUpdate(worker) {
    function promote(waiting) {
      if (!waiting) return;
      log('a new service worker is waiting; asking it to activate');
      try {
        waiting.postMessage({ type: 'SKIP_WAITING' });
      } catch (error) {
        log('could not message the waiting worker', String(error));
      }
    }

    promote(worker.waiting);
    worker.addEventListener('updatefound', function () {
      var installing = worker.installing;
      if (!installing) return;
      installing.addEventListener('statechange', function () {
        if (installing.state === 'installed' && navigator.serviceWorker.controller) {
          promote(worker.waiting || installing);
        }
      });
    });
  }

  function refresh() {
    if (!registration) {
      log('refresh() with no registration; registering instead');
      return register();
    }
    log('checking for a new service worker');
    return registration.update().catch(function (error) {
      log('service worker update check failed', String(error));
      return null;
    });
  }

  /* ── the public API ─────────────────────────────────────────────────── */

  var api = {
    register: register,
    refresh: refresh,
    installPromptAvailable: function () {
      return deferredPrompt !== null;
    },
    install: function () {
      if (!deferredPrompt) {
        log('install() called with no captured prompt');
        return Promise.resolve(false);
      }
      var prompt = deferredPrompt;
      deferredPrompt = null;
      try {
        prompt.prompt();
      } catch (error) {
        log('prompt() threw', String(error));
        return Promise.resolve(false);
      }
      return prompt.userChoice
        .then(function (choice) {
          log('install choice: ' + (choice && choice.outcome));
          if (choice && choice.outcome === 'accepted') {
            forgetDismissal();
            removeCard();
            return true;
          }
          return false;
        })
        .catch(function (error) {
          log('userChoice failed', String(error));
          return false;
        });
    }
  };

  window.HermesPWA = api;

  /* ── wiring ─────────────────────────────────────────────────────────── */

  window.addEventListener('beforeinstallprompt', function (event) {
    /* The browser's default is a mini-infobar we cannot brand or dismiss
       coherently; the card below is the same offer, drawn in the app. */
    event.preventDefault();
    deferredPrompt = event;
    log('beforeinstallprompt captured');
    renderInstallCard();
  });

  window.addEventListener('appinstalled', function () {
    deferredPrompt = null;
    forgetDismissal();
    removeCard();
    log('app installed');
  });

  function start() {
    register();
    if (isStandalone()) {
      log('running inside the installed window; no install affordance');
      return;
    }
    if (isIosSafari()) renderIosHint();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', start);
  } else {
    start();
  }
})();
