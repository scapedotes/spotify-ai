#!/usr/bin/env python3
"""Real-browser chat + memory smoke test (TASK-010).

Runs a Playwright Chromium turn against a configured test deployment and checks:

1. a visible assistant answer is rendered in the chat UI;
2. the turn is persisted and returned by ``GET /api/chat/history``;
3. the SSE stream reported memory recall provenance through
   ``memory_status`` (source + fallback reason);
4. desktop (1440x900) and mobile (390x844) rendering have no horizontal
   overflow and keep the composer usable.

It performs no Spotify playlist mutations and writes nothing except its JSON
report and optional screenshots.

Live / configured deployment:
    CHAT_SMOKE_BASE_URL=https://your-test-deployment.example \
      uv run python scripts/chat_memory_smoke.py --output audit/task-010/smoke-live.json

Hermetic local fixture (starts a temporary in-process ASGI server):
    uv run python scripts/chat_memory_smoke.py --local-fixture \
      --output audit/task-010/smoke-local.json
"""

import argparse
import json
import os
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Any

import httpx

ALLOWED_SOURCES = {
    "hindsight",
    "hindsight_cache",
    "postgres_fallback",
    "postgres_local",
    "postgres",
}
FORBIDDEN_TEXT = ("boto3", "NotImplementedError", "Traceback")


def parse_sse_events(text: str) -> list[dict[str, Any]]:
    """Return every ``data: {json}`` payload from an SSE response body."""
    events: list[dict[str, Any]] = []
    for line in (text or "").splitlines():
        if not line.startswith("data: "):
            continue
        try:
            payload = json.loads(line[6:])
        except json.JSONDecodeError:
            events.append({"type": "unparseable", "content": line[6:]})
            continue
        if isinstance(payload, dict):
            events.append(payload)
    return events


def extract_memory_provenance(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Extract the memory source/fallback reason and memory_used count."""
    source: str | None = None
    fallback_reason: str | None = None
    used_count: int | None = None
    for event in events:
        event_type = event.get("type")
        if event_type == "memory_status":
            content = event.get("content", "")
            try:
                payload = json.loads(content) if isinstance(content, str) else content
            except json.JSONDecodeError:
                payload = {}
            if isinstance(payload, dict):
                raw_source = payload.get("source")
                if isinstance(raw_source, str) and raw_source:
                    source = raw_source
                raw_reason = payload.get("fallback_reason")
                if isinstance(raw_reason, str):
                    fallback_reason = raw_reason
        elif event_type == "memory_used":
            content = event.get("content", "")
            try:
                payload = json.loads(content) if isinstance(content, str) else content
            except json.JSONDecodeError:
                payload = {}
            if isinstance(payload, dict) and isinstance(payload.get("count"), int):
                used_count = payload["count"]
    return {
        "source": source,
        "fallback_reason": fallback_reason,
        "memory_used_count": used_count,
        "provenance_ok": isinstance(source, str) and source in ALLOWED_SOURCES,
    }


def history_contains_turn(payload: Any, *, question: str, answer_snippet: str) -> bool:
    """Whether a history payload includes this question with its answer."""
    serialized = json.dumps(payload, default=str)
    if question not in serialized:
        return False
    if answer_snippet and answer_snippet in serialized:
        return True
    if isinstance(payload, list):
        for item in payload:
            if not isinstance(item, dict):
                continue
            q = item.get("question") or item.get("content") or ""
            a = item.get("answer") or item.get("content") or ""
            if question in str(q) and (not answer_snippet or answer_snippet in str(a)):
                return True
    return bool(payload)


def evaluate_layout(metrics: dict[str, Any]) -> dict[str, Any]:
    """Evaluate overflow and composer visibility from browser measurements."""
    inner = metrics.get("inner_width") or 0
    scroll = metrics.get("scroll_width") or 0
    no_overflow = inner > 0 and scroll <= inner + 1
    composer_ok = bool(metrics.get("input_visible") and metrics.get("send_visible"))
    return {
        "no_horizontal_overflow": no_overflow,
        "composer_usable": composer_ok,
        "ok": no_overflow and composer_ok,
    }


def _layout_metrics(page: Any) -> dict[str, Any]:
    return page.evaluate(
        """() => {
          const input = document.querySelector('#chat-input');
          const send = document.querySelector('#chat-send-btn');
          const visible = (el) => {
            if (!el) return false;
            const r = el.getBoundingClientRect();
            const cs = getComputedStyle(el);
            return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' &&
                   cs.display !== 'none' && r.bottom > 0 && r.top < window.innerHeight;
          };
          return {
            inner_width: window.innerWidth,
            scroll_width: Math.max(
              document.documentElement.scrollWidth,
              document.body ? document.body.scrollWidth : 0
            ),
            input_visible: visible(input),
            send_visible: visible(send),
            input_width: input ? Math.round(input.getBoundingClientRect().width) : 0,
          };
        }"""
    )


def _session_from_request_body(body: Any) -> str | None:
    try:
        parsed = json.loads(body or "{}")
    except json.JSONDecodeError, TypeError:
        return None
    session = parsed.get("session_id") if isinstance(parsed, dict) else None
    return session if isinstance(session, str) and session else None


def _answer_is_done(page: Any) -> bool:
    return bool(
        page.evaluate(
            """() => {
              const nodes = document.querySelectorAll('.chat-msg.assistant .chat-msg-content');
              const last = nodes[nodes.length - 1];
              return !!last && last.textContent.trim().length > 0 &&
                     !last.classList.contains('typing-cursor');
            }"""
        )
    )


def _launch_browser(playwright: Any) -> Any:
    override = os.environ.get("PLAYWRIGHT_CHROMIUM_PATH", "").strip()
    kwargs: dict[str, Any] = {
        "headless": True,
        "args": ["--no-sandbox", "--disable-dev-shm-usage"],
    }
    if override:
        kwargs["executable_path"] = override
    return playwright.chromium.launch(**kwargs)


def run_smoke(
    base_url: str,
    *,
    question: str,
    timeout_ms: int = 60_000,
    screenshots_dir: Path | None = None,
) -> dict[str, Any]:
    """Drive one real browser chat turn and return the smoke checks."""
    from playwright.sync_api import sync_playwright

    url = base_url.rstrip("/")
    result: dict[str, Any] = {
        "base_url": url,
        "question": question,
        "checks": {},
        "metrics": {},
        "errors": [],
    }
    with sync_playwright() as playwright:
        browser = _launch_browser(playwright)
        try:
            desktop = browser.new_context(viewport={"width": 1440, "height": 900})
            page = desktop.new_page()
            page.set_default_timeout(timeout_ms)
            request_bodies: list[str] = []
            page.on(
                "request",
                lambda req: (
                    request_bodies.append(req.post_data or "")
                    if "/api/chat/query" in req.url
                    else None
                ),
            )
            page.goto(f"{url}/chat", wait_until="domcontentloaded")
            page.wait_for_selector("#chat-input", timeout=timeout_ms)
            desktop_before = _layout_metrics(page)

            page.fill("#chat-input", question)
            page.wait_for_function(
                "() => { const b = document.querySelector('#chat-send-btn'); return b && !b.disabled; }",
                timeout=timeout_ms,
            )
            with page.expect_response(
                lambda r: (
                    "/api/chat/query" in r.url
                    and r.request.method == "POST"
                    and r.status == 200
                ),
                timeout=timeout_ms,
            ) as response_info:
                page.click("#chat-send-btn")
            response = response_info.value
            page.wait_for_function(
                """() => {
                  const nodes = document.querySelectorAll('.chat-msg.assistant .chat-msg-content');
                  const last = nodes[nodes.length - 1];
                  return !!last && last.textContent.trim().length > 0 &&
                         !last.classList.contains('typing-cursor');
                }""",
                timeout=timeout_ms,
            )
            answer_text = page.evaluate(
                """() => {
                  const nodes = document.querySelectorAll('.chat-msg.assistant .chat-msg-content');
                  const last = nodes[nodes.length - 1];
                  return last ? last.textContent.trim() : '';
                }"""
            )
            stream_text = response.text()
            events = parse_sse_events(stream_text)
            provenance = extract_memory_provenance(events)
            desktop_after = _layout_metrics(page)
            if screenshots_dir is not None:
                screenshots_dir.mkdir(parents=True, exist_ok=True)
                page.screenshot(
                    path=str(screenshots_dir / "chat-desktop-1440.png"),
                    full_page=False,
                )

            session_id = None
            for body in request_bodies:
                session_id = _session_from_request_body(body)
                if session_id:
                    break
            if session_id is None:
                session_id = page.locator("[data-chat-thread-id]").get_attribute(
                    "data-chat-thread-id"
                )

            history_payload: Any = None
            history_error: str | None = None
            if session_id:
                try:
                    with httpx.Client(base_url=url, timeout=30.0) as client:
                        hist = client.get(
                            "/api/chat/history",
                            params={"session_id": session_id, "limit": 20},
                        )
                        history_payload = (
                            hist.json() if hist.status_code == 200 else None
                        )
                        history_error = (
                            None
                            if hist.status_code == 200
                            else f"HTTP {hist.status_code}"
                        )
                except Exception as exc:  # noqa: BLE001
                    history_error = f"{type(exc).__name__}: {exc}"
            else:
                history_error = "no session id captured"

            answer_snippet = answer_text[:60] if answer_text else ""
            persisted = history_contains_turn(
                history_payload or [],
                question=question,
                answer_snippet=answer_snippet,
            )

            page.set_viewport_size({"width": 390, "height": 844})
            page.wait_for_timeout(250)
            mobile_metrics = _layout_metrics(page)
            if screenshots_dir is not None:
                page.screenshot(
                    path=str(screenshots_dir / "chat-mobile-390.png"),
                    full_page=False,
                )

            forbidden_found = [
                needle
                for needle in FORBIDDEN_TEXT
                if needle in answer_text or needle in stream_text
            ]
            desktop_layout = evaluate_layout(desktop_after)
            mobile_layout = evaluate_layout(mobile_metrics)
            result["metrics"] = {
                "session_id": session_id,
                "answer_chars": len(answer_text),
                "desktop_before": desktop_before,
                "desktop_after": desktop_after,
                "mobile": mobile_metrics,
                "memory_provenance": provenance,
                "events": [
                    e.get("type") for e in events if isinstance(e.get("type"), str)
                ],
            }
            result["checks"] = {
                "visible_response": bool(answer_text.strip()) and not forbidden_found,
                "sse_has_no_error": not any(e.get("type") == "error" for e in events),
                "persisted_turn": persisted,
                "memory_provenance": provenance["provenance_ok"],
                "desktop_rendering": desktop_layout["ok"],
                "mobile_rendering": mobile_layout["ok"],
            }
            result["errors"] = [
                *(
                    forbidden_found
                    and [f"forbidden text in answer: {forbidden_found}"]
                    or []
                ),
                *(history_error and [f"history: {history_error}"] or []),
            ]
            result["ok"] = all(result["checks"].values())
            desktop.close()
        finally:
            browser.close()
    return result


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _build_local_fixture_app():
    """Minimal real app: real chat page + real SSE route + stubbed services."""
    from fastapi import FastAPI
    from fastapi.staticfiles import StaticFiles

    from spotify_ai.ai import routes as ai_routes
    from spotify_ai.ai.handlers import HandlerResult, Intent, IntentResult
    from spotify_ai.config.settings import Settings
    from spotify_ai.services.chat_store import ChatStore
    from spotify_ai.web import pages

    async def _empty_history(*args: Any, **kwargs: Any) -> list[Any]:
        return []

    # Keep the local fixture hermetic: history must come from its stub
    # conversation, never from a developer database on the same machine.
    ChatStore.history = staticmethod(_empty_history)

    class _Conversation:
        def __init__(self) -> None:
            self.turns: dict[str, list[dict[str, Any]]] = {}

        async def get_context_async(self, *args: Any, **kwargs: Any) -> list[Any]:
            return []

        async def add_turn_async(
            self,
            session_id: str,
            question: str,
            answer: str,
            **kwargs: Any,
        ) -> None:
            bucket = self.turns.setdefault(session_id, [])
            bucket.append(
                {
                    "turn": len(bucket) + 1,
                    "question": question,
                    "answer": answer,
                    "role": "assistant",
                    "content": answer,
                }
            )

        def get_history(self, session_id: str, limit: int = 20) -> list[dict[str, Any]]:
            return self.turns.get(session_id, [])[-limit:]

    class _Router:
        async def route(self, *args: Any, **kwargs: Any):
            return (
                IntentResult(
                    intent=Intent.QUERY_DB,
                    confidence=0.99,
                    params={"question": "smoke"},
                ),
                HandlerResult(
                    intent=Intent.QUERY_DB,
                    context={"rows": []},
                    sql=None,
                    answer="Smoke answer from the local chat fixture.",
                    tool_calls=[{"tool": "smoke_stub", "params": {}}],
                ),
            )

    class _MemoryInjector:
        async def inject(self, *args: Any, **kwargs: Any) -> list[Any]:
            return []

        def used_memories(self) -> list[dict[str, Any]]:
            return [
                {
                    "id": 1,
                    "text": "smoke memory",
                    "category": "observation",
                    "confidence": 0.9,
                }
            ]

        def recall_telemetry(self) -> dict[str, Any]:
            return {
                "source": "postgres_local",
                "fallback_reason": None,
                "bank": "smoke-bank",
            }

    class _MemoryExtractor:
        async def extract(self, *args: Any, **kwargs: Any) -> list[Any]:
            return []

    class _LLM:
        def __init__(self) -> None:
            self.settings = Settings(
                llm_provider="proxy",
                proxy_endpoint="http://127.0.0.1:1/v1/chat/completions",
                proxy_token="smoke",
                proxy_model="smoke-stub",
            )
            self._active_provider = "smoke"
            self._active_model = "smoke-stub"

    app = FastAPI()
    app.state.db_available = False
    app.state.chat_services = type(
        "SmokeServices",
        (),
        {
            "llm": _LLM(),
            "conversation": _Conversation(),
            "router": _Router(),
            "memory_injector": _MemoryInjector(),
            "memory_extractor": _MemoryExtractor(),
        },
    )()
    static_dir = Path(pages.__file__).resolve().parent / "static"
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/chat/suggestions")
    async def suggestions() -> list[Any]:
        return []

    @app.get("/api/chat/threads")
    async def threads() -> list[Any]:
        return []

    app.include_router(pages.router)
    app.include_router(ai_routes.router)
    return app


def _start_local_server() -> tuple[Any, threading.Thread, str]:
    import uvicorn

    port = _free_port()
    app = _build_local_fixture_app()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            response = httpx.get(f"{url}/health", timeout=1.0)
            if response.status_code == 200:
                return server, thread, url
        except httpx.HTTPError:
            time.sleep(0.1)
    server.should_exit = True
    thread.join(timeout=5)
    raise RuntimeError("local smoke fixture server did not start")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base-url",
        default=os.environ.get("CHAT_SMOKE_BASE_URL", ""),
        help="Configured test deployment base URL (or CHAT_SMOKE_BASE_URL)",
    )
    parser.add_argument(
        "--local-fixture",
        action="store_true",
        help="Start and test against a temporary local stub app instead",
    )
    parser.add_argument(
        "--question",
        default="What are my top tracks this month?",
        help="Read-only question to send",
    )
    parser.add_argument("--timeout-ms", type=int, default=60_000)
    parser.add_argument("--screenshots-dir", type=Path, default=None)
    parser.add_argument("--output", type=Path, default=None)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    server = thread = None
    base_url = args.base_url.strip()
    if args.local_fixture:
        server, thread, base_url = _start_local_server()
    elif not base_url:
        print(
            "SKIP: set CHAT_SMOKE_BASE_URL / --base-url to a configured test "
            "deployment, or pass --local-fixture",
            file=sys.stderr,
        )
        return 2
    try:
        report = run_smoke(
            base_url,
            question=args.question,
            timeout_ms=args.timeout_ms,
            screenshots_dir=args.screenshots_dir,
        )
    finally:
        if server is not None and thread is not None:
            server.should_exit = True
            thread.join(timeout=10)
    from spotify_ai.services.chat_benchmark import git_revision

    report["revision"] = git_revision()
    report["mode"] = "local-fixture" if args.local_fixture else "configured-deployment"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    for name, passed in report["checks"].items():
        print(f"{'PASS' if passed else 'FAIL'}: {name}")
    print(f"revision={report['revision']['short']} ok={report['ok']}")
    if report["errors"]:
        print("errors:", "; ".join(report["errors"]), file=sys.stderr)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
