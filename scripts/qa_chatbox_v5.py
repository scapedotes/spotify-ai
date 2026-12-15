#!/usr/bin/env python3
"""Live v5 chatbox QA against a public origin."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from playwright.sync_api import sync_playwright  # noqa: E402

BASE = sys.argv[1] if len(sys.argv) > 1 else "https://spotrecap.com"
PW = ""
for line in (ROOT / ".env").read_text().splitlines():
    if line.startswith("SESSION_PASSWORD="):
        PW = line.split("=", 1)[1].strip().strip('"').strip("'")

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    page = ctx.new_page()
    errors: list[str] = []
    failed: list[str] = []
    page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on(
        "response",
        lambda r: failed.append(f"{r.status} {r.url}") if r.status >= 400 else None,
    )
    login = ctx.request.post(
        BASE + "/api/session/login",
        form={"password": PW, "next": "/chat"},
        max_redirects=0,
    )
    page.goto(BASE + "/chat", wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(2500)
    out: dict = {"base": BASE, "login": login.status, "url": page.url}
    out["providers"] = page.locator(
        '[data-chat-role="config-provider"] option'
    ).all_inner_texts()[:10]
    out["models"] = page.locator(
        '[data-chat-role="config-model"] option'
    ).all_inner_texts()[:12]
    out["reasoning"] = page.locator(
        '[data-chat-role="reasoning-quick"] option'
    ).all_inner_texts()

    page.locator('[data-chat-role="settings-toggle"]').click()
    page.wait_for_timeout(600)
    out["settings_visible"] = page.locator("#chat-settings-panel").is_visible()
    out["settings_controls"] = page.locator(
        "#chat-settings-panel [data-setting]"
    ).count()
    out["settings_screenshot"] = "/tmp/opencode/v5_settings.png"
    page.screenshot(path=out["settings_screenshot"])
    page.select_option('[data-setting="response_style"]', "concise")
    page.locator('[data-chat-role="settings-save"]').click()
    page.wait_for_timeout(900)
    out["saved_response_style"] = page.evaluate(
        """() => fetch('/api/chat/settings', {headers:{Accept:'application/json'}})
            .then(r => r.json()).then(b => (b.settings || {}).response_style || b)"""
    )
    page.locator('[data-chat-role="settings-close"]').click()

    # One live turn with the saved preference; verify it completes and renders.
    t0 = time.time()
    page.fill("#chat-input", "What are my top 3 artists this month?")
    page.keyboard.press("Enter")
    done = False
    for _ in range(120):
        page.wait_for_timeout(1000)
        done = page.evaluate(
            """(() => {
              const layout = document.querySelector('.chat-layout');
              if (!layout) return false;
              if (layout.getAttribute('data-chat-streaming') === 'true') return false;
              const bubbles = document.querySelectorAll('.chat-msg');
              let last = null;
              for (let i = bubbles.length - 1; i >= 0; i--) {
                const t = (bubbles[i].innerText || '').trim();
                if (bubbles[i].getAttribute('data-chat-msg-role') === 'assistant' || bubbles[i].classList.contains('assistant') || t.length > 20) {
                  last = bubbles[i];
                  if (bubbles[i].getAttribute('data-chat-msg-role') === 'assistant' || bubbles[i].classList.contains('assistant')) break;
                }
              }
              if (!last) return false;
              const txt = (last.innerText || '').trim();
              return txt.length > 20 && (txt.indexOf('top') !== -1 || txt.indexOf('artist') !== -1 || !!last.querySelector('[data-chat-role="turn-telemetry"]') || !!last.querySelector('.chat-telemetry'));
            })()"""
        )
        if done:
            break
    out["turn_elapsed_s"] = round(time.time() - t0, 1)
    out["turn_done"] = done
    out["answer_tail"] = page.locator("#chat-messages").inner_text()[-320:]
    out["followups_after"] = page.locator(
        ".chat-followups .suggestion-chip"
    ).all_inner_texts()[:5]
    out["followup_insight"] = page.locator(
        '[data-chat-role="followup-insight"]'
    ).inner_text()
    page.screenshot(path="/tmp/opencode/v5_chat_turn.png")
    # Restore defaults (same-origin browser fetch carries the UI headers).
    page.evaluate(
        """() => fetch('/api/chat/settings', {method:'DELETE', headers:{Accept:'application/json'}})"""
    )

    page.locator('[data-chat-role="show-all-suggestions"]').first.click()
    page.wait_for_timeout(7000)
    out["modal_visible"] = page.locator(
        '[data-chat-role="suggestions-modal"]'
    ).is_visible()
    out["modal_chips"] = page.locator(
        '[data-chat-role="suggestions-modal-chips"] .chat-variant-chip'
    ).count()
    out["modal_heavy"] = page.locator(
        '[data-chat-role="suggestions-modal-heavy-chips"] .chat-variant-chip'
    ).count()
    out["modal_insights"] = page.locator(".chat-variant-insight").count()
    out["modal_note"] = page.locator(
        '[data-chat-role="suggestions-modal-note"]'
    ).inner_text()
    page.screenshot(path="/tmp/opencode/v5_showall.png")
    page.locator('[data-chat-role="suggestions-modal-close"]').click()

    page.locator('[data-chat-role="tab-memory"]').click()
    page.wait_for_timeout(1200)
    out["memory_panel"] = page.locator("#chat-memory-panel").is_visible()
    page.locator('[data-hindsight-tab="settings"]').click()
    page.wait_for_timeout(900)
    out["memory_settings_visible"] = page.locator(
        '[data-hindsight-pane="settings"]'
    ).is_visible()
    out["memory_examples"] = page.locator(
        '[data-chat-role="memory-examples"] li'
    ).all_inner_texts()[:3]
    page.screenshot(path="/tmp/opencode/v5_memory_settings.png")

    page.goto(BASE + "/recommend", wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(8000)
    out["recommend_cards"] = page.locator(".fy-card").count()
    out["recommend_empty"] = (
        page.locator("#for-you-empty").inner_text()
        if page.locator("#for-you-empty").count()
        else ""
    )
    out["recommend_play_btns"] = page.locator("[data-fy-play]").count()
    out["recommend_save_btns"] = page.locator(".fy-card [data-track-save]").count()
    out["recommend_first_card"] = (
        page.locator(".fy-card").first.inner_text()[:220]
        if out["recommend_cards"]
        else ""
    )
    out["overflow_x"] = page.evaluate(
        "document.documentElement.scrollWidth > innerWidth + 1"
    )
    out["errors"] = errors[:10]
    out["failed"] = failed[:10]
    print(json.dumps(out, indent=2))
    browser.close()
