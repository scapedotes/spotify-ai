#!/usr/bin/env python3
"""Interactive control sweep for the QA harness.

Visits the key routes, opens every safe disclosure/tab/period control, exercises
quiz / library search / playlist detail / lyrics toggles, and reports failures.
Writes audit/harness/interactions.json.
"""

from __future__ import annotations

import json
import sys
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
    "/library",
    "/insights",
    "/year-in-review",
    "/explore",
    "/visualizer",
    "/history",
    "/time-machine",
    "/discover",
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

SAFE_CONTROLS = (
    "summary",
    "[data-hindsight-tab]",
    ".period-btn",
    ".mem-tabs a, .mem-subnav a, .segmented a",
    "[data-settings-subnav] a",
    "[data-ytd-all]",
)


def main() -> int:
    base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8770"
    out = Path(ROOT / "audit" / "harness")
    out.mkdir(parents=True, exist_ok=True)
    results: dict = {"base": base, "routes": {}}
    exe = chromium_executable()
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=exe, headless=True)
        ctx = browser.new_context(
            viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True
        )
        page = ctx.new_page()
        errs = {"console": [], "page": [], "http": [], "failed": []}
        page.on(
            "console",
            lambda m: (
                errs["console"].append(m.text[:200]) if m.type == "error" else None
            ),
        )
        page.on("pageerror", lambda e: errs["page"].append(str(e)[:200]))
        page.on(
            "response",
            lambda r: (
                errs["http"].append(f"{r.status} {r.url.replace(base, '')[:100]}")
                if r.status >= 400 and "/api/" in r.url
                else None
            ),
        )
        page.on(
            "requestfailed",
            lambda r: (
                errs["failed"].append(r.url.replace(base, "")[:100])
                if "ERR_ABORTED" not in str(r.failure)
                else None
            ),
        )

        for route in ROUTES:
            for k in errs:
                errs[k].clear()
            rec = {"clicks": 0, "clicked": [], "errors": []}
            try:
                page.goto(base + route, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(900)
                for sel in SAFE_CONTROLS:
                    loc = page.locator(sel)
                    n = min(loc.count(), 8)
                    for i in range(n):
                        el = loc.nth(i)
                        try:
                            if not el.is_visible():
                                continue
                            label = (
                                el.inner_text() or el.get_attribute("aria-label") or sel
                            )[:40]
                            el.click(timeout=2500)
                            page.wait_for_timeout(350)
                            rec["clicks"] += 1
                            rec["clicked"].append(f"{sel}:{label.strip()}")
                        except Exception:
                            continue
                # UI-specific checks
                if route == "/quiz":
                    choices = page.locator(
                        "#quiz-choices-container button, #quiz-choices-container .quiz-choice"
                    )
                    if choices.count():
                        before = page.locator("body").inner_text()[:300]
                        choices.first.click()
                        page.wait_for_timeout(600)
                        rec["quiz_advanced"] = (
                            page.locator("body").inner_text()[:300] != before
                        )
                if route == "/library":
                    page.locator("[data-library-search]").first.fill("rock")
                    page.locator("form.library-search button[type=submit]").click()
                    page.wait_for_timeout(800)
                    rec["library_search_url"] = page.url
                    rec["library_search_results"] = page.locator(
                        ".library-card"
                    ).count()
                    rec["library_pager_after_search"] = page.locator(
                        '[data-testid="library-pager"]'
                    ).count()
                    if rec["library_search_results"]:
                        page.locator(".library-card-name a").first.click()
                        page.wait_for_timeout(1000)
                        rec["playlist_detail_url"] = page.url
                        rec["playlist_detail_title"] = page.title()
                        rec["playlist_detail_ok"] = page.locator("h1").count() > 0
                if route == "/track/1":
                    modes = page.locator(".lyrics-mode")
                    if modes.count() > 1:
                        modes.nth(1).click()
                        page.wait_for_timeout(700)
                        rec["lyrics_mode_toggled"] = "mode=plain" in page.url
                if route == "/recommend":
                    sliders = page.locator('input[type="range"]')
                    rec["recommend_sliders"] = sliders.count()
                if route == "/memory":
                    rec["memory_tabs"] = page.locator(".mem-tabs a").count()
                    rec["memory_graph_present"] = page.locator(
                        '[data-testid="hindsight-graph"]'
                    ).count()
                if route == "/time-machine":
                    rec["time_machine_buttons"] = page.locator("button").count()
            except Exception as exc:  # noqa: BLE001
                rec["errors"].append(f"EXC {type(exc).__name__}: {str(exc)[:120]}")
            rec["console"] = errs["console"][-5:]
            rec["page_errors"] = errs["page"][-5:]
            rec["http_errors"] = errs["http"][-5:]
            rec["failed"] = errs["failed"][-5:]
            rec["ok"] = not (
                rec["errors"]
                or rec["console"]
                or rec["page_errors"]
                or rec["http_errors"]
            )
            results["routes"][route] = rec
            print(
                f"{'PASS' if rec['ok'] else 'FAIL'} {route:18s} clicks={rec['clicks']:2d} {rec.get('errors') or rec['console'] or rec['page_errors'] or rec['http_errors'] or ''}"
            )
        ctx.close()
        browser.close()
    dest = out / "interactions.json"
    dest.write_text(json.dumps(results, indent=2))
    failed = [r for r, v in results["routes"].items() if not v["ok"]]
    print(f"WROTE {dest} failed={len(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
