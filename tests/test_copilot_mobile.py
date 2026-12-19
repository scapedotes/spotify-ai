"""Tests for the mobile Copilot/VS Code hub in scripts/copilot_mobile."""

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MOBILE_DIR = ROOT / "scripts" / "copilot_mobile"
SPEC = importlib.util.spec_from_file_location(
    "copilot_mobile_server", MOBILE_DIR / "server.py"
)
assert SPEC is not None and SPEC.loader is not None
server = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(server)


class TestLaunchpadLinks:
    """Links are configurable per call and default to the tailnet surfaces."""

    def test_defaults_cover_all_surfaces(self, monkeypatch) -> None:
        for value in server.LINK_ENV_KEYS.values():
            monkeypatch.delenv(value, raising=False)
        links = server.get_links()
        assert set(links) == {
            "vscode_cloudy",
            "vscode_public",
            "vscode_workspace",
            "t3",
            "opencode",
            "n8n_cloudy",
            "n8n_onecom",
        }
        assert links["vscode_cloudy"] == "https://cloudy.tailb9956.ts.net:8458/"
        assert links["vscode_public"] == "https://vscode.domenode.cloud/"
        assert "164-37-124-45.sslip.io" in links["n8n_cloudy"]
        assert "164-37-124-101.sslip.io" in links["n8n_onecom"]

    def test_env_overrides_are_read_on_every_call(self, monkeypatch) -> None:
        monkeypatch.setenv(
            "COPILOT_MOBILE_LINK_VSCODE_CLOUDY", "https://example.test/vscode"
        )
        monkeypatch.setenv("COPILOT_MOBILE_LINK_T3", "https://example.test/t3")
        links = server.get_links()
        assert links["vscode_cloudy"] == "https://example.test/vscode"
        assert links["t3"] == "https://example.test/t3"


class TestByokRedaction:
    """BYOK summaries expose provider/model names only, never secret fields."""

    def test_parse_byok_drops_secret_and_url_fields(self) -> None:
        raw = [
            {
                "name": "OpenCode Go (Direct BYOK)",
                "vendor": "customendpoint",
                "apiKey": "super-secret-key",
                "requestHeaders": {"authorization": "Bearer super-secret-header"},
                "models": [
                    {
                        "id": "deepseek-v4.1-flash",
                        "url": "https://example.test/secret",
                        "apiKey": "nested-secret",
                    },
                    {"id": "glm-5.3", "apiKey": "another-secret"},
                ],
            }
        ]
        summary = server.parse_byok(raw)
        serialized = json.dumps(summary)
        assert "super-secret" not in serialized
        assert "another-secret" not in serialized
        assert "nested-secret" not in serialized
        assert "https://example.test/secret" not in serialized
        assert summary["source"] == "config"
        assert summary["providers"][0]["name"] == "OpenCode Go (Direct BYOK)"
        assert summary["providers"][0]["models"] == ["deepseek-v4.1-flash", "glm-5.3"]

    def test_byok_falls_back_when_file_is_missing(self, tmp_path: Path) -> None:
        summary = server.byok_summary(str(tmp_path / "missing.json"))
        assert summary["source"] == "fallback"
        names = [provider["name"] for provider in summary["providers"]]
        assert "OpenCode Go" in names
        assert all(provider["models"] == [] for provider in summary["providers"])

    def test_byok_reads_temp_config(self, tmp_path: Path, monkeypatch) -> None:
        path = tmp_path / "chatLanguageModels.json"
        path.write_text(
            json.dumps(
                [
                    {
                        "name": "Hermes Agent",
                        "vendor": "customendpoint",
                        "models": [{"id": "hermes-agent"}],
                    }
                ]
            ),
            encoding="utf-8",
        )
        monkeypatch.setenv("COPILOT_MOBILE_BYOK_PATH", str(path))
        summary = server.byok_summary()
        assert summary["source"] == "config"
        assert summary["providers"] == [
            {
                "name": "Hermes Agent",
                "vendor": "customendpoint",
                "models": ["hermes-agent"],
            }
        ]


class TestStaticSafety:
    """Static file resolution never escapes the scripts/copilot_mobile root."""

    def test_resolve_static_rejects_traversal_and_absolute(self) -> None:
        assert server.resolve_static("../server.py") is None
        assert server.resolve_static("/etc/passwd") is None
        assert server.resolve_static("index.html") == str(
            (MOBILE_DIR / "index.html").resolve()
        )

    def test_chat_bridge_validation_helpers_still_exist(self) -> None:
        assert "auto" in server.MODELS
        assert server.MODELS["deepseek"]["model"] == "deepseek-v4.1-flash"

    def test_n8n_webhook_allowlist_blocks_unknown_paths(self) -> None:
        res = server.call_n8n_webhook("../admin")
        assert res["ok"] is False
        assert "not allowed" in str(res["error"]).lower()
        assert "fleet-status" in server.N8N_ALLOWED_WEBHOOKS
        assert "ai-stack-health" in server.N8N_ALLOWED_WEBHOOKS


class TestMobileFrontend:
    """The PWA shell includes the launchpad, mobile ergonomics, and cache bump."""

    def test_index_has_tabs_launchpad_and_safe_areas(self) -> None:
        html = (MOBILE_DIR / "index.html").read_text(encoding="utf-8")
        for marker in (
            'id="tabChat"',
            'id="tabVscode"',
            'id="vscode"',
            'data-link="vscode_cloudy"',
            'data-link="vscode_workspace"',
            'data-link="vscode_public"',
            'data-link="t3"',
            'data-link="opencode"',
            'data-link="n8n_cloudy"',
            'data-link="n8n_onecom"',
            'id="btnN8nFleet"',
            "/api/n8n/trigger",
            'target="_blank" rel="noopener"',
            "viewport-fit=cover",
            "env(safe-area-inset-bottom)",
            "min-height:44px",
            "VS Code Web → Copilot Chat → model picker → Manage Models",
            "/api/links",
            "/api/byok",
            "grid-template-columns:repeat(auto-fill,minmax(230px,1fr))",
        ):
            assert marker in html, f"index.html missing {marker!r}"

    def test_manifest_is_valid_and_has_shortcuts(self) -> None:
        manifest = json.loads(
            (MOBILE_DIR / "manifest.webmanifest").read_text(encoding="utf-8")
        )
        assert manifest["display"] == "standalone"
        assert manifest["start_url"] == "/"
        assert len(manifest["shortcuts"]) >= 2
        assert any("tab=vscode" in item["url"] for item in manifest["shortcuts"])

    def test_service_worker_uses_v2_cache_and_skips_api(self) -> None:
        sw = (MOBILE_DIR / "sw.js").read_text(encoding="utf-8")
        assert "copilot-mobile-v2" in sw
        assert "startsWith('/api/')" in sw
