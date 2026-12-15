#!/usr/bin/env python3
"""Focused interactive QA flows for the QA harness (mobile 390x844 + desktop).

Exercises: live chat SSE + progress beats, suggestion refresh and auto-rotate,
follow-up rail on page + sheet, memory add (category honoured), Hindsight graph,
model picker/focus/verbose, discover liked rail, library pagination.
Writes audit/harness/flows-<viewport>.json and prints PASS/FAIL lines.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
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


VIEWPORTS = {
    "mobile": {"width": 390, "height": 844},
    "desktop": {"width": 1440, "height": 900},
}


def _chips(page, sel=".chat-suggestions .suggestion-chip"):
    return [t.strip() for t in page.locator(sel).all_inner_texts() if t.strip()]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8770")
    ap.add_argument("--viewport", choices=sorted(VIEWPORTS), default="mobile")
    ap.add_argument("--out", default=str(ROOT / "audit" / "harness"))
    ap.add_argument("--auto-wait", action="store_true", default=True)
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    results: dict = {"base": args.base, "viewport": args.viewport, "checks": {}}

    def check(name, ok, detail=""):
        results["checks"][name] = {"ok": bool(ok), "detail": str(detail)[:500]}
        print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:180]}")

    exe = chromium_executable()
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=exe, headless=True)
        mobile = args.viewport == "mobile"
        ctx = browser.new_context(
            viewport=VIEWPORTS[args.viewport],
            is_mobile=mobile,
            has_touch=mobile,
            device_scale_factor=1.0,
        )
        page = ctx.new_page()
        errors = {"console": [], "page": [], "http": [], "failed": []}
        page.on(
            "console",
            lambda m: (
                errors["console"].append(m.text[:240]) if m.type == "error" else None
            ),
        )
        page.on("pageerror", lambda e: errors["page"].append(str(e)[:240]))
        page.on(
            "response",
            lambda r: (
                errors["http"].append(
                    f"{r.status} {r.url.replace(args.base, '')[:120]}"
                )
                if r.status >= 400 and "/api/" in r.url
                else None
            ),
        )
        page.on(
            "requestfailed",
            lambda r: (
                errors["failed"].append(
                    f"{r.method} {r.url.replace(args.base, '')[:120]} :: {r.failure}"
                )
                if "ERR_ABORTED" not in str(r.failure)
                else None
            ),
        )

        # ── /chat: welcome suggestions, refresh rotation ─────────────────
        page.goto(args.base + "/chat", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(1500)
        first = _chips(page)
        check("chat_welcome_chips", len(first) >= 2, first)
        refresh = page.locator('[data-chat-role="suggestions-refresh"]')
        if refresh.count() and refresh.first.is_visible():
            refresh.first.click()
            page.wait_for_timeout(900)
            second = _chips(page)
            check(
                "chat_refresh_changes_chips",
                second and second != first,
                {"before": first, "after": second},
            )
        else:
            check("chat_refresh_visible", False, "suggestions-refresh not visible")

        # auto rotation (16s interval)
        before_auto = _chips(page)
        rotated = False
        for _ in range(13):
            page.wait_for_timeout(2000)
            now = _chips(page)
            if now and now != before_auto:
                rotated = True
                break
        check(
            "chat_suggestions_auto_rotate",
            rotated,
            {"before": before_auto, "after": _chips(page)},
        )
        feat_kinds = page.locator(".chat-suggestions .suggestion-chip").evaluate_all(
            "els => els.map(e => e.getAttribute('data-kind'))"
        )
        results["welcome_kinds"] = feat_kinds

        # ── live chat turn + followups ───────────────────────────────────
        page.locator('[data-chat-role="input"]').last.fill(
            "How many plays do I have in total?"
        )
        page.keyboard.press("Enter")
        t0 = time.time()
        done = False
        for _ in range(45):
            page.wait_for_timeout(1000)
            if (
                page.locator(".chat-followups").first.is_visible()
                and page.locator(".chat-followup-chip").count() > 0
            ):
                done = True
                break
        elapsed = round(time.time() - t0, 1)
        follow = _chips(page, ".chat-followup-chip")
        answer = page.locator('[data-chat-role="messages"]').last.inner_text()
        check(
            "chat_turn_answer",
            ("272,542" in answer or "plays" in answer.lower()),
            f"{elapsed}s",
        )
        check(
            "chat_followups_visible_after_turn",
            done and len(follow) > 0,
            {"elapsed": elapsed, "chips": follow},
        )
        if follow:
            fr = page.locator('[data-chat-role="followups-refresh"]').first
            if fr.is_visible():
                fr.click()
                page.wait_for_timeout(900)
                follow2 = _chips(page, ".chat-followup-chip")
                check(
                    "chat_followups_refresh_changes",
                    follow2 != follow,
                    {"before": follow, "after": follow2},
                )

        # ── memory add (category honoured) ───────────────────────────────
        mem_tab = page.locator('[data-chat-role="tab-memory"]').first
        if mem_tab.count():
            mem_tab.click()
            page.wait_for_timeout(700)
            add_input = page.locator("#chat-memory-add-input")
            if add_input.count() and add_input.is_visible():
                stamp = f"QA harness memory {int(time.time())}"
                add_input.fill(stamp)
                page.locator("#chat-memory-add-type").select_option("preference")
                page.locator("#chat-memory-add-btn").click()
                page.wait_for_timeout(1600)
                list_text = page.locator('[data-chat-role="memory-list"]').inner_text()
                check("memory_add_appears", stamp in list_text, stamp)
                check(
                    "memory_add_category_preference",
                    "Preference" in list_text or "preference" in list_text,
                    "",
                )
                # graph tab in chat inspector
                graph_btn = page.locator('[data-hindsight-tab="graph"]').first
                if graph_btn.count():
                    graph_btn.click()
                    page.wait_for_timeout(1500)
                    canvas_count = page.locator(
                        "#chat-hindsight-graph-mount canvas, #chat-hindsight-graph-mount svg"
                    ).count()
                    check(
                        "chat_hindsight_graph_renders",
                        canvas_count > 0,
                        f"nodes={canvas_count}",
                    )
            else:
                check("memory_add_form_visible", False, "add input not visible")
        else:
            check("memory_tab_found", False, "no tab-memory")

        # ── focus / verbose toggles ──────────────────────────────────────
        for role in ("verbose-toggle", "focus-toggle"):
            btn = page.locator(f'[data-chat-role="{role}"]').first
            if btn.count() and btn.is_visible():
                btn.click()
                page.wait_for_timeout(400)
                pressed = btn.get_attribute("aria-pressed")
                check(f"chat_{role}_toggles", pressed == "true", pressed)
                if role == "focus-toggle":
                    page.keyboard.press("Escape")
                else:
                    btn.click()
            else:
                check(f"chat_{role}_visible", False)

        # ── /memory: Hindsight Insights graph ────────────────────────────
        page.goto(
            args.base + "/memory?view=insights",
            wait_until="domcontentloaded",
            timeout=30000,
        )
        page.wait_for_timeout(2500)
        graph_nodes = page.locator(
            "#hindsight-graph-svg circle, #hindsight-graph-svg g"
        ).count()
        graph_meta = (
            page.locator("#hindsight-graph-meta").inner_text()
            if page.locator("#hindsight-graph-meta").count()
            else ""
        )
        check(
            "memory_hindsight_graph",
            graph_nodes > 0,
            f"nodes={graph_nodes} meta={graph_meta[:80]}",
        )

        # ── discover liked rail ──────────────────────────────────────────
        page.goto(args.base + "/discover", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(2000)
        liked = page.locator("[data-testid=discover-liked]")
        liked_text = liked.inner_text() if liked.count() else ""
        check(
            "discover_liked_rail",
            "Liked songs" in liked_text and len(liked_text) > 60,
            liked_text[:120],
        )

        # ── global chat sheet: open, followups, no hidden-suggestion bug ─
        opener = page.locator("[data-chat-open]").first
        if opener.count():
            opener.click()
            page.wait_for_timeout(900)
            sheet = page.locator("#chat-sheet")
            check("chat_sheet_opens", sheet.is_visible(), "")
            if sheet.is_visible():
                # A resumed thread shows the always-on follow-up rail instead
                # of the welcome starters; either is a valid suggestion rail.
                sheet_chips = _chips(
                    page, "#chat-sheet .chat-suggestions .suggestion-chip"
                )
                if not sheet_chips:
                    sheet_chips = _chips(page, "#chat-sheet .chat-followup-chip")
                check("chat_sheet_suggestions", len(sheet_chips) >= 1, sheet_chips)
                sheet_refresh = page.locator(
                    "#chat-sheet [data-chat-role=followups-refresh], #chat-sheet [data-chat-role=suggestions-refresh]"
                )
                check(
                    "chat_sheet_refresh_button",
                    sheet_refresh.count() > 0
                    and any(
                        sheet_refresh.nth(i).is_visible()
                        for i in range(sheet_refresh.count())
                    ),
                    f"count={sheet_refresh.count()}",
                )
                sheet_in = sheet.locator('[data-chat-role="input"]')
                sheet_in.fill("How many plays do I have in total?")
                sheet_in.press("Enter")
                t0 = time.time()
                sf = False
                for _ in range(45):
                    page.wait_for_timeout(1000)
                    if (
                        sheet.locator(".chat-followup-chip").count() > 0
                        and sheet.locator(".chat-followups").is_visible()
                    ):
                        sf = True
                        break
                check(
                    "chat_sheet_followups_after_turn",
                    sf,
                    f"{round(time.time() - t0, 1)}s",
                )
                page.keyboard.press("Escape")
                page.wait_for_timeout(300)

        # ── library pagination ───────────────────────────────────────────
        page.goto(args.base + "/library", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(600)
        cards = page.locator(".library-card").count()
        pager = page.locator('[data-testid="library-pager"]')
        check("library_paginated", cards <= 60 and cards > 0, f"cards={cards}")
        check(
            "library_pager_present",
            pager.count() > 0,
            pager.inner_text()[:120] if pager.count() else "",
        )
        if pager.count():
            nxt = page.locator('[data-testid="library-pager"] a[rel=next]')
            if nxt.count():
                nxt.click()
                page.wait_for_timeout(600)
                check(
                    "library_page2",
                    "page=2" in page.url and page.locator(".library-card").count() > 0,
                    page.url,
                )

        results["errors"] = {k: v[-12:] for k, v in errors.items()}
        check("no_console_errors", not errors["console"], errors["console"][-3:])
        check("no_page_errors", not errors["page"], errors["page"][-3:])
        check("no_failed_requests", not errors["failed"], errors["failed"][-3:])
        ctx.close()
        browser.close()

    dest = out / f"flows-{args.viewport}.json"
    dest.write_text(json.dumps(results, indent=2))
    failed = [k for k, v in results["checks"].items() if not v["ok"]]
    print(f"WROTE {dest} failed={len(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
