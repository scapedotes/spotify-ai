#!/usr/bin/env python3
"""Interactive QA harness for SpotRecap.

Commands:
  crawl   --base URL --viewport mobile|desktop  visit every user-facing route,
          record console/page/network errors, overflow, control inventory,
          screenshots, and write JSON.
  interact --base URL (local)                    exercise key interactive flows:
          chat (live SSE + suggestions refresh), memory, discover, player,
          navigation, model picker, focus/verbose toggles.
  summarize --in DIR                              print compact markdown report.

This file is self-contained (no repo imports beyond tests/e2e/conftest for the
Chromium path). Outputs go under audit/harness/ by default.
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


ROUTES = [
    "/",
    "/chat",
    "/library",
    "/insights",
    "/year-in-review",
    "/explore",
    "/visualizer",
    "/history",
    "/time-machine",
    "/discover",
    "/discover/similar",
    "/discover/discography",
    "/discover/genres",
    "/discover/unknown",
    "/discover/releases",
    "/recommend",
    "/cultural",
    "/quiz",
    "/memory",
    "/compatibility",
    "/system-status",
    "/digest",
    "/jobs",
    "/settings",
    "/track/1",
    "/artist/1",
]

VIEWPORTS = {
    "mobile": {"width": 390, "height": 844},
    "desktop": {"width": 1440, "height": 900},
}

AUDIT_JS = r"""
() => {
  const vis = (el) => {
    const cs = getComputedStyle(el);
    const r = el.getBoundingClientRect();
    return cs.display !== 'none' && cs.visibility !== 'hidden' && r.width > 2 && r.height > 2;
  };
  const label = (el) => (el.innerText || el.getAttribute('aria-label') || el.getAttribute('title') || el.getAttribute('name') || el.getAttribute('placeholder') || '').trim().replace(/\s+/g,' ').slice(0, 80);
  const controls = [...document.querySelectorAll('button,a[href],[role=button],input,select,textarea,summary')].filter(vis);
  const small = controls.filter(el => {
    const r = el.getBoundingClientRect();
    return r.width < 40 || r.height < 40;
  }).map(el => ({tag: el.tagName, label: label(el), w: Math.round(el.getBoundingClientRect().width), h: Math.round(el.getBoundingClientRect().height), html: (el.outerHTML || '').slice(0, 140)})).slice(0, 40);
  const overflowEls = [...document.querySelectorAll('body *')].filter(el => {
    if (!vis(el)) return false;
    const r = el.getBoundingClientRect();
    return r.right > window.innerWidth + 1 || r.left < -1;
  }).slice(0, 20).map(el => ({tag: el.tagName, cls: String(el.className).slice(0,60), label: label(el).slice(0,40), right: Math.round(el.getBoundingClientRect().right)}));
  const inputs = [...document.querySelectorAll('input,select,textarea')].filter(vis).map(el => ({tag: el.tagName, type: el.type||'', fs: parseFloat(getComputedStyle(el).fontSize), label: label(el)}));
  const noAria = [...document.querySelectorAll('button')].filter(el => vis(el) && !(el.innerText || '').trim() && !el.getAttribute('aria-label')).slice(0,20).map(el => el.id || String(el.className).slice(0,40));
  const btns = [...new Set(controls.filter(e => e.tagName === 'BUTTON').map(label).filter(Boolean))];
  return {
    title: document.title,
    sw: document.documentElement.scrollWidth,
    iw: window.innerWidth,
    sh: document.documentElement.scrollHeight,
    textLen: (document.body.innerText || '').trim().length,
    controls: controls.length,
    buttons: btns.length,
    buttonSample: btns.slice(0, 40),
    links: controls.filter(e=>e.tagName==='A').length,
    inputs: inputs.length,
    smallInputs: inputs.filter(i => i.fs < 16 && window.innerWidth <= 767).length,
    smallCount: small.length,
    small: small.slice(0, 15),
    overflowEls,
    noAria,
    dialogs: [...document.querySelectorAll('dialog,[role=dialog]')].filter(vis).length,
    screens: [...document.querySelectorAll('[id]')].filter(vis).map(e=>e.id).filter(Boolean).slice(0,60),
  };
}
"""


def _new_page(browser, viewport: str):
    vp = VIEWPORTS[viewport]
    mobile = viewport == "mobile"
    ctx = browser.new_context(
        viewport=vp,
        device_scale_factor=1.0,
        is_mobile=mobile,
        has_touch=mobile,
        user_agent=(
            "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Mobile Safari/537.36"
            if mobile
            else None
        ),
    )
    page = ctx.new_page()
    return ctx, page


def _attach(page, base: str, errors: dict):
    def on_console(m):
        if m.type == "error":
            errors["console"].append(m.text[:300])

    def on_pageerror(e):
        errors["page"].append(str(e)[:300])

    def on_response(r):
        if r.status >= 400 and (r.url.startswith(base) or "/api/" in r.url):
            errors["http"].append(
                f"{r.status} {r.request.method} {r.url.replace(base, '')[:160]}"
            )

    def on_requestfailed(r):
        errors["failed"].append(
            f"{r.method} {r.url.replace(base, '')[:140]} :: {str(r.failure)[:100]}"
        )

    page.on("console", on_console)
    page.on("pageerror", on_pageerror)
    page.on("response", on_response)
    page.on("requestfailed", on_requestfailed)


def cmd_crawl(args) -> int:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    exe = chromium_executable()
    report = {"base": args.base, "viewport": args.viewport, "pages": {}}
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=exe, headless=True)
        ctx, page = _new_page(browser, args.viewport)
        for path in args.routes or ROUTES:
            errors = {"console": [], "page": [], "http": [], "failed": []}
            _attach(page, args.base, errors)
            rec = {"path": path}
            t0 = time.time()
            try:
                resp = page.goto(
                    args.base + path, wait_until="domcontentloaded", timeout=30000
                )
                rec["status"] = resp.status if resp else None
                page.wait_for_timeout(args.settle_ms)
                rec["load_s"] = round(time.time() - t0, 2)
                rec.update(page.evaluate(AUDIT_JS))
                rec["overflow"] = rec["sw"] - rec["iw"]
                if args.shots and path in (
                    "/",
                    "/chat",
                    "/memory",
                    "/insights",
                    "/settings",
                    "/library",
                    "/discover",
                    "/recommend",
                    "/history",
                    "/time-machine",
                ):
                    shot = (
                        out
                        / f"{args.viewport}-{path.strip('/').replace('/', '-') or 'home'}.png"
                    )
                    page.screenshot(path=str(shot), full_page=False)
                    rec["screenshot"] = str(shot)
            except Exception as exc:  # noqa: BLE001
                rec["error"] = str(exc)[:300]
            rec["console_errors"] = errors["console"][-8:]
            rec["page_errors"] = errors["page"][-5:]
            rec["http_errors"] = errors["http"][-12:]
            rec["failed_requests"] = errors["failed"][-8:]
            report["pages"][path] = rec
            page.remove_listener(
                "console", page.listeners("console")[0]
            ) if False else None
            # fresh page per route so listeners never leak
            page.close()
            ctx.close()
            ctx, page = _new_page(browser, args.viewport)
        ctx.close()
        browser.close()
    dest = out / f"crawl-{args.viewport}.json"
    dest.write_text(json.dumps(report, indent=2))
    print(f"wrote {dest} ({len(report['pages'])} pages)")
    bad = 0
    for path, rec in report["pages"].items():
        if path in ("/track/1", "/artist/1") and rec.get("status") in (404,):
            pass
        probs = []
        if rec.get("error"):
            probs.append("ERR " + rec["error"][:70])
        if rec.get("status") and rec["status"] >= 400:
            probs.append(f"HTTP {rec['status']}")
        if rec.get("console_errors"):
            probs.append(f"{len(rec['console_errors'])} console")
        if rec.get("page_errors"):
            probs.append(f"{len(rec['page_errors'])} pageerr")
        if rec.get("http_errors"):
            probs.append(
                f"{len(rec['http_errors'])} http: {rec['http_errors'][0][:60]}"
            )
        if rec.get("failed_requests"):
            probs.append(f"{len(rec['failed_requests'])} failed")
        if rec.get("overflow", 0) > 1:
            probs.append(f"overflow {rec['overflow']}px")
        if rec.get("smallInputs", 0):
            probs.append(f"smallInputs {rec['smallInputs']}")
        if probs:
            bad += 1
        print(
            f"{'FAIL' if probs else 'ok  '} {path:26s} {rec.get('status')} {rec.get('load_s')}s ctl={rec.get('controls', 0)} small={rec.get('smallCount', 0)} {'; '.join(probs)}"
        )
    return 1 if bad else 0


def cmd_interact(args) -> int:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    exe = chromium_executable()
    results: dict = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=exe, headless=True)
        ctx, page = _new_page(browser, "mobile")
        errors = {"console": [], "page": [], "http": [], "failed": []}
        _attach(page, args.base, errors)

        # 1) Chat live turn + suggestions
        page.goto(args.base + "/chat", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(1800)
        chip_sel = ".chat-suggestion, .chat-chip, [data-chat-suggestion], .suggestion-chip, .chat-followup"
        before = page.locator(chip_sel).all_inner_texts()
        page.fill(
            "#chat-input, textarea[name=question], [data-chat-role=composer] textarea, .chat-input",
            "What did I listen to yesterday?",
        )
        page.keyboard.press("Enter")
        page.wait_for_timeout(1000)
        t0 = time.time()
        for _ in range(60):
            page.wait_for_timeout(1000)
            txt = page.locator("#chat-messages, [data-chat-role=messages]").inner_text()
            if any(
                k in txt.lower()
                for k in ("total", "plays", "listened", "tracks", "sorry", "error")
            ):
                break
        after = page.locator(chip_sel).all_inner_texts()
        results["chat"] = {
            "chips_before": before[:6],
            "chips_after": after[:6],
            "elapsed": round(time.time() - t0, 1),
            "answer_sample": page.locator(
                "#chat-messages, [data-chat-role=messages]"
            ).inner_text()[-500:],
            "console": errors["console"][-6:],
            "http": errors["http"][-8:],
        }
        page.screenshot(path=str(out / "interact-chat.png"))

        # 2) Suggestion refresh button
        refresh = page.locator(
            "[data-chat-action=refresh-suggestions], [data-chat-role=suggest-refresh], button:has-text('Refresh prompts'), button:has-text('Refresh')"
        )
        if refresh.count():
            try:
                refresh.first.click(timeout=3000)
                page.wait_for_timeout(1500)
                results["chat"]["refresh_clicked"] = True
                results["chat"]["chips_after_refresh"] = page.locator(
                    chip_sel
                ).all_inner_texts()[:6]
            except Exception as exc:  # noqa: BLE001
                results["chat"]["refresh_error"] = str(exc)[:150]

        # 3) Discover liked rail
        page.goto(args.base + "/discover", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(2000)
        results["discover"] = {
            "liked_text": (
                page.locator("[data-testid=discover-liked]").inner_text()[:400]
                if page.locator("[data-testid=discover-liked]").count()
                else "MISSING"
            ),
            "status_cards": page.locator("a[href^='/discover/']").count(),
        }
        page.screenshot(path=str(out / "interact-discover.png"), full_page=False)

        # 4) Memory page
        page.goto(args.base + "/memory", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(2500)
        results["memory"] = {
            "title": page.title(),
            "controls": page.locator("button, a[role=button], [role=tab]").count(),
            "canvas": page.locator("canvas, svg.mem-graph, [data-mem-graph]").count(),
            "text_sample": page.locator("body").inner_text()[:500],
        }
        page.screenshot(path=str(out / "interact-memory.png"))

        # 5) Settings + LLM health UI
        page.goto(args.base + "/settings", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(1500)
        results["settings"] = {
            "title": page.title(),
            "text_sample": page.locator("body").inner_text()[:400],
        }

        # 6) Playlist library
        page.goto(args.base + "/library", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(1500)
        results["library"] = {
            "title": page.title(),
            "rows": page.locator("a[href^='/playlist/']").count(),
        }

        results["errors"] = {k: v[-10:] for k, v in errors.items()}
        ctx.close()
        browser.close()
    dest = out / "interact.json"
    dest.write_text(json.dumps(results, indent=2))
    print(json.dumps(results, indent=2)[:6000])
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("crawl")
    c.add_argument("--base", default="http://127.0.0.1:8770")
    c.add_argument("--viewport", choices=sorted(VIEWPORTS), default="mobile")
    c.add_argument("--out", default=str(ROOT / "audit" / "harness"))
    c.add_argument("--settle-ms", type=int, default=1200)
    c.add_argument("--shots", action="store_true")
    c.add_argument("--routes", nargs="*")
    c.set_defaults(func=cmd_crawl)
    i = sub.add_parser("interact")
    i.add_argument("--base", default="http://127.0.0.1:8770")
    i.add_argument("--out", default=str(ROOT / "audit" / "harness"))
    i.set_defaults(func=cmd_interact)
    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
