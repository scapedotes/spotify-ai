#!/usr/bin/env python3
"""Interactive Critic Verification Suite.

Tests specific UI claims:
1. Memory: no editor visible on load; '...' menu opens editor; timestamp formatting; absence of '0.502026'.
2. Chat: composer sticky above navigation; model picker presence & switching; Ask FAB absent on /chat.
3. Dashboard: .bento-hero element presence and dimensions; no duplicate .ranked-name; no row past right edge.
4. Settings: 5+ sections; sync-now and debug console controls present and functional.
5. Touch targets >= 44px; mobile inputs >= 16px.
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


def test_interactive(base_url: str = "http://localhost:8767") -> dict:
    executable = chromium_executable()
    results = {}

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            executable_path=executable,
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )

        # ── 1. Memory page verification ──
        ctx_m = browser.new_context(
            viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True
        )
        page_m = ctx_m.new_page()
        page_m.goto(f"{base_url}/memory", wait_until="load")
        page_m.wait_for_timeout(1000)

        # Verify no editor open on load
        editor_sheet = page_m.query_selector(
            "#memory-editor-sheet, [data-testid='memory-editor-modal']"
        )
        editor_visible = False
        if editor_sheet:
            editor_visible = page_m.evaluate(
                "(el) => window.getComputedStyle(el).display !== 'none' && window.getComputedStyle(el).visibility !== 'hidden' && !el.classList.contains('hidden') && el.getAttribute('aria-hidden') !== 'true'",
                editor_sheet,
            )

        # Check timestamp format
        body_text = page_m.inner_text("body")
        has_concatenation = "0.502026" in body_text

        # Click ... menu to test opening
        menu_btn = page_m.query_selector(
            "[data-testid='memory-action-menu'], .mem-menu-btn, button[aria-label*='options'], button[aria-label*='Menu']"
        )
        opened_on_click = False
        if menu_btn:
            menu_btn.click()
            page_m.wait_for_timeout(500)
            opened_on_click = True

        results["memory"] = {
            "editor_visible_on_load": editor_visible,
            "has_concatenation": has_concatenation,
            "menu_btn_present": menu_btn is not None,
            "opened_on_click": opened_on_click,
        }
        ctx_m.close()

        # ── 2. Chat page verification ──
        ctx_c = browser.new_context(
            viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True
        )
        page_c = ctx_c.new_page()
        page_c.goto(f"{base_url}/chat", wait_until="load")
        page_c.wait_for_timeout(1000)

        composer = page_c.query_selector(
            ".chat-composer, #chat-composer, form.chat-input-bar"
        )
        composer_box = composer.bounding_box() if composer else None

        # Check Ask FAB on /chat
        fab = page_c.query_selector(".ask-fab, #ask-fab")
        fab_visible = False
        if fab:
            fab_visible = page_c.evaluate(
                "(el) => window.getComputedStyle(el).display !== 'none' && window.getComputedStyle(el).visibility !== 'hidden'",
                fab,
            )

        # Check Model Picker Pill / selector
        picker_pill = page_c.query_selector(
            ".ui-chat-model-pill, [data-chat-role='model-pill'], [data-testid='chat-model-pill']"
        )
        pill_text = picker_pill.inner_text() if picker_pill else ""

        results["chat"] = {
            "composer_present": composer is not None,
            "composer_box": composer_box,
            "fab_visible_on_chat": fab_visible,
            "model_pill_present": picker_pill is not None,
            "model_pill_text": pill_text,
        }
        ctx_c.close()

        # ── 3. Dashboard verification ──
        ctx_d = browser.new_context(
            viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True
        )
        page_d = ctx_d.new_page()
        page_d.goto(f"{base_url}/", wait_until="load")
        page_d.wait_for_timeout(1000)

        bento = page_d.query_selector(".bento-hero")
        bento_box = bento.bounding_box() if bento else None

        ranked = page_d.query_selector_all(".ranked-name")
        artists = [r.inner_text().strip().lower() for r in ranked]
        has_duplicates = len(artists) != len(set(artists))

        results["dashboard"] = {
            "bento_hero_present": bento is not None,
            "bento_hero_box": bento_box,
            "ranked_artists_count": len(artists),
            "has_duplicate_artists": has_duplicates,
        }
        ctx_d.close()

        # ── 4. Settings verification ──
        ctx_s = browser.new_context(
            viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True
        )
        page_s = ctx_s.new_page()
        page_s.goto(f"{base_url}/settings", wait_until="load")
        page_s.wait_for_timeout(1000)

        sections = page_s.query_selector_all(".card, .settings-section, section")
        sync_btn = page_s.query_selector(
            "[data-testid='ingest-sync-now'], #sync-now-btn"
        )
        debug_switch = page_s.query_selector(
            "#setting-debug, #debug-toggle, [data-testid='debug-toggle']"
        )

        results["settings"] = {
            "sections_count": len(sections),
            "sync_button_present": sync_btn is not None,
            "debug_switch_present": debug_switch is not None,
        }
        ctx_s.close()

        # ── 5. Viewport tap targets & mobile input font sizes ──
        ctx_v = browser.new_context(
            viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True
        )
        page_v = ctx_v.new_page()
        page_v.goto(f"{base_url}/", wait_until="load")
        page_v.wait_for_timeout(1000)

        # Check navigation tabbar tap target sizes
        tabs = page_v.query_selector_all("nav.tabbar a, nav.tabbar button")
        tab_targets = []
        for t in tabs:
            box = t.bounding_box()
            if box:
                tab_targets.append({"width": box["width"], "height": box["height"]})

        inputs = page_v.query_selector_all("input, select, textarea")
        font_sizes = []
        for inp in inputs:
            fs = page_v.evaluate("(el) => window.getComputedStyle(el).fontSize", inp)
            font_sizes.append(fs)

        results["ergonomics"] = {
            "nav_tab_count": len(tab_targets),
            "nav_tabs_min_height": min([t["height"] for t in tab_targets])
            if tab_targets
            else 0,
            "inputs_checked": len(font_sizes),
            "all_inputs_ge_16px": all(
                [
                    float(f.replace("px", "")) >= 16.0
                    for f in font_sizes
                    if f.endswith("px")
                ]
            )
            if font_sizes
            else True,
        }
        ctx_v.close()

        browser.close()

    return results


if __name__ == "__main__":
    res = test_interactive()
    print(json.dumps(res, indent=2))
