/* settings.js — the behaviour the settings page cannot get from the server.
 *
 * Every control on /settings that changes something calls the endpoint that
 * already owns that state; this file adds no state of its own.  In particular:
 *
 *   * Test never renders a green dot on its own.  It asks
 *     /api/system/llm/health, prints exactly what came back (status word,
 *     model count or the probe's error detail, latency) and says when the
 *     answer came from the endpoint's own 15-second cache rather than a fresh
 *     probe.  Until something is pressed the chip reads "not checked yet",
 *     which is what the server rendered.
 *   * Use / Apply / Reset post /api/system/llm and relabel the page from the
 *     API's reply.  A failed call is printed as a failure — with the endpoint
 *     that failed named — and the UI is never optimistically wrong.
 *   * Clear key posts /api/system/llm/key/clear, and only after a confirm():
 *     forgetting a key is destructive enough to ask about.
 *   * The sub-nav is scroll-spied: the section you are between owns the mark.
 *
 * Deliberately plain ES5-compatible script, no build step, no framework — the
 * rest of the shell is written the same way.
 */
(function () {
  'use strict';

  var HEALTH_URL = '/api/system/llm/health';
  var SELECT_URL = '/api/system/llm';
  var KEY_CLEAR_URL = '/api/system/llm/key/clear';

  /* ── small helpers ─────────────────────────────────────────────────── */

  function all(selector, root) {
    return Array.prototype.slice.call((root || document).querySelectorAll(selector));
  }

  function one(selector, root) {
    return (root || document).querySelector(selector);
  }

  function readJson(response) {
    return response.text().then(function (text) {
      var body = null;
      if (text) {
        try {
          body = JSON.parse(text);
        } catch (error) {
          body = null;
        }
      }
      if (!response.ok) {
        var detail = body && (body.detail || body.message);
        var reason = typeof detail === 'string' ? detail : 'HTTP ' + response.status;
        throw new Error(reason);
      }
      return body;
    });
  }

  function request(url, options) {
    var init = options || {};
    init.headers = { Accept: 'application/json' };
    if (init.body) init.headers['Content-Type'] = 'application/json';
    init.credentials = 'same-origin';
    return fetch(url, init).then(readJson);
  }

  /* Disabled while in flight, with a spinner drawn by the CSS layer on the
     same attribute — a silent no-op button would be worse than no button. */
  function busy(button, on) {
    if (!button) return;
    button.disabled = !!on;
    if (on) button.setAttribute('aria-busy', 'true');
    else button.removeAttribute('aria-busy');
  }

  function clockTime() {
    var now = new Date();
    function pad(value) {
      return (value < 10 ? '0' : '') + value;
    }
    return pad(now.getHours()) + ':' + pad(now.getMinutes()) + ':' + pad(now.getSeconds());
  }

  /* The four words the endpoint answers with, in the owner's language.
     `auth` is kept apart from `unreachable` on purpose: a rail that answers and
     rejects the key is a different repair from one that never answered. */
  var STATUS_WORDS = {
    ok: 'reachable',
    auth: 'reached, key rejected',
    unreachable: 'no answer',
    error: 'answered with an error',
    unchecked: 'not checked yet',
    pending: 'checking…'
  };

  function describe(rail) {
    var parts = [];
    if (typeof rail.latency_ms === 'number') parts.push(rail.latency_ms + ' ms');
    parts.push(STATUS_WORDS[rail.status] || rail.status);
    if (rail.detail) parts.push(rail.detail);
    return 'Checked ' + parts.join(' · ');
  }

  /* ── the rail rows ─────────────────────────────────────────────────── */

  function railRow(provider) {
    return document.querySelector('.settings-rail[data-rail="' + provider + '"]');
  }

  function setRailState(provider, status, label) {
    var row = railRow(provider);
    if (!row) return;
    var chip = one('[data-rail-state]', row);
    var text = one('[data-rail-state-label]', row);
    if (chip) chip.setAttribute('data-state', status);
    if (text) text.textContent = label;
  }

  function setRailKey(row, present) {
    if (!row) return;
    row.setAttribute('data-rail-has-key', present ? 'true' : 'false');
    var badge = one('[data-testid="rail-key-' + row.getAttribute('data-rail') + '"]', row);
    if (badge) badge.textContent = present ? 'key present' : 'no key';
  }

  function setRailResult(provider, message, tone) {
    var row = railRow(provider);
    if (!row) return;
    var line = one('[data-rail-result]', row);
    if (!line) return;
    line.textContent = message;
    if (tone) line.setAttribute('data-tone', tone);
    else line.removeAttribute('data-tone');
  }

  function applyHealth(payload) {
    var cached = payload && payload.cached === true;
    var checkedAt = payload && payload.checked_at ? payload.checked_at : '';
    ((payload && payload.rails) || []).forEach(function (rail) {
      setRailState(rail.provider, rail.status || 'error', describe(rail));
      var provenance = cached
        ? 'from the shared probe cache (up to 15 s old)'
        : 'probed just now';
      setRailResult(
        rail.provider,
        describe(rail) + ' · ' + provenance +
          (checkedAt ? ' at ' + checkedAt.slice(11, 19) : ''),
        rail.status === 'ok' ? 'ok' : 'bad'
      );
    });
  }

  function allRowsPending() {
    all('.settings-rail').forEach(function (row) {
      setRailState(row.getAttribute('data-rail'), 'pending', STATUS_WORDS.pending);
    });
  }

  /* ── selection changes ─────────────────────────────────────────────── */

  function paintSelection(selection) {
    var activeProvider = selection ? selection.provider : '';
    var activeModel = selection ? selection.model : '';
    all('.settings-rail').forEach(function (row) {
      var provider = row.getAttribute('data-rail');
      var isActive = provider === activeProvider;
      row.setAttribute('data-rail-active', isActive ? 'true' : 'false');
      var badge = one('[data-rail-active-badge]', row);
      if (isActive && !badge) {
        var head = one('.settings-rail-head', row);
        if (head) {
          var made = document.createElement('span');
          made.className = 'ui-badge ui-badge-accent';
          made.setAttribute('data-rail-active-badge', '');
          made.textContent = 'in use';
          head.insertBefore(made, one('[data-rail-state]', row));
        }
      } else if (!isActive && badge) {
        badge.remove();
      }
      var useButton = one('[data-settings-rail-use="' + provider + '"]', row);
      if (useButton) useButton.disabled = isActive;
      if (isActive && activeModel) {
        var model = one('[data-rail-model]', row);
        if (model) model.textContent = activeModel;
      }
    });

    var providerSelect = one('[data-settings-provider]');
    if (providerSelect && activeProvider) providerSelect.value = activeProvider;
    var modelInput = one('[data-settings-model]');
    if (modelInput && activeModel) modelInput.value = activeModel;

    var active = one('[data-settings-active]');
    if (active) {
      active.textContent = '';
      if (selection) {
        active.appendChild(document.createTextNode('In use: '));
        var strong = document.createElement('strong');
        strong.textContent = selection.provider;
        active.appendChild(strong);
        active.appendChild(document.createTextNode(' · '));
        var code = document.createElement('code');
        code.textContent = selection.model;
        active.appendChild(code);
      } else {
        active.textContent = 'No runtime selection — the deployment default applies again.';
      }
    }
  }

  function choose(provider, model, trigger) {
    busy(trigger, true);
    return request(SELECT_URL, {
      method: 'POST',
      body: JSON.stringify({ provider: provider, model: model })
    })
      .then(function (payload) {
        var selection = (payload && payload.selection) || { provider: provider, model: model };
        paintSelection(selection);
        setRailState(provider, 'checked', 'selected');
        setRailResult(
          provider,
          'Now using ' + provider + ' · ' + selection.model +
            ' (the API accepted it at ' + clockTime() + ').',
          'ok'
        );
      })
      .catch(function (error) {
        setRailResult(
          provider,
          'POST ' + SELECT_URL + ' failed — the selection was not saved: ' + error.message,
          'bad'
        );
      })
      .then(function () {
        busy(trigger, false);
      });
  }

  function resetSelection(button) {
    busy(button, true);
    return request(SELECT_URL, { method: 'DELETE' })
      .then(function (payload) {
        paintSelection((payload && payload.selection) || null);
      })
      .catch(function (error) {
        var active = one('[data-settings-active]');
        if (active) {
          active.textContent =
            'DELETE ' + SELECT_URL + ' failed — the selection is unchanged: ' + error.message;
        }
      })
      .then(function () {
        busy(button, false);
      });
  }

  function clearKey(provider, button) {
    var question = 'Forget the stored key for ' + provider +
      '? The rail will answer with a rejected key until a new one is stored.';
    if (!window.confirm(question)) return;
    busy(button, true);
    return request(KEY_CLEAR_URL, {
      method: 'POST',
      body: JSON.stringify({ provider: provider })
    })
      .then(function () {
        setRailKey(railRow(provider), false);
        setRailResult(provider, 'The stored key for ' + provider + ' was cleared at ' + clockTime() + '.', 'bad');
      })
      .catch(function (error) {
        setRailResult(
          provider,
          'POST ' + KEY_CLEAR_URL + ' failed — the key is unchanged: ' + error.message,
          'bad'
        );
      })
      .then(function () {
        busy(button, false);
      });
  }

  /* ── the sub-nav ───────────────────────────────────────────────────── */

  function spySubnav() {
    var nav = one('[data-settings-subnav]');
    if (!nav) return;
    var links = all('a', nav);
    var sections = links
      .map(function (link) {
        return document.querySelector(link.getAttribute('href'));
      })
      .filter(Boolean);

    var lastCurrentId = null;
    var spyRaf = 0;
    function mark() {
      spyRaf = 0;
      /* The section whose box covers the reading line — one line below the
         sticky nav — owns the mark.  Straight rectangle arithmetic, so the
         result is the same whether the scroll came from a wheel, a jump or an
         in-page anchor. */
      var readingLine = nav.getBoundingClientRect().bottom + 80;
      var current = links[0];
      sections.forEach(function (section) {
        var box = section.getBoundingClientRect();
        if (box.top <= readingLine && box.bottom > readingLine) {
          current = section;
        }
      });
      var currentId = current ? current.id : null;
      if (currentId === lastCurrentId) return;
      lastCurrentId = currentId;
      links.forEach(function (link) {
        link.classList.toggle(
          'is-current',
          !!currentId && link.getAttribute('href') === '#' + currentId
        );
      });
    }

    function scheduleMark() {
      if (spyRaf) return;
      spyRaf = window.requestAnimationFrame(mark);
    }

    mark();
    window.addEventListener('scroll', scheduleMark, { passive: true });
    window.addEventListener('resize', scheduleMark, { passive: true });
  }

  /* ── wiring ────────────────────────────────────────────────────────── */

  function init() {
    spySubnav();

    var checkAllButton = one('[data-settings-check-all]');
    if (checkAllButton) {
      checkAllButton.addEventListener('click', function () {
        busy(checkAllButton, true);
        allRowsPending();
        request(HEALTH_URL)
          .then(function (payload) {
            applyHealth(payload || {});
          })
          .catch(function (error) {
            /* the request itself failed: say so on every row rather than
               leaving "checking…" up forever, which would read as a hang */
            all('.settings-rail').forEach(function (row) {
              var provider = row.getAttribute('data-rail');
              setRailState(provider, 'error', 'check failed');
              setRailResult(
                provider,
                'GET ' + HEALTH_URL + ' could not be read: ' + error.message,
                'bad'
              );
            });
          })
          .then(function () {
            busy(checkAllButton, false);
          });
      });
    }

    all('[data-settings-rail-test]').forEach(function (button) {
      button.addEventListener('click', function () {
        var provider = button.getAttribute('data-settings-rail-test');
        setRailState(provider, 'pending', STATUS_WORDS.pending);
        busy(button, true);
        /* the same endpoint "Check all" uses: one probe set, one cache, so a
           per-rail press can never disagree with the whole set */
        request(HEALTH_URL)
          .then(function (payload) {
            var rails = (payload && payload.rails) || [];
            var mine = null;
            rails.forEach(function (rail) {
              if (rail.provider === provider) mine = rail;
            });
            applyHealth(payload || {});
            if (!mine) {
              setRailState(provider, 'error', 'not reported');
              setRailResult(
                provider,
                'GET ' + HEALTH_URL + ' answered without this rail at all.',
                'bad'
              );
            }
          })
          .catch(function (error) {
            setRailState(provider, 'error', 'check failed');
            setRailResult(
              provider,
              'GET ' + HEALTH_URL + ' could not be read: ' + error.message,
              'bad'
            );
          })
          .then(function () {
            busy(button, false);
          });
      });
    });

    all('[data-settings-rail-use]').forEach(function (button) {
      button.addEventListener('click', function () {
        var provider = button.getAttribute('data-settings-rail-use');
        var row = railRow(provider);
        var modelNode = row ? one('[data-rail-model]', row) : null;
        var model = modelNode ? modelNode.textContent.trim() : '';
        if (!model) {
          setRailResult(provider, 'No model is set for this rail, so there is nothing to select.', 'bad');
          return;
        }
        choose(provider, model, button);
      });
    });

    all('[data-settings-key-clear]').forEach(function (button) {
      button.addEventListener('click', function () {
        clearKey(button.getAttribute('data-settings-key-clear'), button);
      });
    });

    var providerSelect = one('[data-settings-provider]');
    var modelInput = one('[data-settings-model]');
    var applyButton = one('[data-settings-apply]');
    var resetButton = one('[data-settings-reset]');

    if (providerSelect) {
      providerSelect.addEventListener('change', function () {
        var option = providerSelect.options[providerSelect.selectedIndex];
        var fallback = option ? option.getAttribute('data-default-model') || '' : '';
        if (modelInput && fallback) modelInput.value = fallback;
        choose(providerSelect.value, modelInput ? modelInput.value : fallback, applyButton);
      });
    }

    if (modelInput) {
      modelInput.addEventListener('change', function () {
        if (!providerSelect) return;
        var model = modelInput.value.trim();
        if (!model) return;
        choose(providerSelect.value, model, applyButton);
      });
    }

    if (applyButton) {
      applyButton.addEventListener('click', function () {
        if (!providerSelect || !modelInput) return;
        var model = modelInput.value.trim();
        if (!model) {
          var active = one('[data-settings-active]');
          if (active) {
            active.textContent = 'A model name is required before anything can be applied.';
          }
          return;
        }
        choose(providerSelect.value, model, applyButton);
      });
    }

    if (resetButton) {
      resetButton.addEventListener('click', function () {
        resetSelection(resetButton);
      });
    }
  }

  /* ── the debug console: switch, filter, and an honest fallback ────────── */
  /*
   * The switch is *not* a second source of truth.  It writes debugEnabled to
   * the shell Store, and the console (js/debug-console.js) is the only thing
   * that acts on it — so the header's bug button and this switch can never
   * disagree, and a page that never loads the console says so out loud instead
   * of rendering a switch that writes nowhere.
   */

  var FILTER_VALUES = ["all", "api", "ai", "spotify", "hindsight", "error"];

  function debugBridge() {
    return window.HermesDebug && typeof window.HermesDebug.setEnabled === "function"
      ? window.HermesDebug
      : null;
  }

  function paintDebugSwitch(enabled) {
    all("[data-settings-debug-enabled]").forEach(function (node) {
      node.setAttribute("aria-checked", enabled ? "true" : "false");
      node.setAttribute("data-state", enabled ? "on" : "off");
    });
    var label = one("[data-settings-debug-state]");
    if (label) label.textContent = enabled ? "On" : "Off";
  }

  function reportDebugProblem(message) {
    var host = one("[data-settings-debug-error]");
    if (host) host.textContent = message;
  }

  function initDebugSection() {
    var switchButton = one("[data-settings-debug-enabled]");
    var filter = one("[data-settings-debug-filter]");
    if (!switchButton && !filter) return;

    var store = window.Store;
    var bridge = debugBridge();

    if (!store && !bridge) {
      /* Neither the shared store nor the console is on this page: the switch
         would be decoration, so it is disabled and the reason is stated. */
      if (switchButton) {
        switchButton.disabled = true;
        switchButton.setAttribute("aria-checked", "false");
      }
      reportDebugProblem(
        "Neither Store nor HermesDebug loaded on this page, so there is " +
        "nothing for this switch to control. The console script is the file " +
        "that enforces the setting."
      );
      return;
    }

    function isEnabled() {
      if (store && typeof store.get === "function") {
        return store.get("debugEnabled", false) === true;
      }
      return bridge ? bridge.enabled() === true : false;
    }

    function writeEnabled(next) {
      if (store && typeof store.set === "function") {
        /* The console subscribes to this key; writing it is the whole job. */
        store.set("debugEnabled", next);
      } else if (bridge) {
        bridge.setEnabled(next);
      }
      paintDebugSwitch(isEnabled());
    }

    paintDebugSwitch(isEnabled());

    if (switchButton) {
      switchButton.addEventListener("click", function () {
        writeEnabled(!isEnabled());
      });
    }

    if (store && typeof store.subscribe === "function") {
      store.subscribe("debugEnabled", function (value) {
        paintDebugSwitch(value === true);
      });
    }

    if (filter) {
      var stored = "";
      if (store && typeof store.get === "function") stored = store.get("debugFilter", "all");
      if (FILTER_VALUES.indexOf(stored) !== -1) filter.value = stored;
      else filter.value = "all";

      filter.addEventListener("change", function () {
        var value = FILTER_VALUES.indexOf(filter.value) === -1 ? "all" : filter.value;
        if (store && typeof store.set === "function") {
          store.set("debugFilter", value);
          return;
        }
        /* No store: fall back to the same localStorage key the console reads,
           so the choice survives even though the shared state did not load. */
        try {
          window.localStorage.setItem("hermes:debugFilter", JSON.stringify(value));
        } catch (error) {
          reportDebugProblem(
            "Storage refused the filter (" + error.message +
            "), so it applies to this page only."
          );
        }
      });
    }
  }

  /* ── the scope table: measured, or the reason it is not ───────────────── */

  var ME_URL = "/api/spotify/me";
  var CAPABILITIES_URL = "/api/spotify/capabilities";

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function note(host, message) {
    host.appendChild(el("p", "settings-hint", message));
  }

  /* A read that keeps the status code: "401" and "the reader failed" are
     different facts, and the sentence below has to be able to say which. */
  function fetchJson(url) {
    return window
      .fetch(url, { headers: { Accept: "application/json" }, credentials: "same-origin" })
      .then(function (response) {
        return response.text().then(function (text) {
          var body = null;
          try {
            body = text ? JSON.parse(text) : null;
          } catch (error) {
            body = null;
          }
          return {
            ok: response.ok,
            status: response.status,
            statusText: response.statusText,
            body: body
          };
        });
      });
  }

  function describeFailure(label, url, result) {
    var detail = result.body && (result.body.detail || result.body.message);
    var said = typeof detail === "string" ? " (" + detail + ")" : "";
    if (result.status === 401) {
      return label + " is not available to this browser: GET " + url +
        " answered 401 Unauthorized" + said + ", so this session is not signed " +
        'in to the API. That is not the same as "no scopes".';
    }
    return label + " could not be read: GET " + url + " answered " + result.status +
      (result.statusText ? " " + result.statusText : "") + said + ".";
  }

  function renderScopeTable(host, capabilities, profile, profileError, capabilitiesError) {
    var measured = capabilities && capabilities.measured === true;

    var facts = el("dl", "settings-facts");
    var holder = el("div", "settings-fact");
    holder.appendChild(el("dt", null, "Token holder"));
    var holderValue = el("dd");
    if (profile && (profile.display_name || profile.id)) {
      holderValue.textContent = profile.display_name || profile.id;
      if (profile.product) holderValue.textContent += " (" + profile.product + ")";
    } else {
      /* The reason is stated once, as its own sentence below the facts; the
         cell only has to be honest about having no value. */
      holderValue.textContent = "not read";
    }
    holder.appendChild(holderValue);
    facts.appendChild(holder);
    host.appendChild(facts);

    if (profileError) note(host, profileError);

    if (!capabilities) {
      note(host, capabilitiesError ||
        "The scope report could not be read, so no row here would be a measurement.");
      return;
    }

    if (!measured) {
      note(
        host,
        "The token carries no scope string, so the report is not measured " +
        "(source: " + (capabilities.source || "unknown") + "). Every scope " +
        "below is therefore unknown — this page will not call an unmeasured " +
        "scope missing."
      );
    }

    var granted = {};
    (capabilities.granted_scopes || []).forEach(function (scope) {
      granted[scope] = true;
    });

    /* Scope → the capability it belongs to, read from the API's own map so the
       label is the deployment's wording and not this file's invention. */
    var scopeLabels = {};
    var caps = capabilities.capabilities || {};
    Object.keys(caps).forEach(function (key) {
      var capability = caps[key] || {};
      (capability.scopes || []).forEach(function (scope) {
        scopeLabels[scope] = capability.label || key;
      });
    });

    var table = el("table", "settings-scopes-table");
    table.setAttribute("data-testid", "settings-scopes-table");
    table.appendChild(
      el("caption", "settings-keys-caption", "Required scopes, and what each one unlocks")
    );
    var head = el("thead");
    var headRow = el("tr");
    ["Scope", "Unlocks", "State"].forEach(function (title) {
      var cell = el("th", null, title);
      cell.setAttribute("scope", "col");
      headRow.appendChild(cell);
    });
    head.appendChild(headRow);
    table.appendChild(head);

    var body = el("tbody");
    (capabilities.required_scopes || []).forEach(function (scope) {
      var row = el("tr");
      var isGranted = granted[scope] === true;
      var state = !measured ? "not measured" : isGranted ? "granted" : "missing";
      row.setAttribute("data-scope", scope);
      row.setAttribute("data-state", state);
      row.appendChild(el("td", null, scope));
      row.appendChild(el("td", null, scopeLabels[scope] || "—"));
      var stateCell = el("td");
      var badgeClass = "ui-badge";
      if (state === "granted") badgeClass += " ui-badge-accent";
      else if (state === "missing") badgeClass += " ui-badge-warning";
      stateCell.appendChild(el("span", badgeClass, state));
      row.appendChild(stateCell);
      body.appendChild(row);
    });
    table.appendChild(body);
    host.appendChild(table);

    var counts = el(
      "p",
      "settings-hint",
      measured
        ? (capabilities.granted_scopes || []).length + " of " +
          (capabilities.required_scopes || []).length + " required scopes are on the token" +
          (capabilities.checked_at ? " (checked " + capabilities.checked_at + ")." : ".")
        : "No count is stated while the report is unmeasured."
    );
    counts.setAttribute("data-testid", "settings-scopes-counts");
    host.appendChild(counts);
  }

  function initSpotifyScopes() {
    var host = one("[data-settings-scope-table]");
    if (!host) return;

    host.textContent = "";
    var status = el("p", "settings-hint", "Reading the token's profile and scope report…");
    status.setAttribute("data-settings-scope-note", "");
    host.appendChild(status);

    var profile = null;
    var capabilities = null;
    var profileError = "";
    var capabilitiesError = "";

    var profileRequest = fetchJson(ME_URL).then(
      function (result) {
        if (result.ok) profile = result.body || null;
        else profileError = describeFailure("The owner's profile", ME_URL, result);
      },
      function (error) {
        profileError = "The owner's profile could not be read: GET " + ME_URL +
          " never answered — " + error.message;
      }
    );

    var capabilitiesRequest = fetchJson(CAPABILITIES_URL).then(
      function (result) {
        if (result.ok) capabilities = result.body || null;
        else capabilitiesError = describeFailure("The scope report", CAPABILITIES_URL, result);
      },
      function (error) {
        capabilitiesError = "The scope report could not be read: GET " +
          CAPABILITIES_URL + " never answered — " + error.message;
      }
    );

    Promise.all([profileRequest, capabilitiesRequest]).then(function () {
      host.textContent = "";
      renderScopeTable(host, capabilities, profile, profileError, capabilitiesError);
    });
  }

  /* ── session continuity: record this load, report the last one ────────── */

  function threadFromLocation() {
    var thread = "";
    try {
      var params = new URL(window.location.href).searchParams;
      thread = params.get("thread") || params.get("thread_id") || params.get("session_id") || "";
    } catch (error) {
      thread = "";
    }
    if (!thread) {
      var surface = one("[data-chat-thread-id]");
      thread = surface ? surface.getAttribute("data-chat-thread-id") || "" : "";
    }
    return thread === "default" ? "" : thread;
  }

  var SURFACE_LABELS = {
    "/": "Home",
    "/dashboard": "Home",
    "/chat": "Chat",
    "/library": "Library",
    "/library/liked": "Liked Songs",
    "/insights": "Insights",
    "/year-in-review": "Year in Review",
    "/explore": "Explore",
    "/visualizer": "Visualizer",
    "/history": "History",
    "/time-machine": "Time Machine",
    "/discover": "Discover",
    "/discover/similar": "Similar songs",
    "/discover/discography": "Artist discography",
    "/discover/genres": "Explore genres",
    "/discover/unknown": "Discover unknown",
    "/discover/releases": "Releases",
    "/recommend": "Recommendations",
    "/recommend/similar": "Create similar",
    "/cultural": "Cultural",
    "/quiz": "Vibe Quiz",
    "/memory": "Memory",
    "/compatibility": "Blend",
    "/system-status": "Status",
    "/digest": "Weekly digest",
    "/jobs": "Job history",
    "/settings": "Settings"
  };

  function surfaceLabel(path) {
    if (SURFACE_LABELS[path]) return SURFACE_LABELS[path];
    if (path.indexOf("/playlist/") === 0) return "Playlist";
    if (path.indexOf("/track/") === 0) return "Track";
    if (path.indexOf("/artist/") === 0) return "Artist";
    return path ? path.replace(/^\//, "") : "page";
  }

  function initSession() {
    var host = one("[data-settings-resume]");
    var store = window.Store;
    if (!store || typeof store.set !== "function") {
      if (host) {
        host.textContent = "Could not read browser storage, so there is no saved place to resume.";
      }
      return;
    }

    /* Read before writing: the stored surface is the page you came from, and
       writing this page's own path first would destroy exactly that fact. */
    var previousSurface = store.get("surface", "");
    var previousThread = store.get("threadId", "");
    var thread = threadFromLocation();

    store.set("surface", window.location.pathname);
    if (thread) store.set("threadId", thread);

    if (!host) return;
    var current = thread || previousThread;
    host.textContent = "";

    if (!previousSurface) {
      host.appendChild(document.createTextNode(
        "Nothing to resume yet — browse a few pages and your last page will appear here."
      ));
      return;
    }

    if (previousSurface === window.location.pathname) {
      host.appendChild(document.createTextNode("You're on this page. "));
    } else {
      host.appendChild(document.createTextNode("Last page: "));
      var link = el("a", null, surfaceLabel(previousSurface));
      link.setAttribute("href", previousSurface);
      host.appendChild(link);
      host.appendChild(document.createTextNode(". "));
    }
    host.appendChild(document.createTextNode(
      current
        ? "Chat will reopen your last thread."
        : "Chat will start a new thread."
    ));
  }

  function initLearningSection() {
    var list = one("[data-learning-directives]");
    var form = one("[data-learning-directive-form]");
    var input = one("[data-learning-directive-input]");
    var status = one("[data-learning-status]");
    var health = one("[data-learning-health]");
    var settingsRoot = one("[data-learning-signals]");

    function getJSON(url) {
      return fetch(url, { headers: { Accept: "application/json" }, credentials: "same-origin" })
        .then(function (r) { return r.ok ? r.json() : null; })
        .catch(function () { return null; });
    }

    function renderDirectives(rows) {
      if (!list) return;
      list.innerHTML = "";
      if (!rows || !rows.length) {
        var empty = el("li", "settings-hint", "No directives yet — add one above.");
        list.appendChild(empty);
        return;
      }
      rows.forEach(function (row) {
        var li = el("li", "settings-directive-item");
        var text = el("span", "settings-directive-text", row.directive);
        li.appendChild(text);
        var toggle = el("button", "ui-btn ui-btn-ghost", row.enabled ? "On" : "Off");
        toggle.type = "button";
        toggle.setAttribute("aria-pressed", row.enabled ? "true" : "false");
        toggle.addEventListener("click", function () {
          fetch("/api/learning/directives/" + row.id, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            credentials: "same-origin",
            body: JSON.stringify({ enabled: !row.enabled }),
          }).then(loadDirectives).catch(function () {});
        });
        li.appendChild(toggle);
        var del = el("button", "ui-btn ui-btn-ghost", "Delete");
        del.type = "button";
        del.addEventListener("click", function () {
          fetch("/api/learning/directives/" + row.id, {
            method: "DELETE",
            credentials: "same-origin",
          }).then(loadDirectives).catch(function () {});
        });
        li.appendChild(del);
        list.appendChild(li);
      });
    }

    function loadDirectives() {
      return getJSON("/api/learning/directives").then(function (data) {
        renderDirectives(data && data.directives);
      });
    }

    function loadSignals() {
      return getJSON("/api/learning/signals").then(function (data) {
        var signals = (data && data.signals) || {};
        if (!settingsRoot) return;
        Array.prototype.forEach.call(settingsRoot.querySelectorAll("[data-learning-signal]"), function (box) {
          var key = box.getAttribute("data-learning-signal");
          if (key in signals) box.checked = !!signals[key];
        });
      });
    }

    if (settingsRoot) {
      settingsRoot.addEventListener("change", function () {
        var payload = {};
        Array.prototype.forEach.call(settingsRoot.querySelectorAll("[data-learning-signal]"), function (box) {
          payload[box.getAttribute("data-learning-signal")] = !!box.checked;
        });
        fetch("/api/learning/signals", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          credentials: "same-origin",
          body: JSON.stringify(payload),
        }).catch(function () {});
      });
    }

    if (form) {
      form.addEventListener("submit", function (event) {
        event.preventDefault();
        var value = (input && input.value ? input.value : "").trim();
        if (!value) return;
        fetch("/api/learning/directives", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          credentials: "same-origin",
          body: JSON.stringify({ directive: value, enabled: true }),
        }).then(function (r) {
          if (!r.ok) throw new Error("HTTP " + r.status);
          if (input) input.value = "";
          if (status) status.textContent = "Directive saved.";
          return loadDirectives();
        }).catch(function () {
          if (status) status.textContent = "Could not save directive.";
        });
      });
    }

    var rebuild = one("[data-learning-rebuild]");
    if (rebuild) {
      rebuild.addEventListener("click", function () {
        rebuild.disabled = true;
        if (status) status.textContent = "Rebuilding learning memory…";
        fetch("/api/hindsight/synthesize", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          credentials: "same-origin",
          body: JSON.stringify({ background: false }),
        }).then(function (r) { return r.ok ? r.json() : null; }).then(function (data) {
          if (status) status.textContent = data ? "Learning rebuild requested." : "Rebuild unavailable.";
        }).catch(function () {
          if (status) status.textContent = "Rebuild unavailable.";
        }).finally(function () { rebuild.disabled = false; });
      });
    }

    getJSON("/api/hindsight/status").then(function (data) {
      if (!health) return;
      if (!data) {
        health.textContent = "Hindsight status unavailable.";
        return;
      }
      var enabled = data.enabled != null ? (data.enabled ? "enabled" : "disabled") : "unknown";
      health.textContent = "Hindsight: " + enabled + (data.healthy === false ? " · degraded" : "");
    });
    loadDirectives();
    loadSignals();
  }

  function initMcpSection() {
    var list = one("[data-mcp-servers]");
    var form = one("[data-mcp-form]");
    var status = one("[data-mcp-status]");

    function render(servers) {
      if (!list) return;
      list.innerHTML = "";
      (servers || []).forEach(function (srv) {
        var li = el("li", "settings-mcp-item");
        li.appendChild(el("strong", null, srv.name));
        li.appendChild(document.createTextNode(" — " + (srv.url || "") + (srv.enabled ? "" : " (disabled)")));
        var test = el("button", "ui-btn ui-btn-ghost", "Test");
        test.type = "button";
        test.addEventListener("click", function () {
          if (status) status.textContent = "Discovering " + srv.name + "…";
          fetch("/api/mcp/servers/" + encodeURIComponent(srv.name) + "/test", {
            method: "POST",
            credentials: "same-origin",
          }).then(function (r) { return r.json(); }).then(function (data) {
            if (status) status.textContent = data && data.ok
              ? srv.name + ": " + ((data.tools || []).length) + " tool(s)"
              : srv.name + ": unreachable";
          }).catch(function () { if (status) status.textContent = "Test failed."; });
        });
        li.appendChild(test);
        var del = el("button", "ui-btn ui-btn-ghost", "Delete");
        del.type = "button";
        del.addEventListener("click", function () {
          fetch("/api/mcp/servers/" + encodeURIComponent(srv.name), {
            method: "DELETE",
            credentials: "same-origin",
          }).then(load).catch(function () {});
        });
        li.appendChild(del);
        list.appendChild(li);
      });
      if (!servers || !servers.length) {
        list.appendChild(el("li", "settings-hint", "No MCP plugins configured."));
      }
    }

    function load() {
      fetch("/api/mcp/servers", { headers: { Accept: "application/json" }, credentials: "same-origin" })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (data) { render(data && data.servers); })
        .catch(function () { render([]); });
    }

    if (form) {
      form.addEventListener("submit", function (event) {
        event.preventDefault();
        var name = (one("[data-mcp-name]") || {}).value || "";
        var url = (one("[data-mcp-url]") || {}).value || "";
        var token = (one("[data-mcp-token]") || {}).value || "";
        fetch("/api/mcp/servers", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          credentials: "same-origin",
          body: JSON.stringify({ name: name.trim(), url: url.trim(), bearer_token: token.trim(), enabled: true }),
        }).then(function (r) {
          if (!r.ok) throw new Error("HTTP " + r.status);
          if (status) status.textContent = "MCP server saved.";
          form.reset();
          load();
        }).catch(function () { if (status) status.textContent = "Could not save MCP server."; });
      });
    }
    load();
  }

  function initHealthSection() {
    var rail = one("[data-settings-rail-circuit]");
    var quota = one("[data-settings-quota]");
    var poller = one("[data-settings-poller]");
    if (!rail && !quota && !poller) return;
    fetch("/api/system/status", { headers: { Accept: "application/json" }, credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) {
        if (!data) throw new Error("unavailable");
        if (rail) {
          var circuits = data.llm_rail_circuit || {};
          var openKeys = Object.keys(circuits).filter(function (k) {
            return circuits[k] && circuits[k].circuit_open;
          });
          rail.textContent = openKeys.length
            ? "LLM rail circuit open: " + openKeys.join(", ")
            : "LLM rail circuit: all rails closed";
        }
        if (quota) {
          if (data.spotify_quota) {
            var q = data.spotify_quota;
            quota.textContent = q.quota_blocked
              ? "Spotify 24h QUOTA_EXCEEDED breaker open — " + Math.round(q.quota_24h_seconds || 0) + "s left"
              : q.rolling_blocked
                ? "Spotify 30s rolling 429 cooldown — " + Math.round(q.rolling_429_seconds || 0) + "s left"
                : "Spotify quota breaker: closed";
          } else {
            quota.textContent = "Spotify quota breaker: closed";
          }
        }
        if (poller) {
          if (data.scheduler) {
            poller.textContent = "Playback poller: " + (data.scheduler.running ? "running" : "idle");
          } else {
            poller.textContent = "Playback poller: idle";
          }
        }
      })
      .catch(function () {
        if (rail) rail.textContent = "LLM rail circuit: unavailable";
        if (quota) quota.textContent = "Spotify quota breaker: unavailable";
        if (poller) poller.textContent = "Playback poller: unavailable";
      });
  }

  function initSecuritySection() {
    var lock = one("[data-settings-lock]");
    var status = one("[data-settings-security-status]");
    if (!lock) return;
    lock.addEventListener("click", function () {
      lock.disabled = true;
      fetch("/api/session/logout", { method: "POST", credentials: "same-origin" })
        .then(function () {
          if (status) status.textContent = "Signed out — redirecting…";
          window.location.href = "/signin";
        })
        .catch(function () {
          lock.disabled = false;
          if (status) status.textContent = "Sign out failed.";
        });
    });
  }

  function boot() {
    [
      init,
      initDebugSection,
      initSpotifyScopes,
      initSession,
      initLearningSection,
      initMcpSection,
      initHealthSection,
      initSecuritySection
    ].forEach(function (fn) {
      try {
        fn();
      } catch (err) {
        if (window.console && console.warn) {
          console.warn("settings section init failed:", err);
        }
      }
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
