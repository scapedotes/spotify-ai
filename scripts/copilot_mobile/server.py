#!/usr/bin/env python3
"""Copilot Mobile — tiny mobile-first chat proxy for the local model bridge.

Serves a PWA on 127.0.0.1:8099 and proxies chat requests to the local
OpenAI-compatible model bridge (127.0.0.1:4097). No third-party services.
"""

import json
import os
import sys
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = os.environ.get("COPILOT_MOBILE_HOST", "127.0.0.1")
PORT = int(os.environ.get("COPILOT_MOBILE_PORT", "8099"))
ROOT = os.path.dirname(os.path.abspath(__file__))

MODELS = {
    "auto": {
        "url": "http://127.0.0.1:4097/smart/v1/chat/completions",
        "model": "hermes-auto",
        "label": "Hermes Auto",
    },
    "deepseek": {
        "url": "http://127.0.0.1:4097/opencode/v1/chat/completions",
        "model": "deepseek-v4.1-flash",
        "label": "DeepSeek v4.1 Flash",
    },
    "hermes": {
        "url": "http://127.0.0.1:4097/hermes/v1/chat/completions",
        "model": "hermes-agent",
        "label": "Hermes Agent",
    },
    "fast": {
        "url": "http://127.0.0.1:4097/smart/v1/chat/completions",
        "model": "hermes-fast",
        "label": "Hermes Fast",
    },
    "deep": {
        "url": "http://127.0.0.1:4097/smart/v1/chat/completions",
        "model": "hermes-deep",
        "label": "Hermes Deep",
    },
    "review": {
        "url": "http://127.0.0.1:4097/smart/v1/chat/completions",
        "model": "hermes-review",
        "label": "Hermes Review",
    },
}

MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".webmanifest": "application/manifest+json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".json": "application/json; charset=utf-8",
}


def call_bridge(choice, messages, system, temperature):
    spec = MODELS.get(choice) or MODELS["auto"]
    msgs = []
    if system:
        msgs.append({"role": "system", "content": system})
    msgs.extend(messages)
    payload = {
        "model": spec["model"],
        "messages": msgs,
        "temperature": temperature,
        "max_tokens": 2048,
        "stream": False,
    }
    req = urllib.request.Request(
        spec["url"],
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "Authorization": "Bearer local"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            data = json.loads(r.read().decode())
        choice0 = (data.get("choices") or [{}])[0]
        msg = choice0.get("message") or {}
        reply = msg.get("content") or msg.get("reasoning_content") or ""
        return {
            "ok": True,
            "reply": reply,
            "model": data.get("model") or spec["model"],
            "choice": choice,
            "usage": data.get("usage") or {},
        }
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")[:400]
        return {"ok": False, "error": f"Bridge HTTP {e.code}: {body}"}
    except Exception as e:
        return {
            "ok": False,
            "error": f"Bridge error: {type(e).__name__}: {str(e)[:200]}",
        }


class Handler(BaseHTTPRequestHandler):
    server_version = "CopilotMobile/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def send_json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_file(self, rel):
        path = os.path.realpath(os.path.join(ROOT, rel))
        if not path.startswith(ROOT + os.sep) or not os.path.isfile(path):
            self.send_response(404)
            self.end_headers()
            return
        ext = os.path.splitext(path)[1]
        body = open(path, "rb").read()
        self.send_response(200)
        self.send_header("Content-Type", MIME.get(ext, "application/octet-stream"))
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/api/status":
            self.send_json(
                200, {"ok": True, "models": {k: v["label"] for k, v in MODELS.items()}}
            )
            return
        if path in ("/", "/index.html"):
            self.send_file("index.html")
        elif path == "/manifest.webmanifest":
            self.send_file("manifest.webmanifest")
        elif path == "/sw.js":
            self.send_file("sw.js")
        elif path == "/icon.svg":
            self.send_file("icon.svg")
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        if self.path.split("?", 1)[0] != "/api/chat":
            self.send_json(404, {"ok": False, "error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode())
        except Exception as e:
            self.send_json(400, {"ok": False, "error": f"bad json: {e}"})
            return
        messages = body.get("messages") or []
        if not isinstance(messages, list) or not messages:
            self.send_json(400, {"ok": False, "error": "messages required"})
            return
        clean = []
        for m in messages[-24:]:
            if (
                isinstance(m, dict)
                and m.get("role") in ("user", "assistant")
                and m.get("content")
            ):
                clean.append({"role": m["role"], "content": str(m["content"])[:12000]})
        if not clean:
            self.send_json(400, {"ok": False, "error": "no valid messages"})
            return
        try:
            temp = float(body.get("temperature", 0.3))
        except Exception:
            temp = 0.3
        system = body.get("system") or (
            "You are Copilot Mobile, a concise, capable coding and automation assistant for the user's "
            "Replica VPS. Use markdown when useful. Prefer concrete steps and working code."
        )
        result = call_bridge(
            str(body.get("choice") or "auto"), clean, system, max(0.0, min(1.5, temp))
        )
        self.send_json(200 if result.get("ok") else 502, result)


if __name__ == "__main__":
    os.chdir(ROOT)
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"Copilot Mobile listening on http://{HOST}:{PORT}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
