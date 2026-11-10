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

    function mark() {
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
      links.forEach(function (link) {
        link.classList.toggle(
          'is-current',
          !!current && link.getAttribute('href') === '#' + current.id
        );
      });
    }

    mark();
    window.addEventListener('scroll', mark, { passive: true });
    window.addEventListener('resize', mark, { passive: true });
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

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
