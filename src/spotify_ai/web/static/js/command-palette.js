/* v0.2 · Global Command Palette (Cmd/Ctrl+K).
 *
 * One keystroke jumps to any route, artist or track (via /api/search), or runs
 * a chat command.  Route jumps are static (no network); artist/track hits come
 * from the shared catalogue search endpoint and are debounced.
 */
(() => {
  "use strict";

  const ROUTES = [
    { label: "Chat", hint: "/", href: "/", icon: "◌" },
    { label: "Dashboard", hint: "/dashboard", href: "/dashboard", icon: "▦" },
    { label: "Playlists Studio", hint: "/playlists", href: "/playlists", icon: "▤" },
    { label: "Library", hint: "/library", href: "/library", icon: "▤" },
    { label: "Liked Songs", hint: "/library/liked", href: "/library/liked", icon: "♥" },
    { label: "Insights", hint: "/insights", href: "/insights", icon: "▥" },
    { label: "Explore", hint: "/explore", href: "/explore", icon: "◎" },
    { label: "Visualizer", hint: "/visualizer", href: "/visualizer", icon: "≋" },
    { label: "History", hint: "/history", href: "/history", icon: "◷" },
    { label: "Discover", hint: "/discover", href: "/discover", icon: "✦" },
    { label: "Recommend", hint: "/recommend", href: "/recommend", icon: "★" },
    { label: "Cultural", hint: "/cultural", href: "/cultural", icon: "⊕" },
    { label: "Quiz", hint: "/quiz", href: "/quiz", icon: "?" },
    { label: "Memory", hint: "/memory", href: "/memory", icon: "◉" },
    { label: "Blend", hint: "/compatibility", href: "/compatibility", icon: "◍" },
    { label: "System Status", hint: "/system-status", href: "/system-status", icon: "◈" },
    { label: "Digest", hint: "/digest", href: "/digest", icon: "▧" },
    { label: "Jobs", hint: "/jobs", href: "/jobs", icon: "▩" },
    { label: "Settings", hint: "/settings", href: "/settings", icon: "⚙" },
  ];

  const COMMANDS = [
    {
      label: "Ask about your music",
      hint: "Open the chat sheet",
      icon: "◌",
      run: () => {
        const chat = document.getElementById("chat-sheet-open");
        if (chat) chat.click();
        else window.location.href = "/";
      },
    },
    {
      label: "Open Chat page",
      hint: "/",
      icon: "→",
      run: () => {
        window.location.href = "/";
      },
    },
    {
      label: "Toggle sidebar",
      hint: "Collapse / expand navigation",
      icon: "⇤",
      available: () => !!document.getElementById("sidebar-collapse"),
      run: () => {
        const btn = document.getElementById("sidebar-collapse");
        if (btn) btn.click();
      },
    },
  ];

  const backdrop = document.querySelector("[data-command-palette]");
  if (!backdrop) return;
  const input = backdrop.querySelector("[data-command-palette-input]");
  const resultsEl = backdrop.querySelector("#command-palette-results");
  const backdrops = backdrop;

  let items = [];
  let active = -1;
  let searchController = null;
  let searchTimer = 0;
  let searchResults = [];

  function normalize(text) {
    return String(text || "")
      .toLowerCase()
      .trim();
  }

  function isOpen() {
    return !backdrops.hidden;
  }

  function setActive(index) {
    active = index;
    const nodes = resultsEl.querySelectorAll(".cmd-palette-item");
    nodes.forEach((node, i) => {
      const on = i === active;
      node.classList.toggle("is-active", on);
      node.setAttribute("aria-selected", on ? "true" : "false");
      if (on) node.scrollIntoView({ block: "nearest" });
    });
  }

  function render() {
    const term = normalize(input.value);
    const routeHits = ROUTES.filter(
      (r) => !term || normalize(r.label).includes(term) || normalize(r.hint).includes(term),
    ).slice(0, term ? 6 : 8);
    const commandHits = COMMANDS.filter(
      (c) =>
        (!c.available || c.available()) &&
        (!term || normalize(c.label).includes(term) || normalize(c.hint).includes(term)),
    );
    const external = term ? searchResults : [];

    items = [
      ...commandHits.map((c) => ({ ...c, group: "Commands" })),
      ...routeHits.map((r) => ({ ...r, group: "Navigate" })),
      ...external.map((h) => ({ ...h, group: "Music" })),
    ];

    resultsEl.textContent = "";
    if (!items.length) {
      const empty = document.createElement("p");
      empty.className = "cmd-palette-empty";
      empty.textContent = term
        ? 'No matches for "' + input.value.trim() + '".'
        : "Start typing to search pages and music.";
      resultsEl.appendChild(empty);
      active = -1;
      return;
    }

    let group = "";
    items.forEach((item, index) => {
      if (item.group !== group) {
        group = item.group;
        const heading = document.createElement("div");
        heading.className = "cmd-palette-group";
        heading.textContent = group;
        resultsEl.appendChild(heading);
      }
      const row = document.createElement("button");
      row.type = "button";
      row.className = "cmd-palette-item";
      row.setAttribute("role", "option");
      row.setAttribute("aria-selected", "false");
      row.dataset.index = String(index);

      const icon = document.createElement("span");
      icon.className = "cmd-palette-icon";
      icon.textContent = item.icon || "♪";
      const text = document.createElement("span");
      text.className = "cmd-palette-text";
      const label = document.createElement("span");
      label.className = "cmd-palette-label";
      label.textContent = item.label || item.name;
      const hint = document.createElement("span");
      hint.className = "cmd-palette-sub";
      hint.textContent = item.subtitle || item.hint || "";
      text.appendChild(label);
      if (hint.textContent) text.appendChild(hint);
      row.appendChild(icon);
      row.appendChild(text);

      row.addEventListener("mousemove", () => setActive(index));
      row.addEventListener("click", () => {
        activate(index);
      });
      resultsEl.appendChild(row);
    });
    setActive(items.length ? 0 : -1);
  }

  function activate(index) {
    const item = items[index];
    if (!item) return;
    close();
    if (typeof item.run === "function") {
      item.run();
    } else if (item.href) {
      window.location.href = item.href;
    } else if (item.spotifyHref) {
      window.open(item.spotifyHref, "_blank", "noopener");
    }
  }

  function fetchMusic(term) {
    if (!term) {
      searchResults = [];
      render();
      return;
    }
    if (searchController) searchController.abort();
    searchController = new AbortController();
    fetch("/api/search?q=" + encodeURIComponent(term) + "&limit=8", {
      signal: searchController.signal,
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    })
      .then((res) => (res.ok ? res.json() : []))
      .then((hits) => {
        if (normalize(input.value) !== term) return;
        const rows = Array.isArray(hits) ? hits : (hits && hits.results) || [];
        searchResults = rows.map((hit) => {
          const kind = hit.kind || "track";
          let href = null;
          if (kind === "artist" && hit.id) href = "/artist/" + hit.id;
          else if (kind === "track" && hit.id) href = "/track/" + hit.id;
          else if (kind === "playlist" && hit.id) href = "/playlist/" + hit.id;
          const spotifyHref = hit.spotify_id
            ? "https://open.spotify.com/" + kind + "/" + hit.spotify_id
            : "https://open.spotify.com/search/" + encodeURIComponent(hit.name || "");
          return {
            label: hit.name || "",
            hint: hit.subtitle || hit.artist_name || kind,
            icon: kind === "artist" ? "☺" : kind === "playlist" ? "▤" : "♪",
            kind,
            href: href,
            spotifyHref: href ? null : spotifyHref,
          };
        });
        render();
      })
      .catch(() => {
        /* aborted or offline: keep local route/command matches */
      });
  }

  function open() {
    if (isOpen()) return;
    backdrop.hidden = false;
    document.body.classList.add("cmd-palette-open");
    input.value = "";
    searchResults = [];
    render();
    input.focus();
  }

  function close() {
    if (!isOpen()) return;
    backdrop.hidden = true;
    document.body.classList.remove("cmd-palette-open");
    input.blur();
  }

  document.addEventListener("keydown", (event) => {
    const key = event.key ? event.key.toLowerCase() : "";
    if ((event.metaKey || event.ctrlKey) && key === "k") {
      event.preventDefault();
      event.stopPropagation();
      if (isOpen()) close();
      else open();
      return;
    }
    if (event.key === "Escape" && isOpen()) {
      event.preventDefault();
      event.stopPropagation();
      close();
      return;
    }
    if (!isOpen()) return;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      if (!items.length) return;
      setActive((active + 1) % items.length);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      if (!items.length) return;
      setActive((active - 1 + items.length) % items.length);
    } else if (event.key === "Enter") {
      event.preventDefault();
      if (active >= 0) activate(active);
    }
  });

  document.addEventListener("click", (event) => {
    const target = event.target;
    if (!target || typeof target.closest !== "function") return;
    if (target.closest("[data-command-palette-open]")) {
      event.preventDefault();
      open();
      return;
    }
    if (target === backdrop) close();
  });

  input.addEventListener("input", () => {
    render();
    window.clearTimeout(searchTimer);
    const term = normalize(input.value);
    searchTimer = window.setTimeout(() => fetchMusic(term), 180);
  });
})();
