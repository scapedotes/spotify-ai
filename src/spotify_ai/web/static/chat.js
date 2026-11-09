/**
 * Spotify AI Analytics — the chat engine (F-1)
 *
 * One engine, two surfaces.  It binds to every ``[data-chat-surface]`` on the
 * page and finds the parts it needs by ``data-chat-role``:
 *
 * * ``sheet`` — the bottom sheet the shell renders on every page
 *   (``templates/partials/_chat_sheet.html``); ``js/chat-sheet.js`` owns its
 *   chrome (the trigger, the gesture, the scroll it restores) and calls
 *   ``activate()`` when it opens;
 * * ``page`` — ``/chat`` itself.
 *
 * Before F-1 this file read ``#chat-form``/``#chat-input``/… straight out of
 * the document, which is exactly why the chat could only exist on one page.
 * The ids are still there on ``/chat`` (the streaming tests drive them by
 * name), they are just no longer how the engine finds its DOM.
 *
 * The polish U-6 asked for, on both surfaces:
 *
 * * a **streaming cursor** (the ``typing-cursor`` caret, on until ``done``)
 *   and an observable ``data-chat-streaming`` state on the surface;
 * * **stop** — the in-flight turn is aborted, and what already arrived stays;
 * * **retry** — per message, and on the error strip;
 * * **copy** — per message, and for a SQL block;
 * * the **SQL toggle** per message (the block lives in the bubble that owns
 *   it, so two answers cannot share one);
 * * the **session list** — the owner's threads, from ``/api/chat/threads``.
 *
 * Every turn is posted with the surface's ``data-chat-thread-id``: the owner's
 * durable thread, resolved by the server (see ``services/chat_thread.py``).
 * That is what makes a thread survive a deploy — no thread id is minted here.
 *
 * F-2 adds the *other* half of "where": the page also names the entity it is
 * about (this playlist / this artist / this track / this period), the sheet
 * renders it as a chip, and every turn posts it as ``context``.  The value is
 * read out of the document's own markup and never stored, so clearing the chip
 * is the only way it can go away — and leaving the page is the only way it can
 * arrive.
 */

(function () {
  "use strict";

  var QUERY_URL = "/api/chat/query";

  // LLM-1 · the chat's model is a runtime choice, not a deploy.  The server is
  // authoritative (``llm.json`` under the runtime dir, mode 0600); this module
  // keeps the one in-page copy so every surface on the document agrees, and
  // attaches the choice to each turn as ``provider``/``model``.
  var LLM_URL = "/api/system/llm";
  var LLM_TEST_URL = "/api/system/llm/test";
  var LLM_CLEAR_KEY_URL = "/api/system/llm/key/clear";

  var runtimeModel = null; // the active selection, or null for the env rail
  var providerRegistry = null; // GET /api/system/llm → providers
  var defaultModel = ""; // the deployment's model, for the "no choice" label
  var modelWatchers = [];

  /** Register a callback fired whenever the active selection changes. */
  function watchModel(fn) {
    modelWatchers.push(fn);
    fn(runtimeModel);
  }

  /** Publish a selection to every bound surface. */
  function announceModel(selection) {
    runtimeModel = selection || null;
    modelWatchers.forEach(function (fn) {
      try {
        fn(runtimeModel);
      } catch (err) {
        console.error("chat: model watcher failed", err);
      }
    });
  }

  /** Human label for a registry key, falling back to the key itself. */
  function providerLabel(provider) {
    var list = providerRegistry || [];
    for (var i = 0; i < list.length; i++) {
      if (list[i].provider === provider) return list[i].label;
    }
    return provider || "";
  }

  /** The registry entry for a provider key, or null. */
  function providerSpec(provider) {
    var list = providerRegistry || [];
    for (var i = 0; i < list.length; i++) {
      if (list[i].provider === provider) return list[i];
    }
    return null;
  }

  // ── Small helpers ──────────────────────────────────────────────────────

  /** A named part of a surface. */
  function role(root, name) {
    return root.querySelector('[data-chat-role="' + name + '"]');
  }

  /** Escape HTML entities to prevent XSS. */
  function esc(str) {
    var div = document.createElement("div");
    div.appendChild(document.createTextNode(str == null ? "" : String(str)));
    return div.innerHTML;
  }

  /** Minimal markdown-to-HTML for chat output.  Escapes first, always. */
  function markdownToHtml(text) {
    if (!text) return "";
    var html = esc(text);

    var codeBlocks = [];
    html = html.replace(/```(\w*)\s*([\s\S]*?)```/g, function (_, lang, code) {
      var idx = codeBlocks.length;
      codeBlocks.push({
        lang: lang || "",
        code: code.replace(/&amp;quot;/g, "&quot;"),
      });
      return "%%CODEBLOCK_" + idx + "%%";
    });

    html = html.replace(/`([^`]+)`/g, "<code>$1</code>");
    html = html.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    html = html.replace(/\*([^*]+)\*/g, "<em>$1</em>");
    html = html.replace(/\n\n/g, "</p><p>");
    html = html.replace(/\n/g, "<br>");
    if (html.charAt(0) !== "<") html = "<p>" + html + "</p>";

    html = html.replace(/%%CODEBLOCK_(\d+)%%/g, function (_, idx) {
      var block = codeBlocks[parseInt(idx, 10)];
      var lang = block.lang.toLowerCase();
      var code = esc(block.code);
      if (lang === "sql" || lang === "") {
        return sqlBlockMarkup(code);
      }
      return '<pre><code class="language-' + esc(lang) + '">' + code + "</code></pre>";
    });

    return html;
  }

  /** The SQL block: a per-message toggle and its own copy button. */
  function sqlBlockMarkup(code) {
    return (
      '<div class="chat-sql-block" data-chat-role="sql-block">' +
      '<button type="button" class="chat-sql-toggle collapsed" data-chat-role="sql-toggle" aria-expanded="false">' +
      '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="9 18 15 12 9 6"/></svg>' +
      " SQL Query</button>" +
      '<button type="button" class="copy-btn" data-chat-role="sql-copy" title="Copy SQL">' +
      '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>' +
      " Copy</button>" +
      '<div class="chat-sql-body collapsed"><pre><code>' +
      code +
      "</code></pre></div>" +
      "</div>"
    );
  }

  /** Show "Copied!" on *btn* for a moment — the visible half of a copy. */
  function flashCopied(btn, label) {
    var original = btn.getAttribute("data-original-label") || btn.textContent;
    btn.setAttribute("data-original-label", original);
    btn.setAttribute("data-copied", "true");
    btn.textContent = label || "Copied";
    window.setTimeout(function () {
      btn.removeAttribute("data-copied");
      btn.textContent = btn.getAttribute("data-original-label") || "Copy";
    }, 1500);
  }

  /** Copy text to the clipboard, if the page is allowed to (secure context). */
  function copyText(text, btn, label) {
    if (!text) return;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(
        function () {
          if (btn) flashCopied(btn, label);
        },
        function () {
          /* a copy that was refused is not an error worth a toast */
        }
      );
      return;
    }
    if (btn) flashCopied(btn, label);
  }

  // ── The SQL toggle (kept global: older markup calls them by name) ──────

  window.toggleSqlBlock = function (btn) {
    // B-8 · the completed-answer markup puts a copy button between the toggle
    // and its body, so `nextElementSibling` was the *copy button*: activating
    // the toggle (by mouse or keyboard) marked the wrong element and left the
    // SQL collapsed.  The body is found inside the toggle's own block instead.
    var block = btn.closest(".chat-sql-block");
    var body = block ? block.querySelector(".chat-sql-body") : btn.nextElementSibling;
    if (!body) return;
    var wasCollapsed = body.classList.contains("collapsed");
    body.classList.toggle("collapsed");
    btn.classList.toggle("collapsed");
    btn.setAttribute("aria-expanded", wasCollapsed ? "true" : "false");
    if (wasCollapsed) {
      body.style.maxHeight = body.scrollHeight + "px";
      window.requestAnimationFrame(function () {
        body.style.maxHeight = "";
      });
    } else {
      body.style.maxHeight = body.scrollHeight + "px";
      window.requestAnimationFrame(function () {
        body.style.maxHeight = "0";
      });
    }
  };

  window.copySqlBlock = function (btn) {
    var block = btn.closest(".chat-sql-block");
    if (!block) return;
    var code = block.querySelector("code");
    if (!code) return;
    copyText(code.textContent, btn, "Copied!");
  };

  // ── The surface ────────────────────────────────────────────────────────

  /**
   * Wire one chat surface.
   *
   * @param {HTMLElement} root — an element carrying ``data-chat-surface``
   * @returns {object|null} the surface's API, or null when the markup is not
   *   a surface (no transcript container) so one bad element cannot stop the
   *   other surfaces from binding.
   */
  function createSurface(root) {
    var messagesEl = role(root, "messages");
    if (!messagesEl) return null;

    var form = role(root, "form");
    var input = role(root, "input");
    var sendBtn = role(root, "send");
    var stopBtn = role(root, "stop");
    var errorEl = role(root, "error");
    var errorText = role(root, "error-text");
    var errorRetry = role(root, "error-retry");
    var errorDismiss = role(root, "error-dismiss");
    var threadList = role(root, "thread-list");
    var newThreadBtn = role(root, "new-thread");
    var closeBtn = role(root, "close");
    // F-2 · the entity the page named, and the control that clears it.
    var contextEl = role(root, "context");
    var contextClear = role(root, "context-clear");
    // LLM-1 · the model panel (``partials/_chat_model.html``).
    var modelPanel = role(root, "model-panel");
    var modelForm = role(root, "model-form");
    var modelProvider = role(root, "model-provider");
    var modelIdEl = role(root, "model-id");
    var modelKeyEl = role(root, "model-key");
    var modelCurrentEl = role(root, "model-current");
    var modelStatusEl = role(root, "model-status");
    var modelTestBtn = role(root, "model-test");
    var modelClearKeyBtn = role(root, "model-clear-key");
    var modelResetBtn = role(root, "model-reset");

    var urls = {
      query: root.getAttribute("data-chat-query-url") || QUERY_URL,
      thread: root.getAttribute("data-chat-thread-url") || "/api/chat/thread",
      newThread:
        root.getAttribute("data-chat-new-thread-url") || "/api/chat/thread/new",
      threads: root.getAttribute("data-chat-threads-url") || "/api/chat/threads",
      history: root.getAttribute("data-chat-history-url") || "/api/chat/history",
    };

    var restore = root.getAttribute("data-chat-restore") === "true";
    var state = {
      threadId: root.getAttribute("data-chat-thread-id") || "default",
      ownerThreadId: root.getAttribute("data-chat-thread-id") || "default",
      streaming: false,
      controller: null,
      lastQuery: "",
      threadLoaded: false,
      threadsLoaded: false,
      // F-2 · the entity this page named, read out of this document and
      // nowhere else (``readContext`` below); ``null`` once it is cleared.
      context: readContext(),
      // LLM-1 · the provider list is fetched once per surface, on activation.
      modelLoaded: false,
    };
    // The surface states its own context, so a test (or the console) can read
    // it off the element instead of guessing at the chip's attributes.
    if (state.context) root.setAttribute("data-chat-context", state.context.kind);

    // ── The surface's context (F-2) ──────────────────────────────────────

    /**
     * What this page is about, read from the sheet's own markup.
     *
     * Deliberately a read of *the current document* rather than anything
     * remembered: there is no cookie, no ``localStorage`` and no module state
     * behind the chip, so a page the owner has left cannot put a context on
     * this one.  A page that named no entity renders a chip that is ``hidden``
     * and carries no kind — which is why both are checked, and why the check
     * is here rather than at the point of use.
     *
     * @returns {{kind: string, label: string, reference: string}|null}
     */
    function readContext() {
      if (!contextEl || contextEl.hidden) return null;
      var kind = contextEl.getAttribute("data-chat-context-kind");
      if (!kind) return null;
      return {
        kind: kind,
        label: contextEl.getAttribute("data-chat-context-label") || "",
        reference: contextEl.getAttribute("data-chat-context-reference") || "",
      };
    }

    /**
     * Drop the context for this document: the chip goes, and every later turn
     * is asked without it.  Turns already asked are untouched — they were
     * answered with the context they were asked with.
     */
    function clearContext() {
      state.context = null;
      if (contextEl) {
        contextEl.hidden = true;
        contextEl.removeAttribute("data-chat-context-kind");
        contextEl.removeAttribute("data-chat-context-label");
        contextEl.removeAttribute("data-chat-context-reference");
      }
      root.removeAttribute("data-chat-context");
      root.setAttribute("data-chat-context-cleared", "true");
    }

    function setStreaming(on) {
      state.streaming = on;
      root.setAttribute("data-chat-streaming", on ? "true" : "false");
      if (stopBtn) stopBtn.hidden = !on;
      if (sendBtn) sendBtn.disabled = on || !(input && input.value.trim());
    }

    function scrollToBottom() {
      window.requestAnimationFrame(function () {
        messagesEl.scrollTop = messagesEl.scrollHeight;
      });
    }

    function clearWelcome() {
      var welcome = messagesEl.querySelector(".chat-welcome");
      if (welcome) welcome.remove();
    }

    // ── Message rendering ────────────────────────────────────────────────

    /**
     * One bubble.  ``question`` is kept in the closure so *Retry* re-runs the
     * message that produced this answer, not "the last thing anyone asked".
     */
    function createBubble(roleName, text, question) {
      var div = document.createElement("div");
      div.className = "chat-msg " + roleName;
      div.setAttribute("data-chat-msg-role", roleName);

      var label = document.createElement("div");
      label.className = "chat-msg-role";
      label.textContent = roleName === "user" ? "You" : "Spotify AI";
      div.appendChild(label);

      var content = document.createElement("div");
      content.className = "chat-msg-content";
      content.setAttribute("data-chat-role", "msg-content");
      if (text) content.innerHTML = markdownToHtml(text);
      div.appendChild(content);

      var actions = document.createElement("div");
      actions.className = "ui-chat-msg-actions";
      actions.setAttribute("data-chat-role", "msg-actions");

      var copy = document.createElement("button");
      copy.type = "button";
      copy.className = "ui-btn ui-btn-ghost ui-chat-action";
      copy.setAttribute("data-chat-action", "copy");
      copy.textContent = "Copy";
      copy.addEventListener("click", function () {
        copyText(content.textContent, copy, "Copied");
      });
      actions.appendChild(copy);

      if (roleName === "assistant") {
        var retry = document.createElement("button");
        retry.type = "button";
        retry.className = "ui-btn ui-btn-ghost ui-chat-action";
        retry.setAttribute("data-chat-action", "retry");
        retry.textContent = "Retry";
        retry.addEventListener("click", function () {
          if (question) ask(question);
        });
        actions.appendChild(retry);
      }
      div.appendChild(actions);
      return div;
    }

    /** The assistant bubble a page-scoped handler is filling, if any. */
    var current = null; // {bubble, content, question}

    function updateContent(chunk) {
      if (!current) return;
      var blocks = Array.prototype.slice.call(
        current.content.querySelectorAll(".chat-sql-block")
      );
      current.content.innerHTML = markdownToHtml(current.assistantText);
      for (var i = 0; i < blocks.length; i++) current.content.appendChild(blocks[i]);
      scrollToBottom();
    }

    function insertSqlBlock(sql) {
      if (!current || !sql) return;
      current.content.classList.remove("typing-cursor");
      var holder = document.createElement("div");
      holder.innerHTML = sqlBlockMarkup(esc(sql));
      current.content.appendChild(holder.firstChild);
      current.content.classList.add("typing-cursor");
      scrollToBottom();
    }

    function thinkingContainer(bubble) {
      var container = bubble.querySelector(".thinking-steps");
      if (!container) {
        container = document.createElement("div");
        container.className = "thinking-steps";
        var content = bubble.querySelector(".chat-msg-content");
        bubble.insertBefore(container, content);
      }
      return container;
    }

    function memoryContainer(bubble) {
      var container = bubble.querySelector(".memory-indicator-multiple");
      if (!container) {
        container = document.createElement("div");
        container.className = "memory-indicator-multiple";
        var content = bubble.querySelector(".chat-msg-content");
        var steps = bubble.querySelector(".thinking-steps");
        bubble.insertBefore(
          container,
          steps && steps.nextSibling ? steps.nextSibling : content
        );
      }
      return container;
    }

    function loadingIndicator() {
      var div = document.createElement("div");
      div.className = "chat-loading";
      div.setAttribute("data-chat-role", "loading");
      div.innerHTML =
        '<span>Thinking</span><div class="chat-loading-dots"><span></span><span></span><span></span></div>';
      messagesEl.appendChild(div);
      scrollToBottom();
    }

    function hideLoading() {
      var el = role(root, "loading");
      if (el) el.remove();
    }

    // ── Errors ───────────────────────────────────────────────────────────

    function showError(message, retry) {
      if (!errorEl) return;
      if (errorText) errorText.textContent = message;
      errorEl.hidden = false;
      if (errorRetry) {
        errorRetry.hidden = !retry;
        if (retry) {
          errorRetry.onclick = function () {
            hideError();
            ask(state.lastQuery);
          };
        }
      }
      if (errorDismiss) errorDismiss.onclick = hideError;
    }

    function hideError() {
      if (!errorEl) return;
      errorEl.hidden = true;
      if (errorRetry) errorRetry.hidden = true;
    }

    // ── The stream ───────────────────────────────────────────────────────

    function handleEvent(event, bubble) {
      var type = event.type;
      var content = event.content || "";
      switch (type) {
        case "intent":
          var steps = thinkingContainer(bubble);
          var step = document.createElement("details");
          step.className = "thinking-step";
          step.open = true;
          step.innerHTML =
            "<summary>Intent: " +
            esc(content) +
            "</summary>" +
            '<div class="thinking-step-body"><div class="thinking-step-item">' +
            '<span class="thinking-step-label">Classified intent:</span>' +
            '<span class="thinking-step-value"><code>' +
            esc(content) +
            "</code></span></div></div>";
          steps.appendChild(step);
          scrollToBottom();
          break;

        case "tool_call":
          var tools;
          try {
            tools = JSON.parse(content);
          } catch (_) {
            tools = [{ tool: content }];
          }
          var container = thinkingContainer(bubble);
          tools.forEach(function (call) {
            var name = call.tool || call.name || "tool";
            var body =
              '<div class="thinking-step-body"><div class="thinking-step-item">' +
              '<span class="thinking-step-value"><code>' +
              esc(JSON.stringify(call.params || call, null, 2)) +
              "</code></span></div></div>";
            var toolStep = document.createElement("details");
            toolStep.className = "thinking-step";
            toolStep.open = true;
            toolStep.innerHTML = "<summary>Tool: " + esc(name) + "</summary>" + body;
            container.appendChild(toolStep);
          });
          scrollToBottom();
          break;

        case "memory":
          var data;
          try {
            data = JSON.parse(content);
          } catch (_) {
            data = { text: content };
          }
          var badge = document.createElement("span");
          badge.className = "memory-indicator";
          badge.innerHTML =
            '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M21 12c0 1.66-4 3-9 3s-9-1.34-9-3"/><path d="M3 5v14c0 1.66 4 3 9 3s9-1.34 9-3V5"/></svg> ' +
            esc(data.action || data.type || "memory");
          memoryContainer(bubble).appendChild(badge);
          scrollToBottom();
          break;

        case "sql":
          if (!current) break;
          current.sql += content;
          current.sawSql = true;
          break;

        case "text":
          if (!current) break;
          if (current.sawSql && content.trim()) {
            insertSqlBlock(current.sql);
            current.sql = "";
            current.sawSql = false;
            current.sqlFlushed = true;
          }
          current.assistantText += content;
          updateContent(content);
          break;

        case "error":
          if (content) {
            hideLoading();
            removeBubble(bubble);
            showError(content, true);
          }
          break;

        case "done":
          hideLoading();
          if (current) {
            if (current.sql && !current.sqlFlushed) {
              insertSqlBlock(current.sql);
              current.sql = "";
            }
            current.content.classList.remove("typing-cursor");
            if (typeof window.hljs !== "undefined") {
              bubble
                .querySelectorAll(".chat-sql-block code")
                .forEach(function (el) {
                  window.hljs.highlightElement(el);
                });
            }
          }
          break;
      }
    }

    function removeBubble(bubble) {
      if (bubble && bubble.parentNode) bubble.remove();
      if (current && current.bubble === bubble) current = null;
    }

    // ── Runtime model (LLM-1) ────────────────────────────────────────────
    //
    // The panel is a form because that is what a screen reader and the Enter
    // key expect; the buttons that are not "save" are ``type="button"`` so
    // Enter on the model id never probes the rail by accident.

    function setModelStatus(message, tone) {
      if (!modelStatusEl) return;
      modelStatusEl.textContent = message || "";
      if (tone) modelStatusEl.setAttribute("data-tone", tone);
      else modelStatusEl.removeAttribute("data-tone");
    }

    function fillProviders(providers) {
      if (!modelProvider) return;
      modelProvider.innerHTML = "";
      (providers || []).forEach(function (item) {
        var option = document.createElement("option");
        option.value = item.provider;
        option.textContent = item.label + (item.has_key ? " · key set" : "");
        modelProvider.appendChild(option);
      });
    }

    function syncModelControls() {
      var selection = runtimeModel;
      var label = selection
        ? providerLabel(selection.provider) + " · " + selection.model
        : "deployment default" + (defaultModel ? " · " + defaultModel : "");
      if (modelCurrentEl) modelCurrentEl.textContent = label;
      if (selection && modelProvider) modelProvider.value = selection.provider;
      if (selection && modelIdEl) modelIdEl.value = selection.model;
      if (modelKeyEl) {
        modelKeyEl.value = "";
        modelKeyEl.placeholder =
          selection && selection.has_key
            ? "a key is stored — paste a new one to replace it"
            : "paste a key — stored, never shown again";
      }
      root.setAttribute(
        "data-chat-model",
        selection ? selection.provider : ""
      );
    }

    /** Load the registry and the persisted choice, then paint the panel. */
    function loadModelConfig() {
      if (!modelPanel) return Promise.resolve(null);
      return fetch(LLM_URL, { headers: { Accept: "application/json" } })
        .then(function (response) {
          if (!response.ok) throw new Error("HTTP " + response.status);
          return response.json();
        })
        .then(function (data) {
          providerRegistry = data.providers || [];
          defaultModel = (data.default && data.default.model) || "";
          fillProviders(providerRegistry);
          var picked = data.selection
            ? data.selection.provider
            : (data.default && data.default.provider) || "";
          var spec = providerSpec(picked);
          if (modelProvider && picked) modelProvider.value = picked;
          if (modelIdEl && !data.selection && spec) {
            modelIdEl.value = spec.default_model || "";
          }
          announceModel(data.selection);
          syncModelControls();
          return data;
        })
        .catch(function (err) {
          setModelStatus("Could not load providers: " + err.message, "error");
          return null;
        });
    }

    function onProviderChange() {
      var provider = modelProvider ? modelProvider.value : "";
      var spec = providerSpec(provider);
      if (spec) {
        if (modelIdEl) modelIdEl.value = spec.default_model || "";
        if (modelKeyEl) {
          modelKeyEl.placeholder = spec.has_key
            ? "a key is stored — paste a new one to replace it"
            : "paste a key — stored, never shown again";
        }
        setModelStatus(spec.note || "");
      }
    }

    function saveModel(event) {
      if (event) event.preventDefault();
      if (!modelProvider || !modelIdEl) return;
      var provider = modelProvider.value;
      var model = (modelIdEl.value || "").trim();
      if (!provider || !model) {
        setModelStatus("Pick a provider and a model id.", "error");
        return;
      }
      var body = { provider: provider, model: model };
      // An empty key leaves the stored one alone, so re-saving a model does
      // not force the owner to paste the same secret again.
      if (modelKeyEl && modelKeyEl.value) body.api_key = modelKeyEl.value;
      setModelStatus("Saving…");
      fetch(LLM_URL, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      })
        .then(function (response) {
          return response
            .json()
            .catch(function () {
              return {};
            })
            .then(function (data) {
              if (!response.ok) {
                throw new Error(data.detail || "HTTP " + response.status);
              }
              return data;
            });
        })
        .then(function () {
          if (modelKeyEl) modelKeyEl.value = "";
          return loadModelConfig().then(function () {
            setModelStatus(
              "Using " + providerLabel(provider) + " · " + model + ".",
              "ok"
            );
          });
        })
        .catch(function (err) {
          setModelStatus("Save failed: " + err.message, "error");
        });
    }

    function testModel() {
      setModelStatus("Testing…");
      fetch(LLM_TEST_URL, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      })
        .then(function (response) {
          return response
            .json()
            .catch(function () {
              return {};
            })
            .then(function (data) {
              if (!response.ok) {
                throw new Error(data.detail || "HTTP " + response.status);
              }
              return data;
            });
        })
        .then(function (data) {
          if (data.ok) {
            setModelStatus(
              "OK · " +
                data.model +
                " · " +
                data.latency_ms +
                " ms" +
                (data.reply ? " · " + data.reply : ""),
              "ok"
            );
          } else {
            setModelStatus(
              "Test failed · " + (data.error || "unknown error"),
              "error"
            );
          }
        })
        .catch(function (err) {
          setModelStatus("Test failed: " + err.message, "error");
        });
    }

    function clearModelKey() {
      var provider = modelProvider ? modelProvider.value : "";
      if (!provider) return;
      setModelStatus("Clearing key…");
      fetch(LLM_CLEAR_KEY_URL, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ provider: provider }),
      })
        .then(function (response) {
          if (!response.ok) throw new Error("HTTP " + response.status);
          return response.json();
        })
        .then(function () {
          return loadModelConfig().then(function () {
            setModelStatus("Key cleared for " + providerLabel(provider) + ".", "ok");
          });
        })
        .catch(function (err) {
          setModelStatus("Clear failed: " + err.message, "error");
        });
    }

    function resetModel() {
      setModelStatus("Resetting…");
      fetch(LLM_URL, { method: "DELETE" })
        .then(function (response) {
          if (!response.ok) throw new Error("HTTP " + response.status);
          return response.json();
        })
        .then(function () {
          return loadModelConfig().then(function () {
            setModelStatus("Back to the deployment default.", "ok");
          });
        })
        .catch(function (err) {
          setModelStatus("Reset failed: " + err.message, "error");
        });
    }

    /** Ask a question and stream the answer into a new assistant bubble. */
    function ask(question) {
      var trimmed = (question || "").trim();
      if (!trimmed || state.streaming) return;

      hideError();
      state.lastQuery = trimmed;

      if (state.controller) state.controller.abort();
      state.controller =
        typeof AbortController === "undefined" ? null : new AbortController();

      clearWelcome();

      var userBubble = createBubble("user", trimmed, null);
      messagesEl.appendChild(userBubble);

      if (input) {
        input.value = "";
        input.style.height = "auto";
      }

      var bubble = createBubble("assistant", "", trimmed);
      var content = bubble.querySelector(".chat-msg-content");
      content.classList.add("typing-cursor");
      messagesEl.appendChild(bubble);
      current = {
        bubble: bubble,
        content: content,
        question: trimmed,
        assistantText: "",
        sql: "",
        sawSql: false,
        sqlFlushed: false,
      };
      loadingIndicator();
      scrollToBottom();
      setStreaming(true);

      var payload = {
        question: trimmed,
        show_sql: true,
        session_id: state.threadId,
      };
      // F-2 · sent only while the chip is set.  Cleared means cleared: the
      // request carries no context at all, and the server then routes the
      // question exactly as it was typed.
      if (state.context) payload.context = state.context;
      // LLM-1 · the model this surface is set to.  Both halves travel
      // together; a provider with no model is not a choice the server takes.
      if (runtimeModel && runtimeModel.provider && runtimeModel.model) {
        payload.provider = runtimeModel.provider;
        payload.model = runtimeModel.model;
      }

      var request = {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      };
      if (state.controller) request.signal = state.controller.signal;

      return fetch(urls.query, request)
        .then(function (response) {
          if (!response.ok) {
            return response
              .json()
              .catch(function () {
                return {};
              })
              .then(function (body) {
                throw new Error(
                  "HTTP " + response.status + ": " + (body.detail || "Request failed")
                );
              });
          }
          if (!response.body) throw new Error("Response body is null");
          hideLoading();

          var reader = response.body.getReader();
          var decoder = new TextDecoder();
          var buffer = "";
          function pump() {
            return reader.read().then(function (result) {
              if (result.done) {
                if (buffer.indexOf("data: ") === 0) {
                  try {
                    handleEvent(JSON.parse(buffer.slice(6).trim()), bubble);
                  } catch (err) {
                    console.error("chat: failed to handle trailing event", err);
                  }
                }
                return;
              }
              buffer += decoder.decode(result.value, { stream: true });
              var lines = buffer.split("\n");
              buffer = lines.pop() || "";
              lines.forEach(function (line) {
                if (line.indexOf("data: ") !== 0) return;
                var payload = line.slice(6).trim();
                try {
                  handleEvent(JSON.parse(payload), bubble);
                } catch (err) {
                  // Never silent: a throw inside a handler leaves the reply
                  // bubble empty with no trace at all, which reads as "the chat
                  // is broken" and is invisible to anyone debugging from the UI.
                  console.error("chat: failed to handle SSE event", payload, err);
                }
              });
              return pump();
            });
          }
          return pump();
        })
        .catch(function (err) {
          if (err && err.name === "AbortError") {
            // U-6 · stop: the turn is abandoned on purpose.  What arrived is
            // kept, and the message says so rather than looking truncated.
            if (current && current.bubble === bubble) {
              current.content.classList.remove("typing-cursor");
              var stopped = document.createElement("span");
              stopped.className = "ui-chat-stopped";
              stopped.setAttribute("data-chat-role", "stopped");
              stopped.textContent = "Stopped.";
              content.appendChild(stopped);
            }
            hideLoading();
            return;
          }
          hideLoading();
          removeBubble(bubble);
          showError((err && err.message) || "Something went wrong", true);
          scrollToBottom();
        })
        .then(function () {
          setStreaming(false);
          state.controller = null;
          if (current && current.bubble === bubble) {
            current.content.classList.remove("typing-cursor");
            current = null;
          }
          if (sendBtn) sendBtn.disabled = !(input && input.value.trim());
          updateInputHeight();
        });
    }

    // ── The thread (F-1) ─────────────────────────────────────────────────

    /** Render stored turns.  ``messages`` is what ``/api/chat/thread`` returns. */
    function renderStored(messages) {
      clearWelcome();
      messagesEl
        .querySelectorAll('[data-chat-msg-role], [data-chat-role="loading"]')
        .forEach(function (el) {
          el.remove();
        });
      var question = "";
      (messages || []).forEach(function (message) {
        var roleName = message.role === "user" ? "user" : "assistant";
        if (roleName === "user") question = message.content || "";
        var bubble = createBubble(roleName, message.content || "", question);
        bubble.setAttribute("data-chat-stored", "true");
        messagesEl.appendChild(bubble);
      });
      scrollToBottom();
    }

    /** Fetch a thread's turns into the transcript. */
    function loadThread(threadId) {
      var url = urls.history + "?session_id=" + encodeURIComponent(threadId);
      return fetch(url)
        .then(function (response) {
          return response.ok ? response.json() : [];
        })
        .then(function (messages) {
          if (state.threadId !== threadId) return messages;
          if (messages && messages.length) renderStored(messages);
          return messages;
        })
        .catch(function () {
          return [];
        });
    }

    /** Resume the owner's thread: which one, and its messages. */
    function resume() {
      return fetch(urls.thread)
        .then(function (response) {
          return response.ok ? response.json() : null;
        })
        .then(function (thread) {
          if (!thread) return null;
          state.threadId = thread.thread_id || state.threadId;
          state.ownerThreadId = thread.owner_thread_id || state.ownerThreadId;
          if (thread.available === false) {
            showError(
              "The chat history could not be read, so this thread starts empty.",
              false
            );
          }
          root.setAttribute("data-chat-thread-id", state.threadId);
          renderStored(thread.messages || []);
          if (thread.messages && thread.messages.length) clearWelcome();
          return thread;
        })
        .catch(function () {
          return null;
        });
    }

    /** The owner's threads, into the session list (U-6). */
    function loadThreads() {
      if (!threadList) return Promise.resolve([]);
      return fetch(urls.threads)
        .then(function (response) {
          return response.ok ? response.json() : [];
        })
        .then(function (sessions) {
          threadList.innerHTML = "";
          (sessions || []).forEach(function (session) {
            var option = document.createElement("option");
            option.value = session.session_id;
            var label =
              session.title ||
              session.session_id.replace(/^owner-[0-9a-f]+/, "Thread");
            option.textContent = label + " (" + (session.turn_count || 0) + ")";
            if (session.session_id === state.threadId) option.selected = true;
            threadList.appendChild(option);
          });
          threadList.hidden = !(sessions && sessions.length);
          state.threadsLoaded = true;
          return sessions || [];
        })
        .catch(function () {
          return [];
        });
    }

    function startNewThread() {
      return fetch(urls.newThread, { method: "POST" })
        .then(function (response) {
          return response.ok ? response.json() : null;
        })
        .then(function (thread) {
          if (!thread) return null;
          state.threadId = thread.thread_id;
          state.ownerThreadId = thread.owner_thread_id || state.ownerThreadId;
          root.setAttribute("data-chat-thread-id", state.threadId);
          clearWelcome();
          messagesEl
            .querySelectorAll('[data-chat-msg-role], [data-chat-role="loading"]')
            .forEach(function (el) {
              el.remove();
            });
          hideError();
          if (threadList) threadList.hidden = true;
          if (input) input.focus();
          return thread;
        })
        .catch(function () {
          return null;
        });
    }

    // ── Composer wiring ──────────────────────────────────────────────────

    // LLM-1 · the model panel shares the composer's surface; bind it even when
    // the panel is absent (older markup, or a page that opts out) so nothing
    // below has to guard each control again.
    if (modelForm) modelForm.addEventListener("submit", saveModel);
    if (modelProvider) modelProvider.addEventListener("change", onProviderChange);
    if (modelTestBtn) modelTestBtn.addEventListener("click", testModel);
    if (modelClearKeyBtn) {
      modelClearKeyBtn.addEventListener("click", clearModelKey);
    }
    if (modelResetBtn) modelResetBtn.addEventListener("click", resetModel);
    if (modelPanel) watchModel(function () {
      syncModelControls();
    });

    function updateInputHeight() {
      if (!input) return;
      input.style.height = "auto";
      input.style.height = Math.min(input.scrollHeight, 160) + "px";
    }

    if (input) {
      input.addEventListener("input", function () {
        if (sendBtn) sendBtn.disabled = state.streaming || !input.value.trim();
        updateInputHeight();
      });
      input.addEventListener("keydown", function (event) {
        if (event.key === "Enter" && !event.shiftKey) {
          event.preventDefault();
          if (form) form.dispatchEvent(new Event("submit", { cancelable: true }));
        }
      });
    }

    if (form) {
      form.addEventListener("submit", function (event) {
        event.preventDefault();
        if (input && input.value.trim()) ask(input.value);
      });
    }

    if (stopBtn) {
      stopBtn.addEventListener("click", function () {
        if (state.controller) state.controller.abort();
      });
    }

    if (newThreadBtn) {
      newThreadBtn.addEventListener("click", function () {
        startNewThread();
      });
    }

    if (threadList) {
      threadList.addEventListener("change", function () {
        var threadId = threadList.value;
        if (!threadId || threadId === state.threadId) return;
        state.threadId = threadId;
        root.setAttribute("data-chat-thread-id", threadId);
        hideError();
        loadThread(threadId);
      });
    }

    if (closeBtn) {
      closeBtn.addEventListener("click", function () {
        api.close();
      });
    }

    if (contextClear) {
      contextClear.addEventListener("click", function () {
        clearContext();
      });
    }

    // Suggestion chips, and the SQL toggle/copy inside any message.
    messagesEl.addEventListener("click", function (event) {
      var chip = event.target.closest(".suggestion-chip");
      if (chip) {
        var query = chip.getAttribute("data-query");
        if (query) {
          if (input) {
            input.value = query;
            input.dispatchEvent(new Event("input", { bubbles: true }));
          }
          ask(query);
        }
        return;
      }
      var toggle = event.target.closest('[data-chat-role="sql-toggle"]');
      if (toggle) {
        window.toggleSqlBlock(toggle);
        return;
      }
      var sqlCopy = event.target.closest('[data-chat-role="sql-copy"]');
      if (sqlCopy) {
        window.copySqlBlock(sqlCopy);
      }
    });

    var api = {
      root: root,
      variant: root.getAttribute("data-chat-surface"),
      state: state,
      urls: urls,
      /** The surface is on screen: focus the composer, resume the thread. */
      activate: function () {
        if (restore && !state.threadLoaded) {
          state.threadLoaded = true;
          resume();
        }
        if (threadList && !state.threadsLoaded) loadThreads();
        if (modelPanel && !state.modelLoaded) {
          state.modelLoaded = true;
          loadModelConfig();
        }
        if (input) input.focus();
        return api;
      },
      ask: ask,
      stop: function () {
        if (state.controller) state.controller.abort();
      },
      isStreaming: function () {
        return state.streaming;
      },
      threadId: function () {
        return state.threadId;
      },
      /** F-2 · the entity this surface is asking about, or null. */
      context: function () {
        return state.context;
      },
      /** LLM-1 · the runtime model this surface asks with, or null. */
      model: function () {
        return runtimeModel;
      },
      clearContext: clearContext,
      resume: resume,
      renderStored: renderStored,
      loadThread: loadThread,
      loadThreads: loadThreads,
      startNewThread: startNewThread,
      showError: showError,
      hideError: hideError,
      close: function () {
        if (closeBtn) closeBtn.blur();
      },
    };
    return api;
  }

  // ── Bootstrap ──────────────────────────────────────────────────────────

  var surfaces = [];
  var byRoot = [];

  function bind() {
    var roots = document.querySelectorAll("[data-chat-surface]");
    Array.prototype.forEach.call(roots, function (root) {
      var surface = createSurface(root);
      if (!surface) return;
      surfaces.push(surface);
      byRoot.push([root, surface]);
      // A page-shaped surface is already on screen when the document is ready:
      // it takes the caret (that is what the page did before F-1) without
      // resuming the thread — the sheet is the surface that replays one.
      if (surface.variant !== "sheet") surface.activate();
    });
  }

  function find(variant) {
    for (var i = 0; i < surfaces.length; i++) {
      if (!variant || surfaces[i].variant === variant) return surfaces[i];
    }
    return null;
  }

  /** The engine's public handle: the sheet's chrome reaches the surface here. */
  window.SpotifyChat = {
    bind: bind,
    surfaces: surfaces,
    find: find,
    sheet: function () {
      return find("sheet");
    },
    page: function () {
      return find("page");
    },
    createSurface: createSurface,
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bind);
  } else {
    bind();
  }
})();
