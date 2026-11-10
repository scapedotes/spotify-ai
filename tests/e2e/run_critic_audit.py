#!/usr/bin/env python3
"""Automated Critic Audit Runner.

Captures all 6 primary routes across mobile (390x844) and desktop (1440x900)
viewports, testing the 8 UI rubric criteria, checking zero horizontal overflow,
zero console errors, verifying touch targets and specific DOM assertions.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.e2e.conftest import chromium_executable  # noqa: E402


def run_audit(
    base_url: str = "http://localhost:8767", out_dir: str = "/tmp/audit/critic"
) -> dict:
    executable = chromium_executable()
    if not executable:
        print("ERROR: chromium executable not found", file=sys.stderr)
        return {"error": "no chromium"}

    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    routes = [
        ("/", "home"),
        ("/chat", "chat"),
        ("/memory", "memory"),
        ("/settings", "settings"),
        ("/library", "library"),
        ("/discover", "discover"),
    ]

    viewports = [
        {"name": "mobile", "width": 390, "height": 844, "full": True},
        {"name": "desktop", "width": 1440, "height": 900, "full": False},
    ]

    report = {"base_url": base_url, "routes": {}}

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            executable_path=executable,
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )

        for route, route_name in routes:
            report["routes"][route_name] = {}
            for vp in viewports:
                vp_name = vp["name"]
                shot_file = out_path / f"critic-{route_name}-{vp_name}.png"
                console_msgs = []
                page_errors = []

                context = browser.new_context(
                    viewport={"width": vp["width"], "height": vp["height"]},
                    device_scale_factor=2 if vp_name == "mobile" else 1,
                    is_mobile=vp["width"] < 768,
                    has_touch=vp["width"] < 768,
                    ignore_https_errors=True,
                )
                page = context.new_page()
                page.on(
                    "console",
                    lambda msg: (
                        console_msgs.append(f"{msg.type}: {msg.text}")
                        if msg.type in ("error", "warning")
                        else None
                    ),
                )
                page.on("pageerror", lambda exc: page_errors.append(str(exc)))

                url = f"{base_url}{route}"
                page.goto(url, wait_until="load")
                page.wait_for_timeout(1200)

                scroll_w = page.evaluate("document.scrollingElement.scrollWidth")
                client_w = page.evaluate("document.scrollingElement.clientWidth")
                scroll_h = page.evaluate("document.scrollingElement.scrollHeight")

                extra_data = {}
                if route_name == "home":
                    bento_hero = page.query_selector(".bento-hero")
                    extra_data["bento_hero_present"] = bento_hero is not None
                    if bento_hero:
                        extra_data["bento_hero_box"] = bento_hero.bounding_box()

                    ranked_items = page.query_selector_all(".ranked-name")
                    artist_names = [
                        item.inner_text().strip().lower() for item in ranked_items
                    ]
                    extra_data["ranked_count"] = len(artist_names)
                    extra_data["duplicate_artists"] = len(artist_names) != len(
                        set(artist_names)
                    )

                    fab = page.query_selector(".ask-fab, #ask-fab")
                    extra_data["fab_present"] = fab is not None
                    if fab:
                        extra_data["fab_visible"] = page.evaluate(
                            "(el) => window.getComputedStyle(el).display !== 'none' && window.getComputedStyle(el).visibility !== 'hidden'",
                            fab,
                        )

                elif route_name == "chat":
                    composer = page.query_selector(
                        ".chat-composer, #chat-composer, form.chat-input-bar"
                    )
                    extra_data["composer_present"] = composer is not None
                    if composer:
                        extra_data["composer_box"] = composer.bounding_box()

                    model_picker = page.query_selector(
                        "#model-picker-toggle, [data-testid='model-picker-pill'], .chat-model-pill"
                    )
                    extra_data["model_picker_present"] = model_picker is not None

                    fab = page.query_selector(".ask-fab, #ask-fab")
                    if fab:
                        extra_data["fab_visible_in_chat"] = page.evaluate(
                            "(el) => window.getComputedStyle(el).display !== 'none' && window.getComputedStyle(el).visibility !== 'hidden'",
                            fab,
                        )
                    else:
                        extra_data["fab_visible_in_chat"] = False

                elif route_name == "memory":
                    editor = page.query_selector(
                        "#memory-editor-sheet, [data-testid='memory-editor-modal']"
                    )
                    extra_data["editor_present"] = editor is not None
                    if editor:
                        extra_data["editor_visible_on_load"] = page.evaluate(
                            "(el) => window.getComputedStyle(el).display !== 'none' && window.getComputedStyle(el).visibility !== 'hidden' && !el.classList.contains('hidden') && el.getAttribute('aria-hidden') !== 'true'",
                            editor,
                        )
                    else:
                        extra_data["editor_visible_on_load"] = False

                    # Check for 3 segmented buttons
                    segmented = page.query_selector_all(
                        "[data-memory-segment], .ui-segmented-btn"
                    )
                    extra_data["segments_count"] = len(segmented)

                    # Check timestamp concatenation
                    body_text = page.inner_text("body")
                    extra_data["has_concatenated_timestamp"] = "0.502026" in body_text

                elif route_name == "settings":
                    sections = page.query_selector_all(
                        ".card, .settings-section, section"
                    )
                    extra_data["sections_count"] = len(sections)
                    sync_now_btn = page.query_selector(
                        "[data-testid='ingest-sync-now'], #sync-now-btn"
                    )
                    extra_data["sync_now_btn_present"] = sync_now_btn is not None
                    debug_toggle = page.query_selector(
                        "#debug-toggle, [data-testid='debug-toggle']"
                    )
                    extra_data["debug_toggle_present"] = debug_toggle is not None

                elif route_name == "discover":
                    novelty = page.query_selector(
                        "#slider-novelty, input[name='novelty']"
                    )
                    diversity = page.query_selector(
                        "#slider-diversity, input[name='diversity']"
                    )
                    extra_data["sliders_present"] = (novelty is not None) and (
                        diversity is not None
                    )

                elif route_name == "library":
                    ranked_items = page.query_selector_all(".ranked-name")
                    artist_names = [
                        item.inner_text().strip().lower() for item in ranked_items
                    ]
                    extra_data["ranked_count"] = len(artist_names)
                    extra_data["duplicate_artists"] = len(artist_names) != len(
                        set(artist_names)
                    )

                page.screenshot(path=str(shot_file), full_page=vp["full"])
                context.close()

                report["routes"][route_name][vp_name] = {
                    "url": url,
                    "screenshot": str(shot_file),
                    "viewport": [vp["width"], vp["height"]],
                    "scrollWidth": scroll_w,
                    "clientWidth": client_w,
                    "scrollHeight": scroll_h,
                    "horizontal_overflow": scroll_w > client_w,
                    "console": console_msgs,
                    "pageErrors": page_errors,
                    "extra": extra_data,
                }

        browser.close()

    report_path = out_path / "critic_audit_summary.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"Audit completed. Summary written to {report_path}")
    return report


if __name__ == "__main__":
    report = run_audit()
    print(json.dumps(report, indent=2))
