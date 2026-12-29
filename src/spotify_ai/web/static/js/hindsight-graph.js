/* Hindsight Visual Memory Graph — Interactive Knowledge Constellation
 *
 * Reusable across /chat (Memory tab -> Visual Graph) and /memory (Hindsight Insights).
 * Hindsight-styled dark dot-grid canvas with:
 *   - All memories rendered (up to 250) + automatic topic/entity constellation hubs
 *   - Multi-ring glowing nodes, curved semantic Bezier links & animated pulse particles
 *   - Three layouts: Force Constellation, Radial Orbits, Chronological Timeline
 *   - Live in-graph search, cluster filters with counts, Focus 1-hop neighborhood
 *   - Pan, zoom (wheel + buttons + Fit), drag nodes, and rich Hindsight Node Inspector
 */
(function () {
  "use strict";

  const PALETTE = {
    preference: { fill: "#10b981", glow: "rgba(16, 185, 129, 0.38)", ring: "rgba(16, 185, 129, 0.22)", label: "Preference" },
    sentimental: { fill: "#f472b6", glow: "rgba(244, 114, 182, 0.38)", ring: "rgba(244, 114, 182, 0.22)", label: "Sentimental" },
    observation: { fill: "#38bdf8", glow: "rgba(56, 189, 248, 0.38)", ring: "rgba(56, 189, 248, 0.22)", label: "Observation" },
    behavioral_pattern: { fill: "#a855f7", glow: "rgba(168, 85, 247, 0.38)", ring: "rgba(168, 85, 247, 0.22)", label: "Behavioral" },
    insight: { fill: "#f59e0b", glow: "rgba(245, 158, 11, 0.42)", ring: "rgba(245, 158, 11, 0.24)", label: "Insight" },
    hub: { fill: "#e2e8f0", glow: "rgba(148, 163, 184, 0.35)", ring: "rgba(148, 163, 184, 0.16)", label: "Topic Hub" },
    default: { fill: "#94a3b8", glow: "rgba(148, 163, 184, 0.32)", ring: "rgba(148, 163, 184, 0.18)", label: "Memory" },
  };

  const STOPWORDS = new Set([
    "the", "and", "for", "with", "that", "this", "from", "your", "have", "saved",
    "liked", "songs", "song", "track", "tracks", "music", "listen", "listening",
    "played", "into", "about", "user", "prefers", "likes", "often", "very", "more",
    "most", "some", "when", "they", "them", "their", "been", "being", "also", "just",
    "really", "enjoys", "enjoy", "favorite", "favourite", "artist", "artists", "playlist",
  ]);

  function typeKey(raw) {
    const k = String(raw || "").toLowerCase().trim();
    if (k.includes("pref")) return "preference";
    if (k.includes("obs")) return "observation";
    if (k.includes("behav") || k.includes("pattern")) return "behavioral_pattern";
    if (k.includes("sent")) return "sentimental";
    if (k.includes("insight") || k.includes("synth")) return "insight";
    return "default";
  }

  function extractKeywords(text, topic) {
    const base = String(topic || "") + " " + String(text || "");
    const words = base
      .toLowerCase()
      .replace(/[^a-z0-9\s-]/g, " ")
      .split(/\s+/)
      .filter((w) => w.length >= 4 && !STOPWORDS.has(w));
    return Array.from(new Set(words)).slice(0, 8);
  }

  function formatDate(iso) {
    if (!iso) return "";
    try {
      const d = new Date(iso);
      if (isNaN(d.getTime())) return "";
      return d.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
    } catch (_) {
      return "";
    }
  }

  function buildGraphData(items) {
    const nodes = [];
    const edges = [];
    const limited = (items || []).slice(0, 250);
    const n = limited.length;

    // Track keyword frequencies to create Hindsight-style Topic Hubs
    const kwCounts = new Map();
    const parsed = limited.map((m, idx) => {
      const text = String(m.content || m.memory_text || m.text || "").trim();
      const topic = String(m.topic || "").trim();
      const kws = extractKeywords(text, topic);
      kws.forEach((kw) => kwCounts.set(kw, (kwCounts.get(kw) || 0) + 1));
      const ts = m.created_at ? new Date(m.created_at).getTime() : Date.now() - (n - idx) * 3600000;
      return { m, idx, text, topic, kws, ts: isFinite(ts) ? ts : Date.now() };
    });

    // Build memory nodes
    const typeAngles = {
      preference: 0,
      observation: Math.PI * 0.5,
      behavioral_pattern: Math.PI,
      insight: Math.PI * 1.5,
      default: Math.PI * 0.25,
    };

    parsed.forEach(({ m, idx, text, topic, kws, ts }) => {
      const tk = typeKey(m.memory_type || m.category || m.type);
      const baseAngle = (typeAngles[tk] || 0) + ((idx % 17) / 17) * (Math.PI * 0.65) - 0.32;
      const radius = 110 + ((idx * 37) % 190);
      const conf = Number(m.confidence != null ? m.confidence : 0.78);
      const safeConf = isFinite(conf) ? Math.max(0.1, Math.min(1, conf)) : 0.78;
      nodes.push({
        id: String(m.id != null ? m.id : idx),
        rawId: m.id,
        isHub: false,
        type: tk,
        label: text,
        shortLabel: text.length > 32 ? text.slice(0, 31) + "…" : text,
        topic: topic,
        source: m.source || m.session_id || "",
        createdAt: m.created_at || "",
        ts: ts,
        confidence: safeConf,
        pinned: !!m.pinned,
        keywords: kws,
        x: Math.cos(baseAngle) * radius,
        y: Math.sin(baseAngle) * radius,
        vx: 0,
        vy: 0,
        r: Math.max(6.5, Math.min(14, 6.5 + safeConf * 5.5 + (m.pinned ? 2.5 : 0))),
        degree: 0,
      });
    });

    // Create up to 10 Topic Hubs for keywords shared by >= 3 memories
    const hubKeywords = Array.from(kwCounts.entries())
      .filter(([, count]) => count >= 3)
      .sort((a, b) => b[1] - a[1])
      .slice(0, 10);

    const hubIndexByKw = new Map();
    hubKeywords.forEach(([kw, count], hIdx) => {
      const angle = (hIdx / Math.max(1, hubKeywords.length)) * Math.PI * 2;
      const radius = 58 + (hIdx % 2) * 34;
      const nodeIdx = nodes.length;
      hubIndexByKw.set(kw, nodeIdx);
      nodes.push({
        id: "hub:" + kw,
        rawId: null,
        isHub: true,
        type: "hub",
        label: "Topic cluster: #" + kw + " (" + count + " connected memories)",
        shortLabel: "#" + kw,
        topic: kw,
        source: "hindsight-cluster",
        createdAt: "",
        ts: Date.now(),
        confidence: 1,
        pinned: false,
        keywords: [kw],
        x: Math.cos(angle) * radius,
        y: Math.sin(angle) * radius,
        vx: 0,
        vy: 0,
        r: Math.min(16, 10 + Math.sqrt(count) * 1.6),
        degree: 0,
      });
    });

    const edgeSet = new Set();
    const addEdge = (s, t, strong, kind, sharedWord) => {
      if (s === t) return;
      const a = Math.min(s, t);
      const b = Math.max(s, t);
      const key = a + ":" + b;
      if (edgeSet.has(key)) return;
      edgeSet.add(key);
      edges.push({
        source: s,
        target: t,
        strong: !!strong,
        kind: kind || "semantic",
        word: sharedWord || "",
        phase: (a * 0.37 + b * 0.19) % 1,
      });
      nodes[s].degree++;
      nodes[t].degree++;
    };

    // Connect memories to Topic Hubs
    const memCount = parsed.length;
    for (let i = 0; i < memCount; i++) {
      const nd = nodes[i];
      let hubLinks = 0;
      for (const kw of nd.keywords) {
        if (hubIndexByKw.has(kw) && hubLinks < 2) {
          addEdge(i, hubIndexByKw.get(kw), true, "hub", kw);
          hubLinks++;
        }
      }
    }

    // Connect memory-to-memory semantic links
    for (let i = 0; i < memCount; i++) {
      let deg = 0;
      const a = nodes[i];
      for (let j = i + 1; j < memCount && deg < 3; j++) {
        const b = nodes[j];
        const shared = a.keywords.find((k) => b.keywords.includes(k));
        if (shared) {
          addEdge(i, j, true, "semantic", shared);
          deg++;
        } else if (a.type === b.type && j - i <= 2 && deg < 1) {
          addEdge(i, j, false, "cluster", "");
          deg++;
        }
      }
    }

    return { nodes, edges, memCount };
  }

  function mount(container, options) {
    if (!container) return null;
    const opts = options || {};
    const onAskNode = typeof opts.onAskNode === "function" ? opts.onAskNode : null;
    const onDataLoaded = typeof opts.onDataLoaded === "function" ? opts.onDataLoaded : null;

    container.innerHTML = "";
    container.classList.add("hf-graph-root");

    const toolbar = document.createElement("div");
    toolbar.className = "hf-graph-toolbar";
    toolbar.innerHTML =
      '<div class="hf-graph-toolbar-row">' +
        '<div class="hf-graph-filters" role="group" aria-label="Filter graph clusters">' +
          '<button type="button" class="hf-pill is-active" data-filter="all">All <span class="hf-pill-cnt" data-cnt="all">0</span></button>' +
          '<button type="button" class="hf-pill" data-filter="preference"><i class="hf-dot" style="background:#10b981"></i>Preferences <span class="hf-pill-cnt" data-cnt="preference">0</span></button>' +
          '<button type="button" class="hf-pill" data-filter="observation"><i class="hf-dot" style="background:#38bdf8"></i>Observations <span class="hf-pill-cnt" data-cnt="observation">0</span></button>' +
          '<button type="button" class="hf-pill" data-filter="behavioral_pattern"><i class="hf-dot" style="background:#a855f7"></i>Behavioral <span class="hf-pill-cnt" data-cnt="behavioral_pattern">0</span></button>' +
          '<button type="button" class="hf-pill" data-filter="insight"><i class="hf-dot" style="background:#f59e0b"></i>Insights <span class="hf-pill-cnt" data-cnt="insight">0</span></button>' +
          '<button type="button" class="hf-pill" data-filter="pinned"><i class="hf-dot" style="background:#f43f5e"></i>Pinned <span class="hf-pill-cnt" data-cnt="pinned">0</span></button>' +
        "</div>" +
        '<div class="hf-graph-controls-right">' +
          '<input type="search" class="hf-graph-search" placeholder="Find node in graph…" aria-label="Search nodes in graph" autocomplete="off" spellcheck="false">' +
          '<div class="hf-graph-layouts" role="group" aria-label="Graph layout">' +
            '<button type="button" class="hf-zoom-btn is-active" data-layout="force" title="Force-directed constellation">Force</button>' +
            '<button type="button" class="hf-zoom-btn" data-layout="radial" title="Concentric category orbits">Radial</button>' +
            '<button type="button" class="hf-zoom-btn" data-layout="timeline" title="Chronological memory timeline">Timeline</button>' +
          "</div>" +
          '<div class="hf-graph-zoom" role="group" aria-label="Graph zoom controls">' +
            '<button type="button" class="hf-zoom-btn" data-zoom="in" aria-label="Zoom in" title="Zoom in">+</button>' +
            '<button type="button" class="hf-zoom-btn" data-zoom="out" aria-label="Zoom out" title="Zoom out">&minus;</button>' +
            '<button type="button" class="hf-zoom-btn" data-zoom="reset" aria-label="Fit to view" title="Fit to view">Fit</button>' +
          "</div>" +
        "</div>" +
      "</div>";

    const stage = document.createElement("div");
    stage.className = "hf-graph-stage hf-graph-stage--hindsight";
    const canvas = document.createElement("canvas");
    canvas.className = "hf-graph-canvas";
    canvas.setAttribute("aria-label", "Interactive Hindsight memory constellation graph");
    canvas.setAttribute("role", "img");
    stage.appendChild(canvas);

    const statusBadge = document.createElement("div");
    statusBadge.className = "hf-graph-status";
    statusBadge.textContent = "Loading Hindsight memory graph…";
    stage.appendChild(statusBadge);

    const legend = document.createElement("div");
    legend.className = "hf-graph-legend";
    legend.innerHTML =
      '<span><i style="background:#10b981"></i>Pref</span>' +
      '<span><i style="background:#38bdf8"></i>Obs</span>' +
      '<span><i style="background:#a855f7"></i>Behavior</span>' +
      '<span><i style="background:#f59e0b"></i>Insight</span>' +
      '<span><i style="background:#e2e8f0;border-radius:2px;transform:rotate(45deg)"></i>Hub</span>';
    stage.appendChild(legend);

    const inspector = document.createElement("div");
    inspector.className = "hf-graph-inspector";
    inspector.hidden = true;
    stage.appendChild(inspector);

    container.appendChild(toolbar);
    container.appendChild(stage);

    const searchInput = toolbar.querySelector(".hf-graph-search");
    const ctx = canvas.getContext("2d");
    let width = 720;
    let height = 440;
    let dpr = Math.min(window.devicePixelRatio || 1, 2);

    let data = { nodes: [], edges: [], memCount: 0 };
    let activeFilter = "all";
    let layoutMode = "force"; // force | radial | timeline
    let searchQuery = "";
    let focusNeighborsOnly = false;
    let camX = 0;
    let camY = 0;
    let zoom = 1;
    let hoveredIdx = -1;
    let selectedIdx = -1;
    let dragMode = null;
    let dragNodeIdx = -1;
    let lastPtr = { x: 0, y: 0 };
    let alpha = 1.0;
    let rafId = 0;
    let destroyed = false;
    let pulseTick = 0;

    function getNeighbors(idx) {
      const set = new Set();
      if (idx < 0) return set;
      set.add(idx);
      for (let e = 0; e < data.edges.length; e++) {
        const ed = data.edges[e];
        if (ed.source === idx) set.add(ed.target);
        else if (ed.target === idx) set.add(ed.source);
      }
      return set;
    }

    function isNodeVisible(node, idx) {
      if (focusNeighborsOnly && selectedIdx >= 0) {
        const nb = getNeighbors(selectedIdx);
        if (!nb.has(idx)) return false;
      }
      if (node.isHub) {
        if (activeFilter === "all") return true;
        // Show hub if any connected visible memory matches
        return data.edges.some((ed) => {
          const otherIdx = ed.source === idx ? ed.target : ed.target === idx ? ed.source : -1;
          if (otherIdx < 0) return false;
          const other = data.nodes[otherIdx];
          if (!other || other.isHub) return false;
          return activeFilter === "pinned" ? other.pinned : other.type === activeFilter;
        });
      }
      if (activeFilter === "all") return true;
      if (activeFilter === "pinned") return !!node.pinned;
      return node.type === activeFilter;
    }

    function matchesSearch(node) {
      if (!searchQuery) return true;
      return (
        node.label.toLowerCase().includes(searchQuery) ||
        (node.topic && node.topic.toLowerCase().includes(searchQuery)) ||
        node.keywords.some((k) => k.includes(searchQuery))
      );
    }

    function scheduleDraw() {
      if (destroyed || rafId) return;
      rafId = window.requestAnimationFrame(draw);
    }

    function updateFilterCounts() {
      const counts = { all: 0, preference: 0, observation: 0, behavioral_pattern: 0, sentimental: 0, insight: 0, pinned: 0 };
      data.nodes.forEach((nd) => {
        if (nd.isHub) return;
        counts.all++;
        if (counts[nd.type] != null) counts[nd.type]++;
        if (nd.pinned) counts.pinned++;
      });
      Object.keys(counts).forEach((k) => {
        const el = toolbar.querySelector('[data-cnt="' + k + '"]');
        if (el) el.textContent = String(counts[k]);
      });
    }

    function applyStaticLayout() {
      const nodes = data.nodes;
      if (!nodes.length) return;
      if (layoutMode === "radial") {
        const rings = { hub: 0, insight: 1, preference: 2, behavioral_pattern: 3, sentimental: 4, observation: 4, default: 4 };
        const grouped = { 0: [], 1: [], 2: [], 3: [], 4: [] };
        nodes.forEach((nd, i) => grouped[rings[nd.type] != null ? rings[nd.type] : 4].push(i));
        Object.keys(grouped).forEach((ringKey) => {
          const idxs = grouped[ringKey];
          const r = Number(ringKey) === 0 ? 75 : 75 + Number(ringKey) * 78;
          idxs.forEach((nodeIdx, pos) => {
            const ang = (pos / Math.max(1, idxs.length)) * Math.PI * 2 - Math.PI / 2;
            nodes[nodeIdx].x = Math.cos(ang) * r;
            nodes[nodeIdx].y = Math.sin(ang) * r;
            nodes[nodeIdx].vx = 0;
            nodes[nodeIdx].vy = 0;
          });
        });
        alpha = 0;
      } else if (layoutMode === "timeline") {
        const mems = nodes.map((nd, i) => ({ nd, i })).filter((x) => !x.nd.isHub);
        const hubs = nodes.map((nd, i) => ({ nd, i })).filter((x) => x.nd.isHub);
        mems.sort((a, b) => a.nd.ts - b.nd.ts);
        const laneY = { insight: -140, preference: -55, behavioral_pattern: 35, sentimental: 78, observation: 120, default: 170 };
        const span = Math.max(460, mems.length * 22);
        mems.forEach(({ nd }, pos) => {
          const frac = mems.length > 1 ? pos / (mems.length - 1) : 0.5;
          nd.x = (frac - 0.5) * span;
          nd.y = (laneY[nd.type] || 0) + ((pos % 3) - 1) * 22;
          nd.vx = 0;
          nd.vy = 0;
        });
        hubs.forEach(({ nd }, pos) => {
          const frac = hubs.length > 1 ? pos / (hubs.length - 1) : 0.5;
          nd.x = (frac - 0.5) * (span * 0.75);
          nd.y = -215;
          nd.vx = 0;
          nd.vy = 0;
        });
        alpha = 0;
      } else {
        alpha = 1.0;
        for (let k = 0; k < 55; k++) stepPhysics();
      }
    }

    function fitToView() {
      const vis = data.nodes.filter((nd, i) => isNodeVisible(nd, i) && (!searchQuery || matchesSearch(nd)));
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
      const pad = 42;
      const bw = Math.max(80, maxX - minX);
      const bh = Math.max(80, maxY - minY);
      const zx = (width - pad * 2) / bw;
      const zy = (height - pad * 2) / bh;
      zoom = Math.max(0.24, Math.min(1.55, Math.min(zx, zy)));
      camX = -((minX + maxX) / 2) * zoom;
      camY = -((minY + maxY) / 2) * zoom;
    }

    function updateStatus() {
      let visNodes = 0;
      let visHubs = 0;
      for (let i = 0; i < data.nodes.length; i++) {
        if (!isNodeVisible(data.nodes[i], i)) continue;
        if (data.nodes[i].isHub) visHubs++;
        else visNodes++;
      }
      let visEdges = 0;
      for (let e = 0; e < data.edges.length; e++) {
        const ed = data.edges[e];
        if (isNodeVisible(data.nodes[ed.source], ed.source) && isNodeVisible(data.nodes[ed.target], ed.target)) {
          visEdges++;
        }
      }
      statusBadge.textContent = visNodes
        ? visNodes + " memories · " + visHubs + " topic hubs · " + visEdges + " links"
        : "No memories in this view";
    }

    function resize() {
      const rect = stage.getBoundingClientRect();
      width = Math.max(280, Math.floor(rect.width || 720));
      height = Math.max(320, Math.floor(rect.height || 440));
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = width * dpr;
      canvas.height = height * dpr;
      canvas.style.width = width + "px";
      canvas.style.height = height + "px";
      fitToView();
      scheduleDraw();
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
        if (!isNodeVisible(nd, i)) continue;
        const dist = Math.hypot(nd.x - w.x, nd.y - w.y);
        const hitR = Math.max(nd.r + 7, 15 / zoom);
        if (dist <= hitR && dist < bestDist) {
          best = i;
          bestDist = dist;
        }
      }
      return best;
    }

    function focusNode(idx) {
      if (idx < 0 || !data.nodes[idx]) return;
      selectedIdx = idx;
      const nd = data.nodes[idx];
      zoom = Math.max(zoom, 1.15);
      camX = -nd.x * zoom;
      camY = -nd.y * zoom;
      renderInspector();
      scheduleDraw();
    }

    function renderInspector() {
      if (selectedIdx < 0 || !data.nodes[selectedIdx]) {
        inspector.hidden = true;
        return;
      }
      const nd = data.nodes[selectedIdx];
      const pal = PALETTE[nd.type] || PALETTE.default;
      const pct = Math.round(nd.confidence * 100);
      const nbSet = getNeighbors(selectedIdx);
      nbSet.delete(selectedIdx);
      const neighbors = Array.from(nbSet).slice(0, 6);

      inspector.hidden = false;
      inspector.innerHTML =
        '<div class="hf-insp-head">' +
          '<span class="hf-insp-badge" style="border-color:' + pal.fill + ";color:" + pal.fill + '">' +
            pal.label + (nd.pinned ? " · ★ Pinned" : "") +
          "</span>" +
          (!nd.isHub ? '<span class="hf-insp-conf">' + pct + "% conf</span>" : "") +
          (nd.createdAt ? '<span class="hf-insp-date">' + formatDate(nd.createdAt) + "</span>" : "") +
          '<button type="button" class="hf-insp-close" aria-label="Close inspector">&times;</button>' +
        "</div>" +
        (!nd.isHub
          ? '<div class="hf-insp-meter"><div class="hf-insp-meter-fill" style="width:' + pct + "%;background:" + pal.fill + '"></div></div>'
          : "") +
        '<p class="hf-insp-text"></p>' +
        (neighbors.length
          ? '<div class="hf-insp-neighbors"><span class="hf-insp-nb-label">Connected (' + nbSet.size + '):</span><div class="hf-insp-nb-chips"></div></div>'
          : "") +
        '<div class="hf-insp-actions">' +
          '<button type="button" class="ui-btn ui-btn-primary hf-ask-btn">Ask chat</button>' +
          '<button type="button" class="ui-btn ui-btn-secondary hf-focus-btn">' + (focusNeighborsOnly ? "Show all" : "Isolate cluster") + "</button>" +
          (!nd.isHub && nd.rawId != null
            ? '<button type="button" class="ui-btn ui-btn-secondary hf-pin-btn">' + (nd.pinned ? "Unpin" : "Pin") + "</button>"
            : "") +
        "</div>";

      inspector.querySelector(".hf-insp-text").textContent = nd.label;

      const nbWrap = inspector.querySelector(".hf-insp-nb-chips");
      if (nbWrap) {
        neighbors.forEach((nIdx) => {
          const nb = data.nodes[nIdx];
          if (!nb) return;
          const chip = document.createElement("button");
          chip.type = "button";
          chip.className = "hf-insp-nb-chip";
          chip.textContent = nb.shortLabel;
          chip.addEventListener("click", () => focusNode(nIdx));
          nbWrap.appendChild(chip);
        });
      }

      inspector.querySelector(".hf-insp-close").addEventListener("click", () => {
        selectedIdx = -1;
        focusNeighborsOnly = false;
        renderInspector();
        updateStatus();
        scheduleDraw();
      });

      inspector.querySelector(".hf-focus-btn").addEventListener("click", () => {
        focusNeighborsOnly = !focusNeighborsOnly;
        renderInspector();
        fitToView();
        updateStatus();
        scheduleDraw();
      });

      const pinBtn = inspector.querySelector(".hf-pin-btn");
      if (pinBtn && nd.rawId != null) {
        pinBtn.addEventListener("click", async () => {
          const ep = nd.pinned ? "/api/memory/" + nd.rawId + "/unpin" : "/api/memory/" + nd.rawId + "/pin";
          try {
            const resp = await fetch(ep, { method: "POST" });
            if (resp.ok) {
              nd.pinned = !nd.pinned;
              nd.r = Math.max(6.5, Math.min(14, 6.5 + nd.confidence * 5.5 + (nd.pinned ? 2.5 : 0)));
              updateFilterCounts();
              renderInspector();
              scheduleDraw();
            }
          } catch (_) { /* ignore */ }
        });
      }

      inspector.querySelector(".hf-ask-btn").addEventListener("click", () => {
        const prompt = nd.isHub
          ? 'Analyze all my memories and listening patterns related to "' + nd.topic + '"'
          : 'Tell me more about this memory and how it connects to my listening: "' + nd.label.slice(0, 140) + '"';
        if (onAskNode) {
          onAskNode(prompt, nd);
        } else {
          window.location.href = "/chat?q=" + encodeURIComponent(prompt);
        }
      });
    }

    function stepPhysics() {
      if (layoutMode !== "force" || alpha < 0.008) return;
      const nodes = data.nodes;
      const edges = data.edges;
      const repulsion = nodes.length > 100 ? 780 : 1050;
      const springLen = 76;
      const springK = 0.02;
      const gravity = 0.011;

      for (let i = 0; i < nodes.length; i++) {
        const a = nodes[i];
        if (!isNodeVisible(a, i)) continue;
        a.vx -= a.x * gravity * alpha;
        a.vy -= a.y * gravity * alpha;
        for (let j = i + 1; j < nodes.length; j++) {
          const b = nodes[j];
          if (!isNodeVisible(b, j)) continue;
          const dx = b.x - a.x;
          const dy = b.y - a.y;
          const d2 = dx * dx + dy * dy + 30;
          const force = (repulsion / d2) * alpha;
          const inv = 1 / Math.sqrt(d2);
          const fx = dx * inv * force;
          const fy = dy * inv * force;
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
        if (!a || !b || !isNodeVisible(a, ed.source) || !isNodeVisible(b, ed.target)) continue;
        const dx = b.x - a.x;
        const dy = b.y - a.y;
        const dist = Math.hypot(dx, dy) || 1;
        const targetLen = ed.kind === "hub" ? springLen * 0.85 : springLen;
        const k = ed.strong ? springK * 1.45 : springK * 0.85;
        const f = (dist - targetLen) * k * alpha;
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
        nd.vx *= 0.82;
        nd.vy *= 0.82;
        nd.x += nd.vx;
        nd.y += nd.vy;
      }
      alpha *= 0.982;
    }

    function drawBackground(isLight) {
      // Hindsight-style deep obsidian dot-grid with subtle radial focus glow
      if (isLight) {
        ctx.fillStyle = "#f8fafc";
        ctx.fillRect(0, 0, width, height);
      } else {
        const grad = ctx.createRadialGradient(width * 0.5, height * 0.45, 20, width * 0.5, height * 0.5, Math.max(width, height) * 0.72);
        grad.addColorStop(0, "#0f172a");
        grad.addColorStop(0.55, "#090e1a");
        grad.addColorStop(1, "#05070e");
        ctx.fillStyle = grad;
        ctx.fillRect(0, 0, width, height);
      }
      // Subtle coordinate dots
      const step = 28;
      const ox = ((camX % step) + step) % step;
      const oy = ((camY % step) + step) % step;
      ctx.fillStyle = isLight ? "rgba(15, 23, 42, 0.09)" : "rgba(148, 163, 184, 0.12)";
      for (let x = ox; x < width; x += step) {
        for (let y = oy; y < height; y += step) {
          ctx.fillRect(x, y, 1.2, 1.2);
        }
      }
    }

    function draw() {
      if (destroyed) return;
      stepPhysics();
      pulseTick = (pulseTick + 0.008) % 1;

      const isLight = document.documentElement.getAttribute("data-theme") === "light";
      const activeIdx = selectedIdx >= 0 ? selectedIdx : hoveredIdx;
      const activeNeighbors = activeIdx >= 0 ? getNeighbors(activeIdx) : null;

      ctx.save();
      ctx.scale(dpr, dpr);
      drawBackground(isLight);

      ctx.translate(width / 2 + camX, height / 2 + camY);
      ctx.scale(zoom, zoom);

      // Curved semantic edges
      for (let e = 0; e < data.edges.length; e++) {
        const ed = data.edges[e];
        const a = data.nodes[ed.source];
        const b = data.nodes[ed.target];
        if (!a || !b || !isNodeVisible(a, ed.source) || !isNodeVisible(b, ed.target)) continue;

        const hi = activeIdx >= 0 && (ed.source === activeIdx || ed.target === activeIdx);
        const dim = (activeIdx >= 0 && !hi) || (searchQuery && !matchesSearch(a) && !matchesSearch(b));

        const mx = (a.x + b.x) / 2;
        const my = (a.y + b.y) / 2;
        const dx = b.x - a.x;
        const dy = b.y - a.y;
        const curve = ed.kind === "hub" ? 0.08 : 0.14;
        const cx = mx - dy * curve;
        const cy = my + dx * curve;

        ctx.beginPath();
        ctx.moveTo(a.x, a.y);
        ctx.quadraticCurveTo(cx, cy, b.x, b.y);
        if (hi) {
          ctx.strokeStyle = ed.kind === "hub" ? "rgba(56, 189, 248, 0.85)" : "rgba(16, 185, 129, 0.85)";
          ctx.lineWidth = 2.0 / zoom;
        } else if (dim) {
          ctx.strokeStyle = isLight ? "rgba(15, 23, 42, 0.04)" : "rgba(148, 163, 184, 0.05)";
          ctx.lineWidth = 0.7 / zoom;
        } else {
          ctx.strokeStyle = ed.strong
            ? (isLight ? "rgba(16, 185, 129, 0.28)" : "rgba(56, 189, 248, 0.22)")
            : (isLight ? "rgba(15, 23, 42, 0.1)" : "rgba(148, 163, 184, 0.12)");
          ctx.lineWidth = (ed.strong ? 1.15 : 0.75) / zoom;
        }
        ctx.stroke();

        // Animated signal particle along highlighted edges
        if (hi) {
          const t = (pulseTick + ed.phase) % 1;
          const omt = 1 - t;
          const px = omt * omt * a.x + 2 * omt * t * cx + t * t * b.x;
          const py = omt * omt * a.y + 2 * omt * t * cy + t * t * b.y;
          ctx.beginPath();
          ctx.arc(px, py, 2.4 / zoom, 0, Math.PI * 2);
          ctx.fillStyle = "#e2e8f0";
          ctx.fill();
        }
      }

      // Nodes
      for (let i = 0; i < data.nodes.length; i++) {
        const nd = data.nodes[i];
        if (!isNodeVisible(nd, i)) continue;
        const pal = PALETTE[nd.type] || PALETTE.default;
        const isSel = i === selectedIdx;
        const isHov = i === hoveredIdx;
        const isMatch = searchQuery && matchesSearch(nd);
        const dimmed =
          (searchQuery && !isMatch) ||
          (activeNeighbors && !activeNeighbors.has(i));

        ctx.save();
        if (dimmed) ctx.globalAlpha = 0.22;

        // Outer Hindsight aura halo
        if (isSel || isHov || isMatch || nd.pinned || nd.isHub) {
          ctx.beginPath();
          ctx.arc(nd.x, nd.y, nd.r + (isSel ? 8 : isMatch ? 7 : 5), 0, Math.PI * 2);
          ctx.fillStyle = nd.pinned && !nd.isHub ? "rgba(244, 63, 94, 0.28)" : pal.ring;
          ctx.fill();
        }

        if (nd.isHub) {
          // Diamond shape for Topic Hubs
          const r = nd.r;
          ctx.beginPath();
          ctx.moveTo(nd.x, nd.y - r);
          ctx.lineTo(nd.x + r, nd.y);
          ctx.lineTo(nd.x, nd.y + r);
          ctx.lineTo(nd.x - r, nd.y);
          ctx.closePath();
          ctx.fillStyle = isLight ? "#1e293b" : "#1e293b";
          ctx.fill();
          ctx.lineWidth = 1.8 / zoom;
          ctx.strokeStyle = isSel || isHov ? "#38bdf8" : "#94a3b8";
          ctx.stroke();
        } else {
          // Core glowing orb
          ctx.beginPath();
          ctx.arc(nd.x, nd.y, nd.r, 0, Math.PI * 2);
          ctx.fillStyle = pal.fill;
          ctx.fill();

          // Crisp inner highlight ring
          ctx.lineWidth = (isSel ? 2.2 : 1.1) / zoom;
          ctx.strokeStyle = isSel ? "#ffffff" : nd.pinned ? "#f43f5e" : "rgba(255,255,255,0.35)";
          ctx.stroke();
        }

        // Labels (always show for hubs, selected, hovered, search matches, or high zoom)
        if (isSel || isHov || isMatch || nd.isHub || zoom >= 1.18) {
          const fontSize = Math.max(9.5, Math.min(12.5, 11 / Math.max(0.75, zoom * 0.88)));
          ctx.font = (nd.isHub || isSel ? "600 " : "500 ") + fontSize.toFixed(1) + "px system-ui, -apple-system, sans-serif";
          ctx.textAlign = "center";
          const labelY = nd.y + nd.r + (fontSize + 3);
          const txt = nd.shortLabel;
          const tw = ctx.measureText(txt).width;
          // Pill backdrop for legibility
          ctx.fillStyle = isLight ? "rgba(255,255,255,0.85)" : "rgba(9, 14, 26, 0.82)";
          ctx.fillRect(nd.x - tw / 2 - 4, labelY - fontSize + 1, tw + 8, fontSize + 4);
          ctx.fillStyle = isLight ? "#0f172a" : (nd.isHub ? "#e2e8f0" : "#f1f5f9");
          ctx.fillText(txt, nd.x, labelY);
        }

        ctx.restore();
      }

      ctx.restore();
      rafId = 0;
      if (alpha >= 0.008 || dragMode !== null || activeIdx >= 0) {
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
        if (layoutMode === "force") alpha = Math.max(alpha, 0.25);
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
        if (layoutMode === "force") alpha = Math.max(alpha, 0.2);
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
        zoom = Math.max(0.22, Math.min(3.4, zoom * factor));
        scheduleDraw();
      },
      { passive: false }
    );

    if (searchInput) {
      searchInput.addEventListener("input", () => {
        searchQuery = (searchInput.value || "").trim().toLowerCase();
        scheduleDraw();
      });
      searchInput.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter" && searchQuery) {
          ev.preventDefault();
          const idx = data.nodes.findIndex((nd, i) => isNodeVisible(nd, i) && matchesSearch(nd));
          if (idx >= 0) focusNode(idx);
        }
      });
    }

    toolbar.addEventListener("click", (ev) => {
      const fBtn = ev.target.closest("[data-filter]");
      if (fBtn) {
        activeFilter = fBtn.getAttribute("data-filter") || "all";
        focusNeighborsOnly = false;
        toolbar.querySelectorAll("[data-filter]").forEach((b) => b.classList.toggle("is-active", b === fBtn));
        if (layoutMode === "force") alpha = 0.4;
        fitToView();
        updateStatus();
        scheduleDraw();
        return;
      }
      const lBtn = ev.target.closest("[data-layout]");
      if (lBtn) {
        layoutMode = lBtn.getAttribute("data-layout") || "force";
        toolbar.querySelectorAll("[data-layout]").forEach((b) => b.classList.toggle("is-active", b === lBtn));
        applyStaticLayout();
        fitToView();
        scheduleDraw();
        return;
      }
      const zBtn = ev.target.closest("[data-zoom]");
      if (zBtn) {
        const act = zBtn.getAttribute("data-zoom");
        if (act === "in") zoom = Math.min(3.4, zoom * 1.25);
        else if (act === "out") zoom = Math.max(0.22, zoom * 0.8);
        else {
          focusNeighborsOnly = false;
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
          const resp = await fetch("/api/memory/graph", {
            credentials: "same-origin",
            headers: { Accept: "application/json" },
          });
          if (!resp.ok) throw new Error("HTTP " + resp.status);
          const payload = await resp.json();
          const nodes = Array.isArray(payload.nodes) ? payload.nodes : [];
          items = nodes.map((n) => ({
            id: n.id,
            content: n.label || n.content || "",
            memory_type: n.type || n.memory_type || "observation",
            confidence: n.confidence,
            pinned: !!n.pinned,
            created_at: n.month && n.month !== "unknown" ? n.month + "-01" : "",
          }));
          if (typeof payload.total === "number" && payload.total > items.length) {
            statusBadge.setAttribute("data-total-memories", String(payload.total));
          }
        }
        data = buildGraphData(items);
        updateFilterCounts();
        applyStaticLayout();
        fitToView();
        updateStatus();
        scheduleDraw();
        if (onDataLoaded) onDataLoaded(items, data);
      } catch (err) {
        statusBadge.textContent = "Could not load memory graph";
      }
    }

    load(opts.items);

    return {
      reload: load,
      focusNode: focusNode,
      destroy() {
        destroyed = true;
        if (rafId) window.cancelAnimationFrame(rafId);
        if (ro) ro.disconnect();
      },
    };
  }

  window.HindsightFluidGraph = { mount };
})();
