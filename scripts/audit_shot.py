#!/usr/bin/env python3
"""Screenshot + measurement helper for the UI overhaul's audit passes.

One command, one page, one honest JSON answer: the screenshot on disk, the
document's horizontal scroll, every console error, and the boxes of the
selectors you asked about.

    uv run python scripts/audit_shot.py --url http://localhost:8766/ \\
        --out /tmp/audit/home-mobile.png --width 390 --height 844 --full

    # measure specific elements (repeatable)
    ... --box .app-header --box nav.tabbar --box .bento

    # a control that needs a click before the shot (repeatable)
    ... --click '[data-testid="memory-menu"]'

    # print the visible text of a selector instead of measuring it
    ... --text '.chat-railbar'
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

# Guard against long TMPDIR paths causing Chromium SingletonSocket SIGABRT.
if len(os.environ.get("TMPDIR", "")) > 40:
    os.environ["TMPDIR"] = "/tmp"

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.e2e.conftest import chromium_executable  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--width", type=int, default=390)
    parser.add_argument("--height", type=int, default=844)
    parser.add_argument("--full", action="store_true", help="full-page screenshot")
    parser.add_argument("--dark", action="store_true", help="prefer dark scheme")
    parser.add_argument("--box", action="append", default=[])
    parser.add_argument("--text", action="append", default=[])
    parser.add_argument("--click", action="append", default=[])
    parser.add_argument("--wait", type=float, default=1.2, help="seconds after load")
    args = parser.parse_args()

    executable = chromium_executable()
    if executable is None:
        print(json.dumps({"error": "no chromium"}))
        return 2

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    console: list[str] = []
    page_errors: list[str] = []

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            executable_path=executable,
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        context = browser.new_context(
            viewport={"width": args.width, "height": args.height},
            device_scale_factor=2,
            is_mobile=args.width < 768,
            has_touch=args.width < 768,
            color_scheme="dark" if args.dark else "light",
            ignore_https_errors=True,
        )
        page = context.new_page()
        page.on(
            "console",
            lambda msg: (
                console.append(f"{msg.type}: {msg.text}")
                if msg.type in ("error", "warning")
                else None
            ),
        )
        page.on("pageerror", lambda exc: page_errors.append(str(exc)))
        page.goto(args.url, wait_until="load")
        page.wait_for_timeout(int(args.wait * 1000))
        for selector in args.click:
            page.click(selector)
            page.wait_for_timeout(400)
        page.wait_for_timeout(400)

        result: dict = {
            "url": args.url,
            "title": page.title(),
            "viewport": [args.width, args.height],
            "screenshot": str(out),
            "scrollWidth": page.evaluate("document.scrollingElement.scrollWidth"),
            "clientWidth": page.evaluate("document.scrollingElement.clientWidth"),
            "scrollHeight": page.evaluate("document.scrollingElement.scrollHeight"),
            "console": console[-20:],
            "pageErrors": page_errors,
            "boxes": {},
            "text": {},
        }
        for selector in args.box:
            handle = page.query_selector(selector)
            if handle is None:
                result["boxes"][selector] = None
                continue
            result["boxes"][selector] = handle.bounding_box()
        for selector in args.text:
            handle = page.query_selector(selector)
            result["text"][selector] = (
                handle.inner_text().strip()[:1200] if handle else None
            )

        page.screenshot(path=str(out), full_page=args.full)
        browser.close()

    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
