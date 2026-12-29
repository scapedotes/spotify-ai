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
  // L2 · the welcome's chips are derived on the server from real listening
  // data; this is the one endpoint the composer's starter block talks to.
  var SUGGESTIONS_URL = "/api/chat/suggestions";
  var SETTINGS_URL = "/api/chat/settings";
  //: How many chips a welcome shows by default, both surfaces.
  var SUGGESTION_LIMIT = 6;

  // LLM-1 · the chat's model is a runtime choice, not a deploy.  The server is
  // authoritative (``llm.json`` under the runtime dir, mode 0600); this module
  // keeps the one in-page copy so every surface on the document agrees, and
  // attaches the choice to each turn as ``provider``/``model``.
  var LLM_URL = "/api/system/llm";
  var MODELS_URL = "/api/models";
  var LLM_TEST_URL = "/api/system/llm/test";
  var LLM_CLEAR_KEY_URL = "/api/system/llm/key/clear";
  // LLM-1 · reachability of the three rails, for the header chips' tooltip.
  var RAIL_HEALTH_URL = "/api/system/llm/health";
  // F-6b · the memory store the chat recalls from, browsed in the page surface.
  var MEMORY_URL = "/api/memory";
  //: Tooltip vocabulary — the probe reports these four states, and the chip dot
  //: shows them; anything else renders as ``unknown`` instead of throwing.
  var RAIL_STATUS_TEXT = {
    ok: "online",
    auth: "key needed",
    unreachable: "unreachable",
    error: "error",
    unknown: "unknown",
  };

  // S3 & R5 · the model picker's provider tabs.
  var MODEL_TABS = [
    { key: "all", label: "All", match: /.*/ },
    { key: "litellm", label: "LiteLLM", match: /litellm/i },
    { key: "opencode_go", label: "OpenCode Go", match: /opencode/i },
    { key: "9router", label: "9Router", match: /9router|nine[ _-]?router/i },
    { key: "google", label: "Google", match: /google|gemini|vertex/i },
    { key: "deepseek", label: "DeepSeek", match: /deepseek/i },
  ];

  // S3 · the tool-progress pill's vocabulary.  One place, so a pill and a tool
  // call cannot disagree about what is running.
  var TOOL_PILL_PLAYLIST = "\ud83c\udfb5 Creating Spotify playlist\u2026";
  var TOOL_PILL_MEMORY = "\ud83e\udde0 Recalling memories\u2026";
  var TOOL_PILL_MEMORY_COUNT = "\ud83e\udde0 Recalling %n memories\u2026";

  var runtimeModel = null; // the active selection, or null for the env rail
  var providerRegistry = null; // GET /api/system/llm → providers
  var defaultModel = ""; // the deployment's model, for the "no choice" label
  var modelWatchers = [];

  /** Register a callback fired whenever the active selection changes. */
  function watchModel(fn) {
    modelWatchers.push(fn);
    fn(runtimeModel);
  }

  /**
   * Publish a selection to every bound surface, and remember it locally.
   *
   * The server keeps the authoritative choice (``llm.json``); ``window.Store``
   * keeps the *page's* copy so the floating sheet and the /chat page agree the
   * moment either is opened, without a second round-trip.  Nothing else is
   * written — the picker's search text and tab stay in memory.
   */
  function announceModel(selection) {
    runtimeModel = selection || null;
    if (selection && selection.provider && selection.model && window.Store) {
      try {
        window.Store.set("model", {
          provider: selection.provider,
          model: selection.model,
        });
      } catch (err) {
        /* storage disabled: the in-page copy still stands */
      }
    }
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
    var p = String(provider || "").toLowerCase();
    if (p === "litellm") return "LiteLLM";
    if (p === "opencode_go") return "OpenCode Go";
    if (p === "opencode") return "OpenCode Zen";
    if (p === "9router") return "9Router";
    if (p === "google" || p === "gemini") return "Google";
    if (p === "deepseek") return "DeepSeek";
    if (p === "agy") return "AGY";
    if (p === "hermes") return "Hermes";
    if (p === "openai_compatible" || p === "proxy") return "Deployment rail";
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

  /** Inline markdown (already HTML-escaped upstream). */
  function inlineMarkdown(text) {
    return String(text || "")
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>")
      .replace(
        /\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g,
        '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>'
      );
  }

  /** Readable, safe markdown-to-HTML for chat output (no raw HTML passes). */
  function markdownToHtml(text) {
    if (!text) return "";
    var codeBlocks = [];
    var source = String(text).replace(/\r\n?/g, "\n");
    source = source.replace(/```(\w*)\s*\n?([\s\S]*?)```/g, function (_, lang, code) {
      var idx = codeBlocks.length;
      codeBlocks.push({ lang: lang || "", code: code || "" });
      return "\n\n%%CODEBLOCK_" + idx + "%%\n\n";
    });

    var lines = esc(source).split("\n");
    var out = [];
    var para = [];
    var listItems = [];
    var listType = "";

    function flushPara() {
      if (!para.length) return;
      out.push("<p>" + para.map(inlineMarkdown).join("<br>") + "</p>");
      para = [];
    }
    function flushList() {
      if (!listItems.length) return;
      var tag = listType === "ol" ? "ol" : "ul";
      out.push(
        "<" + tag + ">" +
          listItems.map(function (item) {
            return "<li>" + inlineMarkdown(item) + "</li>";
          }).join("") +
          "</" + tag + ">"
      );
      listItems = [];
      listType = "";
    }
    function flushAll() {
      flushPara();
      flushList();
    }
    function tableCells(line) {
      var trimmed = line.trim().replace(/^\|/, "").replace(/\|$/, "");
      return trimmed.split("|").map(function (cell) {
        return cell.trim();
      });
    }
    function isTableSeparator(line) {
      var trimmed = line.trim();
      if (!trimmed || trimmed.indexOf("-") === -1) return false;
      if (trimmed.indexOf("|") === -1) return false;
      return /^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?$/.test(trimmed);
    }
    function isBlockStart(line, next) {
      var trimmed = line.trim();
      if (!trimmed) return true;
      if (/^%%CODEBLOCK_\d+%%$/.test(trimmed)) return true;
      if (/^#{1,4}\s+/.test(trimmed)) return true;
      if (/^(-{3,}|\*{3,}|_{3,})$/.test(trimmed)) return true;
      if (/^&gt;\s?/.test(trimmed)) return true;
      if (/^[-*•]\s+/.test(trimmed)) return true;
      if (/^\d+[.)]\s+/.test(trimmed)) return true;
      if (trimmed.indexOf("|") !== -1 && next !== undefined && isTableSeparator(next))
        return true;
      return false;
    }

    for (var i = 0; i < lines.length; i++) {
      var line = lines[i];
      var trimmed = line.trim();
      if (!trimmed) {
        flushAll();
        continue;
      }
      var codeMatch = trimmed.match(/^%%CODEBLOCK_(\d+)%%$/);
      if (codeMatch) {
        flushAll();
        out.push(trimmed);
        continue;
      }
      var heading = trimmed.match(/^(#{1,4})\s+(.+)$/);
      if (heading) {
        flushAll();
        var level = Math.min(4, heading[1].length);
        out.push("<h" + level + ">" + inlineMarkdown(heading[2]) + "</h" + level + ">");
        continue;
      }
      if (/^(-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
        flushAll();
        out.push("<hr>");
        continue;
      }
      var quoteMatch = trimmed.match(/^&gt;\s?(.*)$/);
      if (quoteMatch) {
        flushAll();
        var quoteLines = [quoteMatch[1]];
        while (i + 1 < lines.length && /^&gt;\s?/.test(lines[i + 1].trim())) {
          i++;
          quoteLines.push(lines[i].trim().replace(/^&gt;\s?/, ""));
        }
        out.push(
          "<blockquote><p>" +
            quoteLines.map(inlineMarkdown).join("<br>") +
            "</p></blockquote>"
        );
        continue;
      }
      var unordered = trimmed.match(/^[-*•]\s+(.+)$/);
      var ordered = trimmed.match(/^\d+[.)]\s+(.+)$/);
      if (unordered || ordered) {
        flushPara();
        var wantType = ordered ? "ol" : "ul";
        if (listItems.length && listType !== wantType) flushList();
        listType = wantType;
        listItems.push((ordered || unordered)[1]);
        continue;
      }
      if (
        trimmed.indexOf("|") !== -1 &&
        i + 1 < lines.length &&
        isTableSeparator(lines[i + 1])
      ) {
        flushAll();
        var headers = tableCells(trimmed);
        i += 2;
        var rows = [];
        while (
          i < lines.length &&
          lines[i].trim() &&
          lines[i].trim().indexOf("|") !== -1 &&
          !isTableSeparator(lines[i])
        ) {
          rows.push(tableCells(lines[i]));
          i++;
        }
        i--;
        var tableHtml =
          '<div class="chat-table-wrap"><table><thead><tr>' +
          headers.map(function (h) { return "<th>" + inlineMarkdown(h) + "</th>"; }).join("") +
          "</tr></thead><tbody>" +
          rows.map(function (cells) {
            return (
              "<tr>" +
              headers.map(function (_, ci) {
                return "<td>" + inlineMarkdown(cells[ci] || "") + "</td>";
              }).join("") +
              "</tr>"
            );
          }).join("") +
          "</tbody></table></div>";
        out.push(tableHtml);
        continue;
      }
      para.push(trimmed);
    }
    flushAll();

    var html = out.join("\n");
    html = html.replace(/%%CODEBLOCK_(\d+)%%/g, function (_, idx) {
      var block = codeBlocks[parseInt(idx, 10)];
      if (!block) return "";
      var lang = block.lang.toLowerCase();
      var code = esc(block.code.replace(/\n$/, ""));
      if (lang === "sql" || lang === "") {
        return sqlBlockMarkup(code);
      }
      return (
        '<pre><code class="language-' +
        esc(lang) +
        '">' +
        code +
        "</code></pre>"
      );
    });
    return html;
  }

  /**
   * P2.3 / v7 P1.1 · Replace raw `spotify:track:` URIs and
   * `https://open.spotify.com/track/<id>` links across prose, lists, tables,
   * and inline `<code>` tags with compact interactive track cards.
   * Fenced `<pre>` / SQL blocks are never altered.
   */
  function enhanceTrackUris(root) {
    if (!root) return;
    var cardApi = window.ChatPlaylistCard;
    var URI_OR_URL_RE = /(spotify:track:[A-Za-z0-9]{6,}|https?:\/\/open\.spotify\.com\/track\/([A-Za-z0-9]{6,})(?:\?[^\s<)"']*)?)/g;

    function normaliseToUri(raw) {
      var str = String(raw || "").trim();
      if (/^spotify:track:[A-Za-z0-9]{6,}$/.test(str)) return str;
      var m = str.match(/open\.spotify\.com\/track\/([A-Za-z0-9]{6,})/);
      return m ? "spotify:track:" + m[1] : "";
    }

    function buildSlot(uri) {
      var holder = document.createElement("span");
      holder.className = "chat-track-uri-slot";
      holder.setAttribute("data-track-uri", uri);
      if (cardApi && typeof cardApi.renderUriCards === "function") {
        try {
          cardApi.renderUriCards([uri], holder);
        } catch (err) {
          holder.textContent = "♪ Track " + uri.slice("spotify:track:".length);
        }
      } else {
        holder.textContent = "♪ Track " + uri.slice("spotify:track:".length);
      }
      return holder;
    }

    // 1. Inline <code>spotify:track:...</code> (skip fenced <pre> / SQL blocks)
    Array.prototype.slice
      .call(root.querySelectorAll("code"))
      .forEach(function (codeEl) {
        if (codeEl.closest && codeEl.closest("pre, .chat-sql-block, .chat-track-uri-card, .chat-playlist-card")) {
          return;
        }
        var uri = normaliseToUri(codeEl.textContent || "");
        if (!uri || !codeEl.parentNode) return;
        codeEl.parentNode.replaceChild(buildSlot(uri), codeEl);
      });

    // 2. Anchor links whose href points to a Spotify track
    Array.prototype.slice
      .call(root.querySelectorAll('a[href*="open.spotify.com/track/"]'))
      .forEach(function (linkEl) {
        if (linkEl.closest && linkEl.closest(".chat-track-uri-card, .chat-playlist-card, .chat-playlist-diff, .chat-dj-card")) {
          return;
        }
        var uri = normaliseToUri(linkEl.getAttribute("href") || "");
        if (!uri || !linkEl.parentNode) return;
        linkEl.parentNode.replaceChild(buildSlot(uri), linkEl);
      });

    // 3. Remaining plain-text spotify:track:... or open.spotify.com/track/...
    var walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, null);
    var nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    nodes.forEach(function (node) {
      var value = node.nodeValue || "";
      if (
        value.indexOf("spotify:track:") === -1 &&
        value.indexOf("open.spotify.com/track/") === -1
      ) {
        return;
      }
      var parent = node.parentElement;
      if (
        parent &&
        parent.closest &&
        parent.closest("pre, .chat-sql-block, .chat-track-uri-card, .chat-playlist-card, .chat-playlist-diff, .chat-dj-card")
      ) {
        return;
      }
      var lastIdx = 0;
      var matched = false;
      var frag = document.createDocumentFragment();
      URI_OR_URL_RE.lastIndex = 0;
      var m;
      while ((m = URI_OR_URL_RE.exec(value)) !== null) {
        var uri = normaliseToUri(m[1]);
        if (!uri) continue;
        matched = true;
        if (m.index > lastIdx) {
          frag.appendChild(document.createTextNode(value.slice(lastIdx, m.index)));
        }
        frag.appendChild(buildSlot(uri));
        lastIdx = m.index + m[0].length;
      }
      if (!matched) return;
      if (lastIdx < value.length) {
        frag.appendChild(document.createTextNode(value.slice(lastIdx)));
      }
      if (node.parentNode) node.parentNode.replaceChild(frag, node);
    });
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
    var errorDebug = role(root, "error-debug");
    var threadList = role(root, "thread-list");
    var newThreadBtn = role(root, "new-thread");
    var clearThreadBtn = role(root, "clear-thread");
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
    // S3 · the searchable picker: provider tabs, the instant search box, and the
    // option list the two of them filter.
    var modelTabsEl = role(root, "model-tabs");
    var modelSearchEl = role(root, "model-search");
    var modelOptionsEl = role(root, "model-options");
    // v5.1 · bottom config bar: provider + specific model + quick reasoning.
    var configProvider = role(root, "config-provider");
    var configModel = role(root, "config-model");
    var configSecondary = role(root, "config-secondary");
    var pickerSecondary = role(root, "picker-secondary");
    var reasoningQuick = role(root, "reasoning-quick");
    var pickerReasoning = role(root, "picker-reasoning");
    var configSyncing = false;
    var SECONDARY_STORAGE_KEY = "spotrecap.secondaryModel";

    // L2 · the composer's own furniture: derived starters, the progress strip,
    // the + menu, the command chips that light up, and the model pill.
    var suggestionsEl = role(root, "suggestions");
    var suggestionsNote = role(root, "suggestions-note");
    var suggestionsInsight = role(root, "suggestions-insight");
    // v5 · in-chat settings panel, fullscreen suggestion variants and insights.
    var settingsToggle = role(root, "settings-toggle");
    var settingsPanel = role(root, "settings-panel");
    var settingsClose = role(root, "settings-close");
    var settingsSave = role(root, "settings-save");
    var settingsReset = role(root, "settings-reset");
    var settingsStatus = role(root, "settings-status");
    var showAllButtons = root.querySelectorAll(
      '[data-chat-role="show-all-suggestions"]'
    );
    var suggestionsModal = role(root, "suggestions-modal");
    var suggestionsModalClose = role(root, "suggestions-modal-close");
    var suggestionsModalChips = role(root, "suggestions-modal-chips");
    var suggestionsModalHeavy = role(root, "suggestions-modal-heavy");
    var suggestionsModalHeavyChips = role(root, "suggestions-modal-heavy-chips");
    var suggestionsModalInsights = role(root, "suggestions-modal-insights");
    var suggestionsModalNote = role(root, "suggestions-modal-note");
    // v4 · always-on follow-up rail above the composer.
    var followupsEl = role(root, "followups");
    var followupChips = role(root, "followup-chips");
    var followupInsights = role(root, "followup-insights");
    var suggestionInsights = role(root, "suggestion-insights");
    var followupsRefresh = role(root, "followups-refresh");
    var followupInsight = role(root, "followup-insight");
    var progressEl = role(root, "progress");
    var progressLabel = role(root, "progress-label");
    var plusToggle = role(root, "plus-toggle");
    var plusMenu = role(root, "plus-menu");
    var commandChips = root.querySelectorAll("[data-chat-role='command-chips'] .chat-command-chip");
    var modelPill = role(root, "model-pill");
    // v0.2 · generation controls popover, slash menu, prompt refresh.
    var controlsToggle = role(root, "controls-toggle");
    var controlsPopover = role(root, "controls-popover");
    var controlsReset = role(root, "controls-reset");
    var suggestionsRefresh = role(root, "suggestions-refresh");
    var slashMenu = role(root, "slash-menu");
    var modelModeEl = role(root, "model-mode");

    // LLM-1 · header rail bar + the Memory view it switches to.
    var railbar = role(root, "railbar");
    var tabChat = role(root, "tab-chat");
    var tabMemory = role(root, "tab-memory");
    var railChips = root.querySelectorAll('[data-chat-role="rail-chip"]');
    var railTooltip = role(root, "rail-tooltip");
    var memoryPanel = role(root, "memory-panel");
    var memorySearch = role(root, "memory-search");
    var memoryFilter = role(root, "memory-filter");
    var memoryStatus = role(root, "memory-status");
    var memoryList = role(root, "memory-list");
    var memoryRefresh = role(root, "memory-refresh");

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
      // LLM-1 · the chat | memory view switch, and what each view has loaded.
      view: "chat",
      memoriesLoaded: false,
      railHealthLoaded: false,
      railHealth: null,
      tooltipRail: null,
      // S3 · the picker's own view state: which tab is showing, and what the
      // search box currently says.  Local to the page on purpose — the *choice*
      // is persisted (window.Store "model"), the browsing is not.
      modelTab: "all",
      modelQuery: "",
      // L2 · the welcome's derived starters, and whether one request is out.
      suggestionsLoading: false,
      suggestionsSeq: 0,
      // v4 · the always-on rail above the composer.
      followupLoading: false,
      followupPending: null,
      followupSeq: 0,
      followupLoadingSeq: 0,
      lastFollowups: [],
      // Recent chip queries are excluded from the next refresh so a turn or a
      // manual refresh never hands back the same set.
      shownSuggestions: [],
      // Attempt bookkeeping for automatic stream retries before any data.
      retryQuestion: null,
      retryCount: 0,
      // v5 · persisted chatbox preferences + the payload behind "Show all".
      preferences: null,
      preferencesLoaded: false,
      preferencesDirty: false,
      preferencesPromise: null,
      settingsSaving: false,
      lastSuggestionPayload: null,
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
      // L2 · the strip above the field narrates the turn while it runs and
      // disappears the moment it is over — a spinner that outlives its work is
      // a lie about what the assistant is doing.
      if (on) setProgress("Thinking…");
      else setProgress(null);
    }

    // U-6 · follow the newest turn only while the reader is already there.  A
    // chunk that arrives while someone is reading an earlier answer must not
    // yank the viewport back down.
    var pinned = true;
    // Streaming polish · how close to the bottom still counts as "following".
    var NEAR_BOTTOM_PX = 80;
    // Streaming polish · the bubble is re-rendered at most this often while
    // text deltas arrive; the final flush always lands synchronously.
    var STREAM_RENDER_MS = 72;
    // Streaming polish · silence longer than this turns the progress strip
    // into a visible "still working…" hint.
    var STALL_MS = 20000;
    var jumpLatestBtn = null;

    function atBottom() {
      return (
        messagesEl.scrollHeight - messagesEl.scrollTop - messagesEl.clientHeight <=
        NEAR_BOTTOM_PX
      );
    }

    /**
     * Move the transcript without the CSS smooth-scroll animation: during a
     * stream that animation emits scroll events at positions that are not yet
     * the bottom, which reads as "the reader scrolled up" and breaks pinning.
     */
    function setScrollTopInstant(top) {
      if (!messagesEl) return;
      try {
        if (typeof messagesEl.scrollTo === "function") {
          messagesEl.scrollTo({ top: top, behavior: "instant" });
          return;
        }
      } catch (_) {
        /* fall through to the assignment */
      }
      messagesEl.scrollTop = top;
    }

    function jumpLatestElement() {
      if (jumpLatestBtn && jumpLatestBtn.parentNode) return jumpLatestBtn;
      jumpLatestBtn = root.querySelector('[data-chat-role="jump-latest"]');
      if (jumpLatestBtn) return jumpLatestBtn;
      if (!messagesEl) return null;
      jumpLatestBtn = document.createElement("button");
      jumpLatestBtn.type = "button";
      jumpLatestBtn.className = "chat-jump-latest";
      jumpLatestBtn.id = "chat-jump-latest";
      jumpLatestBtn.setAttribute("data-chat-role", "jump-latest");
      jumpLatestBtn.setAttribute("aria-label", "Jump to the latest message");
      jumpLatestBtn.textContent = "Jump to latest \u2193";
      jumpLatestBtn.hidden = true;
      jumpLatestBtn.addEventListener("click", function () {
        pinned = true;
        scrollToBottom(true);
        updateJumpLatest();
      });
      messagesEl.appendChild(jumpLatestBtn);
      return jumpLatestBtn;
    }

    /** Show the jump pill only when the reader has scrolled away from the end. */
    function updateJumpLatest() {
      if (!messagesEl) return;
      var btn = jumpLatestElement();
      if (!btn) return;
      var overflows = messagesEl.scrollHeight - messagesEl.clientHeight > NEAR_BOTTOM_PX;
      if (!overflows || atBottom() || pinned) {
        btn.hidden = true;
        return;
      }
      // Sticky positioning needs the pill to be the last child of the scroller.
      if (messagesEl.lastElementChild !== btn) messagesEl.appendChild(btn);
      btn.hidden = false;
    }

    if (messagesEl) {
      messagesEl.addEventListener(
        "scroll",
        function () {
          pinned = atBottom();
          updateJumpLatest();
        },
        { passive: true }
      );
    }

    function scrollToBottom(force) {
      if (!messagesEl) return;
      if (!force && !pinned) {
        updateJumpLatest();
        return;
      }
      window.requestAnimationFrame(function () {
        // v0.2 · on an empty transcript the welcome is taller than a phone's
        // message area; pin its top so the heading is not scrolled under the
        // play bar.  Only a transcript with turns pins to the newest message.
        if (
          messagesEl.querySelector(".chat-welcome") &&
          !messagesEl.querySelector(".chat-msg")
        ) {
          setScrollTopInstant(0);
          pinned = true;
          updateJumpLatest();
          return;
        }
        setScrollTopInstant(messagesEl.scrollHeight);
        pinned = true;
        updateJumpLatest();
      });
    }

    // Keep the original welcome node so "New chat" can bring the starter
    // chips back without rebuilding (and re-binding) the whole block.
    var welcomeNode = messagesEl ? messagesEl.querySelector(".chat-welcome") : null;

    function clearWelcome() {
      var welcome = messagesEl.querySelector(".chat-welcome");
      if (welcome) welcome.remove();
      // Any in-flight welcome-suggestion response is now stale.
      state.suggestionsSeq += 1;
      state.suggestionsLoading = false;
    }

    function restoreWelcome() {
      if (!messagesEl || !welcomeNode) return;
      if (!messagesEl.querySelector(".chat-welcome")) {
        messagesEl.insertBefore(welcomeNode, messagesEl.firstChild);
      }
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
      if (roleName === "assistant") enhanceTrackUris(content);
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
        var pinToMemory = document.createElement("button");
        pinToMemory.type = "button";
        pinToMemory.className = "ui-btn ui-btn-ghost ui-chat-action";
        pinToMemory.setAttribute("data-chat-action", "pin-memory");
        pinToMemory.textContent = "Pin to Memory";
        pinToMemory.addEventListener("click", function () {
          var text = (content.textContent || "").trim().slice(0, 4000);
          if (!text) return;
          pinToMemory.disabled = true;
          fetch("/api/memory", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              content: text,
              category: "observation",
              session_id: state.threadId || "default",
            }),
          })
            .then(function (response) {
              if (!response.ok) throw new Error("HTTP " + response.status);
              return response.json();
            })
            .then(function () {
              pinToMemory.textContent = "Pinned";
              toast("Saved to Memory", "ok");
            })
            .catch(function (err) {
              pinToMemory.disabled = false;
              toast("Could not save memory: " + err.message, "error");
            });
        });
        actions.appendChild(pinToMemory);
      }
      div.appendChild(actions);
      return div;
    }

    /** The assistant bubble a page-scoped handler is filling, if any. */
    var current = null; // {bubble, content, question, ...}

    var renderTimer = null;
    var renderPending = false;

    function stampMs() {
      if (window.performance && typeof window.performance.now === "function") {
        return window.performance.now();
      }
      return Date.now();
    }

    /** Render the whole assistant text once and land it in the bubble. */
    function renderAssistantContent() {
      renderTimer = null;
      renderPending = false;
      if (!current) return;
      var content = current.content;
      // Preserve SQL blocks that were inserted via insertSqlBlock.
      var blocks = Array.prototype.slice.call(
        content.querySelectorAll(".chat-sql-block")
      );
      var sqlNotices = Array.prototype.slice.call(
        content.querySelectorAll(".chat-sql-notice")
      );
      content.innerHTML = markdownToHtml(current.assistantText);
      for (var i = 0; i < blocks.length; i++) content.appendChild(blocks[i]);
      for (var j = 0; j < sqlNotices.length; j++) {
        content.appendChild(sqlNotices[j]);
      }
      enhanceTrackUris(content);
      current.renderCount = (current.renderCount || 0) + 1;
      current.lastRenderAt = stampMs();
      scrollToBottom();
      updateJumpLatest();
    }

    /**
     * Throttled incremental render: many small text deltas coalesce into at
     * most one markdown pass per STREAM_RENDER_MS, and the scroll is only
     * touched when the reader is still pinned to the bottom.
     */
    function scheduleContentRender() {
      if (!current || renderPending) return;
      renderPending = true;
      var since = stampMs() - (current.lastRenderAt || 0);
      var wait = Math.max(0, STREAM_RENDER_MS - since);
      renderTimer = window.setTimeout(function () {
        renderTimer = null;
        renderAssistantContent();
      }, wait);
    }

    /** Land any pending text immediately (done / stop / error / last frame). */
    function flushContentRender() {
      if (renderTimer !== null) {
        window.clearTimeout(renderTimer);
        renderTimer = null;
      }
      if (!renderPending) return;
      renderAssistantContent();
    }

    function cancelContentRender() {
      if (renderTimer !== null) {
        window.clearTimeout(renderTimer);
        renderTimer = null;
      }
      renderPending = false;
    }

    function updateContent(chunk) {
      scheduleContentRender();
    }

    function insertSqlBlock(sql) {
      if (!current || !sql) return;
      flushContentRender();
      var content = current.content;
      content.classList.remove("typing-cursor");
      var holder = document.createElement("div");
      holder.innerHTML = sqlBlockMarkup(esc(sql));
      content.appendChild(holder.firstChild);
      content.classList.add("typing-cursor");
      scrollToBottom();
      updateJumpLatest();
    }

    /** Honest notice when show_sql was requested but the tool produced no SQL. */
    function insertSqlNotice(text) {
      if (!current || !text) return;
      flushContentRender();
      var holder = document.createElement("div");
      holder.innerHTML =
        '<div class="chat-sql-notice" data-chat-role="sql-empty">' +
        esc(text) +
        "</div>";
      current.content.appendChild(holder.firstChild);
      scrollToBottom();
      updateJumpLatest();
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

    // v0.2 · generation controls (temperature / effort / max tokens / persona)
    // persisted per browser and sent on every chat turn. Responses are always
    // SSE from the server, so there is deliberately no streaming toggle here.
    var CONTROLS_KEY = "spotify_chat_controls";
    var CONTROL_DEFAULTS = {
      temperature: 0.7,
      max_tokens: 2048,
      reasoning_effort: "balanced",
      persona: "analyst",
    };

    function controlInput(name) {
      return root.querySelector('[data-chat-role="' + name + '"]');
    }

    function paintControlLabels() {
      var temp = controlInput("temperature");
      var tempOut = controlInput("temperature-value");
      if (temp && tempOut) tempOut.textContent = Number(temp.value).toFixed(1);
      var maxTokens = controlInput("max-tokens");
      var maxOut = controlInput("max-tokens-value");
      if (maxTokens && maxOut) maxOut.textContent = String(maxTokens.value);
      var effort = controlInput("effort");
      if (effort && reasoningQuick) reasoningQuick.value = effort.value;
    }

    function readGenerationControls() {
      var temp = controlInput("temperature");
      var effort = controlInput("effort");
      var maxTokens = controlInput("max-tokens");
      var persona = controlInput("persona");
      var secVal = configSecondary ? configSecondary.value : "";
      if (!secVal) {
        try {
          secVal = window.localStorage.getItem(SECONDARY_STORAGE_KEY) || "";
        } catch (_) {}
      }
      var secParts = secVal && secVal.indexOf("::") !== -1 ? secVal.split("::") : ["", ""];
      return {
        temperature: temp ? parseFloat(temp.value) : CONTROL_DEFAULTS.temperature,
        max_tokens: maxTokens ? parseInt(maxTokens.value, 10) : CONTROL_DEFAULTS.max_tokens,
        reasoning_effort: effort ? effort.value : CONTROL_DEFAULTS.reasoning_effort,
        persona: persona ? persona.value : CONTROL_DEFAULTS.persona,
        fallback_provider: secParts[0] || "",
        fallback_model: secParts[1] || "",
      };
    }

    function applyGenerationControls(config) {
      var merged = Object.assign({}, CONTROL_DEFAULTS, config || {});
      var temp = controlInput("temperature");
      var effort = controlInput("effort");
      var maxTokens = controlInput("max-tokens");
      var persona = controlInput("persona");
      if (temp) temp.value = String(merged.temperature);
      if (effort) effort.value = String(merged.reasoning_effort);
      if (maxTokens) maxTokens.value = String(merged.max_tokens);
      if (persona) persona.value = String(merged.persona);
      paintControlLabels();
    }

    function loadGenerationControls() {
      var stored = null;
      try {
        stored = JSON.parse(localStorage.getItem(CONTROLS_KEY) || "null");
      } catch (err) {
        stored = null;
      }
      applyGenerationControls(stored || CONTROL_DEFAULTS);
    }

    function saveGenerationControls() {
      try {
        localStorage.setItem(CONTROLS_KEY, JSON.stringify(readGenerationControls()));
      } catch (err) {
        /* storage may be disabled */
      }
    }

    // ── v5 · chatbox preferences: performance, visibility, memory/learning ──
    var PREF_DEFAULTS = {
      response_style: "balanced",
      show_thinking: true,
      show_insights: true,
      show_suggestions: true,
      suggestion_count: 6,
      verbose: false,
      parallel_tools: true,
      max_parallel_calls: 4,
      multi_model_mode: "auto",
      memory_enabled: true,
      hindsight_enabled: true,
      memory_top_k: 5,
      learning_enabled: true,
      learning_depth: "balanced",
      memory_auto_save: true,
      auto_create_playlists: false,
    };

    function setSettingsStatus(message) {
      if (settingsStatus) settingsStatus.textContent = message || "";
    }

    function applyPreferencesToSurface(prefs) {
      var merged = Object.assign({}, PREF_DEFAULTS, prefs || {});
      state.preferences = merged;
      root.setAttribute("data-show-thinking", merged.show_thinking ? "true" : "false");
      root.setAttribute("data-show-suggestions", merged.show_suggestions ? "true" : "false");
      root.setAttribute("data-show-insights", merged.show_insights ? "true" : "false");
      // Paint every matching control (panel + memory settings pane).
      Array.prototype.forEach.call(root.querySelectorAll("[data-setting]"), function (el) {
        var key = el.getAttribute("data-setting");
        if (!(key in merged)) return;
        if (el.type === "checkbox") el.checked = Boolean(merged[key]);
        else el.value = String(merged[key]);
      });
      Array.prototype.forEach.call(root.querySelectorAll("[data-memory-setting]"), function (el) {
        var key = el.getAttribute("data-memory-setting");
        if (!(key in merged)) return;
        if (el.type === "checkbox") el.checked = Boolean(merged[key]);
        else el.value = String(merged[key]);
      });
      if (!merged.show_insights) {
        if (followupInsight) followupInsight.hidden = true;
        if (suggestionsInsight) suggestionsInsight.hidden = true;
      }
      if (typeof setVerbose === "function") setVerbose(Boolean(merged.verbose));
      return merged;
    }

    function readPreferencesFromUI() {
      var prefs = Object.assign({}, PREF_DEFAULTS, state.preferences || {});
      Array.prototype.forEach.call(root.querySelectorAll("[data-setting]"), function (el) {
        var key = el.getAttribute("data-setting");
        if (!key) return;
        if (el.type === "checkbox") prefs[key] = Boolean(el.checked);
        else if (el.type === "range" || el.type === "number") prefs[key] = Number(el.value);
        else prefs[key] = el.value;
      });
      return prefs;
    }

    function persistPreferences(prefs, done) {
      state.settingsSaving = true;
      setSettingsStatus("Saving…");
      return fetch(SETTINGS_URL, {
        method: "PUT",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ settings: prefs }),
      })
        .then(function (response) {
          if (!response.ok) throw new Error("HTTP " + response.status);
          return response.json();
        })
        .then(function (body) {
          state.settingsSaving = false;
          var saved = applyPreferencesToSurface(
            (body && body.settings) || prefs
          );
          setSettingsStatus("Saved");
          if (typeof done === "function") done(saved);
          window.setTimeout(function () {
            if (state.settingsSaving) return;
            setSettingsStatus("");
          }, 1800);
          return saved;
        })
        .catch(function () {
          state.settingsSaving = false;
          // Keep the local choice for this session even if the save failed.
          applyPreferencesToSurface(prefs);
          setSettingsStatus("Saved locally — server unreachable");
          if (typeof done === "function") done(state.preferences);
          return state.preferences;
        });
    }

    function loadPreferences() {
      if (state.preferencesLoaded) return Promise.resolve(state.preferences);
      if (state.preferencesPromise) return state.preferencesPromise;
      state.preferencesPromise = fetch(SETTINGS_URL, {
        headers: { Accept: "application/json" },
        cache: "no-store",
      })
        .then(function (response) {
          if (!response.ok) throw new Error("HTTP " + response.status);
          return response.json();
        })
        .then(function (body) {
          state.preferencesLoaded = true;
          state.preferencesPromise = null;
          // A response landing after the owner already edited a control must
          // not clobber their unsaved choice.
          if (state.preferencesDirty) return state.preferences || PREF_DEFAULTS;
          var prefs = (body && body.settings) || {};
          try {
            if (!body || !body.settings) {
              var local = JSON.parse(localStorage.getItem("spotify_chat_prefs") || "null");
              if (local) prefs = local;
            }
          } catch (_) {}
          var applied = applyPreferencesToSurface(prefs);
          try {
            localStorage.setItem("spotify_chat_prefs", JSON.stringify(applied));
          } catch (_) {}
          return applied;
        })
        .catch(function () {
          state.preferencesLoaded = true;
          state.preferencesPromise = null;
          if (state.preferencesDirty) return state.preferences || PREF_DEFAULTS;
          var local = null;
          try {
            local = JSON.parse(localStorage.getItem("spotify_chat_prefs") || "null");
          } catch (_) {}
          return applyPreferencesToSurface(local || PREF_DEFAULTS);
        });
      return state.preferencesPromise;
    }

    function resetPreferencesToDefaults() {
      state.preferencesDirty = false;
      return fetch(SETTINGS_URL, { method: "DELETE", headers: { Accept: "application/json" } })
        .then(function (response) {
          if (!response.ok) throw new Error("HTTP " + response.status);
          return response.json();
        })
        .then(function (body) {
          var applied = applyPreferencesToSurface(
            (body && body.settings) || PREF_DEFAULTS
          );
          setSettingsStatus("Defaults restored");
          return applied;
        })
        .catch(function () {
          applyPreferencesToSurface(PREF_DEFAULTS);
          setSettingsStatus("Defaults restored locally");
          return state.preferences;
        });
    }

    function openSettingsPanel() {
      if (!settingsPanel) return;
      settingsPanel.hidden = false;
      root.classList.add("is-settings-open");
      if (settingsToggle) settingsToggle.setAttribute("aria-expanded", "true");
      loadPreferences();
      var first = settingsPanel.querySelector("input, select, button");
      if (first) {
        try {
          first.focus();
        } catch (_) {}
      }
    }

    function closeSettingsPanel() {
      if (!settingsPanel) return;
      settingsPanel.hidden = true;
      root.classList.remove("is-settings-open");
      if (settingsToggle) settingsToggle.setAttribute("aria-expanded", "false");
    }

    // ── v5 · "Show all": fullscreen variants of suggested prompts ──────────
    function closeSuggestionsModal() {
      if (!suggestionsModal) return;
      suggestionsModal.hidden = true;
    }

    function makeVariantChip(chip) {
      if (!chip || !chip.query) return null;
      var button = document.createElement("button");
      button.type = "button";
      button.className = "chat-variant-chip" + (chip.heavy ? " is-heavy" : "");
      button.setAttribute("data-query", chip.query);
      button.setAttribute("data-kind", chip.kind || "general");
      button.setAttribute("data-heavy", chip.heavy ? "true" : "false");
      if (chip.why) {
        button.setAttribute("data-why", chip.why);
        button.title = chip.why;
      }
      var label = document.createElement("span");
      label.className = "suggestion-label";
      label.textContent = chip.label || chip.query;
      button.appendChild(label);
      if (chip.why) {
        var why = document.createElement("span");
        why.className = "suggestion-why";
        why.textContent = chip.why;
        button.appendChild(why);
      }
      return button;
    }

    function renderSuggestionVariants(payloads) {
      if (!suggestionsModalChips) return;
      var merged = [];
      var seen = {};
      var insights = [];
      var insightSeen = {};
      (payloads || []).forEach(function (payload) {
        if (!payload || typeof payload !== "object") return;
        (payload.suggestions || []).forEach(function (chip) {
          if (!chip || !chip.query || seen[chip.query]) return;
          seen[chip.query] = true;
          merged.push(chip);
        });
        (payload.insights || []).forEach(function (item) {
          if (!item || !item.text) return;
          var key = (item.label || "") + "|" + item.text;
          if (insightSeen[key]) return;
          insightSeen[key] = true;
          insights.push(item);
        });
      });
      var heavy = merged.filter(function (c) { return c.heavy; });
      var regular = merged.filter(function (c) { return !c.heavy; });
      suggestionsModalChips.innerHTML = "";
      (regular.length ? regular : []).forEach(function (chip) {
        var button = makeVariantChip(chip);
        if (button) suggestionsModalChips.appendChild(button);
      });
      if (!regular.length && !heavy.length) {
        fallbackFollowups().forEach(function (chip) {
          var button = makeVariantChip(Object.assign({ heavy: false }, chip));
          if (button) suggestionsModalChips.appendChild(button);
        });
      }
      if (suggestionsModalHeavy && suggestionsModalHeavyChips) {
        suggestionsModalHeavyChips.innerHTML = "";
        heavy.forEach(function (chip) {
          var button = makeVariantChip(chip);
          if (button) suggestionsModalHeavyChips.appendChild(button);
        });
        suggestionsModalHeavy.hidden = heavy.length === 0;
      }
      if (suggestionsModalInsights) {
        suggestionsModalInsights.innerHTML = "";
        insights.slice(0, 6).forEach(function (item) {
          var card = document.createElement("div");
          card.className = "chat-variant-insight";
          var label = document.createElement("strong");
          label.textContent = item.label || "Insight";
          var text = document.createElement("span");
          text.textContent = item.text;
          card.appendChild(label);
          card.appendChild(text);
          suggestionsModalInsights.appendChild(card);
        });
        suggestionsModalInsights.hidden = insights.length === 0;
      }
      if (suggestionsModalNote) {
        suggestionsModalNote.textContent =
          merged.length + " prompts · " + heavy.length + " heavy · " + insights.length +
          " insights — tailored from your listening, memories and this thread.";
      }
    }

    function loadSuggestionVariants() {
      if (suggestionsModalNote) {
        suggestionsModalNote.textContent =
          "Building prompt variants from your listening, memories and current thread…";
      }
      var sid = state.threadId || "";
      var base = root.getAttribute("data-chat-suggestions-url") || SUGGESTIONS_URL;
      var surfaces = ["context", "page", "sheet", "context"];
      var requests = surfaces.map(function (surface) {
        var params = [
          "surface=" + encodeURIComponent(surface),
          "limit=8",
          "session_id=" + encodeURIComponent(sid),
        ];
        return fetch(base + "?" + params.join("&"), {
          headers: { Accept: "application/json" },
          cache: "no-store",
        })
          .then(function (response) {
            return response.ok ? response.json() : null;
          })
          .catch(function () {
            return null;
          });
      });
      var seed = state.lastSuggestionPayload ? [state.lastSuggestionPayload] : [];
      return Promise.all(requests).then(function (payloads) {
        var merged = seed.concat(payloads || []);
        renderSuggestionVariants(merged);
        return merged;
      });
    }

    function openSuggestionsModal() {
      if (!suggestionsModal) {
        // The sheet on other pages has no modal: open the full chatbox page.
        window.location.assign("/chat");
        return;
      }
      suggestionsModal.hidden = false;
      root.classList.add("is-suggestions-open");
      if (state.lastSuggestionPayload) {
        renderSuggestionVariants([state.lastSuggestionPayload]);
      }
      if (suggestionsModalClose) {
        try {
          suggestionsModalClose.focus();
        } catch (_) {}
      }
      loadSuggestionVariants();
    }

    // v0.2 · per-turn telemetry footer: model · latency · tokens · cost, plus a
    // "Saved to Memory" pill with Edit / Undo when auto-hindsight stored facts.
    function renderTurnTelemetry(bubble, meta) {
      if (!bubble || !meta || typeof meta !== "object") return;
      recordVerbose(
        "meta",
        "model=" + (meta.model || "?") +
          " latency=" + (meta.latency_ms != null ? meta.latency_ms : "?") + "ms" +
          " tokens=" + (meta.usage_source === "estimated" ? "~" : "") +
          (meta.tokens_in != null ? meta.tokens_in : "?") + "/" +
          (meta.usage_source === "estimated" ? "~" : "") +
          (meta.tokens_out != null ? meta.tokens_out : "?") +
          " provider=" + (meta.provider || "?")
      );
      var el = bubble.querySelector('[data-chat-role="turn-telemetry"]');
      if (!el) {
        el = document.createElement("div");
        el.className = "chat-telemetry";
        el.setAttribute("data-chat-role", "turn-telemetry");
        var actions = bubble.querySelector('[data-chat-role="msg-actions"]');
        bubble.insertBefore(el, actions || null);
      }
      el.innerHTML = "";
      function add(className, text) {
        var span = document.createElement("span");
        span.className = className;
        span.textContent = text;
        el.appendChild(span);
        return span;
      }
      if (meta.model) add("chat-telemetry-model", String(meta.model));
      if (meta.latency_ms != null) add("chat-telemetry-chip", Math.round(Number(meta.latency_ms)) + " ms");
      if (meta.tokens_in != null || meta.tokens_out != null) {
        var estimated =
          meta.usage_source === "estimated" || meta.usage_estimated === true;
        var prefix = estimated ? "~" : "";
        add(
          "chat-telemetry-chip",
          prefix + (meta.tokens_in != null ? meta.tokens_in : "?") +
            " in / " + prefix + (meta.tokens_out != null ? meta.tokens_out : "?") +
            " out" + (estimated ? " (estimated)" : "")
        );
      }
      if (meta.cost_usd != null) {
        add("chat-telemetry-chip", "$" + Number(meta.cost_usd).toFixed(5));
      } else if (meta.cost_source === "unavailable" || meta.pricing_available === false) {
        add("chat-telemetry-chip", "cost n/a");
      }
      if (meta.fallback_reason || (Array.isArray(meta.skipped_rails) && meta.skipped_rails.length)) {
        var railNote = meta.fallback_reason
          ? "fallback: " + meta.fallback_reason
          : "skipped: " + meta.skipped_rails.join(", ");
        var railChip = add("chat-telemetry-chip", railNote);
        if (railChip) railChip.title = railNote;
      }

      var saved = Number(meta.memories_saved || 0);
      if (saved > 0) {
        var pill = document.createElement("span");
        pill.className = "chat-memory-saved";
        pill.setAttribute("data-chat-role", "learned-chip");
        pill.setAttribute("data-learned-chip", "true");
        var label = document.createElement("span");
        label.textContent = "\u2726 Learned \u00B7 " + saved + " memory" + (saved === 1 ? "" : " items");
        pill.appendChild(label);
        var ids = Array.isArray(meta.memory_ids) ? meta.memory_ids.slice() : [];
        if (ids.length) {
          var inspect = document.createElement("button");
          inspect.type = "button";
          inspect.className = "chat-memory-saved-btn chat-learned-inspect";
          inspect.textContent = "Inspect";
          inspect.addEventListener("click", function () {
            fetch("/api/memory/" + encodeURIComponent(ids[0]), {
              headers: { Accept: "application/json" },
            })
              .then(function (response) { return response.ok ? response.json() : null; })
              .then(function (memory) {
                if (memory) toast("Learned: " + (memory.content || memory.memory_text || ""), "ok");
              })
              .catch(function () {});
          });
          pill.appendChild(inspect);
        }
        var edit = document.createElement("button");
        edit.type = "button";
        edit.className = "chat-memory-saved-btn";
        edit.textContent = "Edit";
        edit.addEventListener("click", function () {
          if (tabMemory) {
            tabMemory.click();
            if (typeof setView === "function") setView("memory");
            return;
          }
          // The global sheet has no Memory tab: edit the saved memory inline so
          // the button never silently does nothing there.
          if (!ids.length) return;
          fetch("/api/memory/" + encodeURIComponent(ids[0]))
            .then(function (response) {
              return response.ok ? response.json() : null;
            })
            .then(function (memory) {
              if (!memory) return;
              var updated = window.prompt("Edit saved memory", memory.content || "");
              if (updated === null) return;
              var next = updated.trim();
              if (!next) return;
              return fetch("/api/memory/" + encodeURIComponent(ids[0]), {
                method: "PATCH",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ content: next }),
              }).then(function (response) {
                if (!response.ok) throw new Error("HTTP " + response.status);
                toast("Memory updated", "ok");
              });
            })
            .catch(function (err) {
              toast("Could not update memory: " + err.message, "error");
            });
        });
        pill.appendChild(edit);
        if (ids.length) {
          var undo = document.createElement("button");
          undo.type = "button";
          undo.className = "chat-memory-saved-btn";
          undo.textContent = "Undo";
          undo.addEventListener("click", function () {
            undo.disabled = true;
            Promise.all(
              ids.map(function (id) {
                return fetch("/api/memory/" + encodeURIComponent(id), {
                  method: "DELETE",
                }).catch(function () {
                  return null;
                });
              })
            ).then(function () {
              pill.remove();
              toast("Memory removed", "ok");
            });
          });
          pill.appendChild(undo);
        }
        el.appendChild(pill);
      }
      scrollToBottom();
    }

    // v0.2 · slash command prompts (the menu runs /clear and /memory directly).
    var SLASH_COMMANDS = {
      "/recap": "Give me a recap of my listening over the last 30 days, with the standout artists and tracks.",
      "/compare": "Compare my listening this month with the previous month.",
      "/playlist": "Create a playlist from what I listened to this week.",
      "/sql": "Show me the SQL for my top artists this month.",
    };

    function runSlashCommand(command) {
      var cmd = (command || "").trim().toLowerCase();
      if (slashMenu) slashMenu.hidden = true;
      if (cmd === "/clear") {
        if (input) {
          input.value = "";
          input.dispatchEvent(new Event("input", { bubbles: true }));
        }
        startNewThread();
        return;
      }
      if (cmd === "/memory") {
        if (input) input.value = "";
        if (typeof setView === "function") setView("memory");
        return;
      }
      var prompt = SLASH_COMMANDS[cmd];
      if (!prompt) return;
      if (input) {
        input.value = prompt;
        input.dispatchEvent(new Event("input", { bubbles: true }));
      }
      ask(prompt);
    }

    function filterSlashMenu() {
      if (!slashMenu || !input) return;
      var value = input.value || "";
      var show = value.charAt(0) === "/" && value.indexOf("\n") === -1 && value.trim().indexOf(" ") === -1;
      slashMenu.hidden = !show;
      if (!show) return;
      var term = value.trim().toLowerCase();
      var any = false;
      Array.prototype.forEach.call(slashMenu.querySelectorAll(".chat-slash-item"), function (btn) {
        var match = btn.getAttribute("data-slash").indexOf(term) === 0;
        btn.hidden = !match;
        if (match) any = true;
      });
      if (!any) slashMenu.hidden = true;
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

    /**
     * L2 · what a refused tool action actually means, in the owner's terms.
     *
     * These are the reasons the handlers emit (``ai/handlers/*``), not invented
     * copy: an unknown reason falls through to the payload's own ``detail``,
     * and a reason with no mapping is shown verbatim rather than softened into
     * "something went wrong".
     */
    var TOOL_FAILURE_TEXT = {
      no_token:
        "No Spotify token is connected, so nothing was sent to a device. Connect Spotify in Settings.",
      missing_scope:
        "The Spotify token is missing a scope this action needs. Re-consent on the Settings page.",
      no_device:
        "No active Spotify device. Open Spotify on a phone, desktop or the web, then try again.",
      unsupported: "This build does not support that playback command yet.",
      unknown_action: "That is not a command this build understands.",
      bad_parameters: "That command's parameters were not valid — nothing was sent.",
      read_failed: "Spotify did not answer the read-back, so the device state is unknown.",
      command_failed: "Spotify refused the command; nothing changed.",
    };

    /** Remove a previously appended Settings link, if any. */
    function clearErrorLink() {
      if (!errorEl) return;
      var old = errorEl.querySelector(".chat-error-settings");
      if (old) old.remove();
    }

    /**
     * Show an error that names the real reason from a tool payload.
     *
     * @param {object|string} payload — the SSE/Fetch payload, or a plain string
     * @param {string} [fallback] — used when the payload names no reason
     */
    function showToolFailure(payload, fallback) {
      var data = payload && typeof payload === "object" ? payload : {};
      var reason =
        (typeof payload === "string" && payload) ||
        data.reason ||
        data.error ||
        data.detail ||
        fallback ||
        "The action failed.";
      var message = TOOL_FAILURE_TEXT[reason];
      if (!message) {
        // A reason this build has no sentence for still gets printed: the
        // owner can quote it, and a maintainer can grep it.
        message =
          (typeof reason === "string" ? reason : "The action failed.") +
          (data.detail && data.detail !== reason ? " — " + data.detail : "");
      }
      showError(message, false);
      if (errorEl && errorEl.isConnected !== false) {
        var link = document.createElement("a");
        link.className = "chat-error-settings";
        link.href = "/settings";
        link.setAttribute("data-chat-role", "error-settings");
        link.textContent = "Open Settings";
        errorEl.appendChild(link);
      }
    }

    function showError(message, retry) {
      if (!errorEl) return;
      recordVerbose("error", String(message || "unknown error"));
      clearErrorLink();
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
      if (errorDebug) {
        errorDebug.onclick = function () {
          setVerbose(true);
          var panel = root.querySelector('[data-chat-role="debug"]');
          if (panel && panel.scrollIntoView) {
            panel.scrollIntoView({ block: "nearest", behavior: "smooth" });
          }
        };
      }
    }

    function hideError() {
      if (!errorEl) return;
      errorEl.hidden = true;
      if (errorRetry) errorRetry.hidden = true;
      if (errorDebug) errorDebug.hidden = false;
    }

    // ── Tool-progress pills (S3) ─────────────────────────────────────────
    //
    // A tool that takes a second is the difference between "the chat is
    // thinking" and "the chat is doing something to my account".  The pill says
    // which, in the tool's own words, and it goes away the moment the tool's
    // result arrives — a spinner that outlives its work is a lie.

    /** The bubble's progress pill, created on first use. */
    function toolPillEl(bubble) {
      var pill = bubble.querySelector('[data-chat-role="tool-progress"]');
      if (pill) return pill;
      pill = document.createElement("div");
      pill.className = "chat-tool-progress";
      pill.setAttribute("data-chat-role", "tool-progress");
      pill.setAttribute("role", "status");
      pill.setAttribute("aria-live", "polite");
      var content = bubble.querySelector(".chat-msg-content");
      bubble.insertBefore(pill, content || null);
      return pill;
    }

    /** Replace the pill's label (the pill is one line by design). */
    function setToolPill(bubble, label) {
      if (!bubble || !label) return;
      var pill = toolPillEl(bubble);
      pill.textContent = label;
      pill.hidden = false;
    }

    /** Remove the pill: the work it described is over, one way or the other. */
    function clearToolPills(bubble) {
      if (!bubble) return;
      Array.prototype.forEach.call(
        bubble.querySelectorAll('[data-chat-role="tool-progress"]'),
        function (pill) {
          pill.remove();
        }
      );
    }

    /** The pill's label for a tool name — the one place the vocabulary lives. */
    function toolPillLabel(name) {
      var lower = String(name || "").toLowerCase();
      if (lower.indexOf("playlist") !== -1) return TOOL_PILL_PLAYLIST;
      if (
        lower.indexOf("memory") !== -1 ||
        lower.indexOf("recall") !== -1 ||
        lower.indexOf("hindsight") !== -1
      ) {
        return TOOL_PILL_MEMORY;
      }
      return "Running " + (name || "tool") + "\u2026";
    }

    /** Structured logging that does nothing when the console is not mounted. */
    function debugLog(category, message, detail) {
      if (!window.HermesDebug || typeof window.HermesDebug.log !== "function") {
        return;
      }
      try {
        window.HermesDebug.log(category, message, detail);
      } catch (err) {
        /* the console is an observer; it must never break the transcript */
      }
    }

    // ── Verbose mode ─────────────────────────────────────────────────────
    //
    // The LLM occasionally stalls, a rail 403s, or a tool refuses. Without a
    // per-turn trace the UI just looks empty. Verbose is a local, opt-in log
    // of exactly what the stream reported (event type, provider/model meta,
    // timings, errors) so the failure is visible instead of silent.
    var verboseEnabled = false;
    var verboseLogEl = null;
    var verboseSummaryEl = null;
    var verboseEntries = [];

    function verboseStamp() {
      var d = new Date();
      return (
        String(d.getHours()).padStart(2, "0") +
        ":" +
        String(d.getMinutes()).padStart(2, "0") +
        ":" +
        String(d.getSeconds()).padStart(2, "0")
      );
    }

    function renderVerbose() {
      if (!verboseLogEl) return;
      verboseLogEl.innerHTML = "";
      verboseEntries.slice(-120).forEach(function (entry) {
        var li = document.createElement("li");
        li.className = "chat-debug-row";
        var time = document.createElement("span");
        time.className = "chat-debug-time";
        time.textContent = entry.at;
        var kind = document.createElement("span");
        kind.className = "chat-debug-kind";
        kind.textContent = entry.kind;
        var text = document.createElement("span");
        text.className = "chat-debug-text";
        text.textContent = entry.text;
        li.append(time, kind, text);
        verboseLogEl.appendChild(li);
      });
      verboseLogEl.scrollTop = verboseLogEl.scrollHeight;
    }

    function recordVerbose(kind, text) {
      // Errors are kept even while the panel is closed: the Debug button on an
      // error strip must be able to show what happened, not open an empty log.
      if (!verboseEnabled && kind !== "error" && kind !== "meta") return;
      verboseEntries.push({
        at: verboseStamp(),
        kind: String(kind || "info"),
        text: String(text == null ? "" : text).slice(0, 400),
      });
      if (verboseEntries.length > 200) verboseEntries.shift();
      if (
        verboseSummaryEl &&
        (kind === "status" || kind === "meta" || kind === "error" || kind === "mode")
      ) {
        verboseSummaryEl.textContent =
          kind === "mode" ? "provider, model, timings and errors for this turn" : text;
      }
      renderVerbose();
    }

    function setVerbose(on) {
      verboseEnabled = !!on;
      var panel = root.querySelector('[data-chat-role="debug"]');
      if (panel) panel.hidden = !verboseEnabled;
      try {
        window.localStorage.setItem("chatVerbose", verboseEnabled ? "1" : "0");
      } catch (_) {
        /* persistence is best-effort */
      }
      var toggle = root.querySelector('[data-chat-role="verbose-toggle"]');
      if (toggle) {
        toggle.setAttribute("aria-pressed", verboseEnabled ? "true" : "false");
        toggle.classList.toggle("is-active", verboseEnabled);
      }
      if (verboseEnabled) recordVerbose("mode", "verbose logging on");
    }

    // ── Focus mode ───────────────────────────────────────────────────────
    //
    // Fullscreen chat: the transcript, the model/reasoning controls and the
    // composer own the viewport; app chrome (header, tab bar, sheets, player)
    // steps out of the way. Escape leaves it, and the choice is remembered.
    function setFocus(on) {
      if (!root || root.getAttribute("data-chat-surface") !== "page") return;
      document.body.classList.toggle("chat-focus-mode", !!on);
      root.classList.toggle("is-focus", !!on);
      var toggle = root.querySelector('[data-chat-role="focus-toggle"]');
      if (toggle) {
        toggle.setAttribute("aria-pressed", on ? "true" : "false");
        toggle.classList.toggle("is-active", !!on);
      }
      try {
        window.localStorage.setItem("chatFocus", on ? "1" : "0");
      } catch (_) {
        /* persistence is best-effort */
      }
      if (messagesEl) {
        window.setTimeout(function () {
          messagesEl.scrollTop = messagesEl.scrollHeight;
        }, 60);
      }
    }

    // ── The stream ───────────────────────────────────────────────────────

    function handleEvent(event, bubble) {
      var type = event.type;
      var content = event.content || "";
      if (type !== "text") {
        recordVerbose(
          "event",
          type + (content ? ": " + String(content).slice(0, 160) : "")
        );
      }
      switch (type) {
        case "status":
          // Backend progress beats: the planner runs before the first answer
          // token, so these keep the turn visibly alive.
          if (content) setProgress(String(content));
          break;
        case "intent":
          // A turn whose intent could not be classified is not worth a line of
          // the answer: "Intent: unknown" is developer telemetry, not an
          // explanation.  A named intent stays, collapsed, so the owner can
          // open it when the answer surprises them.
          if (!content || /^unknown$/i.test(String(content).trim())) break;
          // L2 · the strip says what the turn is doing, in the intent's own
          // vocabulary, instead of a generic spinner.
          setProgress(progressForIntent(content));
          var steps = thinkingContainer(bubble);
          var step = document.createElement("details");
          step.className = "thinking-step";
          step.open = false;
          step.innerHTML =
            "<summary>How I read that: " +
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
            toolStep.open = false;
            toolStep.innerHTML = "<summary>Tool: " + esc(name) + "</summary>" + body;
            container.appendChild(toolStep);
            // S3 · the visible half: one line saying what is happening to the
            // owner's Spotify account, instead of a generic "Thinking".
            setToolPill(bubble, toolPillLabel(name));
            // L2 · and in the strip above the composer, which is on screen
            // even when the bubble's own pill has scrolled away.
            setProgress(toolPillLabel(name));
            // Render inline App Action card for orchestrate_app calls
            if (name === "orchestrate_app" && call.params) {
              var p = call.params;
              var actionUrl =
                p.route ||
                (p.action === "adjust_recommend"
                  ? "/recommend?novelty=" + (p.novelty || 50) + "&diversity=" + (p.diversity || 50)
                  : p.action === "seed_track_lookup" && p.seed_query
                    ? "/recommend?seed=" + encodeURIComponent(p.seed_query)
                    : p.action === "set_theme" && p.theme
                      ? "?theme=" + encodeURIComponent(p.theme)
                      : "/");
              var actionLabel =
                p.label ||
                (p.action === "adjust_recommend"
                  ? "Open Recommendations (Novelty " + (p.novelty || 50) + "%, Diversity " + (p.diversity || 50) + "%)"
                  : p.action === "seed_track_lookup"
                    ? "Seed Track Lookup: " + (p.seed_query || "")
                    : p.action === "set_theme"
                      ? "Switch theme to " + (p.theme || "dark")
                      : "Open " + actionUrl);
              var card = document.createElement("div");
              card.className = "chat-app-action-card";
              card.setAttribute("data-testid", "chat-app-action-card");
              card.innerHTML =
                '<span class="ui-badge">App Action</span>' +
                '<span class="chat-app-action-label">' + esc(actionLabel) + "</span>" +
                '<a class="ui-btn ui-btn-primary chat-app-action-btn" href="' + esc(actionUrl) + '">Open</a>';
              bubble.appendChild(card);
            }
          });
          scrollToBottom();
          break;

        case "memory": {
          var data;
          try {
            data = JSON.parse(content);
          } catch (_) {
            data = { text: content };
          }
          var memHost = memoryContainer(bubble);
          // Roadmap v7 P3.3 · Max 1 compact ✦ Learned pill per turn with 1-tap inspect/Pin/Undo
          if (memHost.querySelector('[data-chat-role="learned-pill"]')) {
            break;
          }
          var memText = String(
            (data && (data.text || data.memory_text || data.summary || data.action)) ||
              "Learned a taste preference"
          ).trim();
          var memId = data && (data.id || data.memory_id);
          var wrap = document.createElement("div");
          wrap.className = "chat-learned-pill-wrap";
          var pillBtn = document.createElement("button");
          pillBtn.type = "button";
          pillBtn.className = "chat-learned-pill";
          pillBtn.setAttribute("data-chat-role", "learned-pill");
          pillBtn.setAttribute("aria-expanded", "false");
          pillBtn.textContent =
            "\u2726 Learned: " +
            (memText.length > 56 ? memText.slice(0, 53) + "…" : memText);
          var pop = document.createElement("div");
          pop.className = "chat-learned-popover";
          pop.hidden = true;
          var popText = document.createElement("p");
          popText.style.margin = "0";
          popText.textContent = memText;
          pop.appendChild(popText);
          var popActions = document.createElement("div");
          popActions.className = "chat-learned-popover-actions";
          if (memId) {
            var pinBtn = document.createElement("button");
            pinBtn.type = "button";
            pinBtn.className = "ui-btn ui-btn-secondary";
            pinBtn.textContent = "Pin";
            pinBtn.addEventListener("click", function () {
              pinBtn.disabled = true;
              fetch("/api/memory/" + encodeURIComponent(memId) + "/pin", {
                method: "POST",
                credentials: "same-origin",
              })
                .then(function (r) {
                  pinBtn.textContent = r.ok ? "Pinned" : "Pin failed";
                })
                .catch(function () {
                  pinBtn.textContent = "Pin failed";
                });
            });
            var undoBtn = document.createElement("button");
            undoBtn.type = "button";
            undoBtn.className = "ui-btn ui-btn-ghost";
            undoBtn.textContent = "Undo";
            undoBtn.addEventListener("click", function () {
              undoBtn.disabled = true;
              fetch("/api/memory/" + encodeURIComponent(memId) + "/retire", {
                method: "POST",
                credentials: "same-origin",
              })
                .then(function (r) {
                  if (r.ok) {
                    pillBtn.textContent = "\u2726 Undone";
                    pop.hidden = true;
                  } else {
                    undoBtn.textContent = "Undo failed";
                  }
                })
                .catch(function () {
                  undoBtn.textContent = "Undo failed";
                });
            });
            popActions.appendChild(pinBtn);
            popActions.appendChild(undoBtn);
          }
          pop.appendChild(popActions);
          pillBtn.addEventListener("click", function () {
            pop.hidden = !pop.hidden;
            pillBtn.setAttribute("aria-expanded", pop.hidden ? "false" : "true");
          });
          wrap.appendChild(pillBtn);
          wrap.appendChild(pop);
          memHost.appendChild(wrap);
          scrollToBottom();
          break;
        }

        case "curation": {
          // Live interactive playlist curation bubble: explains what music
          // is being resolved/added and why, track by track.
          var cur;
          try {
            cur = JSON.parse(content);
          } catch (_) {
            cur = null;
          }
          if (!cur || typeof cur !== "object") break;

          var curBox = bubble.querySelector('[data-chat-role="curation-log"]');
          if (!curBox) {
            curBox = document.createElement("div");
            curBox.className = "chat-curation-log";
            curBox.setAttribute("data-chat-role", "curation-log");
            var header = document.createElement("div");
            header.className = "chat-curation-header";
            header.setAttribute("data-chat-role", "curation-header");
            curBox.appendChild(header);
            var list = document.createElement("ul");
            list.className = "chat-curation-list";
            list.setAttribute("data-chat-role", "curation-list");
            curBox.appendChild(list);
            var actionsNode = bubble.querySelector('[data-chat-role="msg-actions"]');
            bubble.insertBefore(curBox, actionsNode || null);
          }

          var curHeader = curBox.querySelector('[data-chat-role="curation-header"]');
          var curList = curBox.querySelector('[data-chat-role="curation-list"]');
          var plName = cur.playlist_name || "Spotify playlist";
          if (curHeader) {
            if (cur.stage === "adding" && cur.track_index && cur.total_tracks) {
              curHeader.textContent =
                "Curating “" +
                plName +
                "” · adding track " +
                cur.track_index +
                " of " +
                cur.total_tracks;
            } else if (cur.detail) {
              curHeader.textContent = cur.detail;
            } else {
              curHeader.textContent = "Curating “" + plName + "”…";
            }
          }
          if (cur.track && curList) {
            var item = document.createElement("li");
            item.className = "chat-curation-item";
            var titleHtml =
              '<span class="chat-curation-track">' +
              esc(cur.track.name || "Track") +
              "</span>";
            if (cur.track.artist) {
              titleHtml +=
                ' <span class="chat-curation-artist">— ' +
                esc(cur.track.artist) +
                "</span>";
            }
            if (cur.track.reason) {
              titleHtml +=
                '<div class="chat-curation-reason">' +
                esc(cur.track.reason) +
                "</div>";
            }
            item.innerHTML = titleHtml;
            curList.appendChild(item);
          }
          setProgress(curHeader ? curHeader.textContent : "Curating playlist…");
          scrollToBottom();
          break;
        }

        case "playlist": {
          // S3 · the tool wrote a playlist: draw the card.  The payload is the
          // one ``ai/handlers/playlist_handler.py`` produced, and the card is a
          // web-app object — its track rows call the in-page player.
          var playlistCard;
          try {
            playlistCard = JSON.parse(content);
          } catch (_) {
            playlistCard = null;
          }
          if (!playlistCard || typeof playlistCard !== "object") break;
          if (playlistCard.type && playlistCard.type !== "playlist") break;

          var slot = bubble.querySelector('[data-chat-role="playlist-slot"]');
          if (!slot) {
            slot = document.createElement("div");
            slot.className = "chat-playlist-slot";
            slot.setAttribute("data-chat-role", "playlist-slot");
            var msgActions = bubble.querySelector('[data-chat-role="msg-actions"]');
            bubble.insertBefore(slot, msgActions || null);
          }
          var cardApi = window.ChatPlaylistCard;
          if (cardApi && typeof cardApi.render === "function") {
            try {
              if (!cardApi.render(playlistCard, slot)) slot.remove();
            } catch (err) {
              // A card that cannot draw must not take the answer with it.
              console.error("chat: playlist card failed", err);
              slot.remove();
            }
          } else {
            // The card script is not on this page (an older cached bundle):
            // say what was made, in plain text, and link to it.
            var fallbackCard = document.createElement("p");
            fallbackCard.className = "chat-playlist-fallback";
            fallbackCard.textContent =
              (playlistCard.name || "Playlist") +
              (playlistCard.url ? " — " + playlistCard.url : "");
            slot.appendChild(fallbackCard);
          }
          clearToolPills(bubble);
          // L2 · a card in the transcript is easy to miss mid-answer; the toast
          // is the confirmation that the playlist exists, with its real name
          // and track count from the same payload.
          var madeCount =
            typeof playlistCard.track_count === "number"
              ? playlistCard.track_count
              : (playlistCard.tracks || []).length;
          if (playlistCard.ok === false) {
            showToolFailure(playlistCard, "Spotify refused to create the playlist.");
          } else {
            toast(
              (playlistCard.name || "Playlist") +
                " created" +
                (madeCount ? " · " + madeCount + " tracks" : ""),
              "ok"
            );
          }
          setProgress(null);
          scrollToBottom();
          break;
        }

        case "tracks": {
          var tracksPayload;
          try {
            tracksPayload = JSON.parse(content);
          } catch (_) {
            tracksPayload = null;
          }
          if (
            !tracksPayload ||
            typeof tracksPayload !== "object" ||
            !Array.isArray(tracksPayload.tracks) ||
            !tracksPayload.tracks.length
          ) {
            break;
          }
          var tracksSlot = bubble.querySelector('[data-chat-role="tracks-slot"]');
          if (!tracksSlot) {
            tracksSlot = document.createElement("div");
            tracksSlot.className = "chat-playlist-slot";
            tracksSlot.setAttribute("data-chat-role", "tracks-slot");
            var tracksMsgActions = bubble.querySelector('[data-chat-role="msg-actions"]');
            bubble.insertBefore(tracksSlot, tracksMsgActions || null);
          }
          var tracksCardApi = window.ChatPlaylistCard;
          if (tracksCardApi && typeof tracksCardApi.renderTracks === "function") {
            try {
              if (!tracksCardApi.renderTracks(tracksPayload, tracksSlot)) tracksSlot.remove();
            } catch (err) {
              console.error("chat: tracks card failed", err);
              tracksSlot.remove();
            }
          }
          clearToolPills(bubble);
          setProgress(null);
          scrollToBottom();
          break;
        }

        case "playlist_diff": {
          var diffPayload;
          try {
            diffPayload = JSON.parse(content);
          } catch (_) {
            diffPayload = null;
          }
          if (!diffPayload || typeof diffPayload !== "object") break;
          var diffSlot = bubble.querySelector('[data-chat-role="playlist-diff-slot"]');
          if (!diffSlot) {
            diffSlot = document.createElement("div");
            diffSlot.className = "chat-playlist-slot";
            diffSlot.setAttribute("data-chat-role", "playlist-diff-slot");
            var diffMsgActions = bubble.querySelector('[data-chat-role="msg-actions"]');
            bubble.insertBefore(diffSlot, diffMsgActions || null);
          }
          var diffApi = window.ChatPlaylistCard;
          if (diffApi && typeof diffApi.renderPlaylistDiff === "function") {
            try {
              if (!diffApi.renderPlaylistDiff(diffPayload, diffSlot)) diffSlot.remove();
            } catch (err) {
              console.error("chat: playlist diff card failed", err);
              diffSlot.remove();
            }
          }
          clearToolPills(bubble);
          setProgress(null);
          scrollToBottom();
          break;
        }

        case "dj_mix": {
          var djPayload;
          try {
            djPayload = JSON.parse(content);
          } catch (_) {
            djPayload = null;
          }
          if (!djPayload || typeof djPayload !== "object") break;
          var djSlot = bubble.querySelector('[data-chat-role="dj-mix-slot"]');
          if (!djSlot) {
            djSlot = document.createElement("div");
            djSlot.className = "chat-playlist-slot";
            djSlot.setAttribute("data-chat-role", "dj-mix-slot");
            var djMsgActions = bubble.querySelector('[data-chat-role="msg-actions"]');
            bubble.insertBefore(djSlot, djMsgActions || null);
          }
          var djApi = window.ChatPlaylistCard;
          if (djApi && typeof djApi.renderDjMix === "function") {
            try {
              if (!djApi.renderDjMix(djPayload, djSlot)) djSlot.remove();
            } catch (err) {
              console.error("chat: dj mix card failed", err);
              djSlot.remove();
            }
          }
          clearToolPills(bubble);
          setProgress(null);
          scrollToBottom();
          break;
        }

        case "player": {
          // S3 · the transport tool acted. Sync the strip AND render a rich
          // inline Spotify action confirmation / recovery card in the bubble.
          var playerEvent;
          try {
            playerEvent = JSON.parse(content);
          } catch (_) {
            playerEvent = null;
          }
          if (!playerEvent || typeof playerEvent !== "object") break;
          if (playerEvent.state && window.Store && typeof window.Store.set === "function") {
            try {
              window.Store.set("player", playerEvent.state);
            } catch (err) {
              /* storage off */
            }
          }
          var playerApi = window.HermesPlayer;
          if (
            playerApi &&
            typeof playerApi.sync === "function" &&
            playerEvent.state
          ) {
            try {
              playerApi.sync(playerEvent.state);
            } catch (err) {
              console.error("chat: player sync failed", err);
            }
          } else {
            debugLog("Spotify SDK", "player event", playerEvent);
          }
          // Render inline Spotify confirmation / device / recovery card
          try {
            var spSlot = document.createElement("div");
            spSlot.className = "chat-spotify-card" + (playerEvent.ok === false ? " is-error" : " is-ok");
            spSlot.setAttribute("data-chat-role", "spotify-action-card");
            var spActionLabels = {
              play: "Playing on Spotify",
              resume: "Resumed Playback",
              pause: "Paused Playback",
              next: "Skipped to Next Track",
              previous: "Previous Track",
              seek: "Seeked Track",
              shuffle: "Shuffle Updated",
              repeat: "Repeat Mode Updated",
              queue: "Added to Queue",
              transfer: "Transferred Playback",
              devices: "Spotify Connect Devices",
              volume: "Volume Adjusted",
              like: "Saved to Liked Songs",
              unlike: "Removed from Liked Songs",
              add_tracks: "Added Tracks to Playlist",
              remove_tracks: "Removed Tracks from Playlist",
              reorder_tracks: "Reordered Playlist"
            };
            var spAction = String(playerEvent.action || "play");
            var spTitle = spActionLabels[spAction] || ("Spotify: " + spAction);
            var spState = playerEvent.state || {};
            var spTrack = spState.track || null;
            var spDevice = spState.device || null;
            var spOk = playerEvent.ok !== false;

            var spHtml = '<div class="chat-spotify-card-head">' +
              '<span class="chat-spotify-badge ' + (spOk ? 'is-ok' : 'is-warn') + '">' + (spOk ? '✓' : '!') + '</span>' +
              '<strong class="chat-spotify-title">' + esc(spTitle) + '</strong>' +
              (spDevice && spDevice.name ? '<span class="chat-spotify-device">♫ ' + esc(spDevice.name) + '</span>' : '') +
              '</div>';

            if (spTrack && spTrack.name) {
              var artHtml = spTrack.image_url
                ? '<img class="chat-spotify-art" src="' + esc(spTrack.image_url) + '" alt="" loading="lazy">'
                : '<span class="chat-spotify-art chat-spotify-art--fallback" aria-hidden="true">♪</span>';
              spHtml += '<div class="chat-spotify-track">' + artHtml +
                '<div class="chat-spotify-track-meta">' +
                '<div class="chat-spotify-track-name">' + esc(spTrack.name) + '</div>' +
                (spTrack.artists ? '<div class="chat-spotify-track-artist">' + esc(spTrack.artists) + '</div>' : '') +
                '</div></div>';
            } else if (playerEvent.detail) {
              spHtml += '<p class="chat-spotify-detail">' + esc(String(playerEvent.detail)) + '</p>';
            }

            var spDevices = Array.isArray(playerEvent.devices)
              ? playerEvent.devices
              : (playerEvent.recovery && Array.isArray(playerEvent.recovery.devices) ? playerEvent.recovery.devices : []);
            if (spDevices.length) {
              spHtml += '<div class="chat-spotify-devices">';
              spDevices.slice(0, 5).forEach(function (dev) {
                if (!dev || !dev.id) return;
                spHtml += '<button type="button" class="ui-btn ui-btn-secondary chat-spotify-dev-btn" data-transfer-device="' + esc(dev.id) + '">' +
                  (dev.is_active ? '● ' : '') + esc(dev.name || 'Device') + '</button>';
              });
              spHtml += '</div>';
            }

            if (!spOk) {
              var rec = playerEvent.recovery || {};
              var openUrl = rec.open_spotify_url || "https://open.spotify.com";
              spHtml += '<div class="chat-spotify-recovery">';
              if (playerEvent.reason === "no_device") {
                spHtml += '<button type="button" class="ui-btn ui-btn-secondary chat-spotify-rec-btn" data-check-devices>Select device</button>';
              }
              if (rec.settings_url) {
                spHtml += '<a class="ui-btn ui-btn-primary chat-spotify-rec-btn" href="' + esc(rec.settings_url) + '">Connect Spotify</a>';
              }
              spHtml += '<a class="ui-btn ui-btn-secondary chat-spotify-rec-btn" href="' + esc(openUrl) + '" target="_blank" rel="noopener noreferrer">Open in Spotify ↗</a>';
              spHtml += '</div>';
            }

            spSlot.innerHTML = spHtml;
            spSlot.addEventListener("click", function (ev) {
              var devBtn = ev.target && ev.target.closest ? ev.target.closest("[data-transfer-device]") : null;
              if (devBtn) {
                var did = devBtn.getAttribute("data-transfer-device");
                devBtn.disabled = true;
                fetch("/api/spotify/player/command", {
                  method: "POST",
                  headers: { "Content-Type": "application/json" },
                  body: JSON.stringify({ action: "transfer", device_id: did, start_playing: true })
                }).then(function () {
                  devBtn.textContent = "✓ " + devBtn.textContent.replace(/^●\s*/, "");
                }).catch(function () {
                  devBtn.disabled = false;
                });
                return;
              }
              var chkBtn = ev.target && ev.target.closest ? ev.target.closest("[data-check-devices]") : null;
              if (chkBtn) {
                chkBtn.disabled = true;
                chkBtn.textContent = "Checking devices…";
                fetch("/api/spotify/player/devices")
                  .then(function (r) { return r.json(); })
                  .then(function (data) {
                    var devs = (data && data.devices) || [];
                    if (!devs.length) {
                      chkBtn.textContent = "No active devices — open Spotify";
                      return;
                    }
                    var wrap = document.createElement("div");
                    wrap.className = "chat-spotify-devices";
                    devs.slice(0, 5).forEach(function (d) {
                      var b = document.createElement("button");
                      b.type = "button";
                      b.className = "ui-btn ui-btn-secondary chat-spotify-dev-btn";
                      b.setAttribute("data-transfer-device", d.id || "");
                      b.textContent = (d.is_active ? "● " : "") + (d.name || "Device");
                      wrap.appendChild(b);
                    });
                    chkBtn.replaceWith(wrap);
                  })
                  .catch(function () {
                    chkBtn.disabled = false;
                    chkBtn.textContent = "Select device";
                  });
              }
            });
            var spMsgActions = bubble.querySelector('[data-chat-role="msg-actions"]');
            bubble.insertBefore(spSlot, spMsgActions || null);
            scrollToBottom();
          } catch (cardErr) {
            console.error("chat: spotify card render failed", cardErr);
          }
          if (playerEvent.ok === false) {
            showToolFailure(playerEvent, "Spotify refused the playback command.");
          }
          setProgress(null);
          clearToolPills(bubble);
          break;
        }

        case "memory_used": {
          // S4's pill; S3 emits the event and falls back to a plain chip so the
          // turn reads the same before and after the pill lands.
          var usedPayload;
          try {
            usedPayload = JSON.parse(content);
          } catch (_) {
            usedPayload = null;
          }
          if (!usedPayload || typeof usedPayload !== "object") break;
          var usedCount =
            typeof usedPayload.count === "number"
              ? usedPayload.count
              : (usedPayload.memories || []).length;
          if (!usedCount) break;

          var pillApi = window.HermesMemory;
          var rendered = false;
          if (pillApi && typeof pillApi.renderPill === "function") {
            try {
              pillApi.renderPill(bubble, usedPayload);
              rendered = true;
            } catch (err) {
              console.error("chat: memory pill failed", err);
            }
          }
          if (!rendered) {
            var chip = document.createElement("span");
            chip.className = "chat-memory-chip";
            chip.setAttribute("data-chat-role", "memory-used-chip");
            chip.textContent =
              usedCount + " " + (usedCount === 1 ? "memory" : "memories") + " used";
            chip.title = (usedPayload.memories || [])
              .map(function (memory) {
                return memory && memory.text ? memory.text : "";
              })
              .filter(Boolean)
              .join("\n");
            memoryContainer(bubble).appendChild(chip);
          }
          // Broadcast recalled memories so Hindsight Live Log updates in real time.
          try {
            window.dispatchEvent(
              new CustomEvent("spotify:memory-recalled", {
                detail: {
                  count: usedCount,
                  memories: usedPayload.memories || [],
                  source: (railbar && railbar.getAttribute("data-memory-source")) || "hindsight",
                },
              })
            );
          } catch (_) {
            /* ignore CustomEvent failures */
          }
          // The progress pill said "Recalling memories…" before the count was
          // known; now it is known, so it says the number.
          var progress = bubble.querySelector('[data-chat-role="tool-progress"]');
          if (progress) {
            progress.textContent = TOOL_PILL_MEMORY_COUNT.replace(
              "%n",
              String(usedCount)
            );
          }
          break;
        }

        case "memory_status": {
          var memStatus;
          try {
            memStatus = JSON.parse(content);
          } catch (_) {
            memStatus = null;
          }
          if (!memStatus || typeof memStatus !== "object") break;
          var memSource = String(memStatus.source || "postgres");
          if (railbar) {
            railbar.setAttribute("data-memory-source", memSource);
          }
          if (memoryStatus) {
            memoryStatus.textContent =
              memSource === "hindsight" || memSource === "hindsight_cache"
                ? "Hindsight active"
                : "Local memory fallback (" + (memStatus.reason || "Hindsight offline") + ")";
            memoryStatus.setAttribute(
              "data-state",
              memSource === "hindsight" || memSource === "hindsight_cache" ? "ok" : "warn"
            );
          }
          if (window.HermesMemory && typeof window.HermesMemory.updateSource === "function") {
            window.HermesMemory.updateSource(bubble, memSource);
          }
          recordVerbose(
            "memory_status",
            JSON.stringify({
              source: memSource,
              reason: memStatus.reason || null,
            })
          );
          if (
            memSource !== "hindsight" &&
            memSource !== "hindsight_cache" &&
            !state.hindsightFallbackNotified
          ) {
            state.hindsightFallbackNotified = true;
            toast(
              "Using local memory fallback (" + (memStatus.reason || "Hindsight offline") + ")",
              "info"
            );
          }
          break;
        }

        case "sql":
          if (!current) break;
          current.sql += content;
          current.sawSql = true;
          break;

        case "sql_none":
          if (!current) break;
          recordVerbose("sql_none", String(content || "No SQL generated for this turn"));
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
          current.deltas = (current.deltas || 0) + 1;
          if (!current.firstDeltaAt) current.firstDeltaAt = stampMs();
          current.lastDeltaAt = stampMs();
          // Render is throttled: many small deltas become at most one markdown
          // pass per STREAM_RENDER_MS, and done flushes the rest synchronously.
          scheduleContentRender();
          // The answer is arriving, so the tool that produced it is done.
          clearToolPills(bubble);
          break;

        case "error":
          if (content) {
            recordVerbose("error", String(content).slice(0, 300));
            hideLoading();
            removeBubble(bubble);
            // L2 · a tool refusal can arrive as JSON (``{"reason": "no_token"}``)
            // or as prose.  JSON with a reason gets the actionable sentence and
            // the Settings link; prose is shown as the server wrote it.
            var errorPayload = null;
            if (typeof content === "string" && content.trim().charAt(0) === "{") {
              try {
                errorPayload = JSON.parse(content);
              } catch (_) {
                errorPayload = null;
              }
            }
            if (errorPayload && typeof errorPayload === "object") {
              showToolFailure(errorPayload, "The turn failed.");
            } else {
              showError(content, true);
            }
            setProgress(null);
          }
          break;

        case "done":
          hideLoading();
          clearToolPills(bubble);
          if (current && current.bubble === bubble) {
            current.doneSeen = true;
            // Land whatever the throttle still holds before finishing.
            flushContentRender();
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
            if (!bubbleHasAnswer(bubble)) showEmptyAnswer(bubble);
          } else if (bubble.parentNode && !bubbleHasAnswer(bubble)) {
            showEmptyAnswer(bubble);
          }
          recordVerbose("turn", "complete");
          // Refresh the dynamic rail after every completed answer.  Grounded
          // deterministic chips land first; the llm=1 pass then rewrites them
          // from the just-completed turn (the queue ensures it is never dropped).
          if (state.retryQuestion === (current && current.question)) {
            state.retryQuestion = null;
            state.retryCount = 0;
          }
          if (current) current.needsFollowups = true;
          scrollToBottom();
          break;
      }
    }

    function removeBubble(bubble) {
      if (bubble && bubble.parentNode) bubble.remove();
      if (current && current.bubble === bubble) current = null;
      cancelContentRender();
    }

    /** True when the bubble carries something a reader can actually see. */
    function bubbleHasAnswer(bubble) {
      if (!bubble) return true;
      if (current && current.bubble === bubble) {
        if (current.assistantText.trim() || current.sql.trim()) return true;
      }
      var content = bubble.querySelector(".chat-msg-content");
      if (content && content.textContent.trim()) return true;
      return !!bubble.querySelector(
        ".chat-sql-block, .chat-playlist-slot, .chat-spotify-card, " +
          ".chat-app-action-card, .memory-indicator-multiple"
      );
    }

    /**
     * A turn that ended with nothing readable must not leave a blank bubble:
     * say so, and make the existing retry path one click away.
     */
    function showEmptyAnswer(bubble) {
      if (!bubble || !bubble.parentNode) return;
      var question =
        (current && current.bubble === bubble && current.question) || state.lastQuery;
      var content = bubble.querySelector(".chat-msg-content");
      if (content) {
        content.classList.remove("typing-cursor");
        if (!content.querySelector('[data-chat-role="empty-answer"]')) {
          var note = document.createElement("span");
          note.className = "chat-empty-answer";
          note.setAttribute("data-chat-role", "empty-answer");
          note.textContent = "No answer came back for this question.";
          var retry = document.createElement("button");
          retry.type = "button";
          retry.className = "ui-btn ui-btn-secondary chat-empty-retry";
          retry.setAttribute("data-chat-role", "empty-retry");
          retry.textContent = "Retry";
          retry.addEventListener("click", function () {
            hideError();
            ask(question);
          });
          content.appendChild(note);
          content.appendChild(document.createTextNode(" "));
          content.appendChild(retry);
        }
      }
      recordVerbose("error", "empty answer \u2014 the stream ended with no text");
      showError("No answer came back for that question.", true);
    }

    /** A partial answer whose stream closed without a done frame. */
    function appendIncompleteNote(bubble) {
      if (!bubble || !bubble.parentNode) return;
      var content = bubble.querySelector(".chat-msg-content");
      if (!content || content.querySelector('[data-chat-role="incomplete"]')) return;
      var note = document.createElement("span");
      note.className = "chat-empty-answer";
      note.setAttribute("data-chat-role", "incomplete");
      note.textContent = "The response ended early.";
      content.appendChild(note);
      recordVerbose("error", "stream ended without a done frame");
      showError("The response ended early \u2014 Retry to ask again.", true);
    }

    /** Verbose timing record for one turn: delta count and the timings. */
    function recordTurnTiming(turn) {
      if (!turn) return;
      var started = turn.turnStartedAt || stampMs();
      var parts = [];
      var deltas = turn.deltas || 0;
      parts.push(deltas + " text delta" + (deltas === 1 ? "" : "s"));
      var renders = turn.renderCount || 0;
      parts.push(renders + " render" + (renders === 1 ? "" : "s"));
      if (turn.firstDeltaAt) {
        parts.push("first delta +" + Math.round(turn.firstDeltaAt - started) + "ms");
      }
      if (turn.lastDeltaAt) {
        parts.push("last delta +" + Math.round(turn.lastDeltaAt - started) + "ms");
      }
      parts.push("total " + Math.round(stampMs() - started) + "ms");
      recordVerbose("timing", parts.join(" \u00b7 "));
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
      root.querySelectorAll('[data-chat-role="model-current"]').forEach(function (el) {
        el.textContent = label;
      });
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
      // L2 · the same choice, in the composer's own row: one glance, no panel.
      paintModelPill();
      paintConfigBar();
    }

    /** Paint the bottom provider / model / reasoning selects from the registry. */
    function paintConfigBar() {
      if (!configProvider) return;
      var rows = (providerRegistry || []).slice();
      if (
        runtimeModel &&
        runtimeModel.provider &&
        !rows.some(function (row) { return row.provider === runtimeModel.provider; })
      ) {
        rows.unshift({
          provider: runtimeModel.provider,
          label: providerLabel(runtimeModel.provider) || runtimeModel.provider,
          default_model: runtimeModel.model || "",
          models: runtimeModel.model ? [runtimeModel.model] : [],
          health: null,
        });
      }
      if (!rows.length) return;
      configSyncing = true;
      try {
        var signature = rows
          .map(function (r) {
            return (
              r.provider +
              ":" +
              (r.models || []).length +
              ":" +
              ((r.health && r.health.ok === false) ? "off" : "on")
            );
          })
          .join("|");
        if (configProvider.getAttribute("data-sig") !== signature) {
          configProvider.innerHTML = "";
          rows.forEach(function (row) {
            var option = document.createElement("option");
            option.value = row.provider;
            option.textContent =
              row.label +
              (row.health && row.health.ok === false ? " (offline)" : "");
            configProvider.appendChild(option);
          });
          configProvider.setAttribute("data-sig", signature);
        }
        var wantedProvider =
          (runtimeModel && runtimeModel.provider) || configProvider.value || rows[0].provider;
        configProvider.value = wantedProvider;
        if (!configProvider.value) {
          configProvider.value = rows[0].provider;
          wantedProvider = rows[0].provider;
        }
        var selectedRow =
          rows.filter(function (r) { return r.provider === wantedProvider; })[0] ||
          rows[0];
        if (configModel && selectedRow) {
          var models = (selectedRow.models || []).slice();
          if (
            runtimeModel &&
            runtimeModel.provider === selectedRow.provider &&
            runtimeModel.model &&
            models.indexOf(runtimeModel.model) === -1
          ) {
            models.unshift(runtimeModel.model);
          }
          if (
            selectedRow.default_model &&
            models.indexOf(selectedRow.default_model) === -1
          ) {
            models.unshift(selectedRow.default_model);
          }
          configModel.innerHTML = "";
          models.forEach(function (modelId) {
            var option = document.createElement("option");
            option.value = modelId;
            option.textContent = modelId;
            configModel.appendChild(option);
          });
          configModel.disabled = models.length === 0;
          if (
            runtimeModel &&
            runtimeModel.provider === selectedRow.provider &&
            runtimeModel.model &&
            models.indexOf(runtimeModel.model) !== -1
          ) {
            configModel.value = runtimeModel.model;
          } else if (models.length) {
            configModel.value =
              selectedRow.default_model && models.indexOf(selectedRow.default_model) !== -1
                ? selectedRow.default_model
                : models[0];
          }
        }
        var secSelects = [configSecondary, pickerSecondary].filter(Boolean);
        if (secSelects.length) {
          var savedSec = "";
          try {
            savedSec = window.localStorage.getItem(SECONDARY_STORAGE_KEY) || "";
          } catch (_) {}
          var secSig = rows.map(function (r) { return r.provider + ":" + (r.models || []).length; }).join("|");
          secSelects.forEach(function (sel) {
            if (sel.getAttribute("data-sig") !== secSig) {
              sel.innerHTML = "";
              var autoOpt = document.createElement("option");
              autoOpt.value = "";
              autoOpt.textContent = "Auto (no 2nd model)";
              sel.appendChild(autoOpt);
              rows.forEach(function (r) {
                (r.models || []).forEach(function (mid) {
                  var opt = document.createElement("option");
                  opt.value = r.provider + "::" + mid;
                  opt.textContent = (r.label || r.provider) + " · " + mid;
                  sel.appendChild(opt);
                });
              });
              sel.setAttribute("data-sig", secSig);
            }
            if (savedSec) sel.value = savedSec;
          });
        }
        if (reasoningQuick) {
          var effort = controlInput("effort");
          if (effort && effort.value) {
            reasoningQuick.value = effort.value;
            if (pickerReasoning) pickerReasoning.value = effort.value;
          }
        }
      } finally {
        configSyncing = false;
      }
    }

    /** Load the registry and the persisted choice, then paint the panel. */
    function loadModelConfig() {
      if (!modelPanel) return Promise.resolve(null);
      // The stored choice paints first, so the panel never says "loading…" to an
      // owner whose choice is already known — and the server's answer replaces
      // it a moment later, which is what keeps the server authoritative.
      if (!runtimeModel) {
        var stored = readStoredModel();
        if (stored) announceModel(stored);
      }
      return fetch(MODELS_URL, { headers: { Accept: "application/json" } })
        .then(function (response) {
          if (!response.ok) throw new Error("HTTP " + response.status);
          return response.json();
        })
        .then(function (data) {
          if (data && Array.isArray(data.models)) {
            var railHealthMap =
              data.rail_health && typeof data.rail_health === "object"
                ? data.rail_health
                : {};
            var providersMap = {};
            var canonicalProvider = function (raw) {
              var key = String(raw || "litellm").toLowerCase();
              return key === "opencode" ? "opencode_go" : key;
            };
            data.models.forEach(function (m) {
              var p = canonicalProvider(m.provider || "litellm");
              var health = railHealthMap[p] || railHealthMap[m.provider] || m.health || null;
              if (!providersMap[p]) {
                providersMap[p] = {
                  provider: p,
                  label: providerLabel(p) || p,
                  default_model: m.id,
                  models: [],
                  health: health,
                };
              } else if (!providersMap[p].health && health) {
                providersMap[p].health = health;
              }
              if (providersMap[p].models.indexOf(m.id) === -1) {
                providersMap[p].models.push(m.id);
              }
            });
            (data.providers || []).forEach(function (rawP) {
              var p = canonicalProvider(rawP);
              if (!providersMap[p]) {
                providersMap[p] = {
                  provider: p,
                  label: providerLabel(p) || p,
                  default_model: "",
                  models: [],
                  health: railHealthMap[p] || railHealthMap[rawP] || null,
                };
              } else if (!providersMap[p].health && (railHealthMap[p] || railHealthMap[rawP])) {
                providersMap[p].health = railHealthMap[p] || railHealthMap[rawP];
              }
            });
            providerRegistry = Object.keys(providersMap).map(function (k) {
              return providersMap[k];
            });
            if (data.current_selection) {
              announceModel(data.current_selection);
            }
            syncModelControls();
            paintModelTabs();
            paintModelOptions();
            paintConfigBar();
            return data;
          }
          throw new Error("Invalid models structure");
        })
        .catch(function () {
          // Fallback to /api/system/llm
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
              paintModelTabs();
              paintModelOptions();
              paintConfigBar();
              return data;
            });
        })
        .catch(function (err) {
          setModelStatus("Could not load models: " + err.message, "error");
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

    // ── Searchable model picker (S3) ─────────────────────────────────────
    //
    // The panel's form is still there (a model id that the registry has never
    // heard of must remain typeable), but the everyday path is now: type three
    // letters, click the model, done.  Both paths POST the same body to the same
    // endpoint — this is a faster front door, not a second protocol.

    /** The stored model choice, or null — read once per surface. */
    function readStoredModel() {
      var api = window.Store;
      if (!api || typeof api.get !== "function") return null;
      var stored;
      try {
        stored = api.get("model", null);
      } catch (err) {
        return null;
      }
      if (!stored || !stored.provider || !stored.model) return null;
      return { provider: stored.provider, model: stored.model };
    }

    /** The tab a registry row belongs to. */
    function modelTabFor(row) {
      var p = String(row.provider || "").toLowerCase();
      if (p === "opencode") return "opencode_go";
      if (p === "gemini") return "google";
      return p || "other";
    }

    /** Paint the tab bar with standard tabs: All, LiteLLM, OpenCode Go, 9Router, Google, DeepSeek. */
    function paintModelTabs() {
      if (!modelTabsEl) return;
      var tabs = [{ key: "all", label: "All" }];
      (providerRegistry || []).forEach(function (row) {
        var key = modelTabFor(row);
        if (!tabs.some(function (t) { return t.key === key; })) {
          tabs.push({ key: key, label: row.label || providerLabel(key) || key });
        }
      });
      if (tabs.length === 1) {
        tabs = [
          { key: "all", label: "All" },
          { key: "litellm", label: "LiteLLM" },
          { key: "opencode_go", label: "OpenCode Go" },
          { key: "9router", label: "9Router" },
          { key: "agy", label: "AGY" },
          { key: "hermes", label: "Hermes" },
          { key: "google", label: "Google" },
          { key: "deepseek", label: "DeepSeek" },
        ];
      }

      modelTabsEl.innerHTML = "";
      tabs.forEach(function (tab) {
        var button = document.createElement("button");
        button.type = "button";
        button.className = "ui-chat-model-tab";
        button.setAttribute("role", "tab");
        button.setAttribute("data-model-tab", tab.key);
        button.setAttribute(
          "aria-selected",
          state.modelTab === tab.key ? "true" : "false"
        );
        button.classList.toggle("is-active", state.modelTab === tab.key);
        button.textContent = tab.label;
        modelTabsEl.appendChild(button);
      });
    }

    /** The registry rows the current tab + search text select. */
    function visibleModelRows() {
      var rows = providerRegistry || [];
      var query = (state.modelQuery || "").toLowerCase();
      return rows.filter(function (row) {
        if (state.modelTab !== "all" && modelTabFor(row) !== state.modelTab) {
          return false;
        }
        if (!query) return true;
        var inModels = (row.models || []).some(function (m) {
          return String(m).toLowerCase().indexOf(query) !== -1;
        });
        return (
          inModels ||
          String(row.provider || "").toLowerCase().indexOf(query) !== -1 ||
          String(row.label || "").toLowerCase().indexOf(query) !== -1 ||
          String(row.default_model || "").toLowerCase().indexOf(query) !== -1
        );
      });
    }

    /** Paint the option list: one row per model, plus a raw-id escape. */
    function paintModelOptions() {
      if (!modelOptionsEl) return;
      var rows = visibleModelRows();
      var options = [];
      rows.forEach(function (row) {
        var models = row.models && row.models.length ? row.models : [row.default_model];
        models.forEach(function (model) {
          if (!model) return;
          options.push({ row: row, model: model });
        });
      });

      modelOptionsEl.innerHTML = "";
      options.forEach(function (option) {
        var row = option.row;
        var button = document.createElement("button");
        button.type = "button";
        button.className = "ui-chat-model-option";
        button.setAttribute("role", "option");
        button.setAttribute("data-model-provider", row.provider);
        button.setAttribute("data-model-id", option.model);
        var current =
          runtimeModel &&
          runtimeModel.provider === row.provider &&
          runtimeModel.model === option.model;
        button.setAttribute("aria-selected", current ? "true" : "false");
        button.classList.toggle("is-active", !!current);

        var name = document.createElement("span");
        name.className = "ui-chat-model-option-name";
        name.textContent = row.label || providerLabel(row.provider);
        button.appendChild(name);

        var model = document.createElement("code");
        model.className = "ui-chat-model-option-id";
        model.textContent = option.model;
        button.appendChild(model);

        if (row.needs_key && !row.has_key) {
          var hint = document.createElement("span");
          hint.className = "ui-chat-model-option-hint";
          hint.textContent = "key needed";
          button.appendChild(hint);
        }
        if (row.health && row.health.status) {
          var badge = document.createElement("span");
          badge.className = "ui-chat-model-health";
          var healthState = String(row.health.status || "unknown");
          badge.setAttribute("data-state", healthState);
          if (row.health.ok) {
            var msText =
              row.health.latency_ms != null
                ? " \u00B7 " + Math.round(Number(row.health.latency_ms)) + "ms"
                : "";
            badge.textContent = "ok" + msText;
          } else {
            badge.textContent = healthState;
          }
          if (row.health.detail) badge.title = String(row.health.detail);
          button.appendChild(badge);
        }
        modelOptionsEl.appendChild(button);
      });

      var query = (state.modelQuery || "").trim();
      var queryMatchesModel = options.some(function (option) {
        return String(option.model).toLowerCase().indexOf(query.toLowerCase()) !== -1;
      });
      var fallbackProvider =
        (rows.length && rows[0].provider) ||
        (runtimeModel && runtimeModel.provider) ||
        (providerRegistry && providerRegistry.length
          ? providerRegistry[0].provider
          : "");
      var offerRaw =
        query && query.indexOf(" ") === -1 && fallbackProvider && !queryMatchesModel;
      if (offerRaw) {
        var raw = document.createElement("button");
        raw.type = "button";
        raw.className = "ui-chat-model-option ui-chat-model-option-raw";
        raw.setAttribute("role", "option");
        raw.setAttribute("data-model-provider", fallbackProvider);
        raw.setAttribute("data-model-id", query);
        var rawName = document.createElement("span");
        rawName.className = "ui-chat-model-option-name";
        rawName.textContent = "Use model id \u201c" + query + "\u201d";
        raw.appendChild(rawName);
        var rawProvider = document.createElement("code");
        rawProvider.className = "ui-chat-model-option-id";
        rawProvider.textContent = fallbackProvider;
        raw.appendChild(rawProvider);
        modelOptionsEl.appendChild(raw);
      }

      modelOptionsEl.hidden = modelOptionsEl.children.length === 0;
      if (!modelOptionsEl.children.length) {
        var empty = document.createElement("p");
        empty.className = "ui-chat-model-empty";
        empty.textContent = query
          ? "No model matches \u201c" + query + "\u201d."
          : "No model is listed for this rail.";
        modelOptionsEl.appendChild(empty);
        modelOptionsEl.hidden = false;
      }
    }

    /** One-click switch: POST the same body the form posts, then re-read and close sheet. */
    function switchModel(provider, model) {
      if (!provider || !model) return Promise.resolve(null);
      setModelStatus("Switching to " + providerLabel(provider) + " \u00b7 " + model + "\u2026");
      return fetch(LLM_URL, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ provider: provider, model: model }),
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
          announceModel({ provider: provider, model: model });
          if (modelPanel) modelPanel.open = false;
          return loadModelConfig().then(function () {
            setModelStatus(
              "Using " + providerLabel(provider) + " \u00b7 " + model + ".",
              "ok"
            );
            paintModelTabs();
            paintModelOptions();
          });
        })
        .catch(function (err) {
          setModelStatus("Switch failed: " + err.message, "error");
        });
    }

    if (modelTabsEl) {
      modelTabsEl.addEventListener("click", function (event) {
        var button = event.target.closest("[data-model-tab]");
        if (!button) return;
        state.modelTab = button.getAttribute("data-model-tab") || "all";
        paintModelTabs();
        paintModelOptions();
      });
    }
    if (modelSearchEl) {
      modelSearchEl.addEventListener("input", function () {
        state.modelQuery = modelSearchEl.value || "";
        paintModelOptions();
      });
      modelSearchEl.addEventListener("keydown", function (event) {
        // L2 · arrow keys walk the options, Enter takes the focused one, Escape
        // closes the panel.  Typing stays client-side: nothing here fetches.
        if (event.key === "Escape") {
          event.preventDefault();
          if (modelPanel) modelPanel.open = false;
          if (input) input.focus();
          return;
        }
        if (event.key === "ArrowDown" || event.key === "ArrowUp") {
          var options = modelOptionsEl
            ? modelOptionsEl.querySelectorAll("[data-model-provider]")
            : [];
          if (!options.length) return;
          event.preventDefault();
          var step = event.key === "ArrowDown" ? 1 : -1;
          var index = Array.prototype.indexOf.call(options, document.activeElement);
          var next = index === -1 ? (step === 1 ? 0 : options.length - 1) : index + step;
          if (next < 0) next = options.length - 1;
          if (next >= options.length) next = 0;
          options[next].focus();
          return;
        }
        if (event.key !== "Enter") return;
        event.preventDefault();
        var first = modelOptionsEl
          ? modelOptionsEl.querySelector("[data-model-provider]")
          : null;
        if (!first) return;
        switchModel(
          first.getAttribute("data-model-provider"),
          first.getAttribute("data-model-id")
        );
      });
    }
    if (modelOptionsEl) {
      modelOptionsEl.addEventListener("click", function (event) {
        var button = event.target.closest("[data-model-provider]");
        if (!button) return;
        switchModel(
          button.getAttribute("data-model-provider"),
          button.getAttribute("data-model-id")
        );
      });
    }

    var modelSheetClose = root.querySelector('[data-chat-role="model-sheet-close"]');
    var modelBackdrop = root.querySelector('[data-chat-role="model-backdrop"]');
    if (modelSheetClose) {
      modelSheetClose.addEventListener("click", function (e) {
        e.preventDefault();
        if (modelPanel) modelPanel.open = false;
      });
    }
    if (modelBackdrop) {
      modelBackdrop.addEventListener("click", function (e) {
        e.preventDefault();
        if (modelPanel) modelPanel.open = false;
      });
    }

    // v5.1 · bottom config bar behaviour.
    if (configProvider) {
      configProvider.addEventListener("change", function () {
        if (configSyncing) return;
        var provider = configProvider.value;
        var row = providerSpec(provider);
        if (!row || !row.models || !row.models.length) {
          if (configModel) configModel.innerHTML = "";
          return;
        }
        var model =
          row.default_model && row.models.indexOf(row.default_model) !== -1
            ? row.default_model
            : row.models[0];
        if (configModel) {
          configModel.innerHTML = "";
          row.models.forEach(function (id) {
            var opt = document.createElement("option");
            opt.value = id;
            opt.textContent = id;
            configModel.appendChild(opt);
          });
          configModel.value = model;
        }
        switchModel(provider, model);
      });
    }
    if (configModel) {
      configModel.addEventListener("change", function () {
        if (configSyncing) return;
        var provider = configProvider ? configProvider.value : "";
        var model = configModel.value;
        if (provider && model) switchModel(provider, model);
      });
    }
    if (reasoningQuick) {
      reasoningQuick.addEventListener("change", function () {
        var effort = controlInput("effort");
        if (effort) {
          effort.value = reasoningQuick.value;
          effort.dispatchEvent(new Event("input", { bubbles: true }));
          effort.dispatchEvent(new Event("change", { bubbles: true }));
        }
        if (pickerReasoning) pickerReasoning.value = reasoningQuick.value;
      });
    }
    if (pickerReasoning) {
      pickerReasoning.addEventListener("change", function () {
        var effort = controlInput("effort");
        if (effort) {
          effort.value = pickerReasoning.value;
          effort.dispatchEvent(new Event("input", { bubbles: true }));
          effort.dispatchEvent(new Event("change", { bubbles: true }));
        }
        if (reasoningQuick) reasoningQuick.value = pickerReasoning.value;
      });
    }
    function syncSecondaryValue(val) {
      try {
        if (val) window.localStorage.setItem(SECONDARY_STORAGE_KEY, val);
        else window.localStorage.removeItem(SECONDARY_STORAGE_KEY);
      } catch (_) {}
      if (configSecondary && configSecondary.value !== val) configSecondary.value = val;
      if (pickerSecondary && pickerSecondary.value !== val) pickerSecondary.value = val;
    }
    if (configSecondary) {
      configSecondary.addEventListener("change", function () {
        syncSecondaryValue(configSecondary.value);
      });
    }
    if (pickerSecondary) {
      pickerSecondary.addEventListener("change", function () {
        syncSecondaryValue(pickerSecondary.value);
      });
    }

    // ── Header rail bar: view tabs + provider chips (LLM-1) ──────────────

    /** Switch the page between the transcript and the memory browser. */
    function setView(view) {
      state.view = view === "memory" ? "memory" : "chat";
      var showingMemory = state.view === "memory";
      root.setAttribute("data-chat-view", state.view);
      if (tabChat) {
        tabChat.classList.toggle("is-active", !showingMemory);
        tabChat.setAttribute("aria-pressed", showingMemory ? "false" : "true");
      }
      if (tabMemory) {
        tabMemory.classList.toggle("is-active", showingMemory);
        tabMemory.setAttribute("aria-pressed", showingMemory ? "true" : "false");
      }
      if (memoryPanel) memoryPanel.hidden = !showingMemory;
      if (messagesEl) messagesEl.hidden = showingMemory;
      hideRailTooltip();
      if (showingMemory) {
        // Re-read on every activation, not once per page load: a memory is
        // written by the turn the owner just had, so a cached list would hide
        // the very thing this panel exists to show.
        state.memoriesLoaded = true;
        loadMemories();
        if (memorySearch) memorySearch.focus();
      } else if (input) {
        input.focus();
      }
      return state.view;
    }

    /** One chip's tooltip body, built from the last health payload. */
    function railTooltipHtml(provider) {
      var rows = (state.railHealth && state.railHealth.rails) || [];
      var row = null;
      for (var i = 0; i < rows.length; i++) {
        if (rows[i].provider === provider) {
          row = rows[i];
          break;
        }
      }
      var status = row ? row.status : "unknown";
      var name = row ? row.label : providerLabel(provider) || provider;
      var html = [
        '<div class="chat-rail-tooltip-head">',
        "<span>" + esc(name) + "</span>",
        '<span class="chat-rail-tooltip-state" data-state="' + esc(status) + '">' +
          esc(RAIL_STATUS_TEXT[status] || status) +
          "</span>",
        "</div>",
      ];
      if (row) {
        html.push(
          '<div class="chat-rail-tooltip-row"><span>Endpoint</span><code>' +
            esc(row.base_url) +
            "</code></div>"
        );
        html.push(
          '<div class="chat-rail-tooltip-row"><span>Model</span><code>' +
            esc(row.model) +
            "</code></div>"
        );
        html.push(
          '<div class="chat-rail-tooltip-row"><span>Key</span><span>' +
            (row.has_key
              ? "stored"
              : row.needs_key
                ? "missing"
                : "not required") +
            "</span></div>"
        );
        if (row.latency_ms !== null && row.latency_ms !== undefined) {
          html.push(
            '<div class="chat-rail-tooltip-row"><span>Latency</span><span>' +
              Math.round(Number(row.latency_ms)) +
              " ms</span></div>"
          );
        }
        if (row.detail) {
          html.push(
            '<div class="chat-rail-tooltip-row"><span>Detail</span><span>' +
              esc(row.detail) +
              "</span></div>"
          );
        }
      } else {
        html.push(
          '<div class="chat-rail-tooltip-row"><span>Endpoint</span><span>checking…</span></div>'
        );
      }
      html.push(
        row && row.active
          ? '<p class="chat-rail-tooltip-note">Active rail — every turn uses it.</p>'
          : '<p class="chat-rail-tooltip-note">Click to switch every turn to this rail.</p>'
      );
      return html.join("");
    }

    /** Paint the chip dots (and a visible tooltip) from the probe payload. */
    function paintRailHealth() {
      var rows = (state.railHealth && state.railHealth.rails) || [];
      var byProvider = {};
      for (var i = 0; i < rows.length; i++) byProvider[rows[i].provider] = rows[i];
      // With no explicit selection the deployment default applies, and the
      // probe names the model it uses.  Mark the rail that owns that model as
      // "default" instead of leaving every chip cold — the owner should be able
      // to see which rail a turn will actually take.
      var defaultModel = (state.railHealth && state.railHealth.default
        && state.railHealth.default.model) || "";
      var anythingActive = false;
      for (var j = 0; j < rows.length; j++) if (rows[j].active) anythingActive = true;
      Array.prototype.forEach.call(railChips, function (chip) {
        var provider = chip.getAttribute("data-rail");
        var row = byProvider[provider];
        var status = row ? row.status : "unknown";
        var dot = chip.querySelector('[data-chat-role="rail-dot"]');
        if (dot) dot.setAttribute("data-state", status);
        var isDefault =
          !anythingActive && defaultModel && row && row.model === defaultModel;
        if (isDefault) chip.setAttribute("data-rail-default", "true");
        else chip.removeAttribute("data-rail-default");
        chip.classList.toggle("is-active", !!(row && row.active) || !!isDefault);
        chip.setAttribute(
          "aria-label",
          (row ? row.label : provider) + " — " + (RAIL_STATUS_TEXT[status] || status)
        );
      });
      if (state.tooltipRail) {
        railTooltip.innerHTML = railTooltipHtml(state.tooltipRail);
      }
    }

    /**
     * Probe the rails once (server caches for 15 s).  A failed probe degrades
     * to ``unknown`` dots: the header must never claim health it cannot see.
     */
    function loadRailHealth() {
      if (!railChips.length) return Promise.resolve(null);
      return fetch(RAIL_HEALTH_URL, { headers: { Accept: "application/json" } })
        .then(function (response) {
          if (!response.ok) throw new Error("HTTP " + response.status);
          return response.json();
        })
        .then(function (data) {
          state.railHealth = data;
          paintRailHealth();
          return data;
        })
        .catch(function () {
          state.railHealth = null;
          paintRailHealth();
          return null;
        });
    }

    /**
     * Defer the rail health probe off the critical path so /chat paints and
     * becomes interactive without waiting on background health checks.  The
     * tooltip still triggers it immediately when opened.
     */
    function scheduleRailHealthProbe() {
      if (typeof window.requestIdleCallback === "function") {
        window.requestIdleCallback(
          function () {
            loadRailHealth();
          },
          { timeout: 1800 }
        );
        return;
      }
      window.setTimeout(loadRailHealth, 1500);
    }

    function showRailTooltip(provider) {
      if (!railTooltip) return;
      state.tooltipRail = provider;
      railTooltip.innerHTML = railTooltipHtml(provider);
      railTooltip.hidden = false;
      if (!state.railHealth) loadRailHealth();
    }

    function hideRailTooltip() {
      state.tooltipRail = null;
      if (railTooltip) railTooltip.hidden = true;
    }

    /**
     * Make *provider* the rail every turn uses.  The server persists the
     * choice; ``loadModelConfig`` then re-announces it so the model panel and
     * the per-turn payload agree without a reload.
     */
    function selectRail(provider) {
      var ready = providerRegistry ? Promise.resolve(null) : loadModelConfig();
      return ready
        .then(function () {
          var spec = providerSpec(provider);
          var model = spec && spec.default_model;
          if (!model) throw new Error("provider has no default model");
          return fetch(LLM_URL, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ provider: provider, model: model }),
          });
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
          hideError();
          return loadModelConfig().then(function () {
            state.railHealth = null;
            return loadRailHealth();
          });
        })
        .catch(function (err) {
          showError("Could not switch provider: " + err.message);
        });
    }

    // ── L2 · derived starters, the + menu, command chips, the model pill ──

    /**
     * The strip above the field: one line naming what the turn is doing.
     *
     * @param {string|null} label — ``null`` hides it.
     */
    function setProgress(label) {
      if (!progressEl) return;
      if (!label) {
        progressEl.hidden = true;
        progressEl.removeAttribute("data-progress");
        progressEl.removeAttribute("data-stalled");
        return;
      }
      if (progressLabel) progressLabel.textContent = label;
      progressEl.hidden = false;
      progressEl.setAttribute("data-progress", String(label));
    }

    // ── Stall watchdog ──────────────────────────────────────────────────
    //
    // A stream can go quiet in the middle of a turn (a slow rail, a hung
    // tool) without closing.  The strip then says "still working…" instead of
    // sitting on "Thinking…" forever, and the moment another line arrives the
    // next event replaces it.
    var stallTimer = null;

    function clearStallWatchdog() {
      if (stallTimer !== null) {
        window.clearTimeout(stallTimer);
        stallTimer = null;
      }
      if (progressEl) progressEl.removeAttribute("data-stalled");
    }

    function armStallWatchdog() {
      if (stallTimer !== null) window.clearTimeout(stallTimer);
      stallTimer = window.setTimeout(function () {
        stallTimer = null;
        if (!state.streaming) return;
        setProgress("Still working\u2026");
        if (progressEl) progressEl.setAttribute("data-stalled", "true");
        recordVerbose(
          "status",
          "no stream activity for " + Math.round(STALL_MS / 1000) + "s \u2014 still working\u2026"
        );
        armStallWatchdog();
      }, STALL_MS);
    }

    /** Any SSE line proves the turn is alive: re-arm the watchdog. */
    function noteStreamActivity() {
      if (progressEl) progressEl.removeAttribute("data-stalled");
      armStallWatchdog();
    }

    /** What the intent/tool events say, in the strip's vocabulary. */
    function progressForIntent(intent) {
      var name = String(intent || "").toLowerCase();
      if (name.indexOf("playback") !== -1) return "Working the player…";
      if (name.indexOf("playlist") !== -1) return "Building the playlist…";
      if (name.indexOf("memory") !== -1) return "Recalling what I know…";
      if (name.indexOf("recommend") !== -1) return "Finding something to play…";
      return "Thinking…";
    }

    /** A toast: one sentence, announced, gone on its own. */
    function toast(message, tone) {
      if (!message) return null;
      var el = document.createElement("div");
      el.className = "chat-toast";
      if (tone) el.setAttribute("data-tone", tone);
      el.setAttribute("data-chat-role", "toast");
      el.setAttribute("role", "status");
      el.textContent = message;
      document.body.appendChild(el);
      window.setTimeout(function () {
        if (el.parentNode) el.remove();
      }, 4000);
      return el;
    }

    /**
     * Draw the starter chips the endpoint returned.
     *
     * A chip is ``{label, query, kind, why, action?, uri?}``.  ``why`` becomes
     * the ``title`` and a visible line under the label, so the claim ("you
     * played X 9 times") is checkable instead of decorative.  An *action* chip
     * is not a chat turn — it is a real command — so it is a separate class and
     * the page's fill-only interceptor never sees it.
     */
    var MAX_SHOWN_SUGGESTIONS = 24;

    function rememberShownQueries(chips) {
      if (!Array.isArray(chips)) return;
      chips.forEach(function (chip) {
        if (!chip || typeof chip.query !== "string") return;
        var query = chip.query.trim();
        if (!query) return;
        if (state.shownSuggestions.indexOf(query) === -1) {
          state.shownSuggestions.push(query);
        }
      });
      if (state.shownSuggestions.length > MAX_SHOWN_SUGGESTIONS) {
        state.shownSuggestions = state.shownSuggestions.slice(
          state.shownSuggestions.length - MAX_SHOWN_SUGGESTIONS
        );
      }
    }

    function resetShownSuggestions() {
      state.shownSuggestions = [];
    }

    function appendExcludeParam(params) {
      if (!state.shownSuggestions.length) return;
      params.push(
        "exclude=" + encodeURIComponent(JSON.stringify(state.shownSuggestions))
      );
    }

    function renderInsights(container, payload) {
      if (!container) return;
      var insights =
        payload && Array.isArray(payload.insights) ? payload.insights : [];
      container.innerHTML = "";
      var visible = insights.filter(function (item) {
        return item && typeof item.text === "string" && item.text.trim();
      });
      if (!visible.length) {
        container.hidden = true;
        return;
      }
      visible.slice(0, 4).forEach(function (insight) {
        var el = document.createElement(insight.query ? "button" : "span");
        if (insight.query) {
          el.type = "button";
          el.setAttribute("data-query", insight.query);
          el.className = "chat-insight-item chat-insight-action";
        } else {
          el.className = "chat-insight-item";
        }
        el.setAttribute("data-kind", insight.kind || "insight");
        el.textContent = insight.text;
        if (insight.query) el.title = insight.text;
        container.appendChild(el);
      });
      container.hidden = false;
    }

    function sendSuggestionFeedback(action, chip, query) {
      try {
        fetch("/api/chat/suggestions/feedback", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            action: action,
            label: (chip && chip.label) || "",
            query: query || (chip && chip.query) || "",
            kind: (chip && chip.kind) || null,
            session_id: state.threadId || null,
          }),
        }).catch(function () {});
      } catch (_) {
        /* feedback is best-effort */
      }
    }

    function renderSuggestions(payload) {
      if (!suggestionsEl) return;
      if (!payload || !Array.isArray(payload.suggestions) || !payload.suggestions.length) {
        payload = { suggestions: fallbackFollowups(), degraded: true };
      }
      suggestionsEl.innerHTML = "";
      payload.suggestions.forEach(function (chip) {
        if (!chip || !chip.query) return;
        var action = chip.action ? " action" : "";
        var button = document.createElement("button");
        button.type = "button";
        button.className =
          (chip.action ? "chat-action-chip" : "suggestion-chip") +
          (chip.heavy ? " is-heavy" : "");
        button.setAttribute("data-kind", chip.kind || "general");
        button.setAttribute("data-heavy", chip.heavy ? "true" : "false");
        button.setAttribute("data-query", chip.query);
        if (chip.why) {
          button.setAttribute("data-why", chip.why);
          button.title = chip.why;
        }
        if (chip.action) {
          button.setAttribute("data-action", chip.action);
          if (chip.uri) button.setAttribute("data-uri", chip.uri);
        }
        var label = document.createElement("span");
        label.className = "suggestion-label";
        label.textContent = chip.label || chip.query;
        button.appendChild(label);
        if (chip.why) {
          var why = document.createElement("span");
          why.className = "suggestion-why";
          why.textContent = chip.why;
          button.appendChild(why);
        }
        var dismiss = document.createElement("span");
        dismiss.className = "suggestion-dismiss";
        dismiss.setAttribute("role", "button");
        dismiss.setAttribute("tabindex", "0");
        dismiss.setAttribute("aria-label", "Dismiss suggestion");
        dismiss.setAttribute("data-suggestion-dismiss", "true");
        dismiss.title = "Not interested";
        dismiss.textContent = "\u00D7";
        button.appendChild(dismiss);
        suggestionsEl.appendChild(button);
      });
      state.lastSuggestionPayload = payload;
      suggestionsEl.setAttribute("data-suggestions-state", "live");
      suggestionsEl.setAttribute("data-suggestions-degraded", payload.degraded ? "true" : "false");
      if (suggestionsInsight) {
        var welcomeInsight =
          payload && Array.isArray(payload.insights) && payload.insights[0];
        if (
          welcomeInsight &&
          welcomeInsight.text &&
          (!state.preferences || state.preferences.show_insights !== false)
        ) {
          suggestionsInsight.textContent =
            (welcomeInsight.label ? welcomeInsight.label + ": " : "") +
            welcomeInsight.text;
          suggestionsInsight.hidden = false;
        } else {
          suggestionsInsight.hidden = true;
          suggestionsInsight.textContent = "";
        }
      }
      paintDynamicPlaceholder(payload.suggestions);
      if (suggestionsNote) {
        if (payload.explanation) {
          suggestionsNote.textContent = payload.explanation;
          suggestionsNote.hidden = false;
        } else {
          suggestionsNote.hidden = true;
          suggestionsNote.textContent = "";
        }
      }
      renderInsights(suggestionInsights, payload);
      rememberShownQueries(payload.suggestions);
      return payload;
    }

    /** Echo the current top suggestion into the composer placeholder. */
    function paintDynamicPlaceholder(chips) {
      if (!input) return;
      var top = Array.isArray(chips) && chips.length ? chips[0] : null;
      var query = top && top.query ? String(top.query).trim() : "";
      if (query) {
        var text = "Ask: " + query;
        var maxLen = window.innerWidth < 768 ? 27 : 96;
        input.placeholder =
          text.length > maxLen
            ? text.slice(0, maxLen - 1).trimEnd() + "…"
            : text;
      } else {
        input.placeholder = "Ask about your music…";
      }
    }

    /**
     * Ask the endpoint for this surface's chips.
     *
     * Failure is silent-by-design: the server-rendered fallback is already in
     * the document and is honest, so a network hiccup must not empty the
     * welcome.  The state attribute records what happened for the tests.
     */
    function appendLivePlayerParams(params) {
      if (window.Store && typeof window.Store.get === "function") {
        try {
          var livePlayer = window.Store.get("player");
          if (livePlayer && typeof livePlayer === "object") {
            if (livePlayer.track && livePlayer.track.name) {
              params.push("active_track=" + encodeURIComponent(livePlayer.track.name));
              if (livePlayer.track.artists) {
                params.push("active_artist=" + encodeURIComponent(livePlayer.track.artists));
              }
            }
            if (livePlayer.device && livePlayer.device.name) {
              params.push("active_device=" + encodeURIComponent(livePlayer.device.name));
            }
          }
        } catch (_) {
          /* ignore storage read error */
        }
      }
    }

    function getLiveConversationContext() {
      if (!messagesEl) return { lastUser: "", lastAssistant: "", turns: 0 };
      var userMsgs = messagesEl.querySelectorAll(
        '[data-chat-msg-role="user"], .chat-msg.user, .chat-msg-user'
      );
      var assistantMsgs = messagesEl.querySelectorAll(
        '[data-chat-msg-role="assistant"], .chat-msg.assistant, .chat-msg-assistant'
      );
      var lastUserNode = userMsgs.length ? userMsgs[userMsgs.length - 1] : null;
      var lastAssistantNode = assistantMsgs.length
        ? assistantMsgs[assistantMsgs.length - 1]
        : null;
      var extractText = function (node, maxLen) {
        if (!node) return "";
        var body =
          node.querySelector(
            '[data-chat-role="msg-content"], .chat-msg-content, .chat-msg-body, .chat-prose, .message-content'
          ) || node;
        return String(body.textContent || "")
          .replace(/\s+/g, " ")
          .trim()
          .slice(0, maxLen);
      };
      return {
        lastUser: extractText(lastUserNode, 400),
        lastAssistant: extractText(lastAssistantNode, 900),
        turns: Math.max(userMsgs.length, assistantMsgs.length),
      };
    }

    function appendLiveConversationParams(params, forceRefresh) {
      var ctx = getLiveConversationContext();
      if (ctx.lastUser) params.push("last_user=" + encodeURIComponent(ctx.lastUser));
      if (ctx.lastAssistant) {
        params.push("last_assistant=" + encodeURIComponent(ctx.lastAssistant));
      }
      if (ctx.turns > 0) params.push("turn_count=" + String(ctx.turns));
      if (state.suggestionNonce > 0) {
        params.push("nonce=" + String(state.suggestionNonce));
      }
      if (forceRefresh) params.push("refresh=1");
    }

    function loadSuggestions(useLlm, allowUpgrade, forceRefresh) {
      if (!suggestionsEl) return Promise.resolve(null);
      // The chips belong to the welcome; a transcript with turns has no place
      // to put them.  Each activation re-asks so two opens differ (the server
      // rotates), but a second in-flight request is pointless.
      if (!messagesEl.querySelector(".chat-welcome")) return Promise.resolve(null);
      if (state.suggestionsLoading) {
        return state.suggestionsPromise || Promise.resolve(null);
      }
      state.suggestionsLoading = true;
      var seq = ++state.suggestionsSeq;
      var surface = root.getAttribute("data-chat-surface") || "page";
      var prefsCount =
        (state.preferences && Number(state.preferences.suggestion_count)) ||
        SUGGESTION_LIMIT;
      var params = [
        "surface=" + encodeURIComponent(surface),
        "limit=" + Math.max(1, Math.min(8, prefsCount)),
        "session_id=" + encodeURIComponent(state.threadId || ""),
      ];
      appendLivePlayerParams(params);
      appendLiveConversationParams(params, !!forceRefresh);
      appendExcludeParam(params);
      if (useLlm) params.push("llm=1");
      var url =
        (root.getAttribute("data-chat-suggestions-url") || SUGGESTIONS_URL) +
        "?" +
        params.join("&");
      var request = fetch(url, {
        headers: { Accept: "application/json" },
        credentials: "same-origin",
        cache: "no-store",
      })
        .then(function (response) {
          if (!response.ok) throw new Error("HTTP " + response.status);
          return response.json();
        })
        .then(function (payload) {
          if (seq !== state.suggestionsSeq) return null;
          state.suggestionsLoading = false;
          state.suggestionsPromise = null;
          var rendered = renderSuggestions(payload);
          // Deterministic chips land immediately; upgrade them with the LLM
          // pass on open/clear so the welcome is fresh and context-aware.
          if (
            !useLlm &&
            allowUpgrade &&
            messagesEl.querySelector(".chat-welcome")
          ) {
            window.setTimeout(function () {
              if (state.suggestionsLoading) return;
              if (!messagesEl.querySelector(".chat-welcome")) return;
              loadSuggestions(true, false);
            }, 0);
          }
          return rendered;
        })
        .catch(function () {
          if (seq !== state.suggestionsSeq) return null;
          state.suggestionsLoading = false;
          state.suggestionsPromise = null;
          // Keep the server-rendered set; say why it is generic.
          suggestionsEl.setAttribute("data-suggestions-state", "fallback");
          if (suggestionsNote && !suggestionsNote.textContent) {
            suggestionsNote.textContent =
              "Showing generic starters — your listening data could not be loaded.";
            suggestionsNote.hidden = false;
          }
          return null;
        });
      state.suggestionsPromise = request;
      return request;
    }

    /**
     * v4 · the always-on follow-up rail.
     *
     * The welcome cards are removed with the welcome; these live above the
     * composer for the whole thread.  Each assistant turn asks the suggestion
     * service for a fresh 3-chip set built from listening history, saved
     * memories and the page's active context.
     */
    function fallbackFollowups() {
      return [
        { query: "What did I listen to most this week?", label: "Top this week", why: "quick listening summary", kind: "fallback" },
        { query: "Recommend 5 tracks based on my recent taste", label: "Recommend tracks", why: "uses your recent listening", kind: "fallback" },
        { query: "What patterns do you see in my listening?", label: "Listening insights", why: "memory + history", kind: "fallback" }
      ];
    }

    function renderFollowups(payload) {
      if (!followupsEl || !followupChips) return null;
      var chips = payload && Array.isArray(payload.suggestions) ? payload.suggestions : [];
      var seen = {};
      var chosen = [];
      chips.forEach(function (chip) {
        if (!chip || !chip.query || seen[chip.query]) return;
        seen[chip.query] = true;
        chosen.push(chip);
      });
      followupChips.innerHTML = "";
      renderInsights(followupInsights, payload);
      if (!chosen.length) {
        chosen = fallbackFollowups();
      }
      // A longer thread is shown more chips (server limit scales with depth);
      // each one is still a single tap wide on a phone via horizontal scroll.
      var followupLimit = Math.max(3, Math.min(8, Number(payload && payload.limit) || 6));
      chosen.slice(0, followupLimit).forEach(function (chip) {
        var button = document.createElement("button");
        button.type = "button";
        button.className =
          "suggestion-chip chat-followup-chip" + (chip.heavy ? " is-heavy" : "");
        button.setAttribute("data-query", chip.query);
        button.setAttribute("data-kind", chip.kind || "followup");
        button.setAttribute("data-heavy", chip.heavy ? "true" : "false");
        if (chip.why) button.title = chip.why;
        var label = document.createElement("span");
        label.className = "suggestion-label";
        label.textContent = chip.label || chip.query;
        button.appendChild(label);
        followupChips.appendChild(button);
      });
      if (followupInsight) {
        var insight =
          payload && Array.isArray(payload.insights) && payload.insights[0];
        var showInsight =
          insight && insight.text && (!state.preferences || state.preferences.show_insights !== false);
        if (showInsight) {
          followupInsight.textContent =
            (insight.label ? insight.label + ": " : "") + insight.text;
          followupInsight.hidden = false;
        } else {
          followupInsight.hidden = true;
          followupInsight.textContent = "";
        }
      }
      state.lastSuggestionPayload = payload;
      followupsEl.hidden = false;
      followupsEl.setAttribute("data-followups-state", payload.degraded ? "degraded" : "live");
      followupsEl.setAttribute("data-depth", String(chosen.length));
      state.lastFollowups = chosen.map(function (chip) {
        return chip.query;
      });
      renderInlineFollowups(chosen);
      rememberShownQueries(chosen);
      paintDynamicPlaceholder(chosen);
      return payload;
    }

    /** Mount 3-4 contextual next-step chips right beneath the latest assistant reply. */
    function renderInlineFollowups(chosen) {
      if (!messagesEl) return;
      Array.prototype.forEach.call(
        messagesEl.querySelectorAll("[data-inline-followups]"),
        function (old) {
          if (old.parentNode) old.parentNode.removeChild(old);
        }
      );
      if (!Array.isArray(chosen) || !chosen.length) return;
      var assistants = messagesEl.querySelectorAll(
        '[data-chat-msg-role="assistant"], .chat-msg.assistant, .chat-msg-assistant'
      );
      if (!assistants.length) return;
      var latest = assistants[assistants.length - 1];
      var wrap = document.createElement("div");
      wrap.className = "chat-inline-followups";
      wrap.setAttribute("data-inline-followups", "true");
      wrap.setAttribute("role", "group");
      wrap.setAttribute("aria-label", "Suggested next prompts");

      var lbl = document.createElement("span");
      lbl.className = "chat-inline-followups-label";
      lbl.textContent = "Next ✦";
      wrap.appendChild(lbl);

      var kindLabels = {
        followup: "Follow-up",
        memory: "Memory",
        hindsight: "Memory",
        insight: "Data",
        explore: "Explore",
      };

      chosen.slice(0, 4).forEach(function (chip) {
        var btn = document.createElement("button");
        btn.type = "button";
        var chipKind = String(chip.kind || "followup").toLowerCase();
        btn.className = "chat-inline-followup-chip is-kind-" + chipKind;
        btn.setAttribute("data-query", chip.query);
        btn.setAttribute("data-kind", chipKind);
        if (chip.why) btn.title = chip.why;
        var badgeText = kindLabels[chipKind];
        if (badgeText) {
          var badge = document.createElement("span");
          badge.className = "chat-inline-followup-kind";
          badge.textContent = badgeText;
          btn.appendChild(badge);
        }
        var txt = document.createElement("span");
        txt.className = "chat-inline-followup-text";
        txt.textContent = chip.label || chip.query;
        btn.appendChild(txt);
        btn.addEventListener("click", function () {
          try {
            fetch("/api/chat/suggestions/feedback", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              credentials: "same-origin",
              body: JSON.stringify({
                action: "click",
                label: chip.label || "",
                query: chip.query || "",
                kind: chipKind,
                session_id: state.threadId || null,
              }),
            }).catch(function () {});
          } catch (_) {
            /* best-effort feedback */
          }
          if (typeof ask === "function") {
            ask(chip.query);
          } else if (input) {
            input.value = chip.query;
            input.dispatchEvent(new Event("input", { bubbles: true }));
            if (form) form.requestSubmit();
          }
        });
        wrap.appendChild(btn);
      });

      var refreshBtn = document.createElement("button");
      refreshBtn.type = "button";
      refreshBtn.className = "chat-inline-followup-refresh";
      refreshBtn.title = "Load fresh suggestions";
      refreshBtn.setAttribute("aria-label", "Reload suggestions");
      refreshBtn.textContent = "↻";
      refreshBtn.addEventListener("click", function () {
        state.suggestionNonce = (state.suggestionNonce || 0) + 1;
        refreshBtn.disabled = true;
        loadFollowups(true, false, true)
          .then(function () {
            return loadFollowups(true, true, true);
          })
          .finally(function () {
            refreshBtn.disabled = false;
          });
      });
      wrap.appendChild(refreshBtn);

      latest.appendChild(wrap);
    }

    function loadFollowups(force, useLlm, forceRefresh) {
      if (!followupsEl || !followupChips) return Promise.resolve(null);
      if (!force && !messagesEl.querySelector(".chat-msg")) {
        followupsEl.hidden = true;
        return Promise.resolve(null);
      }
      // A refresh requested while one is in flight (e.g. the deterministic
      // pass followed by the llm=1 upgrade) is queued, never dropped.  The
      // LLM pass wins if both are queued.
      if (state.followupLoading) {
        if (!state.followupPending || useLlm) {
          state.followupPending = {
            force: force,
            useLlm: !!useLlm,
            forceRefresh: !!forceRefresh,
          };
        }
        return Promise.resolve(null);
      }
      state.followupLoading = true;
      var seq = ++state.followupSeq;
      state.followupLoadingSeq = seq;
      var surface = root.getAttribute("data-chat-surface") || "page";
      // Depth-aware rail: the first answer offers four directions, and every
      // few turns adds one more until the cap.  The chips themselves get more
      // specific server-side (see ``build_suggestions``).
      var turns = Math.floor(messagesEl.querySelectorAll(".chat-msg").length / 2);
      var depthLimit = Math.min(8, 6 + Math.floor(turns / 4));
      var params = [
        "surface=context",
        "limit=" + depthLimit,
        "session_id=" + encodeURIComponent(state.threadId || ""),
      ];
      if (state.context && state.context.kind) {
        params.push("context_kind=" + encodeURIComponent(state.context.kind));
        params.push("context_label=" + encodeURIComponent(state.context.label || ""));
        params.push(
          "context_reference=" + encodeURIComponent(state.context.reference || "")
        );
      }
      appendLivePlayerParams(params);
      appendLiveConversationParams(params, !!forceRefresh);
      appendExcludeParam(params);
      if (useLlm) params.push("llm=1");
      var url =
        (root.getAttribute("data-chat-suggestions-url") || SUGGESTIONS_URL) +
        "?" +
        params.join("&");
      if (followupsRefresh) followupsRefresh.disabled = true;
      followupsEl.setAttribute("data-followups-loading", "true");
      var release = function () {
        if (state.followupLoadingSeq !== seq) return false;
        state.followupLoading = false;
        if (followupsRefresh) followupsRefresh.disabled = false;
        followupsEl.removeAttribute("data-followups-loading");
        return true;
      };
      return fetch(url, {
        headers: { Accept: "application/json" },
        credentials: "same-origin",
        cache: "no-store",
      })
        .then(function (response) {
          if (!response.ok) throw new Error("HTTP " + response.status);
          return response.json();
        })
        .then(function (payload) {
          var owner = release();
          if (!owner) return null;
          if (seq !== state.followupSeq) return null;
          return renderFollowups(payload);
        })
        .catch(function () {
          release();
          renderFollowups({ suggestions: fallbackFollowups(), degraded: true });
          return null;
        })
        .then(function (result) {
          if (state.followupLoadingSeq === seq) {
            var pending = state.followupPending;
            state.followupPending = null;
            if (pending) {
              return loadFollowups(
                pending.force,
                pending.useLlm,
                pending.forceRefresh
              ).then(function () {
                return result;
              });
            }
          }
          return result;
        });
    }

    function hideFollowups() {
      state.followupSeq += 1;
      state.followupPending = null;
      if (state.followupLoadingSeq < state.followupSeq) {
        state.followupLoading = false;
      }
      if (followupsEl) {
        followupsEl.hidden = true;
        followupsEl.removeAttribute("data-followups-loading");
      }
      if (followupChips) followupChips.innerHTML = "";
      if (followupInsights) {
        followupInsights.innerHTML = "";
        followupInsights.hidden = true;
      }
      state.lastFollowups = [];
      paintDynamicPlaceholder([]);
    }

    /**
     * Run a player action without an LLM round trip.
     *
     * @returns {boolean} false when there is no player on this page, so the
     *   caller can fall back to asking the chat instead of doing nothing.
     */
    function runPlayerAction(action, uri) {
      var player = window.HermesPlayer;
      if (!player || typeof player.command !== "function") return false;
      var params = {};
      if (action === "play_uri" && uri) params.uri = uri;
      try {
        var result = player.command(action, params);
        if (result && typeof result.then === "function") {
          result.then(function (outcome) {
            if (outcome && outcome.ok === false) {
              showToolFailure(outcome.data || {}, "Spotify refused the command.");
            }
          });
        }
        return true;
      } catch (err) {
        showToolFailure(err && err.message ? err.message : "The player refused the command.");
        return true;
      }
    }

    /** Light the command chips whose tool the typed text names. */
    function paintCommandChips(text) {
      var lower = String(text || "").toLowerCase();
      var matches = {
        play: /\bplay\b|\bresume\b/.test(lower),
        pause: /\bpause\b|\bstop\b/.test(lower),
        queue: /\bqueue\b|\badd to (the )?queue\b/.test(lower),
        create_playlist: /\bcreate\b.*\bplaylist\b|\bmake\b.*\bplaylist\b|\bplaylist\b/.test(
          lower
        ),
      };
      Array.prototype.forEach.call(commandChips, function (chip) {
        var key = chip.getAttribute("data-command");
        var on = !!matches[key];
        chip.setAttribute("data-active", on ? "true" : "false");
        chip.classList.toggle("is-active", on);
        chip.setAttribute("aria-pressed", on ? "true" : "false");
      });
    }

    /** The active model, in the composer's own row and mobile header pill. */
    function paintModelPill() {
      var label = runtimeModel
        ? runtimeModel.model
        : defaultModel || "deployment default";
      var modelAttr = runtimeModel
        ? runtimeModel.provider + "/" + runtimeModel.model
        : "";
      var titleText = runtimeModel
        ? "Answering with " + providerLabel(runtimeModel.provider) + " · " + runtimeModel.model
        : "Answering with the deployment default" + (defaultModel ? " · " + defaultModel : "");
      if (modelPill) {
        modelPill.textContent = label;
        modelPill.setAttribute("data-model", modelAttr);
        modelPill.title = titleText;
      }
      var headerPill = role(root, "header-model-pill");
      if (headerPill) {
        var shortLabel = label.length > 16 ? label.slice(0, 15) + "\u2026" : label;
        var labelSpan = headerPill.querySelector('[data-chat-role="header-model-label"]');
        if (labelSpan) labelSpan.textContent = shortLabel;
        else headerPill.textContent = shortLabel;
        headerPill.setAttribute("data-model", modelAttr);
        headerPill.title = titleText;
      }
      if (modelModeEl) {
        modelModeEl.textContent = runtimeModel
          ? "Pin model: " + providerLabel(runtimeModel.provider) + " · " + runtimeModel.model
          : "Auto-route (smart fallback)";
      }
    }

    /** Show the model panel — the pill and the + menu both land here. */
    function openModelPanel() {
      if (!modelPanel) return;
      modelPanel.open = true;
      if (typeof modelPanel.scrollIntoView === "function") {
        modelPanel.scrollIntoView({ block: "nearest" });
      }
      if (modelSearchEl) modelSearchEl.focus();
    }

    /**
     * The four entries behind the leading ``+``.
     *
     * Each one is a real affordance, not a label: "Play something" sends a
     * transport command when a player exists and asks the chat when it does
     * not; "Switch model" opens the panel it names.
     */
    function runMenuAction(kind) {
      if (kind === "create-playlist") {
        if (input) {
          input.value = "Create a playlist from what I listened to this month";
          input.dispatchEvent(new Event("input", { bubbles: true }));
          input.focus();
        }
        return;
      }
      if (kind === "play-something") {
        if (!runPlayerAction("play", null)) {
          if (input) {
            input.value = "Play something for me";
            input.dispatchEvent(new Event("input", { bubbles: true }));
          }
        }
        return;
      }
      if (kind === "paste-link") {
        if (input) {
          input.focus();
          var read = navigator.clipboard && navigator.clipboard.readText;
          if (typeof read === "function") {
            navigator.clipboard.readText().then(
              function (text) {
                if (text && /open\.spotify\.com|spotify:/.test(text)) {
                  input.value = text.trim();
                  input.dispatchEvent(new Event("input", { bubbles: true }));
                }
              },
              function () {
                /* permission refused: focusing the field is the whole offer */
              }
            );
          }
        }
        return;
      }
      if (kind === "switch-model") openModelPanel();
    }

    /** Open/close the + menu, and close it on a click anywhere else. */
    function setPlusMenu(open) {
      if (!plusMenu || !plusToggle) return;
      plusMenu.hidden = !open;
      plusToggle.setAttribute("aria-expanded", open ? "true" : "false");
    }

    // ── Memory view (F-6b) ───────────────────────────────────────────────

    /** The API URL for the current search box + category filter. */
    function memoryUrl() {
      var params = ["limit=50"];
      var query = memorySearch ? (memorySearch.value || "").trim() : "";
      var type = memoryFilter ? memoryFilter.value : "";
      if (query) params.push("search=" + encodeURIComponent(query));
      if (type) params.push("memory_type=" + encodeURIComponent(type));
      return MEMORY_URL + "?" + params.join("&");
    }

    /** Add any category the loaded rows mention to the filter, once. */
    function fillMemoryCategories(items) {
      if (!memoryFilter) return;
      var seen = {};
      Array.prototype.forEach.call(memoryFilter.options, function (option) {
        seen[option.value] = true;
      });
      (items || []).forEach(function (item) {
        var name = item && item.category;
        if (!name || seen[name]) return;
        seen[name] = true;
        var option = document.createElement("option");
        option.value = name;
        option.textContent = name;
        memoryFilter.appendChild(option);
      });
    }

    function memoryRow(m) {
      var meta = [];
      if (m.category) meta.push(m.category);
      if (m.confidence !== null && m.confidence !== undefined) {
        meta.push("confidence " + Number(m.confidence).toFixed(2));
      }
      if (m.created_at) meta.push(String(m.created_at).substring(0, 10));
      return (
        '<li class="chat-memory-row" data-memory-id="' +
        esc(m.id) +
        '">' +
        '<div class="chat-memory-row-main">' +
        '<p class="chat-memory-row-text">' +
        esc(m.content) +
        "</p>" +
        '<p class="chat-memory-row-meta">' +
        esc(meta.join(" · ")) +
        "</p></div>" +
        '<div class="chat-memory-row-actions">' +
        '<button type="button" class="ui-btn ui-btn-ghost chat-memory-action" ' +
        'data-chat-role="memory-pin" data-memory-id="' +
        esc(m.id) +
        '" data-pinned="' +
        (m.pinned ? "true" : "false") +
        '" aria-pressed="' +
        (m.pinned ? "true" : "false") +
        '">' +
        (m.pinned ? "Unpin" : "Pin") +
        "</button>" +
        '<button type="button" class="ui-btn ui-btn-ghost chat-memory-action" ' +
        'data-chat-role="memory-edit" data-memory-id="' +
        esc(m.id) +
        '">Edit</button>' +
        '<button type="button" class="ui-btn ui-btn-ghost chat-memory-action" ' +
        'data-chat-role="memory-toggle" data-memory-id="' +
        esc(m.id) +
        '" data-retired="' +
        (m.retired ? "true" : "false") +
        '">' +
        (m.retired ? "Enable" : "Disable") +
        "</button>" +
        '<button type="button" class="ui-btn ui-btn-ghost chat-memory-delete" ' +
        'data-chat-role="memory-delete" data-memory-id="' +
        esc(m.id) +
        '" aria-label="Delete memory ' +
        esc(m.id) +
        '">Delete</button></div></li>'
      );
    }

    function setMemoryStatus(text, status) {
      if (!memoryStatus) return;
      memoryStatus.textContent = text;
      memoryStatus.setAttribute("data-state", status || "ok");
    }

    /** Fetch the page of memories the toolbar describes and render it. */
    function loadMemories() {
      if (!memoryList) return Promise.resolve(null);
      setMemoryStatus("Loading…", "loading");
      return fetch(memoryUrl(), { headers: { Accept: "application/json" } })
        .then(function (response) {
          if (!response.ok) throw new Error("HTTP " + response.status);
          return response.json();
        })
        .then(function (data) {
          var items = data.memories || [];
          var total = data.total === null || data.total === undefined ? items.length : data.total;
          fillMemoryCategories(items);
          memoryList.innerHTML = items.map(memoryRow).join("");
          var query = memorySearch ? (memorySearch.value || "").trim() : "";
          if (items.length === 0) {
            setMemoryStatus(
              query
                ? 'No memories match "' + query + '" — try different keywords.'
                : "No memories yet — chat a little and they will appear here.",
              "empty"
            );
          } else {
            setMemoryStatus(
              total + (total === 1 ? " memory" : " memories") +
                (total > items.length ? " · showing " + items.length : ""),
              "ok"
            );
          }
          return data;
        })
        .catch(function (err) {
          memoryList.innerHTML = "";
          setMemoryStatus("Could not load memories: " + err.message, "error");
          return null;
        });
    }

    /** Delete one entry, then re-read the list so the count stays honest. */
    function deleteMemory(id) {
      if (!id) return Promise.resolve(null);
      setMemoryStatus("Deleting…", "loading");
      return fetch(MEMORY_URL + "/" + encodeURIComponent(id), { method: "DELETE" })
        .then(function (response) {
          if (!response.ok) throw new Error("HTTP " + response.status);
          return response
            .json()
            .catch(function () {
              return {};
            });
        })
        .then(function () {
          return loadMemories();
        })
        .catch(function (err) {
          setMemoryStatus("Delete failed: " + err.message, "error");
          return null;
        });
    }

    // ── Rail bar wiring ──────────────────────────────────────────────────

    if (tabChat) {
      tabChat.addEventListener("click", function () {
        setView("chat");
      });
    }
    if (tabMemory) {
      tabMemory.addEventListener("click", function () {
        setView("memory");
      });
    }
    Array.prototype.forEach.call(railChips, function (chip) {
      var provider = chip.getAttribute("data-rail");
      chip.addEventListener("mouseenter", function () {
        showRailTooltip(provider);
      });
      chip.addEventListener("focus", function () {
        showRailTooltip(provider);
      });
      chip.addEventListener("mouseleave", hideRailTooltip);
      chip.addEventListener("blur", hideRailTooltip);
      chip.addEventListener("click", function () {
        selectRail(provider);
      });
    });
    if (railbar) {
      railbar.addEventListener("keydown", function (event) {
        if (event.key === "Escape") hideRailTooltip();
      });
    }
    // Hovering does not move focus, so the Escape that closes a tooltip has to
    // be heard on the document too — otherwise the tooltip hangs over the
    // transcript until the pointer leaves the chip.
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && state.tooltipRail) hideRailTooltip();
    });

    var memorySearchTimer = null;
    if (memorySearch) {
      memorySearch.addEventListener("input", function () {
        if (memorySearchTimer) window.clearTimeout(memorySearchTimer);
        memorySearchTimer = window.setTimeout(loadMemories, 250);
      });
    }
    if (memoryFilter) {
      memoryFilter.addEventListener("change", function () {
        loadMemories();
      });
    }
    if (memoryRefresh) {
      memoryRefresh.addEventListener("click", function () {
        loadMemories();
      });
    }
    function patchMemory(id, body) {
      if (!id) return Promise.resolve(null);
      return fetch(MEMORY_URL + "/" + encodeURIComponent(id), {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      })
        .then(function (response) {
          if (!response.ok) throw new Error("HTTP " + response.status);
          return response.json();
        })
        .then(function () {
          return loadMemories();
        })
        .catch(function (err) {
          setMemoryStatus("Could not update memory: " + err.message, "error");
        });
    }

    function toggleMemoryPin(id) {
      if (!id) return;
      setMemoryStatus("Updating pin…", "loading");
      fetch(MEMORY_URL + "/" + encodeURIComponent(id) + "/pin", { method: "POST" })
        .then(function (response) {
          if (response.status === 405 || response.status === 404) {
            return fetch(MEMORY_URL + "/" + encodeURIComponent(id) + "/unpin", {
              method: "POST",
            });
          }
          return response;
        })
        .catch(function () {
          return null;
        })
        .then(function () {
          return loadMemories();
        });
    }

    function toggleMemoryRetired(id, retired) {
      if (!id) return;
      setMemoryStatus(retired ? "Enabling…" : "Disabling…", "loading");
      fetch(
        MEMORY_URL +
          "/" +
          encodeURIComponent(id) +
          (retired ? "/restore" : "/retire"),
        { method: "POST" }
      )
        .then(function (response) {
          if (!response.ok) throw new Error("HTTP " + response.status);
          return loadMemories();
        })
        .catch(function (err) {
          setMemoryStatus("Could not update memory: " + err.message, "error");
        });
    }

    if (memoryList) {
      memoryList.addEventListener("click", function (event) {
        var button = event.target.closest("[data-chat-role]");
        if (!button) return;
        var roleName = button.getAttribute("data-chat-role");
        var id = button.getAttribute("data-memory-id");
        if (roleName === "memory-delete") {
          if (
            typeof window.confirm === "function" &&
            !window.confirm("Delete this memory? This cannot be undone.")
          ) {
            return;
          }
          deleteMemory(id);
          return;
        }
        if (roleName === "memory-toggle") {
          toggleMemoryRetired(id, button.getAttribute("data-retired") === "true");
          return;
        }
        if (roleName === "memory-pin") {
          var pinnedNow = button.getAttribute("data-pinned") === "true";
          fetch(
            MEMORY_URL +
              "/" +
              encodeURIComponent(id) +
              (pinnedNow ? "/unpin" : "/pin"),
            { method: "POST" }
          )
            .then(function (response) {
              if (!response.ok) throw new Error("HTTP " + response.status);
              return loadMemories();
            })
            .catch(function (err) {
              setMemoryStatus("Could not update pin: " + err.message, "error");
            });
          return;
        }
        if (roleName === "memory-edit") {
          var row = button.closest(".chat-memory-row");
          var textEl = row ? row.querySelector(".chat-memory-row-text") : null;
          if (!textEl) return;
          var current = textEl.textContent || "";
          var updated = window.prompt("Edit memory", current);
          if (updated && updated.trim() && updated.trim() !== current.trim()) {
            patchMemory(id, { content: updated.trim() });
          }
        }
      });
    }

    /** Ask a question and stream the answer into a new assistant bubble. */
    function ask(question, trackPayload) {
      var trimmed = (question || "").trim();
      if (!trimmed || state.streaming) return;

      var currentTrack = trackPayload || state.trackPayload || null;
      hideError();
      state.lastQuery = trimmed;

      if (state.controller) state.controller.abort();
      state.controller =
        typeof AbortController === "undefined" ? null : new AbortController();

      clearWelcome();
      // The previous turn's chips are stale the moment a new question starts;
      // the rail returns with fresh context when this turn finishes.
      if (followupsEl) {
        followupsEl.hidden = false;
        followupsEl.setAttribute("data-followups-state", "stale");
        if (followupChips && !followupChips.children.length) {
          renderFollowups({ suggestions: fallbackFollowups(), degraded: true });
        }
      }

      var userBubble = createBubble("user", trimmed, null);
      messagesEl.appendChild(userBubble);

      if (input) {
        input.value = "";
        input.style.height = "auto";
        saveDraft();
      }

      var priorRetries =
        state.retryQuestion === trimmed ? state.retryCount : 0;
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
        // Streaming polish · per-turn counters for the verbose timing line.
        deltas: 0,
        renderCount: 0,
        firstDeltaAt: 0,
        lastDeltaAt: 0,
        lastRenderAt: 0,
        turnStartedAt: stampMs(),
        doneSeen: false,
        failed: false,
        stopped: false,
        retryCount: priorRetries,
      };
      loadingIndicator();
      // A question the reader just asked is always worth showing.
      scrollToBottom(true);
      setStreaming(true);
      // The stream starts silent until the first byte: arm the watchdog now so
      // a server that never answers is called out, not left spinning.
      noteStreamActivity();

      var payload = {
        question: trimmed,
        show_sql: true,
        progress: true,
        session_id: state.threadId,
      };
      if (currentTrack) {
        payload.trackId = currentTrack.trackId || currentTrack.id || "";
        payload.artistId = currentTrack.artistId || "";
        payload.trackName = currentTrack.trackName || currentTrack.name || "";
        payload.artistName = currentTrack.artistName || currentTrack.artist || "";
      }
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
      // v0.2 · generation controls from the composer's Tune popover.
      var genControls = readGenerationControls();
      payload.temperature = genControls.temperature;
      payload.max_tokens = genControls.max_tokens;
      payload.reasoning_effort = genControls.reasoning_effort;
      payload.persona = genControls.persona;
      if (state.preferences) payload.preferences = state.preferences;

      var request = {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      };
      if (state.controller) request.signal = state.controller.signal;

      var receivedSse = false;
      var retrying = false;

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
              if (!result.done && result.value && result.value.length) {
                receivedSse = true;
              }
              if (result.done) {
                if (buffer.indexOf(": meta ") === 0) {
                  try {
                    renderTurnTelemetry(bubble, JSON.parse(buffer.slice(7).trim()));
                  } catch (err) {
                    console.error("chat: failed to handle trailing telemetry", err);
                  }
                } else if (buffer.indexOf("data: ") === 0) {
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
                // Any line (event or keepalive) proves the turn is alive.
                noteStreamActivity();
                if (line.indexOf(": meta ") === 0) {
                  try {
                    renderTurnTelemetry(bubble, JSON.parse(line.slice(7).trim()));
                  } catch (err) {
                    /* malformed telemetry never breaks the transcript */
                  }
                  return;
                }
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
            // Land any throttled text first so the stop note is never wiped by
            // a render that was still queued.
            flushContentRender();
            if (current && current.bubble === bubble) {
              current.stopped = true;
              current.content.classList.remove("typing-cursor");
              var stopped = document.createElement("span");
              stopped.className = "ui-chat-stopped";
              stopped.setAttribute("data-chat-role", "stopped");
              stopped.textContent = "Stopped.";
              content.appendChild(stopped);
              scrollToBottom();
            }
            hideLoading();
            setProgress(null);
            return;
          }
          // Network failure before any SSE byte arrived: retry automatically
          // twice with a short backoff.  The question may safely be re-asked
          // because no partial answer or stream cursor was rendered yet.
          if (
            !receivedSse &&
            current &&
            current.bubble === bubble &&
            current.retryCount < 2 &&
            !(state.controller && state.controller.signal && state.controller.signal.aborted)
          ) {
            current.retryCount += 1;
            state.retryQuestion = trimmed;
            state.retryCount = current.retryCount;
            hideLoading();
            clearStallWatchdog();
            setProgress(null);
            setStreaming(false);
            state.controller = null;
            removeBubble(bubble);
            if (userBubble && userBubble.parentNode) userBubble.remove();
            retrying = true;
            recordVerbose("status", "network error before stream — retrying (" + current.retryCount + "/2)");
            window.setTimeout(function () {
              ask(trimmed, currentTrack);
            }, 350 * current.retryCount);
            return;
          }
          // A failure after content arrived must never destroy the partial
          // answer: keep the bubble, mark it interrupted and offer Retry.
          if (current && current.bubble === bubble) {
            current.failed = true;
            flushContentRender();
            current.content.classList.remove("typing-cursor");
            if (!bubbleHasAnswer(bubble)) {
              showEmptyAnswer(bubble);
            } else {
              appendIncompleteNote(bubble);
            }
            showError(
              (err && err.message) ||
                (typeof err === "string" && err) ||
                "The connection dropped — Retry to ask again.",
              true
            );
          } else {
            removeBubble(bubble);
            showError(
              (err && err.message) ||
                (typeof err === "string" && err) ||
                "Something went wrong",
              true
            );
          }
          hideLoading();
          scrollToBottom();
        })
        .then(function () {
          clearStallWatchdog();
          if (retrying) return;
          setStreaming(false);
          state.controller = null;
          var shouldRefreshFollowups = false;
          if (current && current.bubble === bubble) {
            var turn = current;
            // A stream can close without a done frame (proxy timeout, dropped
            // connection): flush what exists and say so instead of leaving a
            // cursor or a blank bubble behind.
            flushContentRender();
            turn.content.classList.remove("typing-cursor");
            if (!turn.doneSeen && !turn.failed && !turn.stopped) {
              if (!bubbleHasAnswer(bubble)) {
                showEmptyAnswer(bubble);
              } else {
                appendIncompleteNote(bubble);
              }
            }
            shouldRefreshFollowups =
              !turn.failed &&
              !turn.stopped &&
              (turn.doneSeen || turn.needsFollowups || bubbleHasAnswer(bubble));
            recordTurnTiming(turn);
            current = null;
          } else {
            cancelContentRender();
          }
          if (shouldRefreshFollowups && state.lastQuery === trimmed) {
            // Fast grounded chips first, then non-blocking LLM+Hindsight upgrade.
            loadFollowups(true, false).then(function () {
              if (state.streaming || state.lastQuery !== trimmed) return null;
              return loadFollowups(true, true);
            });
            if (messagesEl.querySelector(".chat-welcome")) {
              loadSuggestions(false, false);
            }
          }
          if (sendBtn) sendBtn.disabled = !(input && input.value.trim());
          updateInputHeight();
        });
    }

    // ── The thread (F-1) ─────────────────────────────────────────────────

    /** Render stored turns.  ``messages`` is what ``/api/chat/thread`` returns. */
    function renderStored(messages) {
      var list = messages || [];
      // An empty (freshly cleared) thread must keep the welcome and its
      // starters — otherwise the page would resume into a blank column.
      if (!list.length) {
        restoreWelcome();
        loadSuggestions(false, true);
        return;
      }
      clearWelcome();
      messagesEl
        .querySelectorAll('[data-chat-msg-role], [data-chat-role="loading"]')
        .forEach(function (el) {
          el.remove();
        });
      var question = "";
      list.forEach(function (message) {
        var roleName = message.role === "user" ? "user" : "assistant";
        if (roleName === "user") question = message.content || "";
        var bubble = createBubble(roleName, message.content || "", question);
        bubble.setAttribute("data-chat-stored", "true");
        messagesEl.appendChild(bubble);
      });
      scrollToBottom();
      // v4 · a resumed thread gets follow-ups too, not just new entries;
      // grounded chips first, then the llm=1 upgrade from the latest turn.
      loadFollowups(true, false).then(function () {
        return loadFollowups(true, true);
      });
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
          restoreDraft();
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
      // Clearing is the ONE action that abandons the current conversation.
      // Stop any in-flight turn first so its tokens cannot land in the fresh
      // thread, and reset the progress strip before the transcript empties.
      if (state.controller) {
        try {
          state.controller.abort();
        } catch (_) {
          /* already finished */
        }
      }
      setProgress(null);
      clearStallWatchdog();
      return fetch(urls.newThread, { method: "POST" })
        .then(function (response) {
          return response.ok ? response.json() : null;
        })
        .then(function (thread) {
          if (!thread) return null;
          state.threadId = thread.thread_id;
          state.ownerThreadId = thread.owner_thread_id || state.ownerThreadId;
          state.threadLoaded = true;
          root.setAttribute("data-chat-thread-id", state.threadId);
          clearWelcome();
          messagesEl
            .querySelectorAll(
              '[data-chat-msg-role], [data-chat-role="loading"], .chat-jump-latest'
            )
            .forEach(function (el) {
              el.remove();
            });
          hideError();
          hideFollowups();
          resetShownSuggestions();
          if (welcomeNode) {
            var staleInsight = welcomeNode.querySelector('[data-chat-role="suggestions-insight"]');
            if (staleInsight) {
              staleInsight.textContent = "";
              staleInsight.hidden = true;
            }
            var staleInsights = welcomeNode.querySelector('[data-chat-role="suggestion-insights"]');
            if (staleInsights) {
              staleInsights.innerHTML = "";
              staleInsights.hidden = true;
            }
          }
          setView("chat");
          restoreWelcome();
          loadSuggestions(false, true);
          if (threadList) threadList.hidden = true;
          if (input) {
            input.value = "";
            input.style.height = "";
            input.dispatchEvent(new Event("input", { bubbles: true }));
            input.focus();
          }
          return thread;
        })
        .catch(function () {
          return null;
        });
    }

    // ── v0.2 · generation controls, slash menu, prompt refresh ──────────
    loadGenerationControls();
    ["temperature", "effort", "max-tokens", "persona"].forEach(
      function (name) {
        var el = controlInput(name);
        if (!el) return;
        el.addEventListener("input", function () {
          paintControlLabels();
          saveGenerationControls();
        });
        el.addEventListener("change", function () {
          paintControlLabels();
          saveGenerationControls();
        });
      }
    );
    if (controlsToggle && controlsPopover) {
      controlsToggle.addEventListener("click", function (event) {
        event.stopPropagation();
        var open = controlsPopover.hidden;
        controlsPopover.hidden = !open;
        controlsToggle.setAttribute("aria-expanded", open ? "true" : "false");
      });
      document.addEventListener("click", function (event) {
        if (controlsPopover.hidden) return;
        if (
          controlsPopover.contains(event.target) ||
          controlsToggle.contains(event.target)
        )
          return;
        controlsPopover.hidden = true;
        controlsToggle.setAttribute("aria-expanded", "false");
      });
    }
    if (controlsReset) {
      controlsReset.addEventListener("click", function () {
        applyGenerationControls(CONTROL_DEFAULTS);
        saveGenerationControls();
      });
    }
    if (suggestionsRefresh) {
      suggestionsRefresh.addEventListener("click", function () {
        if (!suggestionsEl) return;
        state.suggestionNonce = (state.suggestionNonce || 0) + 1;
        if (messagesEl.querySelector(".chat-welcome")) {
          suggestionsRefresh.disabled = true;
          var chipSignature = function () {
            return Array.prototype.map
              .call(suggestionsEl.querySelectorAll(".suggestion-chip"), function (el) {
                return (el.textContent || "").trim();
              })
              .join("|");
          };
          var before = chipSignature();
          var inFlight =
            state.suggestionsPromise && typeof state.suggestionsPromise.then === "function"
              ? state.suggestionsPromise.catch(function () { return null; })
              : Promise.resolve(null);
          inFlight
            .then(function () {
              return loadSuggestions(false, false, true);
            })
            .then(function () {
              if (chipSignature() === before) return loadSuggestions(true, false, true);
              return loadSuggestions(true, false, false);
            })
            .then(function () {
              suggestionsRefresh.disabled = false;
            });
        } else {
          loadFollowups(true, false, true).then(function () {
            return loadFollowups(true, true, true);
          });
        }
      });
    }
    if (followupsRefresh) {
      followupsRefresh.addEventListener("click", function () {
        state.suggestionNonce = (state.suggestionNonce || 0) + 1;
        loadFollowups(true, false, true).then(function () {
          return loadFollowups(true, true, true);
        });
      });
    }

    // ── Auto-rotating suggestions ───────────────────────────────────────
    // Rotate the starter / follow-up chips while the surface is idle and
    // visible, so successive sets tour different features and data signals.
    // Server-side rotation guarantees each call differs from the last.
    function suggestionRotationIdle() {
      if (
        document.hidden ||
        state.streaming ||
        state.suggestionsLoading ||
        state.followupLoading
      ) {
        return false;
      }
      var active = document.activeElement;
      if (
        active &&
        root.contains(active) &&
        (active.tagName === "TEXTAREA" ||
          active.tagName === "INPUT" ||
          active.tagName === "SELECT" ||
          active.isContentEditable)
      ) {
        return false;
      }
      if (
        root.querySelector &&
        root.querySelector(".chat-suggestions:hover, .chat-followups:hover")
      ) {
        return false;
      }
      return true;
    }

    function rotateSuggestionsOnce() {
      if (!suggestionRotationIdle()) return;
      if (!root.offsetParent && !root.getClientRects().length) return;
      if (messagesEl.querySelector(".chat-welcome")) {
        loadSuggestions(false);
      } else if (followupsEl && !followupsEl.hidden) {
        loadFollowups(true, false);
      } else if (followupsEl && messagesEl.querySelector(".chat-msg")) {
        loadFollowups(true, false);
      }
    }

    var suggestionRotationTimer = window.setInterval(rotateSuggestionsOnce, 20000);
    document.addEventListener("visibilitychange", function () {
      if (!document.hidden) rotateSuggestionsOnce();
    });
    if (slashMenu) {
      slashMenu.addEventListener("click", function (event) {
        var btn = event.target.closest(".chat-slash-item");
        if (!btn) return;
        runSlashCommand(btn.getAttribute("data-slash"));
      });
    }

    // ── Fullscreen focus + verbose diagnostics ──────────────────────────
    verboseLogEl = root.querySelector('[data-chat-role="debug-log"]');
    verboseSummaryEl = root.querySelector('[data-chat-role="debug-summary"]');
    var focusToggle = root.querySelector('[data-chat-role="focus-toggle"]');
    var verboseToggle = root.querySelector('[data-chat-role="verbose-toggle"]');
    var debugClear = root.querySelector('[data-chat-role="debug-clear"]');
    if (focusToggle) {
      focusToggle.addEventListener("click", function () {
        setFocus(!root.classList.contains("is-focus"));
      });
    }
    if (verboseToggle) {
      verboseToggle.addEventListener("click", function () {
        setVerbose(!verboseEnabled);
      });
    }
    if (debugClear) {
      debugClear.addEventListener("click", function () {
        verboseEntries = [];
        renderVerbose();
      });
    }
    document.addEventListener("keydown", function (event) {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      if (!root.classList.contains("is-focus")) return;
      // A visible modal owns Escape first; only an unhandled Escape leaves
      // fullscreen.  Visibility is checked, not just the hidden attribute:
      // the closed model-sheet <details> also holds a role="dialog".
      var dialogOpen = Array.prototype.some.call(
        document.querySelectorAll('[role="dialog"]'),
        function (el) {
          if (el.hidden || el.closest("details:not([open])")) return false;
          var rect = el.getBoundingClientRect();
          return rect.width > 0 && rect.height > 0;
        }
      );
      if (dialogOpen) return;
      setFocus(false);
    });
    try {
      if (window.localStorage.getItem("chatVerbose") === "1") setVerbose(true);
      if (window.localStorage.getItem("chatFocus") === "1") setFocus(true);
    } catch (_) {
      /* storage can be denied; the defaults stay */
    }

    // v5 · chatbox settings panel, memory settings pane and "Show all" variants.
    if (settingsToggle) {
      settingsToggle.addEventListener("click", function () {
        if (settingsPanel && settingsPanel.hidden) openSettingsPanel();
        else closeSettingsPanel();
      });
    }
    if (settingsClose) settingsClose.addEventListener("click", closeSettingsPanel);
    if (settingsSave) {
      settingsSave.addEventListener("click", function () {
        var prefs = readPreferencesFromUI();
        state.preferencesDirty = false;
        try {
          localStorage.setItem("spotify_chat_prefs", JSON.stringify(prefs));
        } catch (_) {}
        persistPreferences(prefs);
      });
    }
    if (settingsReset) {
      settingsReset.addEventListener("click", function () {
        resetPreferencesToDefaults();
      });
    }
    Array.prototype.forEach.call(
      root.querySelectorAll('[data-chat-role="settings-panel"] [data-setting]'),
      function (el) {
        el.addEventListener("change", function () {
          state.preferencesDirty = true;
          setSettingsStatus("Unsaved changes");
          if (el.getAttribute("data-setting") === "verbose") {
            setVerbose(el.type === "checkbox" ? el.checked : el.value === "true");
          }
        });
      }
    );
    // Memory/Hindsight settings pane (the second set of controls lives in the
    // Memory tab; its Save button mirrors the panel's PUT).
    function readMemorySettingsFromUI() {
      var prefs = Object.assign({}, PREF_DEFAULTS, state.preferences || {});
      Array.prototype.forEach.call(
        root.querySelectorAll("[data-memory-setting]"),
        function (el) {
          var key = el.getAttribute("data-memory-setting");
          if (!key) return;
          if (el.type === "checkbox") prefs[key] = Boolean(el.checked);
          else if (el.type === "range" || el.type === "number")
            prefs[key] = Number(el.value);
          else prefs[key] = el.value;
        }
      );
      return prefs;
    }
    var memorySettingsSave = role(root, "memory-settings-save");
    var memorySettingsStatus = role(root, "memory-settings-status");
    var memorySettingsRefresh = role(root, "memory-settings-refresh");
    if (memorySettingsRefresh) {
      memorySettingsRefresh.addEventListener("click", function () {
        state.preferencesLoaded = false;
        loadPreferences();
      });
    }
    if (memorySettingsSave) {
      memorySettingsSave.addEventListener("click", function () {
        var prefs = readMemorySettingsFromUI();
        if (memorySettingsStatus) memorySettingsStatus.textContent = "Saving…";
        persistPreferences(prefs).then(function () {
          if (memorySettingsStatus)
            memorySettingsStatus.textContent =
              (settingsStatus && settingsStatus.textContent) || "Saved";
        });
      });
    }
    Array.prototype.forEach.call(showAllButtons, function (button) {
      button.addEventListener("click", function (event) {
        event.preventDefault();
        event.stopPropagation();
        openSuggestionsModal();
      });
    });
    if (suggestionsModalClose) {
      suggestionsModalClose.addEventListener("click", closeSuggestionsModal);
    }
    if (suggestionsModal) {
      suggestionsModal.addEventListener("click", function (event) {
        if (event.target === suggestionsModal) {
          closeSuggestionsModal();
          return;
        }
        var chip = event.target.closest
          ? event.target.closest(".chat-variant-chip")
          : null;
        if (!chip) return;
        event.preventDefault();
        var query = chip.getAttribute("data-query") || "";
        closeSuggestionsModal();
        if (query) {
          if (input) {
            input.value = query;
            input.dispatchEvent(new Event("input", { bubbles: true }));
          }
          ask(query);
        }
      });
    }
    document.addEventListener("keydown", function (event) {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      if (suggestionsModal && !suggestionsModal.hidden) {
        event.preventDefault();
        closeSuggestionsModal();
        return;
      }
      if (settingsPanel && !settingsPanel.hidden) {
        event.preventDefault();
        closeSettingsPanel();
      }
    });
    loadPreferences();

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
      paintConfigBar();
    });

    function updateInputHeight() {
      if (!input) return;
      input.style.height = "auto";
      // L2 · grow to ~6 rows, then scroll.  Measured from the computed line
      // height so a theme that changes the type scale does not clip the field.
      var lineHeight = parseFloat(window.getComputedStyle(input).lineHeight) || 24;
      var max = Math.round(lineHeight * 12);
      input.style.height = Math.min(input.scrollHeight, max) + "px";
    }

    function draftStorageKey() {
      return "spotrecap.chat.draft." + (state.threadId || "default");
    }

    function saveDraft() {
      if (!input) return;
      try {
        if (input.value && input.value.trim()) {
          window.localStorage.setItem(draftStorageKey(), input.value);
        } else {
          window.localStorage.removeItem(draftStorageKey());
        }
      } catch (_) {
        /* private mode / storage disabled: drafts are best-effort */
      }
    }

    function restoreDraft() {
      if (!input) return;
      try {
        var saved = window.localStorage.getItem(draftStorageKey());
        if (saved && !input.value) {
          input.value = saved;
          input.dispatchEvent(new Event("input", { bubbles: true }));
        }
      } catch (_) {
        /* ignore storage read error */
      }
    }

    if (input) {
      input.addEventListener("input", function () {
        var hasText = !!input.value.trim();
        if (document.body) {
          if (hasText) document.body.setAttribute("data-composer-typing", "true");
          else document.body.removeAttribute("data-composer-typing");
        }
        if (sendBtn) sendBtn.disabled = state.streaming || !hasText;
        updateInputHeight();
        // L2 · the command chips light up when the typed text names a tool.
        paintCommandChips(input.value);
        filterSlashMenu();
        saveDraft();
      });
      input.addEventListener("keydown", function (event) {
        // Enter sends; Shift+Enter is a newline; Ctrl/Cmd+Enter also sends, for
        // the people whose muscle memory is the other way round.
        if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
          event.preventDefault();
          if (form) form.dispatchEvent(new Event("submit", { cancelable: true }));
          return;
        }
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

    // ── L2 · the + menu, the command chips, the model pill ───────────────
    if (plusToggle) {
      plusToggle.addEventListener("click", function (event) {
        event.stopPropagation();
        setPlusMenu(plusMenu ? plusMenu.hidden : false);
      });
    }
    if (plusMenu) {
      plusMenu.addEventListener("click", function (event) {
        var item = event.target.closest("[data-chat-menu]");
        if (!item) return;
        setPlusMenu(false);
        runMenuAction(item.getAttribute("data-chat-menu"));
      });
      // A menu is a transient thing: a click elsewhere, or Escape, puts it away.
      document.addEventListener("click", function (event) {
        if (plusMenu.hidden) return;
        if (event.target.closest("[data-chat-role='plus']")) return;
        setPlusMenu(false);
      });
      document.addEventListener("keydown", function (event) {
        if (event.key === "Escape" && !plusMenu.hidden) setPlusMenu(false);
      });
    }

    Array.prototype.forEach.call(commandChips, function (chip) {
      chip.addEventListener("click", function () {
        var command = chip.getAttribute("data-command");
        var query = chip.getAttribute("data-query") || "";
        // A transport command with a player on the page is a command, not a
        // conversation: no LLM round trip, no token spent.
        if (command === "play" || command === "pause") {
          if (runPlayerAction(command, null)) return;
        }
        if (input) {
          input.value = query;
          input.dispatchEvent(new Event("input", { bubbles: true }));
          input.focus();
        }
        if (query) ask(query);
      });
    });

    if (modelPill) {
      modelPill.addEventListener("click", function () {
        openModelPanel();
      });
    }
    var headerModelPillBtn = role(root, "header-model-pill");
    if (headerModelPillBtn) {
      headerModelPillBtn.addEventListener("click", function () {
        openModelPanel();
      });
    }

    if (newThreadBtn) {
      newThreadBtn.addEventListener("click", function () {
        startNewThread();
      });
    }

    if (clearThreadBtn) {
      clearThreadBtn.addEventListener("click", function () {
        startNewThread().then(function (thread) {
          if (thread) toast("Conversation cleared — fresh thread ready", "success");
        });
      });
    }

    if (threadList) {
      threadList.addEventListener("change", function () {
        var threadId = threadList.value;
        if (!threadId || threadId === state.threadId) return;
        state.threadId = threadId;
        root.setAttribute("data-chat-thread-id", threadId);
        hideError();
        resetShownSuggestions();
        hideFollowups();
        loadThread(threadId).then(function () {
          restoreDraft();
        });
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

    // Suggestion chips, insights, and the SQL toggle/copy inside any surface.
    root.addEventListener("click", function (event) {
      var insightItem = event.target.closest(".chat-insight-item[data-query]");
      if (insightItem) {
        var insightQuery = insightItem.getAttribute("data-query");
        if (insightQuery) {
          if (input) {
            input.value = insightQuery;
            input.dispatchEvent(new Event("input", { bubbles: true }));
          }
          ask(insightQuery);
        }
        return;
      }
      // L2 · an action chip is a real command, not a question: it goes to the
      // player directly when one is on the page, and falls back to asking the
      // chat when there is none (so the button is never a dead end).
      var actionChip = event.target.closest(".chat-action-chip");
      if (actionChip) {
        var action = actionChip.getAttribute("data-action");
        var actionUri = actionChip.getAttribute("data-uri") || null;
        var actionQuery = actionChip.getAttribute("data-query") || "";
        if (action && runPlayerAction(action, actionUri)) return;
        if (actionQuery) {
          if (input) {
            input.value = actionQuery;
            input.dispatchEvent(new Event("input", { bubbles: true }));
            input.focus();
          }
          ask(actionQuery);
        }
        return;
      }
      var dismissBtn = event.target.closest("[data-suggestion-dismiss]");
      if (dismissBtn) {
        event.preventDefault();
        event.stopPropagation();
        var hostChip = dismissBtn.closest(".suggestion-chip");
        var dismissedQuery = hostChip ? hostChip.getAttribute("data-query") : "";
        sendSuggestionFeedback("dismiss", { query: dismissedQuery }, dismissedQuery);
        if (hostChip) hostChip.remove();
        return;
      }
      var chip = event.target.closest(".suggestion-chip");
      if (chip) {
        var query = chip.getAttribute("data-query");
        sendSuggestionFeedback("click", {
          label: (chip.querySelector(".suggestion-label") || chip).textContent,
          query: query,
          kind: chip.getAttribute("data-kind"),
        }, query);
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

    // ── M1 · Android virtual keyboard & visualViewport resilience ────────
    var lastPageKbInset = -1;
    var pageKbRaf = 0;
    function syncPageKeyboard() {
      pageKbRaf = 0;
      if (root.getAttribute("data-chat-surface") !== "page") return;
      var vv = window.visualViewport;
      if (!vv) return;
      var inset = Math.max(0, Math.round(window.innerHeight - vv.height - vv.offsetTop));
      if (inset === lastPageKbInset) return;
      lastPageKbInset = inset;
      var open = inset > 80;
      root.style.setProperty("--chat-keyboard-inset-num", String(inset));
      root.setAttribute("data-chat-keyboard", open ? "open" : "closed");
      if (document.body && document.body.classList) {
        document.body.classList.toggle("is-keyboard-open", open);
      }
      if (open) scrollToBottom();
    }

    function schedulePageKeyboard() {
      if (pageKbRaf) return;
      pageKbRaf = window.requestAnimationFrame(syncPageKeyboard);
    }

    if (root.getAttribute("data-chat-surface") === "page" && window.visualViewport) {
      window.visualViewport.addEventListener("resize", schedulePageKeyboard, { passive: true });
      window.visualViewport.addEventListener("scroll", schedulePageKeyboard, { passive: true });
    }

    // ── Roadmap v7 P4.1 · Slide-over Thread Switcher & Continuity ────────
    var threadsToggleBtn = role(root, "threads-toggle");
    var threadsDrawer = role(root, "threads-drawer");
    var threadsDrawerList = role(root, "threads-drawer-list");
    var threadsCloseBtn = role(root, "threads-close");
    var drawerNewThreadBtn = role(root, "drawer-new-thread");

    function persistActiveThread(tid) {
      if (!tid) return;
      try {
        window.localStorage.setItem("spotrecap_active_thread_id", String(tid));
      } catch (_) {
        /* ignore storage errors */
      }
    }

    function renderThreadsDrawer() {
      if (!threadsDrawerList || !urls.threads) return;
      fetch(urls.threads, {
        credentials: "same-origin",
        headers: { Accept: "application/json" },
      })
        .then(function (r) {
          return r.ok ? r.json() : null;
        })
        .then(function (body) {
          var list = (body && (body.threads || body.items)) || [];
          threadsDrawerList.innerHTML = "";
          if (!list.length) {
            var empty = document.createElement("li");
            empty.className = "settings-hint";
            empty.textContent = "No saved threads yet.";
            threadsDrawerList.appendChild(empty);
            return;
          }
          list.forEach(function (t) {
            var tid = t.session_id || t.id || "";
            if (!tid) return;
            var li = document.createElement("li");
            var btn = document.createElement("button");
            btn.type = "button";
            btn.className =
              "chat-threads-item-btn" + (tid === state.threadId ? " is-active" : "");
            btn.textContent = t.title || t.preview || ("Thread " + tid.slice(0, 8));
            btn.addEventListener("click", function () {
              state.threadId = tid;
              root.setAttribute("data-chat-thread-id", tid);
              persistActiveThread(tid);
              if (threadsDrawer) threadsDrawer.hidden = true;
              if (threadsToggleBtn) threadsToggleBtn.setAttribute("aria-expanded", "false");
              hideError();
              resetShownSuggestions();
              hideFollowups();
              loadThread(tid).then(function () {
                restoreDraft();
                if (messagesEl.querySelector(".chat-msg")) {
                  loadFollowups(true, false, false);
                }
              });
            });
            li.appendChild(btn);
            threadsDrawerList.appendChild(li);
          });
        })
        .catch(function () {});
    }

    if (threadsToggleBtn && threadsDrawer) {
      threadsToggleBtn.dataset.v7DrawerHandled = "1";
      threadsToggleBtn.addEventListener("click", function () {
        var opening = threadsDrawer.hidden;
        threadsDrawer.hidden = !opening;
        threadsToggleBtn.setAttribute("aria-expanded", opening ? "true" : "false");
        if (opening) renderThreadsDrawer();
      });
    }
    if (threadsCloseBtn && threadsDrawer) {
      threadsCloseBtn.addEventListener("click", function () {
        threadsDrawer.hidden = true;
        if (threadsToggleBtn) threadsToggleBtn.setAttribute("aria-expanded", "false");
      });
    }
    if (drawerNewThreadBtn) {
      drawerNewThreadBtn.addEventListener("click", function () {
        if (threadsDrawer) threadsDrawer.hidden = true;
        if (threadsToggleBtn) threadsToggleBtn.setAttribute("aria-expanded", "false");
        startNewThread().then(function (thread) {
          if (thread && thread.session_id) persistActiveThread(thread.session_id);
        });
      });
    }

    // ── Roadmap v7 P4.2 · Dismissible Proactive Taste Pulse Card ─────────
    var tastePulseEl = role(root, "taste-pulse");
    var tastePulseText = role(root, "taste-pulse-text");
    var tastePulseDismiss = role(root, "taste-pulse-dismiss");
    var tastePulseExplore = role(root, "taste-pulse-explore");
    var tastePulsePlaylist = role(root, "taste-pulse-playlist");

    if (tastePulseDismiss && tastePulseEl) {
      tastePulseDismiss.addEventListener("click", function () {
        tastePulseEl.hidden = true;
        try {
          window.sessionStorage.setItem("spotrecap_taste_pulse_dismissed", "1");
        } catch (_) {
          /* ignore */
        }
      });
    }
    if (tastePulseExplore) {
      tastePulseExplore.addEventListener("click", function () {
        ask("Summarize what you've learned about my recent taste and what's shifting");
      });
    }
    if (tastePulsePlaylist) {
      tastePulsePlaylist.addEventListener("click", function () {
        ask("Build a preview-first playlist based on my recent taste pulse");
      });
    }

    function loadTastePulse() {
      if (!tastePulseEl || !tastePulseText) return;
      try {
        if (window.sessionStorage.getItem("spotrecap_taste_pulse_dismissed") === "1") {
          return;
        }
      } catch (_) {
        /* ignore */
      }
      fetch("/api/learning/summary?limit=2", {
        credentials: "same-origin",
        headers: { Accept: "application/json" },
      })
        .then(function (r) {
          return r.ok ? r.json() : null;
        })
        .then(function (data) {
          if (!data || !data.narrative) return;
          var latest =
            Array.isArray(data.items) && data.items[0] && data.items[0].text
              ? " Latest: " + data.items[0].text
              : "";
          tastePulseText.textContent = data.narrative + latest;
          tastePulseEl.hidden = false;
        })
        .catch(function () {});
    }

    // ── M3 · Android PWA Web Share Target & query pre-seeding ────────────
    function seedFromShareParams() {
      if (root.getAttribute("data-chat-surface") !== "page") return null;
      if (!input) return null;
      var search = (window.location && window.location.search) || "";
      if (!search || typeof URLSearchParams !== "function") return null;
      var params = new URLSearchParams(search);
      var q = (params.get("q") || "").trim();
      var rawUrl = (params.get("url") || "").trim();
      var rawText = (params.get("text") || "").trim();
      var rawTitle = (params.get("title") || "").trim();
      if (!q && !rawUrl && !rawText && !rawTitle) return null;

      var combined = [rawUrl, rawText].filter(Boolean).join(" ");
      var spotifyMatch = combined.match(
        /(https?:\/\/open\.spotify\.com\/[^\s]+|spotify:[a-z]+:[A-Za-z0-9]+)/i
      );
      var prompt = "";
      if (q) {
        prompt = q;
      } else if (spotifyMatch) {
        var ref = spotifyMatch[1];
        prompt = rawTitle
          ? "Play or tell me about " + rawTitle + " (" + ref + ")"
          : "Play or tell me about " + ref;
      } else {
        prompt = [rawTitle, rawText, rawUrl].filter(Boolean).join(" — ");
      }
      if (!prompt) return null;

      state.seededQuery = prompt;
      input.value = prompt;
      root.setAttribute("data-chat-shared", "true");
      input.dispatchEvent(new Event("input", { bubbles: true }));
      try {
        if (window.history && typeof window.history.replaceState === "function") {
          ["q", "url", "text", "title"].forEach(function (k) {
            params.delete(k);
          });
          var rest = params.toString();
          var cleanUrl =
            window.location.pathname +
            (rest ? "?" + rest : "") +
            (window.location.hash || "");
          window.history.replaceState(null, "", cleanUrl);
        }
      } catch (_) {
        /* history replace is best-effort */
      }
      return prompt;
    }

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
        if (railbar && !state.railHealthLoaded) {
          state.railHealthLoaded = true;
          scheduleRailHealthProbe();
        }
        // L2 · every activation refreshes the starters while the welcome is
        // still showing — the endpoint rotates, so two opens differ.  The
        // deterministic pass renders immediately, then an LLM pass upgrades it.
        loadSuggestions(false, true);
        loadTastePulse();
        var seeded = seedFromShareParams();
        if (!seeded) restoreDraft();
        paintModelPill();
        syncPageKeyboard();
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
      setTrackContext: function (track) {
        state.trackPayload = track;
      },
      /** LLM-1 · the runtime model this surface asks with, or null. */
      model: function () {
        return runtimeModel;
      },
      /** LLM-1 · switch between the transcript and the memory browser. */
      setView: setView,
      view: function () {
        return state.view;
      },
      /** LLM-1 · make a rail the one every turn uses. */
      selectRail: selectRail,
      railHealth: function () {
        return state.railHealth;
      },
      /** F-6b · reload the memory list the view is showing. */
      loadMemories: loadMemories,
      deleteMemory: deleteMemory,
      clearContext: clearContext,
      resume: resume,
      renderStored: renderStored,
      loadThread: loadThread,
      loadThreads: loadThreads,
      startNewThread: startNewThread,
      showError: showError,
      hideError: hideError,
      // L2 · the composer's new surface, exposed so a test (or the console) can
      // drive it without reaching into the closure.
      loadSuggestions: loadSuggestions,
      renderSuggestions: renderSuggestions,
      showToolFailure: showToolFailure,
      syncKeyboard: syncPageKeyboard,
      seedFromShareParams: seedFromShareParams,
      toast: toast,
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
