/* Listening Clock — Local | UTC toggle.
 *
 * The server renders UTC (clock.timezone) and embeds the 24 UTC hour buckets
 * in data-utc-hours.  On load this script converts those buckets to the
 * browser's own timezone by default, so "you press play most at HH:00" is a
 * statement about the reader's wall clock.  The compact Local | UTC pill in
 * the card header switches views; the choice is remembered in localStorage.
 */
(() => {
  "use strict";

  const STORAGE_KEY = "spotify_clock_tz";
  const SLOT_W = 27.8;
  const SIGN = "\u2212"; // minus sign for the provenance note

  function localZone() {
    try {
      const tz = Intl.DateTimeFormat().resolvedOptions().timeZone || "Local";
      if (tz === "UTC" || tz === "Etc/UTC") return "Local";
      return tz;
    } catch (err) {
      return "Local";
    }
  }

  function localShiftHours() {
    // Convert the UTC offset in minutes to a whole-hour bucket shift.
    const minutes = -new Date().getTimezoneOffset();
    return Math.round(minutes / 60);
  }

  function render(root, utcPlays, mode) {
    const isUtc = mode === "utc";
    const shift = isUtc ? 0 : localShiftHours();
    const zone = isUtc ? "UTC" : localZone();

    const shifted = [];
    for (let hour = 0; hour < 24; hour += 1) {
      shifted.push(Number(utcPlays[((hour - shift) % 24 + 24) % 24] || 0));
    }
    const peakPlays = Math.max.apply(null, shifted.concat([0]));
    const peakHour = shifted.indexOf(peakPlays);

    const svg = root.querySelector(".listening-clock-svg");
    if (!svg) return;
    const bars = svg.querySelectorAll(".listening-clock-bar");
    bars.forEach((bar, index) => {
      const hour = index;
      const plays = shifted[index];
      const maxPlays = peakPlays || 1;
      const barH = Math.round((plays / maxPlays) * 125 * 10) / 10;
      const barY = 145 - barH;
      const isPeak = plays === peakPlays && peakPlays > 0;
      bar.setAttribute("data-hour", String(hour));
      bar.setAttribute("data-plays", String(plays));
      bar.setAttribute("data-is-peak", isPeak ? "true" : "false");
      bar.setAttribute("y", barY.toFixed(1));
      bar.setAttribute("height", barH.toFixed(1));
      bar.setAttribute("fill", isPeak ? "var(--accent)" : "var(--bg-input)");
      bar.setAttribute("opacity", isPeak ? "1.0" : "0.8");
      bar.classList.toggle("listening-clock-peak", isPeak);
      let title = bar.querySelector("title");
      if (!title) {
        title = document.createElementNS("http://www.w3.org/2000/svg", "title");
        bar.appendChild(title);
      }
      const hh = String(hour).padStart(2, "0");
      title.textContent =
        hh + ":00: " + plays.toLocaleString() + " plays" + (isPeak ? " (Peak)" : "");
    });

    // Hour labels are emitted only for every third hour; rewrite text per x slot.
    svg.querySelectorAll("text").forEach((label) => {
      const x = parseFloat(label.getAttribute("x") || "0");
      const slot = Math.round((x - 18 - 36) / SLOT_W);
      if (slot < 0 || slot > 23 || slot % 3 !== 0) return;
      const plays = shifted[slot];
      const isPeak = plays === peakPlays && peakPlays > 0;
      label.setAttribute("fill", isPeak ? "var(--accent)" : "var(--text-secondary)");
      label.setAttribute(
        "font-weight",
        isPeak ? "var(--font-weight-bold)" : "var(--font-weight-regular)",
      );
    });

    const sentence = root.querySelector('[data-testid="listening-clock-sentence"]');
    const peakHourSpan = root.querySelector(".listening-clock-peak-hour");
    const peakCount = root.querySelector(".listening-clock-peak-count");
    const tzLabel = root.querySelector('[data-testid="listening-clock-tz"]');
    const hh = String(peakHour).padStart(2, "0");
    if (sentence) sentence.textContent = "You press play most at " + hh + ":00";
    if (peakHourSpan) peakHourSpan.textContent = hh + ":00";
    if (peakCount) peakCount.textContent = peakPlays.toLocaleString();
    if (tzLabel) tzLabel.textContent = "(" + zone + ")";

    root.setAttribute("data-peak-hour", String(peakHour));
    root.setAttribute("data-peak-plays", String(peakPlays));
    root.setAttribute("data-timezone", zone);

    const note = root.querySelector('[data-testid="chart-provenance"] .chart-provenance-fact');
    const allFacts = root.querySelectorAll(
      '[data-testid="chart-provenance"] .chart-provenance-fact',
    );
    allFacts.forEach((fact) => {
      if (fact.textContent && fact.textContent.indexOf("all 24 hours of the day are plotted") !== -1) {
        fact.textContent =
          "all 24 hours of the day are plotted (" +
          zone +
          "); an hour the view has no row for is a measured zero, not a gap";
      }
    });
    void note;

    root.querySelectorAll("[data-clock-tz]").forEach((btn) => {
      const active = btn.getAttribute("data-clock-tz") === mode;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-pressed", active ? "true" : "false");
    });
  }

  function init() {
    const root = document.getElementById("listening-clock");
    if (!root) return;
    let utcPlays;
    try {
      utcPlays = JSON.parse(root.getAttribute("data-utc-hours") || "[]");
    } catch (err) {
      return;
    }
    if (!Array.isArray(utcPlays) || utcPlays.length !== 24) return;

    // If the server already rendered a non-UTC zone, leave its data as-is for
    // the UTC baseline by deriving UTC from the embedded values is impossible;
    // the route renders UTC so this is the common path.
    let stored = "local";
    try {
      stored = localStorage.getItem(STORAGE_KEY) || "local";
    } catch (err) {
      stored = "local";
    }
    const mode = stored === "utc" ? "utc" : "local";
    render(root, utcPlays, mode);

    root.querySelectorAll("[data-clock-tz]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const next = btn.getAttribute("data-clock-tz") === "utc" ? "utc" : "local";
        try {
          localStorage.setItem(STORAGE_KEY, next);
        } catch (err) {
          /* storage may be disabled */
        }
        render(root, utcPlays, next);
      });
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
