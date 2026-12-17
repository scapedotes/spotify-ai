#!/usr/bin/env python3
"""Small visual/DOM probe for the chat page."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from playwright.sync_api import sync_playwright  # noqa: E402

BASE = sys.argv[1] if len(sys.argv) > 1 else "https://spotrecap.com"
OUT = sys.argv[2] if len(sys.argv) > 2 else "/tmp/opencode/chat_before.jpg"
PW = ""
for line in (ROOT / ".env").read_text().splitlines():
    if line.startswith("SESSION_PASSWORD="):
        PW = line.split("=", 1)[1].strip().strip('"').strip("'")

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    ctx = browser.new_context(viewport={"width": 1280, "height": 820})
    page = ctx.new_page()
    ctx.request.post(
        BASE + "/api/session/login",
        form={"password": PW, "next": "/chat"},
        max_redirects=0,
    )
    page.goto(BASE + "/chat", wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(2500)
    page.screenshot(path=OUT, type="jpeg", quality=32)
    info = page.evaluate(
        """() => {
          const vis = s => Array.from(document.querySelectorAll(s)).filter(el => {
            const cs = getComputedStyle(el); const r = el.getBoundingClientRect();
            return cs.display !== 'none' && cs.visibility !== 'hidden' && r.width > 0 && r.height > 0;
          });
          return {
            chrome: ['.app-header','.sidebar','.app-sidebar','.tabbar','.mini-player','.app-footer'].map(s => [s, vis(s).length]),
            layout: (() => { const r = document.querySelector('.chat-layout').getBoundingClientRect(); return {x:Math.round(r.x),y:Math.round(r.y),w:Math.round(r.width),h:Math.round(r.height)}; })(),
            visible: ['.chat-railbar','.chat-rails','.chat-tabs','.chat-railbar-actions','.chat-welcome','.chat-suggestions','.chat-suggestions-actions','.chat-followups','.chat-composer','.chat-config-bar','.chat-messages'].map(s => [s, vis(s).length]),
            fonts: {body: getComputedStyle(document.body).fontFamily, msg: getComputedStyle(document.querySelector('.chat-msg-content') || document.body).fontSize},
            inputs: Array.from(document.querySelectorAll('.chat-config-select')).map(el => [el.getAttribute('aria-label'), el.value, el.getBoundingClientRect().width])
          };
        }"""
    )
    print(json.dumps(info, indent=2))
    browser.close()
