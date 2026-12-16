import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from playwright.sync_api import sync_playwright  # noqa: E402

from tests.e2e.conftest import chromium_executable  # noqa: E402

with sync_playwright() as pw:
    browser = pw.chromium.launch(executable_path=chromium_executable())
    for name, width, height in [("desktop", 1440, 900), ("android", 412, 915)]:
        ctx = browser.new_context(viewport={"width": width, "height": height})
        page = ctx.new_page()
        page.goto("http://127.0.0.1:8765/chat", wait_until="domcontentloaded")
        page.wait_for_timeout(1800)
        page.screenshot(path=f"/tmp/opencode/chat-{name}-before.png", full_page=False)
        print(
            name,
            page.evaluate(
                """() => { const q=s=>document.querySelector(s); const r=s=>{const e=q(s);if(!e)return null;const b=e.getBoundingClientRect();return [Math.round(b.x),Math.round(b.y),Math.round(b.width),Math.round(b.height)]}; return {layout:r('.chat-layout'),messages:r('.chat-messages'),composer:r('.chat-composer'),input:r('#chat-input'),tools:r('.chat-composer-tools'),config:r('.chat-config-bar'),telemetry:r('.chat-telemetry-strip'),hint:r('.chat-composer-hint'),follow:r('.chat-followups'),suggest:r('.chat-suggestions'),rail:r('.chat-railbar'),msgCount:document.querySelectorAll('.chat-msg').length,scrollH:q('.chat-messages')?.scrollHeight}; }"""
            ),
        )
        ctx.close()
    browser.close()
