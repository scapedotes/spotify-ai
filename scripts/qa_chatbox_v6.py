#!/usr/bin/env python3
"""Live v6 chatbox QA: minimal full-screen layout, personal evolving prompts."""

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


def login(ctx) -> None:
    ctx.request.post(
        BASE + "/api/session/login",
        form={"password": PW, "next": "/chat"},
        max_redirects=0,
    )


with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    ctx = browser.new_context(viewport={"width": 1280, "height": 820})
    login(ctx)
    page = ctx.new_page()
    errors: list[str] = []
    failed: list[str] = []
    page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on(
        "response",
        lambda r: failed.append(f"{r.status} {r.url}") if r.status >= 400 else None,
    )
    page.goto(BASE + "/chat", wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(2200)
    out: dict = {"base": BASE}

    # Full-screen minimal layout.
    out["geometry"] = page.evaluate(
        """() => {
          const l = document.querySelector('.chat-layout').getBoundingClientRect();
          const vis = s => Array.from(document.querySelectorAll(s)).filter(el => {
            const cs = getComputedStyle(el); const r = el.getBoundingClientRect();
            return cs.display !== 'none' && cs.visibility !== 'hidden' && r.width > 0 && r.height > 0;
          }).length;
          return {
            layout: {x: Math.round(l.x), y: Math.round(l.y), w: Math.round(l.width), h: Math.round(l.height)},
            vw: innerWidth, vh: innerHeight,
            sidebar: vis('.sidebar'),
            header: vis('.app-header'),
            banner: vis('.spotify-connect-mobile'),
            rails: vis('.chat-rails'),
            followsViewport: l.width >= innerWidth - 2 && l.height >= innerHeight - 2,
            font: getComputedStyle(document.body).fontFamily.split(',')[0],
            msgFont: getComputedStyle(document.querySelector('.chat-msg-content') || document.body).fontSize,
            overflowX: document.documentElement.scrollWidth > innerWidth + 1,
          };
        }"""
    )

    # Start a fresh thread to inspect the welcome suggestions.
    page.locator("#chat-clear-btn").click()
    page.wait_for_selector(".chat-welcome-title", timeout=20000)
    page.wait_for_timeout(1500)
    out["welcome_title"] = (
        page.locator(".chat-welcome-title").inner_text()
        if page.locator(".chat-welcome-title").count()
        else ""
    )
    out["welcome_chips"] = page.locator(
        ".chat-suggestions .suggestion-chip"
    ).all_inner_texts()
    out["welcome_chip_count"] = len(out["welcome_chips"])
    out["welcome_insight"] = (
        page.locator('[data-chat-role="suggestions-insight"]').inner_text()
        if page.locator('[data-chat-role="suggestions-insight"]').count()
        else ""
    )
    out["placeholder_before"] = page.locator("#chat-input").get_attribute("placeholder")
    page.screenshot(path="/tmp/opencode/v6_welcome.jpg", type="jpeg", quality=35)
    page.locator('[data-chat-role="suggestions-refresh"]').click()
    page.wait_for_timeout(2500)
    out["welcome_chips_after_refresh"] = page.locator(
        ".chat-suggestions .suggestion-chip"
    ).all_inner_texts()
    out["welcome_changed"] = out["welcome_chips"] != out["welcome_chips_after_refresh"]

    # One live turn, then check the always-on prompt rail + placeholder.
    page.fill("#chat-input", "What are my top 3 artists this month?")
    page.keyboard.press("Enter")
    t0 = time.time()
    done = False
    for _ in range(120):
        page.wait_for_timeout(1000)
        done = page.evaluate(
            """() => {
              const layout = document.querySelector('.chat-layout');
              if (!layout || layout.getAttribute('data-chat-streaming') === 'true') return false;
              const bubbles = document.querySelectorAll('.chat-msg.assistant');
              const last = bubbles[bubbles.length - 1];
              if (!last) return false;
              const txt = (last.innerText || '').trim();
              return txt.length > 20 && !!last.querySelector('.chat-msg-content');
            }"""
        )
        if done:
            break
    page.wait_for_timeout(2200)
    out["turn_elapsed_s"] = round(time.time() - t0, 1)
    out["turn_done"] = done
    out["markdown_blocks"] = page.evaluate(
        """() => ({
          tables: document.querySelectorAll('.chat-msg-content table').length,
          headings: document.querySelectorAll('.chat-msg-content h1,.chat-msg-content h2,.chat-msg-content h3,.chat-msg-content h4').length,
          lists: document.querySelectorAll('.chat-msg-content ul,.chat-msg-content ol').length,
        })"""
    )
    out["followups"] = page.locator(
        ".chat-followups .suggestion-chip"
    ).all_inner_texts()
    out["followup_insight"] = (
        page.locator('[data-chat-role="followup-insight"]').inner_text()
        if page.locator('[data-chat-role="followup-insight"]').count()
        else ""
    )
    out["placeholder_after"] = page.locator("#chat-input").get_attribute("placeholder")
    page.screenshot(path="/tmp/opencode/v6_conversation.jpg", type="jpeg", quality=35)

    # Show-all modal still works and now returns more variants.
    page.locator('[data-chat-role="show-all-suggestions"]').first.click()
    page.wait_for_timeout(4500)
    out["modal_chips"] = page.locator(
        '[data-chat-role="suggestions-modal-chips"] .chat-variant-chip'
    ).count()
    out["modal_heavy"] = page.locator(
        '[data-chat-role="suggestions-modal-heavy-chips"] .chat-variant-chip'
    ).count()
    out["modal_insights"] = page.locator(".chat-variant-insight").count()
    page.locator('[data-chat-role="suggestions-modal-close"]').click()

    # Mobile sanity.
    mctx = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True)
    login(mctx)
    mpage = mctx.new_page()
    mpage.goto(BASE + "/chat", wait_until="domcontentloaded", timeout=45000)
    mpage.wait_for_timeout(2000)
    out["mobile"] = mpage.evaluate(
        """() => ({
          overflowX: document.documentElement.scrollWidth > innerWidth + 1,
          sidebar: Array.from(document.querySelectorAll('.sidebar')).filter(el => getComputedStyle(el).display !== 'none').length,
          configVisible: (() => { const el = document.querySelector('.chat-config-bar'); if (!el) return false; const r = el.getBoundingClientRect(); return getComputedStyle(el).display !== 'none' && r.width > 0 && r.height > 0; })(),
          composerVisible: (() => { const r = document.querySelector('.chat-composer').getBoundingClientRect(); return r.bottom <= innerHeight + 2 && r.height > 30; })(),
        })"""
    )
    mpage.screenshot(path="/tmp/opencode/v6_mobile.jpg", type="jpeg", quality=35)

    out["errors"] = errors[:10]
    out["failed"] = failed[:10]
    print(json.dumps(out, indent=2))
    browser.close()
