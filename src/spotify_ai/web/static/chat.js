/**
 * Spotify AI Analytics — Chat Interface
 *
 * Handles SSE streaming via fetch(), message rendering, SQL expand/collapse,
 * auto-resize textarea, and keyboard shortcuts.
 */

(function () {
  "use strict";

  // ── DOM refs ───────────────────────────────────────────────────────────

  const form = document.getElementById("chat-form");
  const input = document.getElementById("chat-input");
  const sendBtn = document.getElementById("chat-send-btn");
  const messagesEl = document.getElementById("chat-messages");
  const errorEl = document.getElementById("chat-error");
  const errorText = document.getElementById("chat-error-text");
  const errorRetry = document.getElementById("chat-error-retry");
  const errorDismiss = document.getElementById("chat-error-dismiss");

  // ── State ──────────────────────────────────────────────────────────────

  let isStreaming = false;
  let abortController = null;
  let lastQuery = "";
  let currentAssistantMsgEl = null;

  // ── Utility ────────────────────────────────────────────────────────────

  /** Escape HTML entities to prevent XSS. */
  function esc(str) {
    const div = document.createElement("div");
    div.appendChild(document.createTextNode(str));
    return div.innerHTML;
  }

  /** Return current ISO timestamp. */
  function now() {
    return new Date().toISOString();
  }

  // ── Message Rendering ──────────────────────────────────────────────────

  /**
   * Create a message bubble element.
   * @param {"user"|"assistant"} role
   * @param {string} text — optional initial text content
   * @returns {HTMLDivElement}
   */
  function createMessageBubble(role, text) {
    const div = document.createElement("div");
    div.className = "chat-msg " + role;

    const roleLabel = document.createElement("div");
    roleLabel.className = "chat-msg-role";
    roleLabel.textContent = role === "user" ? "You" : "Spotify AI";
    div.appendChild(roleLabel);

    const content = document.createElement("div");
    content.className = "chat-msg-content";
    if (text) {
      content.innerHTML = markdownToHtml(text);
    }
    div.appendChild(content);

    return div;
  }

  /** Minimal markdown-to-HTML for chat output. */
  function markdownToHtml(text) {
    if (!text) return "";

    // Escape HTML first
    let html = esc(text);

    // Code blocks (```...```) — must come before inline code
    // Use a placeholder to avoid double-processing
    const codeBlocks = [];
    html = html.replace(/```(\w*)\s*([\s\S]*?)```/g, function (_, lang, code) {
      const idx = codeBlocks.length;
      codeBlocks.push({
        lang: lang || "",
        code: code.replace(/&amp;quot;/g, "&quot;"), // already escaped, restore &quot;
      });
      return `%%CODEBLOCK_${idx}%%`;
    });

    // Inline code
    html = html.replace(/`([^`]+)`/g, "<code>$1</code>");

    // Bold
    html = html.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");

    // Italic
    html = html.replace(/\*([^*]+)\*/g, "<em>$1</em>");

    // Line breaks — double newline = paragraph, single newline = <br>
    html = html.replace(/\n\n/g, "</p><p>");
    html = html.replace(/\n/g, "<br>");

    // Wrap in paragraphs if not already
    if (!html.startsWith("<")) {
      html = "<p>" + html + "</p>";
    }

    // Restore code blocks with SQL toggle UI
    html = html.replace(/%%CODEBLOCK_(\d+)%%/g, function (_, idx) {
      const block = codeBlocks[parseInt(idx)];
      const lang = block.lang.toLowerCase();
      const isSql = lang === "sql" || lang === "";
      const code = esc(block.code);

      if (isSql) {
        return (
          '<div class="chat-sql-block">' +
          '<button class="chat-sql-toggle collapsed" onclick="toggleSqlBlock(this)">' +
          '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 18 15 12 9 6"/></svg>' +
          " SQL Query" +
          "</button>" +
          '<div class="chat-sql-body collapsed">' +
          "<pre><code>" +
          code +
          "</code></pre>" +
          "</div>" +
          "</div>"
        );
      }

      return (
        "<pre><code class=\"language-" +
        esc(lang) +
        "\">" +
        code +
        "</code></pre>"
      );
    });

    return html;
  }

  // ── SQL Toggle (global function, called from onclick) ──────────────────

  window.toggleSqlBlock = function (btn) {
    const body = btn.nextElementSibling;
    if (!body) return;
    const isCollapsed = body.classList.contains("collapsed");
    body.classList.toggle("collapsed");
    btn.classList.toggle("collapsed");
    // Animate properly
    if (isCollapsed) {
      body.style.maxHeight = body.scrollHeight + "px";
      requestAnimationFrame(function () {
        body.style.maxHeight = "";
      });
    } else {
      body.style.maxHeight = body.scrollHeight + "px";
      requestAnimationFrame(function () {
        body.style.maxHeight = "0";
      });
    }
  };

  // ── Copy-to-clipboard for SQL blocks ──────────────────────────────────

  /** Copy SQL text to clipboard and show a "Copied!" tooltip. */
  window.copySqlBlock = function (btn) {
    var block = btn.closest(".chat-sql-block");
    if (!block) return;
    var code = block.querySelector("code");
    if (!code) return;
    var text = code.textContent;

    navigator.clipboard.writeText(text).then(function () {
      var tooltip = document.createElement("span");
      tooltip.className = "copy-tooltip visible";
      tooltip.textContent = "Copied!";
      block.appendChild(tooltip);

      setTimeout(function () {
        tooltip.classList.remove("visible");
        setTimeout(function () {
          if (tooltip.parentNode) tooltip.remove();
        }, 200);
      }, 1500);
    });
  };

  // ── Loading Indicator ──────────────────────────────────────────────────

  function showLoading() {
    const div = document.createElement("div");
    div.className = "chat-loading";
    div.id = "chat-loading";
    div.innerHTML =
      '<span>Thinking</span><div class="chat-loading-dots"><span></span><span></span><span></span></div>';
    messagesEl.appendChild(div);
    scrollToBottom();
  }

  function hideLoading() {
    const el = document.getElementById("chat-loading");
    if (el) el.remove();
  }

  // ── Scroll ─────────────────────────────────────────────────────────────

  function scrollToBottom() {
    requestAnimationFrame(function () {
      messagesEl.scrollTop = messagesEl.scrollHeight;
    });
  }

  // ── Error Handling ─────────────────────────────────────────────────────

  function showError(msg, showRetry) {
    errorText.textContent = msg;
    errorEl.hidden = false;
    errorRetry.hidden = !showRetry;
    if (showRetry) {
      errorRetry.onclick = function () {
        hideError();
        sendMessage(lastQuery);
      };
    }
    errorDismiss.onclick = hideError;
  }

  function hideError() {
    errorEl.hidden = true;
    errorRetry.hidden = true;
  }

  // ── SSE Streaming via fetch() ──────────────────────────────────────────

  async function sendMessage(question) {
    if (!question || isStreaming) return;

    const trimmed = question.trim();
    if (!trimmed) return;

    hideError();

    // Remember for retry
    lastQuery = trimmed;

    // Abort any in-flight request
    if (abortController) {
      abortController.abort();
    }
    abortController = new AbortController();

    // Clear welcome
    const welcome = messagesEl.querySelector(".chat-welcome");
    if (welcome) welcome.remove();

    // Append user message
    const userBubble = createMessageBubble("user", trimmed);
    messagesEl.appendChild(userBubble);
    scrollToBottom();

    // Clear input
    input.value = "";
    input.style.height = "auto";
    sendBtn.disabled = true;

    // Start assistant message bubble (empty, filled progressively)
    const assistantBubble = createMessageBubble("assistant", "");
    currentAssistantMsgEl = assistantBubble;
    assistantBubble.querySelector(".chat-msg-content").classList.add("typing-cursor");
    messagesEl.appendChild(assistantBubble);
    showLoading();
    scrollToBottom();

    isStreaming = true;

    try {
      const response = await fetch("/api/chat/query", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          question: trimmed,
          show_sql: true,
          session_id: "default",
        }),
        signal: abortController.signal,
      });

      if (!response.ok) {
        let errDetail = "Request failed";
        try {
          const errBody = await response.json();
          errDetail = errBody.detail || errDetail;
        } catch (_) {
          /* ignore parse errors */
        }
        throw new Error(
          "HTTP " + response.status + ": " + errDetail
        );
      }

      if (!response.body) {
        throw new Error("Response body is null");
      }

      hideLoading();

      // Read the SSE stream
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let assistantContent = "";
      let sqlContent = "";
      let lastSqlEvent = false;
      let inSqlBlock = false;
      let done = false;

      while (!done) {
        const { value, done: streamDone } = await reader.read();
        done = streamDone;

        if (value) {
          buffer += decoder.decode(value, { stream: true });

          // Parse SSE events from buffer
          const lines = buffer.split("\n");
          buffer = lines.pop() || ""; // keep incomplete line in buffer

          for (const line of lines) {
            if (line.startsWith("data: ")) {
              const dataStr = line.slice(6).trim();
              try {
                const event = JSON.parse(dataStr);
                handleSSEEvent(event);
              } catch (_) {
                /* skip malformed JSON */
              }
            }
          }
        }
      }

      // Process leftover buffer
      if (buffer.startsWith("data: ")) {
        try {
          const event = JSON.parse(buffer.slice(6).trim());
          handleSSEEvent(event);
        } catch (_) {
          /* skip */
        }
      }
    } catch (err) {
      if (err.name === "AbortError") return;
      hideLoading();
      removeAssistantBubble();
      showError(err.message || "Something went wrong", true);
      scrollToBottom();
    } finally {
      isStreaming = false;
      abortController = null;
      currentAssistantMsgEl = null;
      sendBtn.disabled = !input.value.trim();
      updateInputHeight();
    }

    // ── Inner SSE event handler ──────────────────────────────────────
    function handleSSEEvent(event) {
      const type = event.type;
      const content = event.content || "";

      switch (type) {
        case "intent":
          var tsContainer = getThinkingStepsContainer();
          var stepEl = document.createElement("details");
          stepEl.className = "thinking-step";
          stepEl.open = true;
          stepEl.innerHTML =
            "<summary>Intent: " + esc(content) + "</summary>" +
            '<div class="thinking-step-body">' +
            '<div class="thinking-step-item">' +
            '<span class="thinking-step-label">Classified intent:</span>' +
            '<span class="thinking-step-value"><code>' + esc(content) + "</code></span>" +
            "</div></div>";
          tsContainer.appendChild(stepEl);
          scrollToBottom();
          break;

        case "tool_call":
          var tsContainer2 = getThinkingStepsContainer();
          var tools = [];
          try {
            tools = JSON.parse(content);
          } catch (_) {
            tools = [{ tool: content }];
          }
          tools.forEach(function (tc) {
            var toolName = tc.tool || tc.name || "tool";
            var toolStep = document.createElement("details");
            toolStep.className = "thinking-step";
            toolStep.open = true;
            var toolBody = '<div class="thinking-step-body">';
            if (tc.params) {
              toolBody +=
                '<div class="thinking-step-item"><span class="thinking-step-value"><code>' +
                esc(JSON.stringify(tc.params, null, 2)) +
                "</code></span></div>";
            } else {
              toolBody +=
                '<div class="thinking-step-item"><span class="thinking-step-value"><code>' +
                esc(JSON.stringify(tc)) +
                "</code></span></div>";
            }
            toolBody += "</div>";
            toolStep.innerHTML = "<summary>Tool: " + esc(toolName) + "</summary>" + toolBody;
            tsContainer2.appendChild(toolStep);
          });
          scrollToBottom();
          break;

        case "memory":
          var memData = {};
          try {
            memData = JSON.parse(content);
          } catch (_) {
            memData = { text: content };
          }
          var memContainer = getMemoryIndicatorsContainer();
          var badge = document.createElement("span");
          badge.className = "memory-indicator";
          var label = memData.action || memData.type || "memory";
          badge.innerHTML =
            '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M21 12c0 1.66-4 3-9 3s-9-1.34-9-3"/><path d="M3 5v14c0 1.66 4 3 9 3s9-1.34 9-3V5"/></svg> ' +
            esc(label);
          memContainer.appendChild(badge);
          scrollToBottom();
          break;

        case "sql":
          sqlContent += content;
          lastSqlEvent = true;
          break;

        case "text":
          if (lastSqlEvent && content.trim()) {
            // Insert SQL block into the assistant message
            insertSqlBlock(sqlContent);
            sqlContent = "";
            lastSqlEvent = false;
            inSqlBlock = true;
          }

          assistantContent += content;
          updateAssistantContent(content);
          break;

        case "error":
          if (content) {
            hideLoading();
            removeAssistantBubble();
            showError(content, true);
          }
          break;

        case "done":
          hideLoading();
          // Finalise — remove typing cursor
          const contentEl =
            assistantBubble.querySelector(".chat-msg-content");
          if (contentEl) {
            contentEl.classList.remove("typing-cursor");
          }
          // If SQL was never flushed by a text event, flush it now
          if (sqlContent && !inSqlBlock) {
            insertSqlBlock(sqlContent);
            sqlContent = "";
          }
          // Highlight code blocks with highlight.js
          if (typeof hljs !== "undefined") {
            assistantBubble.querySelectorAll(".chat-sql-block code").forEach(function (el) {
              hljs.highlightElement(el);
            });
          }
          break;
      }
    }

    function updateAssistantContent(chunk) {
      const contentEl =
        assistantBubble.querySelector(".chat-msg-content");
      if (!contentEl) return;

      // Preserve SQL blocks that were inserted via insertSqlBlock
      var sqlBlocks = Array.from(contentEl.querySelectorAll(".chat-sql-block"));
      contentEl.innerHTML = markdownToHtml(assistantContent);
      for (var i = 0; i < sqlBlocks.length; i++) {
        contentEl.appendChild(sqlBlocks[i]);
      }
      scrollToBottom();
    }

    function insertSqlBlock(sql) {
      const contentEl =
        assistantBubble.querySelector(".chat-msg-content");
      if (!contentEl || !sql) return;

      // Remove typing cursor while inserting
      contentEl.classList.remove("typing-cursor");

      const block = document.createElement("div");
      block.className = "chat-sql-block";
      block.innerHTML =
        '<button class="chat-sql-toggle collapsed" onclick="toggleSqlBlock(this)">' +
        '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 18 15 12 9 6"/></svg>' +
        " SQL Query" +
        '</button>' +
        '<button class="copy-btn" onclick="copySqlBlock(this)" title="Copy SQL">' +
        '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>' +
        " Copy" +
        '</button>' +
        '<div class="chat-sql-body collapsed"><pre><code>' +
        esc(sql) +
        "</code></pre></div>";
      contentEl.appendChild(block);

      // Re-add typing cursor
      contentEl.classList.add("typing-cursor");
      scrollToBottom();
    }

    function removeAssistantBubble() {
      if (currentAssistantMsgEl && currentAssistantMsgEl.parentNode) {
        currentAssistantMsgEl.remove();
        currentAssistantMsgEl = null;
      }
      // Also remove any extra assistant bubbles that may have been added
      const latest = messagesEl.querySelector(
        ".chat-msg.assistant:last-child"
      );
      if (latest && latest.querySelector(".chat-msg-content").innerHTML === "") {
        latest.remove();
      }
    }

    // ── Thinking steps container ────────────────────────────────────────

    /** Get or create the .thinking-steps container in the assistant bubble. */
    function getThinkingStepsContainer() {
      var container = assistantBubble.querySelector(".thinking-steps");
      if (!container) {
        container = document.createElement("div");
        container.className = "thinking-steps";
        var contentEl = assistantBubble.querySelector(".chat-msg-content");
        assistantBubble.insertBefore(container, contentEl);
      }
      return container;
    }

    // ── Memory indicators container ─────────────────────────────────────

    /** Get or create the .memory-indicator-multiple container. */
    function getMemoryIndicatorsContainer() {
      var container = assistantBubble.querySelector(".memory-indicator-multiple");
      if (!container) {
        container = document.createElement("div");
        container.className = "memory-indicator-multiple";
        var contentEl = assistantBubble.querySelector(".chat-msg-content");
        var tSteps = assistantBubble.querySelector(".thinking-steps");
        assistantBubble.insertBefore(container, tSteps && tSteps.nextSibling ? tSteps.nextSibling : contentEl);
      }
      return container;
    }
  }

  // ── Input Handling ─────────────────────────────────────────────────────

  function updateInputHeight() {
    input.style.height = "auto";
    input.style.height = Math.min(input.scrollHeight, 160) + "px";
  }

  input.addEventListener("input", function () {
    sendBtn.disabled = !input.value.trim();
    updateInputHeight();
  });

  // Enter to send, Shift+Enter for newline
  input.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      form.dispatchEvent(new Event("submit"));
    }
  });

  // ── Form Submit ────────────────────────────────────────────────────────

  form.addEventListener("submit", function (e) {
    e.preventDefault();
    const text = input.value.trim();
    if (text) {
      sendMessage(text);
    }
  });

  // ── Suggestion Chips ───────────────────────────────────────────────────

  messagesEl.addEventListener("click", function (e) {
    const chip = e.target.closest(".suggestion-chip");
    if (chip) {
      const query = chip.getAttribute("data-query");
      if (query) {
        input.value = query;
        input.dispatchEvent(new Event("input"));
        form.dispatchEvent(new Event("submit"));
      }
    }
  });

  // ── Mobile viewport / on-screen keyboard ───────────────────────────────

  function syncViewport() {
    const vv = window.visualViewport;
    const root = document.documentElement;
    if (!vv) return;
    root.style.setProperty("--app-vh", vv.height + "px");
    root.style.setProperty("--app-vv-top", Math.max(0, vv.offsetTop) + "px");
    const keyboardOpen = vv.height < window.innerHeight * 0.75;
    document.body.classList.toggle("kb-open", keyboardOpen);
    root.style.setProperty(
      "--app-chat-bottom", keyboardOpen ? "0px" : "var(--mobile-nav-h)"
    );
    if (keyboardOpen) messagesEl.scrollTop = messagesEl.scrollHeight;
  }

  if (window.visualViewport) {
    syncViewport();
    window.visualViewport.addEventListener("resize", syncViewport);
    window.visualViewport.addEventListener("scroll", syncViewport);
  }
  window.addEventListener("orientationchange", syncViewport);
  window.addEventListener("resize", syncViewport);

  // ── Initial focus ──────────────────────────────────────────────────────
  // Don't pop the on-screen keyboard on phones; keep desktop autofocus.

  if (window.matchMedia("(min-width: 769px)").matches) {
    input.focus();
  }
})();
