#!/usr/bin/env python3
"""Live chatbox verification: focus mode, verbose log, adaptive suggestions.

Runs against a live server on desktop and mobile viewports and prints one
JSON report. Exits non-zero if any hard check fails.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from playwright.sync_api import sync_playwright  # noqa: E402

try:
    from tests.e2e.conftest import chromium_executable  # noqa: E402
except Exception:  # pragma: no cover

    def chromium_executable():  # type: ignore
        return None


VIEWPORTS = {
    "desktop": {"width": 1440, "height": 900},
    "mobile": {"width": 390, "height": 844},
}
CHIPS = ".chat-suggestions .suggestion-chip, .chat-followups .suggestion-chip"


def run_view(browser, base: str, name: str) -> dict:
    ctx = browser.new_context(viewport=VIEWPORTS[name])
    page = ctx.new_page()
    console: list[str] = []
    page.on("console", lambda m: console.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: console.append(f"pageerror: {e}"))
    out: dict = {"viewport": name}
    page.goto(base + "/chat", wait_until="domcontentloaded", timeout=30000)
    page.wait_for_timeout(1500)

    # welcome chips + refresh
    before = page.locator(CHIPS).all_inner_texts()
    out["chips_before"] = before[:4]
    refresh = page.locator('[data-chat-role="suggestions-refresh"]')
    if refresh.count():
        refresh.first.click(timeout=3000)
        page.wait_for_timeout(1500)
        out["chips_after_refresh"] = page.locator(CHIPS).all_inner_texts()[:4]

    # focus mode geometry
    focus = page.locator('[data-chat-role="focus-toggle"]')
    out["focus_button"] = focus.count() > 0
    if focus.count():
        focus.first.click()
        page.wait_for_timeout(400)
        out["focus_on"] = page.evaluate(
            "document.body.classList.contains('chat-focus-mode')"
        )
        out["focus_geometry"] = page.evaluate(
            """(() => {
              const vw = window.innerWidth, vh = window.innerHeight;
              const l = document.querySelector('.chat-layout').getBoundingClientRect();
              const hidden = ['.app-header', '.sidebar', '.tabbar', '.mini-player', '.hero', '.app-footer']
                .filter(s => { const el = document.querySelector(s); return el && getComputedStyle(el).display !== 'none' && el.getBoundingClientRect().height > 0; });
              const vis = s => { const el = document.querySelector(s); if (!el) return false; const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
              return {
                vw, vh, layout: {x: Math.round(l.x), y: Math.round(l.y), w: Math.round(l.width), h: Math.round(l.height)},
                fills: l.width >= vw - 2 && l.height >= vh - 2,
                chrome_visible: hidden,
                model_visible: vis('[data-chat-role="config-model"]'),
                reasoning_visible: vis('[data-chat-role="reasoning-quick"]'),
                input_visible: vis('#chat-input'),
                focus_toggle_visible: vis('[data-chat-role="focus-toggle"]'),
                composer_visible: vis('[data-chat-role="composer"]'),
              };
            })()"""
        )

    # verbose toggle
    verbose = page.locator('[data-chat-role="verbose-toggle"]')
    if verbose.count():
        verbose.first.click()
        page.wait_for_timeout(200)
        out["verbose_panel_visible"] = page.locator(
            '[data-chat-role="debug"]'
        ).is_visible()

    # live turn
    before_followups = page.locator(CHIPS).all_inner_texts()
    page.fill("#chat-input", "What are my top 3 artists this month?")
    page.keyboard.press("Enter")
    t0 = time.time()
    for _ in range(120):
        page.wait_for_timeout(500)
        done = page.evaluate(
            """(() => {
              const bubbles = document.querySelectorAll('.chat-msg');
              const last = bubbles[bubbles.length - 1];
              if (!last) return false;
              return !!last.querySelector('[data-chat-role="turn-telemetry"]')
                || !!last.querySelector('.chat-telemetry')
                || last.textContent.indexOf('timed out') >= 0
                || last.textContent.indexOf('could not') >= 0;
            })()"""
        )
        if done:
            break
    out["turn_elapsed"] = round(time.time() - t0, 1)
    page.wait_for_timeout(2500)
    out["verbose_rows"] = page.locator(".chat-debug-row").count()
    out["answer_tail"] = page.locator("#chat-messages").inner_text()[-260:]
    followups = page.locator(".chat-followups .suggestion-chip")
    out["followups_after"] = (
        followups.all_inner_texts()[:6] if followups.count() else []
    )
    out["followups_changed"] = out["followups_after"] != before_followups
    out["density"] = page.evaluate(
        """(() => {
          const r = s => { const e = document.querySelector(s); if (!e) return null; const b = e.getBoundingClientRect(); return Math.round(b.height); };
          return {
            composer: r('.chat-composer'),
            messages: r('.chat-messages'),
            input: r('#chat-input'),
            overflowX: document.documentElement.scrollWidth > innerWidth + 1,
          };
        })()"""
    )

    # leave focus with Escape (desktop) / button (all)
    if page.evaluate("document.body.classList.contains('chat-focus-mode')"):
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
        out["focus_exited_esc"] = not page.evaluate(
            "document.body.classList.contains('chat-focus-mode')"
        )

    # Leave and return: the same conversation must come back untouched.
    count_before_reload = page.locator(".chat-msg").count()
    page.reload(wait_until="domcontentloaded")
    page.wait_for_timeout(1800)
    out["messages_before_reload"] = count_before_reload
    out["messages_after_reload"] = page.locator(".chat-msg").count()
    out["persisted_after_reload"] = (
        out["messages_after_reload"] == count_before_reload
        and count_before_reload > 0
    )

    # Clear -> empty, and still empty after a reload.
    clear = page.locator('[data-chat-role="clear-thread"]')
    if clear.count():
        clear.first.click()
        page.wait_for_timeout(800)
        out["messages_after_clear"] = page.locator(".chat-msg").count()
        page.reload(wait_until="domcontentloaded")
        page.wait_for_timeout(1500)
        out["messages_after_clear_reload"] = page.locator(".chat-msg").count()
        out["clear_persisted"] = (
            out["messages_after_clear"] == 0
            and out["messages_after_clear_reload"] == 0
        )

    out["console_errors"] = console[-6:]
    ctx.close()
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8765")
    ap.add_argument("--out", default=str(ROOT / "audit" / "harness" / "chatbox.json"))
    args = ap.parse_args()
    exe = chromium_executable()
    report: dict = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=exe, headless=True)
        for name in ("desktop", "mobile"):
            report[name] = run_view(browser, args.base, name)
        browser.close()
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    ok = True
    for name, r in report.items():
        geo = r.get("focus_geometry", {})
        checks = {
            "focus_on": r.get("focus_on") is True,
            "fills_viewport": geo.get("fills") is True,
            "no_chrome": not geo.get("chrome_visible"),
            "model_visible": geo.get("model_visible") is True,
            "reasoning_visible": geo.get("reasoning_visible") is True,
            "input_visible": geo.get("input_visible") is True,
            "verbose_panel": r.get("verbose_panel_visible") is True,
            "verbose_rows": (r.get("verbose_rows") or 0) > 0,
            "followups_after": len(r.get("followups_after") or []) >= 3,
            "persisted_after_reload": r.get("persisted_after_reload") is True,
            "clear_persisted": r.get("clear_persisted") is True,
            "no_overflow_x": (r.get("density") or {}).get("overflowX") is False,
            "composer_compact": ((r.get("density") or {}).get("composer") or 999) <= 130,
        }
        bad = [k for k, v in checks.items() if not v]
        if bad:
            ok = False
            print(f"FAIL {name}: {bad}", file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
