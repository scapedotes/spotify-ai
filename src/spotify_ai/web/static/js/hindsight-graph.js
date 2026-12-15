/* Hindsight Fluid Visual Graph — 60fps Canvas Force-Directed Explorer
 *
 * Reusable across /chat (Memory tab -> Graph) and /memory (Hindsight Insights).
 * Features:
 *   - Smooth spring + charge repulsion + center-gravity physics (rAF)
 *   - Pan & Zoom (wheel + pointer drag + touch-friendly +/-/Reset buttons)
 *   - Cluster filtering by memory_type (All / Preference / Observation / Behavioral / Insight)
 *   - Hover & Tap node inspection with one-click "Ask chat about this node"
 */
(function () {
  "use strict";

  const PALETTE = {
    preference: { fill: "#1db954", ring: "rgba(29, 185, 84, 0.35)", label: "Preference" },
    observation: { fill: "#38bdf8", ring: "rgba(56, 189, 248, 0.35)", label: "Observation" },
    behavioral_pattern: { fill: "#a855f7", ring: "rgba(168, 85, 247, 0.35)", label: "Behavioral" },
    insight: { fill: "#f59e0b", ring: "rgba(245, 158, 11, 0.35)", label: "Insight" },
    default: { fill: "#94a3b8", ring: "rgba(148, 163, 184, 0.35)", label: "Memory" },
  };

  function typeKey(raw) {
    const k = String(raw || "").toLowerCase().trim();
    if (k.includes("pref")) return "preference";
    if (k.includes("obs")) return "observation";
    if (k.includes("behav") || k.includes("pattern")) return "behavioral_pattern";
    if (k.includes("insight") || k.includes("synth")) return "insight";
    return "default";
  }

  function extractKeywords(text) {
    const stop = new Set([
      "the", "and", "for", "with", "that", "this", "from", "your", "have", "saved",
      "liked", "songs", "track", "music", "listen", "listening", "played", "into", "about",
    ]);
    return String(text || "")
      .toLowerCase()
      .replace(/[^a-z0-9\s]/g, " ")
      .split(/\s+/)
      .filter((w) => w.length >= 4 && !stop.has(w))
      .slice(0, 8);
  }

  function buildGraphData(items) {
    const nodes = [];
    const edges = [];
    const limited = (items || []).slice(0, 65);
    const n = limited.length;

    limited.forEach((m, idx) => {
      const angle = (idx / Math.max(1, n)) * Math.PI * 2;
      const radius = 90 + (idx % 4) * 38;
      const tk = typeKey(m.memory_type || m.category);
      const conf = Number(m.confidence != null ? m.confidence : 0.75);
      nodes.push({
        id: String(m.id != null ? m.id : idx),
        rawId: m.id,
        type: tk,
        label: String(m.content || m.text || "").trim(),
        shortLabel: String(m.content || m.text || "").trim().slice(0, 34),
        confidence: isFinite(conf) ? conf : 0.75,
        pinned: !!m.pinned,
        keywords: extractKeywords(m.content || m.text || ""),
        x: Math.cos(angle) * radius,
        y: Math.sin(angle) * radius,
        vx: 0,
        vy: 0,
        r: Math.max(7, Math.min(15, 7 + (isFinite(conf) ? conf * 6 : 4) + (m.pinned ? 2 : 0))),
      });
    });

    // Connect nodes sharing keywords or same cluster (capped for clean visual clarity)
    const edgeSet = new Set();
    for (let i = 0; i < nodes.length; i++) {
      let deg = 0;
      for (let j = i + 1; j < nodes.length && deg < 3; j++) {
        const a = nodes[i];
        const b = nodes[j];
        const sharedKw = a.keywords.some((k) => b.keywords.includes(k));
        const sameCluster = a.type === b.type && (j - i) <= 2;
        if (sharedKw || sameCluster) {
          const key = a.id + ":" + b.id;
          if (!edgeSet.has(key)) {
            edgeSet.add(key);
            edges.push({ source: i, target: j, strong: sharedKw });
            deg++;
          }
        }
      }
    }
    return { nodes, edges };
  }

  function mount(container, options) {
    if (!container) return null;
    const opts = options || {};
    const onAskNode = typeof opts.onAskNode === "function" ? opts.onAskNode : null;

    container.innerHTML = "";
    container.classList.add("hf-graph-root");

    const toolbar = document.createElement("div");
    toolbar.className = "hf-graph-toolbar";
    toolbar.innerHTML =
      '<div class="hf-graph-filters" role="group" aria-label="Filter graph clusters">' +
      '<button type="button" class="hf-pill is-active" data-filter="all">All</button>' +
      '<button type="button" class="hf-pill" data-filter="preference">Preferences</button>' +
      '<button type="button" class="hf-pill" data-filter="observation">Observations</button>' +
      '<button type="button" class="hf-pill" data-filter="behavioral_pattern">Behavioral</button>' +
      '<button type="button" class="hf-pill" data-filter="insight">Insights</button>' +
      "</div>" +
      '<div class="hf-graph-zoom" role="group" aria-label="Graph zoom controls">' +
      '<button type="button" class="hf-zoom-btn" data-zoom="in" aria-label="Zoom in">+</button>' +
      '<button type="button" class="hf-zoom-btn" data-zoom="out" aria-label="Zoom out">&minus;</button>' +
      '<button type="button" class="hf-zoom-btn" data-zoom="reset" aria-label="Reset view">Reset</button>' +
      "</div>";

    const stage = document.createElement("div");
    stage.className = "hf-graph-stage";
    const canvas = document.createElement("canvas");
    canvas.className = "hf-graph-canvas";
    canvas.setAttribute("aria-label", "Interactive Hindsight memory graph");
    canvas.setAttribute("role", "img");
    stage.appendChild(canvas);

    const statusBadge = document.createElement("div");
    statusBadge.className = "hf-graph-status";
    statusBadge.textContent = "Loading memory graph…";
    stage.appendChild(statusBadge);

    const inspector = document.createElement("div");
    inspector.className = "hf-graph-inspector";
    inspector.hidden = true;
    stage.appendChild(inspector);

    container.appendChild(toolbar);
    container.appendChild(stage);

    const ctx = canvas.getContext("2d");
    let width = 640;
    let height = 340;
    let dpr = Math.min(window.devicePixelRatio || 1, 2);

    let data = { nodes: [], edges: [] };
    let activeFilter = "all";
    let camX = 0;
    let camY = 0;
    let zoom = 1;
    let hoveredIdx = -1;
    let selectedIdx = -1;
    let dragMode = null; // "pan" | "node"
    let dragNodeIdx = -1;
    let lastPtr = { x: 0, y: 0 };
    let alpha = 1.0;
    let rafId = 0;
    let destroyed = false;

    function scheduleDraw() {
      if (destroyed || rafId) return;
      rafId = window.requestAnimationFrame(draw);
    }

    function fitToView() {
      const vis = data.nodes.filter(isNodeVisible);
      if (!vis.length) {
        camX = 0;
        camY = 0;
        zoom = 1;
        return;
      }
      let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
      vis.forEach((nd) => {
        if (nd.x - nd.r < minX) minX = nd.x - nd.r;
        if (nd.x + nd.r > maxX) maxX = nd.x + nd.r;
        if (nd.y - nd.r < minY) minY = nd.y - nd.r;
        if (nd.y + nd.r > maxY) maxY = nd.y + nd.r;
      });
      const pad = 28;
      const bw = Math.max(60, maxX - minX);
      const bh = Math.max(60, maxY - minY);
      const zx = (width - pad * 2) / bw;
      const zy = (height - pad * 2) / bh;
      zoom = Math.max(0.32, Math.min(1.6, Math.min(zx, zy)));
      const cx = (minX + maxX) / 2;
      const cy = (minY + maxY) / 2;
      camX = -cx * zoom;
      camY = -cy * zoom;
    }

    function updateStatus() {
      const visNodes = data.nodes.filter(isNodeVisible).length;
      let visEdges = 0;
      for (let e = 0; e < data.edges.length; e++) {
        const a = data.nodes[data.edges[e].source];
        const b = data.nodes[data.edges[e].target];
        if (a && b && isNodeVisible(a) && isNodeVisible(b)) visEdges++;
      }
      statusBadge.textContent = visNodes
        ? visNodes + " nodes · " + visEdges + " links"
        : "No memories in this cluster";
    }

    function resize() {
      const rect = stage.getBoundingClientRect();
      width = Math.max(260, Math.floor(rect.width || 640));
      height = Math.max(260, Math.floor(rect.height || 340));
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = width * dpr;
      canvas.height = height * dpr;
      canvas.style.width = width + "px";
      canvas.style.height = height + "px";
      fitToView();
      scheduleDraw();
    }

    function isNodeVisible(node) {
      return activeFilter === "all" || node.type === activeFilter;
    }

    function screenToWorld(sx, sy) {
      return {
        x: (sx - width / 2 - camX) / zoom,
        y: (sy - height / 2 - camY) / zoom,
      };
    }

    function findNodeAt(sx, sy) {
      const w = screenToWorld(sx, sy);
      let best = -1;
      let bestDist = Infinity;
      for (let i = 0; i < data.nodes.length; i++) {
        const nd = data.nodes[i];
        if (!isNodeVisible(nd)) continue;
        const dx = nd.x - w.x;
        const dy = nd.y - w.y;
        const dist = Math.hypot(dx, dy);
        const hitR = Math.max(nd.r + 8, 16 / zoom);
        if (dist <= hitR && dist < bestDist) {
          best = i;
          bestDist = dist;
        }
      }
      return best;
    }

    function renderInspector() {
      if (selectedIdx < 0 || !data.nodes[selectedIdx]) {
        inspector.hidden = true;
        return;
      }
      const nd = data.nodes[selectedIdx];
      const pal = PALETTE[nd.type] || PALETTE.default;
      const pct = Math.round(nd.confidence * 100);
      inspector.hidden = false;
      inspector.innerHTML =
        '<div class="hf-insp-head">' +
        '<span class="hf-insp-badge" style="border-color:' + pal.fill + ";color:" + pal.fill + '">' +
        pal.label + (nd.pinned ? " · Pinned" : "") + "</span>" +
        '<span class="hf-insp-conf">' + pct + "% conf</span>" +
        '<button type="button" class="hf-insp-close" aria-label="Close inspector">&times;</button>' +
        "</div>" +
        '<p class="hf-insp-text"></p>' +
        '<div class="hf-insp-actions">' +
        '<button type="button" class="ui-btn ui-btn-primary hf-ask-btn">Ask chat about this node</button>' +
        "</div>";
      inspector.querySelector(".hf-insp-text").textContent = nd.label;
      inspector.querySelector(".hf-insp-close").addEventListener("click", () => {
        selectedIdx = -1;
        renderInspector();
      });
      inspector.querySelector(".hf-ask-btn").addEventListener("click", () => {
        const prompt = 'Tell me more about this memory and how it connects to my listening: "' + nd.label.slice(0, 140) + '"';
        if (onAskNode) {
          onAskNode(prompt, nd);
        } else {
          window.location.href = "/chat?q=" + encodeURIComponent(prompt);
        }
      });
    }

    function stepPhysics() {
      if (alpha < 0.008) return;
      const nodes = data.nodes;
      const edges = data.edges;
      const repulsion = 950;
      const springLen = 78;
      const springK = 0.018;
      const gravity = 0.012;

      for (let i = 0; i < nodes.length; i++) {
        const a = nodes[i];
        if (!isNodeVisible(a)) continue;
        // Center gravity
        a.vx -= a.x * gravity * alpha;
        a.vy -= a.y * gravity * alpha;
        for (let j = i + 1; j < nodes.length; j++) {
          const b = nodes[j];
          if (!isNodeVisible(b)) continue;
          let dx = b.x - a.x;
          let dy = b.y - a.y;
          let d2 = dx * dx + dy * dy + 25;
          let force = (repulsion / d2) * alpha;
          let inv = 1 / Math.sqrt(d2);
          let fx = dx * inv * force;
          let fy = dy * inv * force;
          a.vx -= fx;
          a.vy -= fy;
          b.vx += fx;
          b.vy += fy;
        }
      }

      for (let e = 0; e < edges.length; e++) {
        const ed = edges[e];
        const a = nodes[ed.source];
        const b = nodes[ed.target];
        if (!a || !b || !isNodeVisible(a) || !isNodeVisible(b)) continue;
        const dx = b.x - a.x;
        const dy = b.y - a.y;
        const dist = Math.hypot(dx, dy) || 1;
        const k = ed.strong ? springK * 1.4 : springK;
        const f = (dist - springLen) * k * alpha;
        const fx = (dx / dist) * f;
        const fy = (dy / dist) * f;
        a.vx += fx;
        a.vy += fy;
        b.vx -= fx;
        b.vy -= fy;
      }

      for (let i = 0; i < nodes.length; i++) {
        const nd = nodes[i];
        if (i === dragNodeIdx) continue;
        nd.vx *= 0.84;
        nd.vy *= 0.84;
        nd.x += nd.vx;
        nd.y += nd.vy;
      }
      alpha *= 0.985;
    }

    function draw() {
      if (destroyed) return;
      stepPhysics();

      const isLight = document.documentElement.getAttribute("data-theme") === "light";
      ctx.save();
      ctx.scale(dpr, dpr);
      ctx.clearRect(0, 0, width, height);

      ctx.translate(width / 2 + camX, height / 2 + camY);
      ctx.scale(zoom, zoom);

      // Edges
      for (let e = 0; e < data.edges.length; e++) {
        const ed = data.edges[e];
        const a = data.nodes[ed.source];
        const b = data.nodes[ed.target];
        if (!a || !b || !isNodeVisible(a) || !isNodeVisible(b)) continue;
        const hi = ed.source === selectedIdx || ed.target === selectedIdx || ed.source === hoveredIdx || ed.target === hoveredIdx;
        ctx.beginPath();
        ctx.moveTo(a.x, a.y);
        ctx.lineTo(b.x, b.y);
        ctx.strokeStyle = hi
          ? "rgba(29, 185, 84, 0.72)"
          : isLight
            ? "rgba(15, 23, 42, 0.14)"
            : "rgba(255, 255, 255, 0.12)";
        ctx.lineWidth = hi ? 1.8 / zoom : (ed.strong ? 1.2 : 0.8) / zoom;
        ctx.stroke();
      }

      // Nodes
      for (let i = 0; i < data.nodes.length; i++) {
        const nd = data.nodes[i];
        if (!isNodeVisible(nd)) continue;
        const pal = PALETTE[nd.type] || PALETTE.default;
        const isSel = i === selectedIdx;
        const isHov = i === hoveredIdx;

        if (isSel || isHov || nd.pinned) {
          ctx.beginPath();
          ctx.arc(nd.x, nd.y, nd.r + (isSel ? 6 : 4), 0, Math.PI * 2);
          ctx.fillStyle = pal.ring;
          ctx.fill();
        }

        ctx.beginPath();
        ctx.arc(nd.x, nd.y, nd.r, 0, Math.PI * 2);
        ctx.fillStyle = pal.fill;
        ctx.fill();

        if (isSel || isHov || zoom >= 1.25) {
          ctx.font = (11 / Math.max(0.85, zoom * 0.85)).toFixed(1) + "px system-ui, -apple-system, sans-serif";
          ctx.fillStyle = isLight ? "#0f172a" : "#f1f5f9";
          ctx.textAlign = "center";
          ctx.fillText(nd.shortLabel, nd.x, nd.y + nd.r + 13 / Math.max(0.85, zoom * 0.85));
        }
      }

      ctx.restore();
      rafId = 0;
      if (alpha >= 0.008 || dragMode !== null) {
        scheduleDraw();
      }
    }

    // Pointer interactions
    canvas.addEventListener("pointerdown", (ev) => {
      const rect = canvas.getBoundingClientRect();
      const sx = ev.clientX - rect.left;
      const sy = ev.clientY - rect.top;
      lastPtr = { x: sx, y: sy };
      const hit = findNodeAt(sx, sy);
      if (hit >= 0) {
        dragMode = "node";
        dragNodeIdx = hit;
        selectedIdx = hit;
        alpha = Math.max(alpha, 0.35);
        renderInspector();
      } else {
        dragMode = "pan";
        dragNodeIdx = -1;
      }
      canvas.setPointerCapture(ev.pointerId);
      scheduleDraw();
    });

    canvas.addEventListener("pointermove", (ev) => {
      const rect = canvas.getBoundingClientRect();
      const sx = ev.clientX - rect.left;
      const sy = ev.clientY - rect.top;
      if (dragMode === "pan") {
        camX += sx - lastPtr.x;
        camY += sy - lastPtr.y;
        lastPtr = { x: sx, y: sy };
        scheduleDraw();
      } else if (dragMode === "node" && dragNodeIdx >= 0) {
        const w = screenToWorld(sx, sy);
        data.nodes[dragNodeIdx].x = w.x;
        data.nodes[dragNodeIdx].y = w.y;
        data.nodes[dragNodeIdx].vx = 0;
        data.nodes[dragNodeIdx].vy = 0;
        alpha = Math.max(alpha, 0.25);
        scheduleDraw();
      } else {
        const prev = hoveredIdx;
        hoveredIdx = findNodeAt(sx, sy);
        canvas.style.cursor = hoveredIdx >= 0 ? "pointer" : "grab";
        if (prev !== hoveredIdx) scheduleDraw();
      }
    });

    const endDrag = () => {
      dragMode = null;
      dragNodeIdx = -1;
    };
    canvas.addEventListener("pointerup", endDrag);
    canvas.addEventListener("pointercancel", endDrag);

    canvas.addEventListener(
      "wheel",
      (ev) => {
        ev.preventDefault();
        const factor = ev.deltaY < 0 ? 1.12 : 0.89;
        zoom = Math.max(0.32, Math.min(3.2, zoom * factor));
        scheduleDraw();
      },
      { passive: false }
    );

    // Filter & zoom controls
    toolbar.addEventListener("click", (ev) => {
      const fBtn = ev.target.closest("[data-filter]");
      if (fBtn) {
        activeFilter = fBtn.getAttribute("data-filter") || "all";
        toolbar.querySelectorAll("[data-filter]").forEach((b) => b.classList.toggle("is-active", b === fBtn));
        alpha = 0.45;
        fitToView();
        updateStatus();
        scheduleDraw();
        return;
      }
      const zBtn = ev.target.closest("[data-zoom]");
      if (zBtn) {
        const act = zBtn.getAttribute("data-zoom");
        if (act === "in") zoom = Math.min(3.2, zoom * 1.25);
        else if (act === "out") zoom = Math.max(0.32, zoom * 0.8);
        else {
          fitToView();
        }
        scheduleDraw();
      }
    });

    const ro = typeof ResizeObserver !== "undefined" ? new ResizeObserver(resize) : null;
    if (ro) ro.observe(stage);
    resize();

    async function load(itemsOverride) {
      try {
        let items = itemsOverride;
        if (!Array.isArray(items)) {
          const resp = await fetch("/api/memory?limit=65", { headers: { Accept: "application/json" } });
          if (!resp.ok) throw new Error("HTTP " + resp.status);
          const payload = await resp.json();
          items = payload.items || payload.memories || [];
        }
        data = buildGraphData(items);
        // Pre-settle physics for 40 ticks so initial fitToView() frames the final layout cleanly
        alpha = 1.0;
        for (let k = 0; k < 40; k++) stepPhysics();
        fitToView();
        updateStatus();
        scheduleDraw();
      } catch (err) {
        statusBadge.textContent = "Could not load memory graph";
      }
    }

    load(opts.items);

    return {
      reload: load,
      destroy() {
        destroyed = true;
        if (rafId) window.cancelAnimationFrame(rafId);
        if (ro) ro.disconnect();
      },
    };
  }

  window.HindsightFluidGraph = { mount };
})();
