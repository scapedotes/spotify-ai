/* Interactive Charts & Taste Drift Explorer — SpotRecap
 *
 * Mounts on /insights (#interactive-charts-root):
 *   1. Listening Velocity & Streak Heatmap (7 days × 6 time blocks, touch-scrubbing)
 *   2. Audio-Feature Radar (Current vs. Baseline across 5 axes, interactive spokes)
 *   3. Taste Drift & Era Explorer (compare any two windows side-by-side)
 *   4. Drill-Down Bottom Sheet / Panel with one-tap "Ask Chat about this"
 */
(function () {
  "use strict";

  const root = document.getElementById("interactive-charts-root");
  if (!root) return;

  const DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  const BLOCKS = ["00–04", "04–08", "08–12", "12–16", "16–20", "20–24"];
  const AXES = [
    { key: "energy", label: "Energy" },
    { key: "valence", label: "Valence" },
    { key: "danceability", label: "Dance" },
    { key: "acousticness", label: "Acoustic" },
    { key: "tempo", label: "Tempo" },
  ];

  let periodA = "30d";
  let periodB = "365d";

  const drawer = document.getElementById("chart-drilldown-sheet");
  const drawerTitle = document.getElementById("chart-drilldown-title");
  const drawerBody = document.getElementById("chart-drilldown-body");
  const drawerAsk = document.getElementById("chart-drilldown-ask");
  const drawerClose = document.getElementById("chart-drilldown-close");

  function openDrilldown(title, bodyText, chatPrompt) {
    if (!drawer) return;
    if (drawerTitle) drawerTitle.textContent = title;
    if (drawerBody) drawerBody.textContent = bodyText;
    if (drawerAsk) {
      drawerAsk.href = "/chat?q=" + encodeURIComponent(chatPrompt);
    }
    drawer.hidden = false;
  }

  if (drawerClose && drawer) {
    drawerClose.addEventListener("click", () => {
      drawer.hidden = true;
    });
  }

  function renderHeatmap(matrix) {
    const container = document.getElementById("ic-heatmap-grid");
    if (!container) return;
    let maxVal = 1;
    matrix.forEach((row) => row.forEach((v) => { if (v > maxVal) maxVal = v; }));

    let html = '<div class="ic-hm-header"><span></span>' +
      BLOCKS.map((b) => "<span>" + b + "</span>").join("") + "</div>";
    matrix.forEach((row, dIdx) => {
      html += '<div class="ic-hm-row"><span class="ic-hm-day">' + DAYS[dIdx] + "</span>";
      row.forEach((val, bIdx) => {
        const ratio = val / maxVal;
        const level = val === 0 ? 0 : ratio < 0.25 ? 1 : ratio < 0.55 ? 2 : ratio < 0.8 ? 3 : 4;
        html +=
          '<button type="button" class="ic-hm-cell ic-hm-l' + level + '"' +
          ' data-day="' + DAYS[dIdx] + '" data-block="' + BLOCKS[bIdx] + '" data-plays="' + val + '"' +
          ' aria-label="' + DAYS[dIdx] + " " + BLOCKS[bIdx] + ": " + val + ' plays">' +
          '<span class="ic-hm-val">' + (val > 0 ? val : "") + "</span></button>";
      });
      html += "</div>";
    });
    container.innerHTML = html;

    container.querySelectorAll(".ic-hm-cell").forEach((cell) => {
      cell.addEventListener("click", () => {
        const day = cell.getAttribute("data-day");
        const blk = cell.getAttribute("data-block");
        const plays = cell.getAttribute("data-plays");
        openDrilldown(
          day + " · " + blk + "h",
          plays + " plays recorded during " + day + " (" + blk + "h) in the selected window.",
          "Analyze what I listen to on " + day + " around " + blk + "h and make a matching playlist."
        );
      });
    });
  }

  function renderRadar(radarA, radarB) {
    const svg = document.getElementById("ic-radar-svg");
    if (!svg) return;
    const cx = 140;
    const cy = 125;
    const R = 82;
    const n = AXES.length;

    function pt(idx, val) {
      const ang = (idx / n) * Math.PI * 2 - Math.PI / 2;
      return [cx + Math.cos(ang) * R * val, cy + Math.sin(ang) * R * val];
    }

    let rings = "";
    [0.25, 0.5, 0.75, 1.0].forEach((r) => {
      const pts = AXES.map((_, i) => pt(i, r).join(",")).join(" ");
      rings += '<polygon class="ic-radar-ring" points="' + pts + '"/>';
    });

    const ptsB = AXES.map((a, i) => pt(i, radarB[a.key] || 0.5).join(",")).join(" ");
    const ptsA = AXES.map((a, i) => pt(i, radarA[a.key] || 0.5).join(",")).join(" ");

    let labels = "";
    AXES.forEach((a, i) => {
      const [lx, ly] = pt(i, 1.22);
      const [dx, dy] = pt(i, radarA[a.key] || 0.5);
      const va = Math.round((radarA[a.key] || 0) * 100);
      const vb = Math.round((radarB[a.key] || 0) * 100);
      labels +=
        '<text class="ic-radar-label" x="' + lx.toFixed(1) + '" y="' + ly.toFixed(1) + '" text-anchor="middle">' + a.label + "</text>" +
        '<circle class="ic-radar-dot" cx="' + dx.toFixed(1) + '" cy="' + dy.toFixed(1) + '" r="6"' +
        ' data-axis="' + a.label + '" data-va="' + va + '" data-vb="' + vb + '" tabindex="0" role="button"' +
        ' aria-label="' + a.label + " " + va + "% vs baseline " + vb + '%"/>';
    });

    svg.innerHTML =
      rings +
      '<polygon class="ic-radar-poly-b" points="' + ptsB + '"/>' +
      '<polygon class="ic-radar-poly-a" points="' + ptsA + '"/>' +
      labels;

    svg.querySelectorAll(".ic-radar-dot").forEach((dot) => {
      dot.addEventListener("click", () => {
        const ax = dot.getAttribute("data-axis");
        const va = dot.getAttribute("data-va");
        const vb = dot.getAttribute("data-vb");
        openDrilldown(
          ax + " Profile (" + va + "%)",
          "Current window (" + periodA + "): " + va + "% vs. baseline (" + periodB + "): " + vb + "%.",
          "Explain how my " + ax.toLowerCase() + " listening shifted between " + periodA + " and " + periodB + "."
        );
      });
    });
  }

  function renderDrift(data) {
    const out = document.getElementById("ic-drift-summary");
    if (!out) return;
    const a = data.period_a || {};
    const b = data.period_b || {};
    const shifts = data.shifts || [];

    const shiftHtml = shifts.length
      ? shifts
          .map((s) => {
            const sign = s.delta_pct >= 0 ? "+" : "";
            const tone = s.delta_pct >= 0 ? "is-up" : "is-down";
            return (
              '<button type="button" class="ic-drift-chip ' + tone + '" data-artist="' + s.artist.replace(/"/g, "&quot;") + '">' +
              "<strong>" + s.artist + "</strong>" +
              "<span>" + sign + s.delta_pct + "% share (" + s.plays_a + " plays)</span></button>"
            );
          })
          .join("")
      : '<span class="ui-text-muted">Not enough plays in this comparison window yet.</span>';

    out.innerHTML =
      '<div class="ic-drift-kpis">' +
      '<div class="ic-drift-kpi"><span class="ic-drift-k-label">' + periodA + '</span><strong>' + (a.plays || 0) + ' plays</strong><span>' + (a.artists || 0) + " artists</span></div>" +
      '<div class="ic-drift-kpi"><span class="ic-drift-k-label">' + periodB + '</span><strong>' + (b.plays || 0) + ' plays</strong><span>' + (b.artists || 0) + " artists</span></div>" +
      "</div>" +
      '<div class="ic-drift-shifts">' + shiftHtml + "</div>";

    out.querySelectorAll(".ic-drift-chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        const artist = btn.getAttribute("data-artist");
        openDrilldown(
          "Taste Drift · " + artist,
          artist + " shifted in share between " + periodA + " and " + periodB + ".",
          "Compare my listening to " + artist + " across " + periodA + " vs " + periodB + " and suggest similar tracks."
        );
      });
    });
  }

  async function loadAll() {
    try {
      const resp = await fetch(
        "/api/insights/taste-drift?period_a=" + encodeURIComponent(periodA) + "&period_b=" + encodeURIComponent(periodB),
        { headers: { Accept: "application/json" } }
      );
      if (!resp.ok) return;
      const data = await resp.json();
      renderHeatmap(data.heatmap || []);
      renderRadar(data.radar_a || {}, data.radar_b || {});
      renderDrift(data);
    } catch {
      /* fail gracefully */
    }
  }

  const selA = document.getElementById("ic-drift-a");
  const selB = document.getElementById("ic-drift-b");
  if (selA) {
    selA.addEventListener("change", () => {
      periodA = selA.value;
      loadAll();
    });
  }
  if (selB) {
    selB.addEventListener("change", () => {
      periodB = selB.value;
      loadAll();
    });
  }

  loadAll();
})();
