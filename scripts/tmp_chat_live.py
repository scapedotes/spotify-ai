import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from playwright.sync_api import sync_playwright  # noqa: E402

from tests.e2e.conftest import chromium_executable  # noqa: E402

BASE = "http://127.0.0.1:8765"


def geometry(page):
    return page.evaluate(
        """() => {
          const q = s => document.querySelector(s);
          const r = s => { const e = q(s); if (!e) return null; const b = e.getBoundingClientRect(); return [Math.round(b.x), Math.round(b.y), Math.round(b.width), Math.round(b.height)]; };
          const vis = s => { const e = q(s); if (!e) return false; const b = e.getBoundingClientRect(); return b.width > 0 && b.height > 0 && getComputedStyle(e).display !== 'none'; };
          const cfg = [...document.querySelectorAll('.chat-config-bar label')].filter(l => l.getBoundingClientRect().width > 0).map(l => l.className.split('--').pop());
          return {
            vw: innerWidth, vh: innerHeight,
            layout: r('.chat-layout'), messages: r('.chat-messages'), composer: r('.chat-composer'),
            input: r('#chat-input'), config: r('.chat-config-bar'), follow: r('.chat-followups'),
            rail: r('.chat-railbar'), visibleConfig: cfg,
            msgCount: document.querySelectorAll('.chat-msg').length,
            welcome: !!q('.chat-welcome'),
            overflowX: document.documentElement.scrollWidth > innerWidth + 1,
            chipCount: document.querySelectorAll('.chat-followup-chip').length,
            chips: [...document.querySelectorAll('.chat-followup-chip')].map(c => c.innerText.trim()).slice(0, 6),
            inputMin: q('#chat-input') ? getComputedStyle(q('#chat-input')).minHeight : null,
            progressVisible: vis('[data-chat-role="progress"]'),
            progressText: q('[data-chat-role="progress-label"]')?.textContent.trim() || '',
            stream: q('.chat-layout')?.getAttribute('data-chat-streaming'),
          };
        }"""
    )


def wait_turn(page, timeout=60000):
    page.wait_for_function(
        """() => {
          const root = document.querySelector('.chat-layout');
          const last = document.querySelector('.chat-msg.assistant:last-of-type .chat-msg-content');
          return root && root.getAttribute('data-chat-streaming') !== 'true' &&
                 last && (last.textContent || '').trim().length > 20;
        }""",
        timeout=timeout,
    )


with sync_playwright() as pw:
    browser = pw.chromium.launch(executable_path=chromium_executable())
    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE + "/chat", wait_until="domcontentloaded")
    page.wait_for_timeout(2200)
    before = geometry(page)
    print("desktop_restored", json.dumps(before))

    # Clear -> empty; reload must stay empty.
    page.locator('[data-chat-role="clear-thread"]').click()
    page.wait_for_timeout(1200)
    cleared = geometry(page)
    print("after_clear", json.dumps(cleared))
    page.reload(wait_until="domcontentloaded")
    page.wait_for_timeout(2200)
    reloaded_clear = geometry(page)
    print("reload_after_clear", json.dumps(reloaded_clear))

    # One real turn, then reload and compare.
    page.fill("#chat-input", "What are my top 3 artists this month?")
    page.press("#chat-input", "Enter")
    page.wait_for_timeout(300)
    thinking = geometry(page)
    print("while_thinking", json.dumps(thinking))
    wait_turn(page)
    page.wait_for_timeout(2500)
    after_turn = geometry(page)
    print("after_turn", json.dumps(after_turn))
    answer = page.locator(".chat-msg.assistant .chat-msg-content").last.inner_text()
    page.screenshot(path="/tmp/opencode/chat-desktop-live.png")
    page.reload(wait_until="domcontentloaded")
    page.wait_for_timeout(2600)
    restored = geometry(page)
    answer2 = page.locator(".chat-msg.assistant .chat-msg-content").last.inner_text()
    print(
        "reload_after_turn",
        json.dumps(restored),
        "same_answer",
        answer[:40] == answer2[:40],
    )
    ctx.close()

    for name, width, height in [("android", 412, 915), ("android-large", 480, 1040)]:
        ctx = browser.new_context(viewport={"width": width, "height": height})
        page = ctx.new_page()
        page.goto(BASE + "/chat", wait_until="domcontentloaded")
        page.wait_for_timeout(2200)
        print(name, json.dumps(geometry(page)))
        page.screenshot(path=f"/tmp/opencode/chat-{name}-live.png")
        ctx.close()

    print("page_errors", errors)
    browser.close()
