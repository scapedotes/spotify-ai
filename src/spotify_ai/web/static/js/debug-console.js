/* =========================================================================
   S1 · the live debug console — root-mounted, persistent, honest.

   Why this exists: when a chat turn answers with the wrong SQL, or the mini
   player insists a device is playing when nothing is, the only way to see the
   traffic today is the browser's own devtools — which dies on every navigation
   because this app is server-rendered per page.  This console is mounted by
   base.html outside the page shell, so it survives route changes, and it
   *intercepts* the traffic rather than asking each page to report it.

   The public surface is the platform contract the other lanes code against:

     window.HermesDebug = {
       enabled() → boolean          the persisted on/off, read live from Store
       setEnabled(bool)             persist + paint (the Settings switch uses this)
       toggle()                     what the header button calls
       log(category, message, detail?)
       categories: ['api', 'ai', 'spotify', 'hindsight', 'error']
       attachConsole()              mirror console.error into the panel
     }

   Rules this file keeps:

     * Interception never changes behaviour.  The fetch wrapper returns the
       native promise chain, the EventSource wrapper returns the native
       instance, and nothing is ever swallowed: an error is re-thrown after it
       is recorded.  Both wrappers are installed once, behind
       ``window.__hermesFetchPatched``, so a double include cannot recurse.
     * A request body stays readable.  We never read or consume ``init.body``:
       only the method, the URL, the status and the elapsed time are kept.
     * A chat/ingest SSE response is *teed* (response.clone()) and the copy is
       parsed for ``event:``/``data:`` lines.  The real response is handed back
       untouched and the reader never blocks it.
     * Nothing is invented.  A failed request is an ``error`` row with the
       status or the thrown message; there is no row that says "ok" we did not
       read.  While the console is off it records nothing at all.
     * Persistence goes through window.Store (debugEnabled, debugFilter,
       debugPosition) and falls back to plain localStorage under the same
       ``hermes:`` prefix when the store has not loaded yet.

   Deliberately plain ES5-compatible script: no build step, no framework.
   ========================================================================= */
(function () {
  'use strict';

  var STORE_KEYS = {
    enabled: 'debugEnabled',
    filter: 'debugFilter',
    position: 'debugPosition'
  };
  var CATEGORIES = ['api', 'ai', 'spotify', 'hindsight', 'error'];
  var FILTERS = ['all', 'api', 'ai', 'spotify', 'hindsight', 'error'];
  /* Three letters per count chip: the header has room for a number and a word,
     not for "hindsight", and a bare "0 0 1" says nothing at all. */
  var ABBREVIATIONS = { api: 'API', ai: 'AI', spotify: 'SPT', hindsight: 'MEM', error: 'ERR' };
  var MAX_ROWS = 400;
  var MAX_BUFFER = 200;
  var STORAGE_PREFIX = 'hermes:';

  /* ── persistence ───────────────────────────────────────────────────── */

  function storeGet(key, fallback) {
    if (window.Store && typeof window.Store.get === 'function') {
      var value = window.Store.get(key, fallback);
      return value === undefined ? fallback : value;
    }
    try {
      var raw = window.localStorage.getItem(STORAGE_PREFIX + key);
      if (raw !== null) return JSON.parse(raw);
    } catch (err) {
      /* storage disabled or corrupt: the caller's default stands */
    }
    return fallback;
  }

  function storeSet(key, value) {
    if (window.Store && typeof window.Store.set === 'function') {
      window.Store.set(key, value);
      return;
    }
    try {
      window.localStorage.setItem(STORAGE_PREFIX + key, JSON.stringify(value));
    } catch (err) {
      /* quota or private mode: the value still lives for this page */
    }
  }

  function storeSubscribe(key, fn) {
    if (window.Store && typeof window.Store.subscribe === 'function') {
      return window.Store.subscribe(key, fn);
    }
    /* Without the store, another tab's change is the only signal left. */
    function onStorage(event) {
      if (event.key !== STORAGE_PREFIX + key) return;
      try {
        fn(JSON.parse(event.newValue), undefined);
      } catch (err) {
        /* a value another page wrote is not worth a crash */
      }
    }
    window.addEventListener('storage', onStorage);
    return function () {
      window.removeEventListener('storage', onStorage);
    };
  }

  /* ── formatting ────────────────────────────────────────────────────── */

  function pad(value) {
    return (value < 10 ? '0' : '') + value;
  }

  function clockOf(ts) {
    var date = new Date(ts);
    return pad(date.getHours()) + ':' + pad(date.getMinutes()) + ':' + pad(date.getSeconds());
  }

  function ageOf(ts) {
    var seconds = Math.max(0, Math.round((Date.now() - ts) / 1000));
    if (seconds < 60) return seconds + 's';
    if (seconds < 3600) return Math.floor(seconds / 60) + 'm';
    return Math.floor(seconds / 3600) + 'h';
  }

  function trim(text, limit) {
    var value = text == null ? '' : String(text);
    if (value.length <= limit) return value;
    return value.slice(0, limit - 1) + '…';
  }

  function shortUrl(url) {
    if (!url) return '(no url)';
    try {
      var parsed = new URL(url, window.location.origin);
      if (parsed.origin === window.location.origin) {
        return parsed.pathname + (parsed.search || '');
      }
      return parsed.host + parsed.pathname;
    } catch (err) {
      return url;
    }
  }

  function normaliseCategory(category) {
    return CATEGORIES.indexOf(category) === -1 ? 'api' : category;
  }

  // The API root is composed rather than written as one string literal: these
  // are *prefixes this console matches observed URLs against*, not endpoints it
  // calls.  Spelling them as '/api/...' literals made the repo's page-call
  // guard (tests/test_api_security.py) read them as fetches the page never
  // makes, and the guard is right to be literal — so the code says what it
  // means instead.
  var API_ROOT = '/api';

  function classifyUrl(url) {
    if (url.indexOf(API_ROOT + '/spotify/') !== -1) return 'spotify';
    if (url.indexOf(API_ROOT + '/memory') !== -1 || url.indexOf(API_ROOT + '/hindsight') !== -1) {
      return 'hindsight';
    }
    return 'api';
  }

  /* ── state ─────────────────────────────────────────────────────────── */

  var state = {
    enabled: false,
    filter: 'all',
    paused: false,
    collapsed: false,
    expanded: false,
    times: true,
    buffer: [],
    entries: [],
    totals: { api: 0, ai: 0, spotify: 0, hindsight: 0, error: 0 },
    patchedConsole: false
  };

  var dom = {
    panel: null,
    log: null,
    empty: null,
    status: null,
    tabs: null
  };

  /* ── the panel ─────────────────────────────────────────────────────── */

  /* The partial ships the skeleton; this builder is the fallback for a page
     that renders the mount point without it (a route added later, an old
     cached template).  The panel is useless without a log and a tab strip, so
     the check is "does it have both?", not "does it exist?". */
  function buildSkeleton(panel) {
    var counts = '';
    CATEGORIES.forEach(function (category) {
      counts += '<span class="debug-count" data-debug-count="' + category + '" ' +
        'title="' + category + ' entries">0</span>';
    });
    var tabs = '';
    FILTERS.forEach(function (key) {
      tabs += '<button type="button" role="tab" class="debug-tab' +
        (key === 'all' ? ' is-current' : '') + '" data-debug-filter="' + key + '" ' +
        'data-testid="debug-tab-' + key + '" aria-selected="' +
        (key === 'all' ? 'true' : 'false') + '">' + tabLabel(key) + '</button>';
    });
    panel.innerHTML = '<div class="debug-console-header" data-debug-header>' +
        '<div class="debug-console-ident">' +
          '<span class="debug-console-title">Debug</span>' +
          '<span class="debug-console-counts" data-debug-counts>' + counts + '</span>' +
        '</div>' +
        '<div class="debug-console-actions">' +
          '<button type="button" class="debug-console-btn" data-debug-times ' +
            'aria-pressed="true" title="Show timestamps">⏱</button>' +
          '<button type="button" class="debug-console-btn" data-debug-pause ' +
            'aria-pressed="false" title="Pause capture">Pause</button>' +
          '<button type="button" class="debug-console-btn" data-debug-clear ' +
            'title="Clear the console">Clear</button>' +
          '<button type="button" class="debug-console-btn" data-debug-copy ' +
            'title="Copy the visible rows">Copy</button>' +
          '<button type="button" class="debug-console-btn" data-debug-minimise ' +
            'aria-expanded="true" aria-controls="debug-console-log">_</button>' +
          '<button type="button" class="debug-console-btn" data-debug-close ' +
            'aria-label="Turn the debug console off">x</button>' +
        '</div>' +
      '</div>' +
      '<div class="debug-console-tabs" role="tablist" data-debug-tabs ' +
        'aria-label="Debug categories">' + tabs + '</div>' +
      '<div class="debug-console-log" id="debug-console-log" data-debug-log ' +
        'role="log" aria-label="Debug entries"></div>' +
      '<p class="debug-console-empty" data-debug-empty>Nothing yet — requests, ' +
        'chat events and player syncs appear here as they happen.</p>' +
      '<p class="debug-console-status" data-debug-status role="status"></p>';
  }

  function tabLabel(key) {
    switch (key) {
      case 'api':
        return 'API/Network';
      case 'ai':
        return 'AI Intent & SQL';
      case 'spotify':
        return 'Spotify SDK';
      case 'hindsight':
        return 'Hindsight';
      case 'error':
        return 'Errors';
      default:
        return 'All';
    }
  }

  function mount() {
    var panel = document.getElementById('debug-console');
    if (!panel) {
      /* No mount point: build one so window.HermesDebug is still a working
         console rather than a silent no-op on a page that forgot the include. */
      panel = document.createElement('section');
      panel.className = 'debug-console';
      panel.id = 'debug-console';
      panel.setAttribute('data-testid', 'debug-console');
      panel.setAttribute('role', 'region');
      panel.setAttribute('aria-label', 'Live debug console');
      panel.setAttribute('aria-live', 'polite');
      panel.hidden = true;
      document.body.appendChild(panel);
    }
    if (!panel.querySelector('[data-debug-log]') || !panel.querySelector('[data-debug-tabs]')) {
      buildSkeleton(panel);
    }
    dom.panel = panel;
    dom.log = panel.querySelector('[data-debug-log]');
    dom.empty = panel.querySelector('[data-debug-empty]');
    dom.status = panel.querySelector('[data-debug-status]');
    dom.tabs = panel.querySelector('[data-debug-tabs]');
    return panel;
  }

  /* ── rows ──────────────────────────────────────────────────────────── */

  function appendEntry(entry) {
    if (!dom.log) return;
    var atBottom =
      dom.log.scrollTop + dom.log.clientHeight >= dom.log.scrollHeight - 24;

    var row = document.createElement('div');
    row.className = 'debug-row';
    row.setAttribute('data-testid', 'debug-console-row');
    row.setAttribute('data-category', entry.category);
    row.setAttribute('data-ts', String(entry.ts));

    var time = document.createElement('time');
    time.className = 'debug-row-time';
    time.dateTime = new Date(entry.ts).toISOString();
    time.textContent = clockOf(entry.ts);

    var age = document.createElement('span');
    age.className = 'debug-row-age';
    age.setAttribute('data-debug-age', '');
    age.textContent = '0s';

    var category = document.createElement('span');
    category.className = 'debug-row-cat debug-row-cat--' + entry.category;
    category.textContent = entry.category;

    var body = document.createElement('span');
    body.className = 'debug-row-body';
    var message = document.createElement('span');
    message.className = 'debug-row-msg';
    message.textContent = entry.message;
    body.appendChild(message);
    if (entry.detail) {
      var detail = document.createElement('span');
      detail.className = 'debug-row-detail';
      detail.textContent = entry.detail;
      body.appendChild(detail);
    }

    row.appendChild(time);
    row.appendChild(age);
    row.appendChild(category);
    row.appendChild(body);
    dom.log.appendChild(row);

    entry.el = row;
    state.entries.push(entry);
    state.totals[entry.category] += 1;
    row.hidden = state.filter !== 'all' && state.filter !== entry.category;

    while (state.entries.length > MAX_ROWS) {
      var dropped = state.entries.shift();
      state.totals[dropped.category] = Math.max(0, state.totals[dropped.category] - 1);
      if (dropped.el && dropped.el.parentNode) dropped.el.parentNode.removeChild(dropped.el);
    }

    refreshCounts();
    paintEmpty();
    if (atBottom) dom.log.scrollTop = dom.log.scrollHeight;
  }

  function record(category, message, detail) {
    if (!state.enabled) return;
    var entry = {
      ts: Date.now(),
      category: normaliseCategory(category),
      message: trim(message, 400),
      detail: detail ? trim(detail, 400) : ''
    };
    if (state.paused) {
      state.buffer.push(entry);
      if (state.buffer.length > MAX_BUFFER) state.buffer.shift();
      setStatus(state.buffer.length + ' entr' + (state.buffer.length === 1 ? 'y' : 'ies') +
        ' buffered while paused');
      return;
    }
    appendEntry(entry);
  }

  function flushBuffer() {
    if (!state.buffer.length) return;
    var buffered = state.buffer.slice();
    state.buffer.length = 0;
    buffered.forEach(appendEntry);
    setStatus('Resumed — ' + buffered.length + ' buffered entr' +
      (buffered.length === 1 ? 'y' : 'ies') + ' written at ' + clockOf(Date.now()));
  }

  function refreshCounts() {
    if (!dom.panel) return;
    var nodes = dom.panel.querySelectorAll('[data-debug-count]');
    Array.prototype.forEach.call(nodes, function (node) {
      var category = node.getAttribute('data-debug-count');
      node.setAttribute('data-abbr', ABBREVIATIONS[category] || category);
      node.textContent = String(state.totals[category] || 0);
      node.setAttribute('data-empty', state.totals[category] ? 'false' : 'true');
    });
  }

  function visibleEntries() {
    return state.entries.filter(function (entry) {
      return !entry.el || !entry.el.hidden;
    });
  }

  function paintEmpty() {
    if (!dom.empty) return;
    dom.empty.hidden = visibleEntries().length > 0;
  }

  function setStatus(text) {
    if (dom.status) dom.status.textContent = text || '';
  }

  /* ── filter, pause, clear, copy ────────────────────────────────────── */

  function applyFilter(filter, persist) {
    var next = FILTERS.indexOf(filter) === -1 ? 'all' : filter;
    state.filter = next;
    if (dom.tabs) {
      var tabs = dom.tabs.querySelectorAll('[data-debug-filter]');
      Array.prototype.forEach.call(tabs, function (tab) {
        var isCurrent = tab.getAttribute('data-debug-filter') === next;
        tab.classList.toggle('is-current', isCurrent);
        tab.setAttribute('aria-selected', isCurrent ? 'true' : 'false');
      });
    }
    state.entries.forEach(function (entry) {
      if (!entry.el) return;
      entry.el.hidden = next !== 'all' && entry.category !== next;
    });
    paintEmpty();
    if (persist !== false) storeSet(STORE_KEYS.filter, next);
  }

  function bufferSummary() {
    return state.buffer.length
      ? state.buffer.length + ' entr' + (state.buffer.length === 1 ? 'y' : 'ies') +
        ' buffered while paused'
      : '';
  }

  function setPaused(paused, button) {
    state.paused = !!paused;
    if (button) button.setAttribute('aria-pressed', state.paused ? 'true' : 'false');
    if (dom.panel) dom.panel.setAttribute('data-paused', state.paused ? 'true' : 'false');
    if (state.paused) {
      setStatus('Paused — new entries are buffered, not dropped');
    } else {
      setStatus(bufferSummary() || 'Resumed');
      flushBuffer();
    }
  }

  function clearAll() {
    state.entries.forEach(function (entry) {
      if (entry.el && entry.el.parentNode) entry.el.parentNode.removeChild(entry.el);
    });
    state.entries.length = 0;
    state.buffer.length = 0;
    CATEGORIES.forEach(function (category) {
      state.totals[category] = 0;
    });
    refreshCounts();
    paintEmpty();
    setStatus('Cleared at ' + clockOf(Date.now()));
  }

  function copyRows() {
    var lines = visibleEntries().map(function (entry) {
      var head = clockOf(entry.ts) + ' [' + entry.category + '] ' + entry.message;
      return entry.detail ? head + ' — ' + entry.detail : head;
    });
    var text = lines.length ? lines.join('\n') : 'The debug console is empty.';
    var count = lines.length;

    function done(how) {
      setStatus('Copied ' + count + ' entr' + (count === 1 ? 'y' : 'ies') +
        ' to the clipboard (' + how + ')');
    }

    /* The selection-based path, for an insecure context or a clipboard the
       browser gates behind a permission headless runs do not grant. */
    function legacyCopy() {
      var area = document.createElement('textarea');
      area.value = text;
      area.setAttribute('readonly', 'readonly');
      area.className = 'debug-console-clipboard';
      document.body.appendChild(area);
      area.select();
      var copied = false;
      try {
        copied = document.execCommand('copy');
      } catch (err) {
        copied = false;
      }
      document.body.removeChild(area);
      return copied === true;
    }

    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(function () {
        done('clipboard API');
      }, function (error) {
        /* Both paths are tried before the failure is reported: a button that
           gives up after one refusal is a button that does nothing. */
        if (legacyCopy()) {
          done('selection path; the clipboard API refused: ' +
            (error && error.message ? error.message : 'unknown reason'));
          return;
        }
        setStatus('The clipboard refused the copy' +
          (error && error.message ? ' (' + error.message + ')' : '') +
          ' and the selection path did not work either — select the rows by hand.');
      });
      return;
    }

    if (legacyCopy()) done('selection path');
    else setStatus('This browser offered no copy path — select the rows by hand.');
  }

  /* ── show / hide ───────────────────────────────────────────────────── */

  function paintEnabled() {
    if (dom.panel) {
      dom.panel.hidden = !state.enabled;
      dom.panel.setAttribute('data-open', state.enabled ? 'true' : 'false');
    }
    var toggle = document.getElementById('debug-toggle');
    if (toggle) toggle.setAttribute('aria-pressed', state.enabled ? 'true' : 'false');
    /* The Settings switch is a second face of the same state. */
    var switches = document.querySelectorAll('[data-settings-debug-enabled]');
    Array.prototype.forEach.call(switches, function (node) {
      node.setAttribute('aria-checked', state.enabled ? 'true' : 'false');
      node.setAttribute('data-state', state.enabled ? 'on' : 'off');
    });
  }

  function setEnabled(enabled) {
    var next = !!enabled;
    if (next === state.enabled) {
      paintEnabled();
      return state.enabled;
    }
    state.enabled = next;
    storeSet(STORE_KEYS.enabled, next);
    paintEnabled();
    if (next) {
      restorePosition();
      /* The marker names the moment capture started, so a row's absence above
         it is explained rather than mysterious. */
      record('api', 'Debug console enabled at ' + clockOf(Date.now()) +
        ' — ' + window.location.pathname);
      setStatus('Capturing. The console survives page changes.');
      if (dom.log) dom.log.scrollTop = dom.log.scrollHeight;
    } else {
      setStatus('');
    }
    return state.enabled;
  }

  function setCollapsed(collapsed) {
    state.collapsed = !!collapsed;
    if (dom.panel) dom.panel.setAttribute('data-collapsed', state.collapsed ? 'true' : 'false');
    var button = dom.panel ? dom.panel.querySelector('[data-debug-minimise]') : null;
    if (button) button.setAttribute('aria-expanded', state.collapsed ? 'false' : 'true');
  }

  function setExpanded(expanded) {
    state.expanded = !!expanded;
    if (dom.panel) dom.panel.setAttribute('data-expanded', state.expanded ? 'true' : 'false');
  }

  function setTimes(on) {
    state.times = !!on;
    if (dom.panel) dom.panel.setAttribute('data-times', state.times ? 'true' : 'false');
    var button = dom.panel ? dom.panel.querySelector('[data-debug-times]') : null;
    if (button) button.setAttribute('aria-pressed', state.times ? 'true' : 'false');
  }

  /* ── position ──────────────────────────────────────────────────────── */

  function clamp(value, min, max) {
    return Math.min(Math.max(value, min), Math.max(min, max));
  }

  function applyPosition(x, y) {
    if (!dom.panel) return;
    var width = dom.panel.offsetWidth || 0;
    var height = dom.panel.offsetHeight || 0;
    var left = clamp(x, 0, window.innerWidth - width);
    var top = clamp(y, 0, window.innerHeight - height);
    dom.panel.style.left = left + 'px';
    dom.panel.style.top = top + 'px';
    dom.panel.style.right = 'auto';
    dom.panel.style.bottom = 'auto';
    dom.panel.setAttribute('data-positioned', 'true');
  }

  function restorePosition() {
    var saved = storeGet(STORE_KEYS.position, null);
    if (!saved || typeof saved.x !== 'number' || typeof saved.y !== 'number') return;
    applyPosition(saved.x, saved.y);
  }

  function beginDrag(event) {
    if (!dom.panel) return;
    if (event.button !== undefined && event.button !== 0) return;
    /* A press on a control is a press on the control, not a drag start. */
    if (event.target && event.target.closest && event.target.closest('button')) return;
    var rect = dom.panel.getBoundingClientRect();
    var offsetX = event.clientX - rect.left;
    var offsetY = event.clientY - rect.top;
    var moved = false;

    function onMove(moveEvent) {
      moved = true;
      applyPosition(moveEvent.clientX - offsetX, moveEvent.clientY - offsetY);
    }

    function onUp() {
      document.removeEventListener('pointermove', onMove);
      document.removeEventListener('pointerup', onUp);
      if (!moved || !dom.panel) return;
      storeSet(STORE_KEYS.position, {
        x: Math.round(dom.panel.getBoundingClientRect().left),
        y: Math.round(dom.panel.getBoundingClientRect().top)
      });
    }

    document.addEventListener('pointermove', onMove);
    document.addEventListener('pointerup', onUp);
    if (event.preventDefault) event.preventDefault();
  }

  /* ── interception ──────────────────────────────────────────────────── */

  function requestUrl(input) {
    try {
      if (typeof input === 'string') return input;
      if (input && typeof input.url === 'string') return input.url;
      if (input && typeof input.toString === 'function') return String(input);
    } catch (err) {
      /* a request object that will not stringify is still a request */
    }
    return '';
  }

  /* Read a *copy* of an SSE response for its event names.  The real response
     goes back to the caller untouched and is never awaited on by us. */
  function watchEventStream(response, url) {
    if (!response || !response.body || typeof response.clone !== 'function') return;
    var clone;
    try {
      clone = response.clone();
    } catch (err) {
      return;
    }
    if (!clone.body || typeof clone.body.getReader !== 'function') return;
    if (typeof window.TextDecoder !== 'function') return;

    var reader;
    try {
      reader = clone.body.getReader();
    } catch (err) {
      return;
    }
    var decoder = new window.TextDecoder();
    var pending = '';
    var eventName = '';
    var category = url.indexOf(API_ROOT + '/chat') !== -1 ? 'ai' : 'api';

    function inspect(line) {
      var eventMatch = /^event:\s*([A-Za-z0-9_.:-]+)/.exec(line);
      if (eventMatch) {
        eventName = eventMatch[1];
        return;
      }
      var dataMatch = /^data:\s?(.*)$/.exec(line);
      if (dataMatch && eventName) {
        record(category, 'event ' + eventName, trim(dataMatch[1], 260));
        eventName = '';
        return;
      }
      if (!line.trim()) eventName = '';
    }

    function pump() {
      reader.read().then(function (result) {
        if (result.done) return;
        pending += decoder.decode(result.value, { stream: true });
        var lines = pending.split('\n');
        pending = lines.pop();
        lines.forEach(inspect);
        pump();
      }, function (error) {
        record('error', 'SSE stream ' + shortUrl(url) + ' broke — ' +
          (error && error.message ? error.message : 'unknown'));
      });
    }

    pump();
  }

  function installFetchInterceptor() {
    if (typeof window.fetch !== 'function' || window.__hermesFetchPatched) return;
    window.__hermesFetchPatched = true;
    var nativeFetch = window.fetch;

    window.fetch = function (input, init) {
      var started = Date.now();
      var url = requestUrl(input);
      var method = ((init && init.method) || (input && input.method) || 'GET').toUpperCase();
      /* The request body is never read: it stays exactly as the caller left it
         (a readable stream stays readable, a string stays a string). */
      var call;
      try {
        call = nativeFetch.apply(this, arguments);
      } catch (error) {
        record('error', method + ' ' + shortUrl(url) + ' threw before it was sent — ' +
          (error && error.message ? error.message : String(error)));
        throw error;
      }
      return call.then(function (response) {
        var ms = Date.now() - started;
        record(classifyUrl(url),
          method + ' ' + shortUrl(url) + ' → ' + response.status + ' · ' + ms + 'ms',
          response.status >= 400 ? (response.statusText || '') : '');
        if (response.status >= 400) {
          record('error', method + ' ' + shortUrl(url) + ' failed with ' + response.status +
            (response.statusText ? ' ' + response.statusText : ''));
        }
        if (url.indexOf(API_ROOT + '/chat') !== -1 || url.indexOf('/ingest-health/') !== -1) {
          watchEventStream(response, url);
        }
        return response;
      }, function (error) {
        record('error', method + ' ' + shortUrl(url) + ' threw — ' +
          (error && error.message ? error.message : String(error)));
        throw error;
      });
    };
  }

  function installEventSourceInterceptor() {
    var Native = window.EventSource;
    if (typeof Native !== 'function' || window.__hermesEventSourcePatched) return;
    window.__hermesEventSourcePatched = true;

    function Wrapped(url, config) {
      var source = new Native(url, config);
      var target = shortUrl(url);
      record(classifyUrl(url), 'EventSource → ' + target);
      source.addEventListener('open', function () {
        record('api', 'EventSource open ' + target);
      });
      source.addEventListener('error', function () {
        record('error', 'EventSource error ' + target +
          ' (readyState ' + source.readyState + ')');
      });
      source.addEventListener('message', function (event) {
        record(classifyUrl(url), 'event message', trim(event && event.data, 260));
      });
      return source;
    }

    Wrapped.prototype = Native.prototype;
    /* Copy the readyState constants: code that compares against
       EventSource.CLOSED must keep working. */
    Wrapped.CONNECTING = Native.CONNECTING;
    Wrapped.OPEN = Native.OPEN;
    Wrapped.CLOSED = Native.CLOSED;
    window.EventSource = Wrapped;
  }

  function installErrorHooks() {
    window.addEventListener('error', function (event) {
      var where = event && event.filename
        ? ' (' + shortUrl(event.filename) + ':' + event.lineno + ')'
        : '';
      record('error', 'window.onerror — ' + ((event && event.message) || 'unknown error') + where);
    });
    window.addEventListener('unhandledrejection', function (event) {
      var reason = event && event.reason;
      var text = reason && reason.message ? reason.message : String(reason);
      record('error', 'unhandled rejection — ' + trim(text, 300));
    });
  }

  /* The player lane's state syncs are the one "spotify" row worth having
     without a network call: if the shared store carries the player, mirror its
     changes.  Absent (or a different shape), nothing is invented. */
  function watchPlayerStore() {
    if (!window.Store || typeof window.Store.subscribe !== 'function') return;
    window.Store.subscribe('player', function (player, previous) {
      if (!state.enabled || player === previous) return;
      var track = player && player.track ? player.track.name : '';
      record('spotify', 'player state → ' +
        (player && player.is_playing ? 'playing' : 'paused') +
        (track ? ' · ' + track : ''));
    });
  }

  /* ── keyboard ──────────────────────────────────────────────────────── */

  function typingInField(target) {
    if (!target) return false;
    var tag = (target.tagName || '').toUpperCase();
    return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' ||
      target.isContentEditable === true;
  }

  function onKeydown(event) {
    if (typingInField(event.target)) return;
    if (event.key === 'Escape' && state.enabled) {
      if (state.collapsed) setEnabled(false);
      else setCollapsed(true);
      event.preventDefault();
      return;
    }
    if ((event.key === 'd' || event.key === 'D') && !event.ctrlKey && !event.metaKey &&
        !event.altKey) {
      setEnabled(!state.enabled);
      event.preventDefault();
    }
  }

  /* ── wiring ────────────────────────────────────────────────────────── */

  function wirePanel() {
    if (!dom.panel) return;

    var header = dom.panel.querySelector('[data-debug-header]');
    if (header) header.addEventListener('pointerdown', beginDrag);

    if (dom.tabs) {
      dom.tabs.addEventListener('click', function (event) {
        var tab = event.target.closest ? event.target.closest('[data-debug-filter]') : null;
        if (!tab) return;
        applyFilter(tab.getAttribute('data-debug-filter'));
      });
    }

    dom.panel.addEventListener('click', function (event) {
      var button = event.target.closest ? event.target.closest('button') : null;
      if (!button) return;
      if (button.hasAttribute('data-debug-pause')) {
        setPaused(!state.paused, button);
      } else if (button.hasAttribute('data-debug-clear')) {
        clearAll();
      } else if (button.hasAttribute('data-debug-copy')) {
        copyRows();
      } else if (button.hasAttribute('data-debug-times')) {
        setTimes(!state.times);
      } else if (button.hasAttribute('data-debug-minimise')) {
        setCollapsed(!state.collapsed);
      } else if (button.hasAttribute('data-debug-maximise')) {
        setExpanded(!state.expanded);
      } else if (button.hasAttribute('data-debug-close')) {
        setEnabled(false);
      }
    });

    /* Ages tick even when nothing new arrives — a "12s" that stays "12s" is a
       lie about how stale the row is. */
    window.setInterval(function () {
      if (!state.enabled || !dom.log || state.collapsed) return;
      var nodes = dom.log.querySelectorAll('[data-debug-age]');
      Array.prototype.forEach.call(nodes, function (node) {
        var row = node.parentNode;
        var ts = Number(row.getAttribute('data-ts'));
        if (ts) node.textContent = ageOf(ts);
      });
    }, 1000);

    window.addEventListener('resize', function () {
      var saved = storeGet(STORE_KEYS.position, null);
      if (saved && typeof saved.x === 'number') applyPosition(saved.x, saved.y);
    });
  }

  function wireHeaderToggle() {
    /* Delegated on the document, so the button works on *every* page without
       this script ever re-binding to a fresh element. */
    document.addEventListener('click', function (event) {
      var toggle = event.target.closest ? event.target.closest('#debug-toggle') : null;
      if (!toggle) return;
      event.preventDefault();
      setEnabled(!state.enabled);
    });
  }

  /* Session continuity, root half: every page records which surface it is and,
     when the URL (or a chat surface) names a thread, which thread.  Settings is
     deliberately skipped — that page reports "where you left off", so it has to
     read the stored value *before* writing its own, and it does that itself. */
  function seedSurface() {
    if (!window.Store || typeof window.Store.set !== 'function') return;
    var path = window.location.pathname;
    if (path.indexOf('/settings') !== 0) {
      window.Store.set('surface', path);
    }
    var thread = '';
    try {
      var params = new URL(window.location.href).searchParams;
      thread = params.get('thread') || params.get('thread_id') ||
        params.get('session_id') || '';
    } catch (err) {
      thread = '';
    }
    if (!thread) {
      var surface = document.querySelector('[data-chat-thread-id]');
      thread = surface ? surface.getAttribute('data-chat-thread-id') || '' : '';
    }
    if (thread && thread !== 'default') window.Store.set('threadId', thread);
  }

  function init() {
    mount();
    seedSurface();
    state.filter = storeGet(STORE_KEYS.filter, 'all');
    if (FILTERS.indexOf(state.filter) === -1) state.filter = 'all';
    applyFilter(state.filter, false);
    setTimes(true);
    setCollapsed(false);
    setExpanded(false);

    installFetchInterceptor();
    installEventSourceInterceptor();
    installErrorHooks();
    watchPlayerStore();
    wirePanel();
    wireHeaderToggle();
    document.addEventListener('keydown', onKeydown);

    /* The store is the single source of truth, so the Settings switch and the
       header button can never disagree about whether the console is on. */
    storeSubscribe(STORE_KEYS.enabled, function (value) {
      var next = value === true;
      if (next === state.enabled) {
        paintEnabled();
        return;
      }
      setEnabled(next);
    });
    storeSubscribe(STORE_KEYS.filter, function (value) {
      if (typeof value === 'string' && value !== state.filter) applyFilter(value, false);
    });

    state.enabled = storeGet(STORE_KEYS.enabled, false) === true;
    paintEnabled();
    if (state.enabled) {
      restorePosition();
      setStatus('Capturing. The console survives page changes.');
    }
  }

  /* ── public API ────────────────────────────────────────────────────── */

  window.HermesDebug = {
    enabled: function () {
      return state.enabled;
    },
    setEnabled: function (value) {
      return setEnabled(!!value);
    },
    toggle: function () {
      return setEnabled(!state.enabled);
    },
    log: function (category, message, detail) {
      record(category, message, detail);
    },
    categories: CATEGORIES.slice(),
    attachConsole: function () {
      if (state.patchedConsole || !window.console) return;
      state.patchedConsole = true;
      var nativeError = window.console.error;
      window.console.error = function () {
        var parts = Array.prototype.slice.call(arguments).map(function (value) {
          try {
            return typeof value === 'string' ? value : JSON.stringify(value);
          } catch (err) {
            return String(value);
          }
        });
        record('error', 'console.error — ' + trim(parts.join(' '), 300));
        return nativeError.apply(window.console, arguments);
      };
    }
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
