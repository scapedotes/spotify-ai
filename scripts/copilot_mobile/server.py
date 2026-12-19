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

LINK_DEFAULTS = {
    "vscode_cloudy": "https://cloudy.tailb9956.ts.net:8458/",
    "vscode_public": "https://vscode.domenode.cloud/",
    "vscode_workspace": "https://cloudy.tailb9956.ts.net:8458/?folder=/home/ubuntu/repos/my-repo",
    "t3": "https://cloudy.tailb9956.ts.net:8446/",
    "opencode": "https://cloudy.tailb9956.ts.net:8447/",
    "n8n_cloudy": "https://n8nwithpostgrescs2459327jvkc4a-n8nwithpo-045ed2-164-37-124-45.sslip.io/",
    "n8n_onecom": "https://n8nwithpostgrescs2456083nyf3a3-n8nwithpo-5733bd-164-37-124-101.sslip.io/",
}
LINK_ENV_KEYS = {
    "vscode_cloudy": "COPILOT_MOBILE_LINK_VSCODE_CLOUDY",
    "vscode_public": "COPILOT_MOBILE_LINK_VSCODE_PUBLIC",
    "vscode_workspace": "COPILOT_MOBILE_LINK_VSCODE_WORKSPACE",
    "t3": "COPILOT_MOBILE_LINK_T3",
    "opencode": "COPILOT_MOBILE_LINK_OPENCODE",
    "n8n_cloudy": "COPILOT_MOBILE_LINK_N8N_CLOUDY",
    "n8n_onecom": "COPILOT_MOBILE_LINK_N8N_ONECOM",
}
N8N_ALLOWED_WEBHOOKS = {
    "ai-stack-health": "GET",
    "fleet-status": "GET",
    "github-repo-lookup": "POST",
    "ai-chat": "POST",
}
BYOK_PATH = os.environ.get(
    "COPILOT_MOBILE_BYOK_PATH",
    os.path.expanduser("~/.vscode-server/data/User/chatLanguageModels.json"),
)
BYOK_FALLBACK_PROVIDERS = (
    ("Hermes Smart Router", "customendpoint"),
    ("OpenCode Go", "customendpoint"),
    ("LiteLLM Proxy", "customendpoint"),
    ("9Router", "customendpoint"),
    ("Azure Foundry Direct", "customendpoint"),
    ("Hermes Agent", "customendpoint"),
    ("Antigravity (AGY)", "customendpoint"),
    ("Ollama", "customendpoint"),
)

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


def get_links() -> dict[str, str]:
    """Return launchpad links with env overrides evaluated on each call."""
    return {
        key: os.environ.get(LINK_ENV_KEYS[key], default)
        for key, default in LINK_DEFAULTS.items()
    }


def parse_byok(data: object) -> dict[str, object]:
    """Reduce provider config to names/vendors/model ids only (never secrets)."""
    providers: list[dict[str, object]] = []
    if isinstance(data, list):
        for item in data:
            if not isinstance(item, dict):
                continue
            name = item.get("name") or item.get("providerId") or item.get("id")
            if not isinstance(name, str) or not name.strip():
                continue
            vendor = item.get("vendor") if isinstance(item.get("vendor"), str) else ""
            models: list[str] = []
            for key in (
                "models",
                "modelList",
                "modelConfigurations",
                "localAndProjectModels",
            ):
                raw = item.get(key)
                if not isinstance(raw, list):
                    continue
                for entry in raw:
                    if isinstance(entry, str):
                        models.append(entry)
                    elif isinstance(entry, dict):
                        model_id = (
                            entry.get("id") or entry.get("modelId") or entry.get("name")
                        )
                        if isinstance(model_id, str):
                            models.append(model_id)
            providers.append(
                {
                    "name": name[:80],
                    "vendor": vendor[:60],
                    "models": sorted(set(models))[:50],
                }
            )
    if not providers:
        return {
            "ok": True,
            "source": "fallback",
            "providers": [
                {"name": name, "vendor": vendor, "models": []}
                for name, vendor in BYOK_FALLBACK_PROVIDERS
            ],
        }
    return {"ok": True, "source": "config", "providers": providers[:40]}


def byok_summary(path: str | None = None) -> dict[str, object]:
    """Read chatLanguageModels.json safely and return a redacted summary."""
    target = path or os.environ.get("COPILOT_MOBILE_BYOK_PATH") or BYOK_PATH
    try:
        with open(target, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except OSError:
        data = None
    except ValueError:
        data = None
    return parse_byok(data)


def get_n8n_base() -> str:
    """Return the configured primary n8n base URL without trailing slash."""
    return (
        os.environ.get("COPILOT_MOBILE_N8N_BASE")
        or os.environ.get(LINK_ENV_KEYS["n8n_cloudy"])
        or LINK_DEFAULTS["n8n_cloudy"]
    ).rstrip("/")


def call_n8n_webhook(
    webhook: str, payload: dict[str, object] | None = None, timeout: float = 15.0
) -> dict[str, object]:
    """Call an allowlisted n8n webhook on the primary VPS and return parsed JSON."""
    method = N8N_ALLOWED_WEBHOOKS.get(webhook)
    if not method:
        return {"ok": False, "error": f"Webhook not allowed: {webhook}"}
    url = f"{get_n8n_base()}/webhook/{webhook}"
    headers = {"Accept": "application/json", "User-Agent": "CopilotMobile/1.1"}
    data = None
    if method == "POST":
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload or {}).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            parsed = json.loads(raw) if raw.strip() else {}
            return {
                "ok": True,
                "webhook": webhook,
                "status": int(resp.status),
                "data": parsed,
            }
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:300]
        return {
            "ok": False,
            "webhook": webhook,
            "error": f"n8n HTTP {exc.code}: {body}",
        }
    except Exception as exc:
        return {
            "ok": False,
            "webhook": webhook,
            "error": f"n8n error: {type(exc).__name__}: {str(exc)[:200]}",
        }


def resolve_static(rel: str) -> str | None:
    """Resolve a static asset inside ROOT, refusing traversal escapes."""
    path = os.path.realpath(os.path.join(ROOT, rel))
    if not path.startswith(ROOT + os.sep) or not os.path.isfile(path):
        return None
    return path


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
        path = resolve_static(rel)
        if not path:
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
                200,
                {
                    "ok": True,
                    "models": {k: v["label"] for k, v in MODELS.items()},
                    "links": get_links(),
                },
            )
            return
        if path == "/api/links":
            self.send_json(200, {"ok": True, "links": get_links()})
            return
        if path == "/api/byok":
            self.send_json(200, byok_summary())
            return
        if path == "/api/n8n/status":
            result = call_n8n_webhook("fleet-status", timeout=10.0)
            if not result.get("ok"):
                result = call_n8n_webhook("ai-stack-health", timeout=10.0)
            self.send_json(200 if result.get("ok") else 502, result)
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
        path = self.path.split("?", 1)[0]
        if path == "/api/n8n/trigger":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode() or "{}")
            except Exception as e:
                self.send_json(400, {"ok": False, "error": f"bad json: {e}"})
                return
            webhook = str(body.get("webhook") or "").strip("/")
            payload = body.get("payload")
            if payload is not None and not isinstance(payload, dict):
                self.send_json(400, {"ok": False, "error": "payload must be an object"})
                return
            result = call_n8n_webhook(webhook, payload)
            code = (
                200
                if result.get("ok")
                else (400 if webhook not in N8N_ALLOWED_WEBHOOKS else 502)
            )
            self.send_json(code, result)
            return
        if path != "/api/chat":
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
