"""Track B · UI/UX accessibility, broken <img> markup, EME guard, and copy polish.

Covers the five Track B deliverables from
``docs/UI_UX_PERFORMANCE_DATA_AUDIT_AND_AGENTIC_ROADMAP.md``:

1. Explicit ``aria-label`` and ``title`` on ``.ui-track-action-queue`` and all
   track-row action buttons in ``templates/_macros.html``.
2. Accurate singular/plural play counts (``"1 play"`` vs ``"N plays"``) in
   ``plural_plays`` and key track/genre/artist/digest/session templates.
3. Valid 1x1 transparent SVG placeholder ``src`` on ``#mp-art``, ``#pd-art``,
   and ``[data-chat-player-role="art"]`` (never bare ``<img>`` without ``src``
   and never ``removeAttribute("src")`` in JS).
4. EME capability guard (``requestMediaKeySystemAccess``) and 429/rate_limited
   exponential backoff in ``player.js``, plus deduplicated boot state fetch in
   ``chat-player.js``.
5. Touch-target floor (``>= 44px`` via ``var(--tap-min)``) and anti-zoom input
   font-size (``max(16px, 1rem)``) under mobile/coarse media queries in
   ``components.css``.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from jinja2 import Environment, FileSystemLoader

from spotify_ai.web import pages
from spotify_ai.web.deep_links import TEMPLATE_GLOBALS

WEB_DIR = Path(pages.__file__).resolve().parent
TEMPLATES_DIR = WEB_DIR / "templates"
PARTIALS_DIR = TEMPLATES_DIR / "partials"
STATIC_DIR = WEB_DIR / "static"
PLAYER_JS = STATIC_DIR / "js" / "player.js"
CHAT_PLAYER_JS = STATIC_DIR / "js" / "chat-player.js"
COMPONENTS_CSS = STATIC_DIR / "css" / "components.css"
MINI_PLAYER_HTML = PARTIALS_DIR / "_mini_player.html"
CHAT_PLAYER_HTML = PARTIALS_DIR / "_chat_player.html"

TRANSPARENT_SVG_PREFIX = "data:image/svg+xml,"
IMG_TAG_RE = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
BUTTON_RE = re.compile(r"<button\b(?P<attrs>[^>]*)>(?P<body>.*?)</button>", re.DOTALL)


def _jinja_env() -> Environment:
    env = Environment(loader=FileSystemLoader(str(TEMPLATES_DIR)), autoescape=True)
    env.globals.update(TEMPLATE_GLOBALS)
    return env


def _render_macro(source: str, **context: Any) -> str:
    env = _jinja_env()
    return env.from_string(source).render(**context)


class TestTrackActionAccessibility:
    """Every button emitted by track_actions() carries a clear accessible name."""

    def test_queue_button_has_aria_label_and_title(self) -> None:
        html = _render_macro(
            "{% from '_macros.html' import track_actions with context %}"
            "{{ track_actions(track, queue_enabled=true) }}",
            track={
                "name": "Windowlicker",
                "artist_name": "Aphex Twin",
                "spotify_id": "4uLU6hMCjMI75M1A2tKUQC",
            },
        )
        queue_match = re.search(
            r"<button\b[^>]*class=\"[^\"]*ui-track-action-queue[^\"]*\"[^>]*>",
            html,
        )
        assert queue_match is not None
        tag = queue_match.group(0)
        assert 'aria-label="Add Windowlicker by Aphex Twin to queue"' in tag
        assert 'title="Add to queue"' in tag

    def test_queue_button_fallback_label_when_track_name_missing(self) -> None:
        html = _render_macro(
            "{% from '_macros.html' import track_actions with context %}"
            "{{ track_actions(track, queue_enabled=true) }}",
            track={"name": "", "artist_name": ""},
        )
        queue_match = re.search(
            r"<button\b[^>]*class=\"[^\"]*ui-track-action-queue[^\"]*\"[^>]*>",
            html,
        )
        assert queue_match is not None
        assert 'aria-label="Add track to queue"' in queue_match.group(0)

    @pytest.mark.parametrize("queue_enabled", [False, True])
    def test_every_button_in_track_actions_has_accessible_name(
        self, queue_enabled: bool
    ) -> None:
        html = _render_macro(
            "{% from '_macros.html' import track_actions with context %}"
            "{{ track_actions(track, queue_enabled=enabled) }}",
            track={"name": "Xtal", "artist_name": "Aphex Twin"},
            enabled=queue_enabled,
        )
        buttons = list(BUTTON_RE.finditer(html))
        assert len(buttons) >= (3 if queue_enabled else 2)
        for match in buttons:
            attrs = match.group("attrs")
            visible_text = re.sub(r"<[^>]+>", "", match.group("body")).strip()
            has_aria = bool(re.search(r'aria-label="[^"]+"', attrs))
            assert has_aria or bool(visible_text), (
                f"Unlabeled <button> in track_actions: {match.group(0)}"
            )


class TestPlayCountPluralization:
    """Singular counts render '1 play', never '1 plays'."""

    @pytest.mark.parametrize(
        ("count", "expected"),
        [(0, "0 plays"), (1, "1 play"), (2, "2 plays"), (42, "42 plays")],
    )
    def test_plural_plays_macro(self, count: int, expected: str) -> None:
        rendered = _render_macro(
            "{% from '_macros.html' import plural_plays %}{{ plural_plays(n) }}",
            n=count,
        )
        assert rendered == expected

    def test_genres_partial_pluralizes_singular_play(self) -> None:
        env = _jinja_env()
        template = env.get_template("partials/_genres.html")
        html = template.render(
            genres=[
                {"genre": "ambient", "plays": 1, "percentage": 25.0},
                {"genre": "idm", "plays": 3, "percentage": 75.0},
            ],
            db_offline=False,
        )
        assert "1 play</span>" in html
        assert "1 plays</span>" not in html
        assert "3 plays</span>" in html

    @pytest.mark.parametrize(
        "rel_path",
        [
            "explore.html",
            "artist.html",
            "digest.html",
            "session.html",
            "partials/_genres.html",
        ],
    )
    def test_templates_use_conditional_pluralization_for_plays(
        self, rel_path: str
    ) -> None:
        source = (TEMPLATES_DIR / rel_path).read_text(encoding="utf-8")
        assert 'play{{ "" if ' in source


class TestBrokenImgPrevention:
    """Player art <img> elements always carry a valid inline SVG placeholder src."""

    @pytest.mark.parametrize("path", [MINI_PLAYER_HTML, CHAT_PLAYER_HTML])
    def test_player_partials_never_emit_img_without_src(self, path: Path) -> None:
        html = path.read_text(encoding="utf-8")
        imgs = IMG_TAG_RE.findall(html)
        assert imgs, f"Expected at least one <img> tag in {path.name}"
        for tag in imgs:
            match = re.search(r'src="([^"]+)"', tag)
            assert match is not None, f"<img> missing src in {path.name}: {tag}"
            assert match.group(1).startswith(TRANSPARENT_SVG_PREFIX)

    @pytest.mark.parametrize("script_path", [PLAYER_JS, CHAT_PLAYER_JS])
    def test_player_scripts_never_remove_img_src_attribute(
        self, script_path: Path
    ) -> None:
        text = script_path.read_text(encoding="utf-8")
        assert 'removeAttribute("src")' not in text
        assert "removeAttribute('src')" not in text
        assert TRANSPARENT_SVG_PREFIX in text


class TestPlayerJsEmeAndBackoff:
    """player.js guards EME and backs off on 429/rate_limited; chat-player deduplicates boot."""

    @pytest.mark.parametrize("script_path", [PLAYER_JS, CHAT_PLAYER_JS])
    def test_player_scripts_pass_node_syntax_check(self, script_path: Path) -> None:
        node = shutil.which("node")
        if node is None:
            pytest.skip("node is not installed")
        result = subprocess.run(
            [node, "--check", str(script_path)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, (
            f"{script_path.name} failed check: {result.stderr}"
        )

    def test_chat_player_delegates_boot_probe_to_hermes_player(self) -> None:
        script = CHAT_PLAYER_JS.read_text(encoding="utf-8")
        assert "window.HermesPlayer.refresh()" in script

    def test_player_js_eme_guard_and_rate_limit_backoff_behavior(self) -> None:
        node = shutil.which("node")
        if node is None:
            pytest.skip("node is not installed")

        harness = r"""
const fs = require("fs");
const vm = require("vm");

const scriptPath = process.argv[1];
const code = fs.readFileSync(scriptPath, "utf8");

let fetchCalls = [];
let createdScripts = [];
let emeCalled = 0;

function makeEl(id) {
  return {
    id,
    hidden: false,
    textContent: "",
    src: "",
    style: {},
    value: "0",
    disabled: false,
    attributes: {},
    classList: {
      toggle() {},
      add() {},
      remove() {}
    },
    setAttribute(k, v) { this.attributes[k] = String(v); },
    getAttribute(k) { return this.attributes[k] || null; },
    removeAttribute(k) { delete this.attributes[k]; },
    addEventListener() {},
    querySelector() { return null; },
    querySelectorAll() { return []; }
  };
}

const elements = {
  "mini-player": makeEl("mini-player"),
  "mp-art": makeEl("mp-art"),
  "mp-art-fallback": makeEl("mp-art-fallback"),
  "pd-art": makeEl("pd-art"),
  "pd-art-fallback": makeEl("pd-art-fallback"),
  "pd-sdk": makeEl("pd-sdk"),
  "pd-reason": makeEl("pd-reason")
};

const document = {
  readyState: "complete",
  visibilityState: "visible",
  body: {
    classList: { add() {}, remove() {} },
    appendChild() {},
    contains() { return false; }
  },
  head: {
    appendChild(el) { createdScripts.push(el.src); }
  },
  getElementById(id) { return elements[id] || null; },
  querySelector() { return null; },
  querySelectorAll() { return []; },
  createElement(tag) { return { tagName: tag.toUpperCase(), src: "" }; },
  addEventListener() {}
};

const windowObj = {
  document,
  addEventListener() {},
  dispatchEvent() {},
  setInterval() { return 1; },
  setTimeout() { return 1; },
  clearTimeout() {},
  fetch(url) {
    fetchCalls.push(url);
    if (url.includes("/api/spotify/player/state")) {
      return Promise.resolve({
        ok: true,
        status: 200,
        headers: { get() { return null; } },
        json() {
          return Promise.resolve({
            connected: true,
            available: false,
            is_playing: false,
            reason: "rate_limited",
            retry_after_seconds: 60,
            detail: "Rate limited"
          });
        }
      });
    }
    if (url.includes("/api/spotify/player/token")) {
      return Promise.resolve({
        ok: true,
        status: 200,
        headers: { get() { return null; } },
        json() {
          return Promise.resolve({
            token: "tok",
            sdk: { enabled: true }
          });
        }
      });
    }
    return Promise.resolve({
      ok: true,
      status: 200,
      headers: { get() { return null; } },
      json() { return Promise.resolve({}); }
    });
  }
};

const navigatorObj = {
  requestMediaKeySystemAccess() {
    emeCalled += 1;
    return Promise.reject(new Error("No supported keysystem was found."));
  }
};

const context = vm.createContext({
  window: windowObj,
  document,
  navigator: navigatorObj,
  console,
  Date,
  Math,
  Promise,
  Object,
  Array,
  String,
  Number,
  Boolean,
  encodeURIComponent,
  CustomEvent: function (name, init) { this.name = name; this.detail = init && init.detail; }
});
windowObj.window = windowObj;

vm.runInContext(code, context);

(async () => {
  // Let boot promises settle (initial poll + maybeStartSDK EME probe)
  await new Promise((r) => setTimeout(r, 30));

  const stateCallsAfterBoot = fetchCalls.filter((u) => u.includes("/player/state")).length;
  const isRateLimitedAfterBoot = windowObj.HermesPlayer.isRateLimited();

  // Second poll during cooldown must be skipped without hitting fetch
  const skippedRes = await windowObj.HermesPlayer.refresh(false);
  const stateCallsAfterSecondPoll = fetchCalls.filter((u) => u.includes("/player/state")).length;

  // EME probe failed -> SDK script must NOT be injected
  const emeSupported = await windowObj.HermesPlayer.checkEmeSupport();

  console.log(JSON.stringify({
    stateCallsAfterBoot,
    isRateLimitedAfterBoot,
    skipped: Boolean(skippedRes && skippedRes.skipped && skippedRes.rateLimited),
    stateCallsAfterSecondPoll,
    emeCalled,
    emeSupported,
    createdScripts,
    sdkNote: elements["pd-sdk"].textContent,
    mpArtSrc: elements["mp-art"].src
  }));
})();
"""
        result = subprocess.run(
            [node, "-e", harness, str(PLAYER_JS)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, f"Node harness failed: {result.stderr}"
        data = json.loads(result.stdout.strip())
        assert data["stateCallsAfterBoot"] == 1
        assert data["isRateLimitedAfterBoot"] is True
        assert data["skipped"] is True
        assert data["stateCallsAfterSecondPoll"] == 1
        assert data["emeCalled"] >= 1
        assert data["emeSupported"] is False
        assert data["createdScripts"] == []
        assert "DRM/EME unsupported" in data["sdkNote"]
        assert data["mpArtSrc"].startswith(TRANSPARENT_SVG_PREFIX)


class TestMobileTouchTargetsAndInputsCss:
    """components.css enforces >=16px inputs and >=44px tap targets on touch/mobile."""

    def test_components_css_declares_touch_input_font_size_and_tap_floor(self) -> None:
        css = COMPONENTS_CSS.read_text(encoding="utf-8")
        assert "@media (max-width: 768px), (pointer: coarse)" in css
        assert "font-size: max(16px, 1rem);" in css
        assert ".ui-track-action-queue" in css
        assert "min-height: var(--tap-min);" in css
        assert "min-width: var(--tap-min);" in css
