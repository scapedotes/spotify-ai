#!/usr/bin/env python3
"""Deep interactive QA crawl for the Spotify AI app.

Breadth-first visits every internal page reachable from "/", records console
errors, page errors, failed requests, horizontal overflow, and a lightweight
inventory of interactive controls (buttons, links, inputs, tabs) so the audit
can name what exists on every surface.

Usage:
    python scripts/qa_deep_crawl.py --base http://127.0.0.1:8770 \
        --out /tmp/audit/deep --max-pages 40 --viewport mobile
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import deque
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from playwright.sync_api import sync_playwright  # noqa: E402

from tests.e2e.conftest import chromium_executable  # noqa: E402

SKIP_PREFIXES = (
    "/api/",
    "/static/",
    "/favicon",
    "/_",
    "/docs",
    "/redoc",
    "/openapi.json",
)
SKIP_SUFFIX = (
    ".png",
    ".jpg",
    ".jpeg",
    ".svg",
    ".webp",
    ".ico",
    ".css",
    ".js",
    ".woff",
    ".woff2",
    ".pdf",
)

VIEWPORTS = {
    "mobile": {"width": 390, "height": 844},
    "desktop": {"width": 1440, "height": 900},
}


def _norm(path: str) -> str:
    parsed = urlparse(path)
    if parsed.scheme and parsed.netloc:
        return parsed.path or "/"
    return path or "/"


def _crawl(base: str, out: Path, max_pages: int, viewport: str, settle_ms: int) -> dict:
    exe = chromium_executable()
    if not exe:
        raise SystemExit("chromium executable not found")
    out.mkdir(parents=True, exist_ok=True)

    queue: deque[str] = deque(["/"])
    seen: set[str] = set()
    pages: dict[str, dict] = {}
    blocked_external: set[str] = set()

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=exe, headless=True)
        ctx = browser.new_context(
            viewport=VIEWPORTS[viewport],
            device_scale_factor=2.0,
            is_mobile=viewport == "mobile",
            has_touch=viewport == "mobile",
        )
        page = ctx.new_page()

        console_errors: list[str] = []
        page_errors: list[str] = []
        failed_requests: list[str] = []

        page.on(
            "console",
            lambda m: (
                console_errors.append(f"{m.type}: {m.text}"[:300])
                if m.type == "error"
                else None
            ),
        )
        page.on("pageerror", lambda e: page_errors.append(str(e)[:300]))
        page.on(
            "requestfailed",
            lambda r: (
                failed_requests.append(f"{r.method} {r.url} :: {r.failure}"[:300])
                if not r.url.startswith(base)
                else failed_requests.append(f"{r.method} {r.url} :: {r.failure}"[:300])
            ),
        )

        while queue and len(pages) < max_pages:
            path = queue.popleft()
            if path in seen or any(path.startswith(p) for p in SKIP_PREFIXES):
                continue
            if path.endswith(SKIP_SUFFIX):
                continue
            seen.add(path)

            console_errors.clear()
            page_errors.clear()
            failed_requests.clear()
            record: dict = {"path": path}
            started = time.time()
            try:
                resp = page.goto(
                    base + path, wait_until="domcontentloaded", timeout=30000
                )
                page.wait_for_timeout(settle_ms)
                record["status"] = resp.status if resp else None
                record["title"] = page.title()
                record["load_s"] = round(time.time() - started, 2)

                metrics = page.evaluate(
                    """() => {
                        const q = (s) => Array.from(document.querySelectorAll(s));
                        const vis = (el) => {
                            const r = el.getBoundingClientRect();
                            const st = getComputedStyle(el);
                            return r.width > 0 && r.height > 0 && st.visibility !== 'hidden' && st.display !== 'none';
                        };
                        const btn = q('button, [role=button], .btn, a.btn').filter(vis);
                        const links = q('a[href]').filter(vis);
                        const inputs = q('input, select, textarea').filter(vis);
                        return {
                            scrollWidth: document.documentElement.scrollWidth,
                            clientWidth: document.documentElement.clientWidth,
                            textLen: (document.body.innerText || '').trim().length,
                            buttons: btn.length,
                            links: links.length,
                            inputs: inputs.length,
                            buttonSample: btn.slice(0, 25).map(b => (b.innerText || b.getAttribute('aria-label') || b.id || b.className || '?').trim().slice(0, 40)),
                            inputSample: inputs.slice(0, 15).map(i => (i.getAttribute('placeholder') || i.getAttribute('name') || i.id || i.type || '?').slice(0, 40)),
                            forms: q('form').length,
                            dialogs: q('dialog, [role=dialog]').filter(vis).length,
                            iframes: q('iframe').length,
                            innerLinks: Array.from(new Set(links.map(a => a.getAttribute('href')).filter(h => h && h.startsWith('/') && !h.startsWith('//')))).slice(0, 80),
                        };
                    }"""
                )
                record.update(metrics)
                record["overflow"] = metrics["scrollWidth"] - metrics["clientWidth"]
                record["console_errors"] = console_errors[:10]
                record["page_errors"] = page_errors[:10]
                record["failed_requests"] = failed_requests[:10]
                if path in (
                    "/",
                    "/chat",
                    "/memory",
                    "/insights",
                    "/settings",
                    "/library",
                    "/discover",
                ):
                    shot = out / f"{viewport}-{path.strip('/') or 'home'}.png"
                    try:
                        page.screenshot(path=str(shot), full_page=path != "/chat")
                        record["screenshot"] = str(shot)
                    except Exception as exc:  # noqa: BLE001
                        record["screenshot_error"] = str(exc)[:120]

                for link in metrics.get("innerLinks", []):
                    lp = _norm(link)
                    if (
                        lp not in seen
                        and lp not in queue
                        and not lp.startswith(tuple(SKIP_PREFIXES))
                    ):
                        queue.append(lp)
            except Exception as exc:  # noqa: BLE001
                record["error"] = str(exc)[:300]
                record["load_s"] = round(time.time() - started, 2)
            pages[path] = record

        ctx.close()
        browser.close()

    return {
        "base": base,
        "viewport": viewport,
        "pages": pages,
        "page_count": len(pages),
        "external_links_seen": sorted(blocked_external)[:20],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8770")
    ap.add_argument("--out", default="/tmp/audit/deep")
    ap.add_argument("--max-pages", type=int, default=40)
    ap.add_argument("--viewport", choices=sorted(VIEWPORTS), default="mobile")
    ap.add_argument("--settle-ms", type=int, default=700)
    args = ap.parse_args()

    report = _crawl(
        args.base.rstrip("/"),
        Path(args.out),
        args.max_pages,
        args.viewport,
        args.settle_ms,
    )
    dest = Path(args.out) / f"crawl-{args.viewport}.json"
    dest.write_text(json.dumps(report, indent=2))
    print(f"wrote {dest} ({report['page_count']} pages)")

    bad = 0
    for path, rec in report["pages"].items():
        problems = []
        if rec.get("error"):
            problems.append(f"ERROR {rec['error'][:80]}")
        if rec.get("status") and rec["status"] >= 400:
            problems.append(f"HTTP {rec['status']}")
        if rec.get("console_errors"):
            problems.append(f"{len(rec['console_errors'])} console")
        if rec.get("page_errors"):
            problems.append(f"{len(rec['page_errors'])} pageerror")
        if rec.get("overflow", 0) > 1:
            problems.append(f"overflow {rec['overflow']}px")
        slow = rec.get("load_s", 0) > 3
        flag = "FAIL" if problems or slow else "ok  "
        if problems:
            bad += 1
        print(
            f"{flag} {path:32s} {rec.get('status')} {rec.get('load_s')}s {'; '.join(problems)}"
        )
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
