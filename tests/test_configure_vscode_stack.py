"""Tests for scripts/configure_vscode_stack.py."""

import importlib.util
import json
import os
from pathlib import Path

SCRIPT_PATH = (
    Path(__file__).resolve().parents[1] / "scripts" / "configure_vscode_stack.py"
)
SPEC = importlib.util.spec_from_file_location("configure_vscode_stack", SCRIPT_PATH)
assert SPEC is not None and SPEC.loader is not None
configure = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(configure)

TEMPLATE_PATH = (
    Path(__file__).resolve().parents[1] / "config" / "vscode" / "settings.json"
)


def test_parse_env_text_supports_quotes_export_and_comments() -> None:
    env = configure.parse_env_text(
        "# comment\n"
        "PLAIN=value\n"
        "export EXPORTED='quoted value'\n"
        'DOUBLE="double value"\n'
        "INVALID LINE\n"
        "WITH_EQUALS=a=b=c\n"
    )
    assert env == {
        "PLAIN": "value",
        "EXPORTED": "quoted value",
        "DOUBLE": "double value",
        "WITH_EQUALS": "a=b=c",
    }


def test_format_systemd_env_quotes_and_escapes_newlines() -> None:
    rendered = configure.format_systemd_env(
        {"B_KEY": "two words", "A_LINE": "one\ntwo"}
    )
    assert rendered == 'A_LINE="one\\ntwo"\nB_KEY="two words"\n'


def test_build_chat_language_models_adds_direct_byok_providers() -> None:
    env = {
        "OPENCODE_GO_API_KEY": "test-opencode",
        "LITELLM_API_KEY": "test-litellm",
        "ROUTER9_API_KEY": "test-router",
        "AZURE_FOUNDRY_KEY_UE2": "test-azure",
        "DEEPSEEK_API_KEY": "test-deepseek",
    }
    providers = configure.build_chat_language_models(env)
    by_name = {provider["name"]: provider for provider in providers}
    assert "Hermes Smart Router (Auto Failover + Cache)" in by_name
    assert by_name["OpenCode Go (Direct BYOK)"]["apiKey"] == "test-opencode"
    assert by_name["OpenCode Go (Direct BYOK)"]["vendor"] == "customendpoint"
    assert by_name["LiteLLM Proxy (Direct BYOK)"]["apiKey"] == "test-litellm"
    assert by_name["9Router (Direct BYOK)"]["apiKey"] == "test-router"
    assert by_name["Azure Foundry (Direct BYOK)"]["apiKey"] == "test-azure"
    assert "DeepSeek (Direct BYOK)" not in by_name
    opencode_models = by_name["OpenCode Go (Direct BYOK)"]["models"]
    assert opencode_models[0]["requestHeaders"] == {
        "x-opencode-session": "ses_vscode_byok"
    }
    assert "requestHeaders" not in by_name["LiteLLM Proxy (Direct BYOK)"]["models"][0]


def test_build_chat_language_models_omits_direct_groups_without_keys() -> None:
    providers = configure.build_chat_language_models({})
    assert all(not provider.get("apiKey") for provider in providers)
    assert len(providers) == 11


def test_build_chat_language_models_can_omit_ollama() -> None:
    providers = configure.build_chat_language_models({}, include_ollama=False)
    names = [provider["name"] for provider in providers]
    assert "Ollama (100% Local Offline)" not in names
    assert len(providers) == 10


def test_build_mcp_config_resolves_host_local_binary(tmp_path: Path) -> None:
    fake = tmp_path / ".local/bin/codegraph"
    fake.parent.mkdir(parents=True)
    fake.write_text("#!/bin/sh\n", encoding="utf-8")
    existing = {
        "servers": {
            "dynamic-workflow": {"type": "http", "url": "http://127.0.0.1:4098/mcp"}
        }
    }
    config = configure.build_mcp_config(existing, tmp_path)
    assert config["servers"]["codegraph"]["command"] == str(fake)
    assert config["servers"]["codegraph"]["args"] == ["serve", "--mcp"]
    assert config["servers"]["dynamic-workflow"]["type"] == "http"
    assert "n8n" not in config["servers"]


def test_build_mcp_config_preserves_custom_servers_and_inputs(tmp_path: Path) -> None:
    github = {
        "type": "http",
        "url": "https://github-mcp.example.test/",
        "headers": {"Authorization": "Bearer ${input:github-token}"},
    }
    inputs = [{"id": "github-token", "type": "promptString", "password": True}]
    existing = {"servers": {"github": github}, "inputs": inputs}

    config = configure.build_mcp_config(existing, tmp_path)

    assert config["servers"].get("github") == github
    assert config["inputs"] == inputs
    assert "codegraph" in config["servers"]


def test_build_mcp_config_removes_n8n_when_url_is_unset(tmp_path: Path) -> None:
    existing = configure.build_mcp_config(
        None,
        tmp_path,
        {
            "N8N_MCP_URL": "https://n8n.example.test/mcp-server/http",
            "N8N_MCP_API_KEY": "test-n8n-jwt",
        },
    )

    config = configure.build_mcp_config(existing, tmp_path, {})

    assert "n8n" not in config["servers"]


def test_build_mcp_config_wires_n8n_when_env_present(tmp_path: Path) -> None:
    env = {
        "N8N_MCP_URL": "https://n8n.example.test/mcp-server/http",
        "N8N_MCP_API_KEY": "test-n8n-jwt",
    }
    config = configure.build_mcp_config(None, tmp_path, env)
    assert config["servers"]["n8n"] == {
        "type": "http",
        "url": "https://n8n.example.test/mcp-server/http",
        "headers": {"Authorization": "Bearer test-n8n-jwt"},
    }


def test_detect_acp_agents_prefers_existing_command(tmp_path: Path) -> None:
    fake = tmp_path / ".local/bin/hermes"
    fake.parent.mkdir(parents=True)
    fake.write_text("#!/bin/sh\n", encoding="utf-8")
    existing = {"Hermes Agent": {"command": str(fake), "args": ["acp"]}}
    agents = configure.detect_acp_agents(tmp_path, existing)
    assert agents["Hermes Agent"] == {"command": str(fake), "args": ["acp"]}
    assert set(agents) == {
        "Hermes Agent",
        "OpenCode 2.0",
        "Antigravity (AGY)",
        "GitHub Copilot CLI",
    }


def test_prune_extensions_keeps_allowlist_and_rewrites_manifest(tmp_path: Path) -> None:
    ext_dir = tmp_path / ".vscode-server/data/extensions"
    for relative in ("keep.ext-1.0", "drop.ext-2.0"):
        target = ext_dir / relative
        target.mkdir(parents=True)
        (target / "package.json").write_text("{}", encoding="utf-8")
    entries = [
        {"identifier": {"id": "keep.ext"}, "relativeLocation": "keep.ext-1.0"},
        {"identifier": {"id": "drop.ext"}, "relativeLocation": "drop.ext-2.0"},
    ]
    (ext_dir / "extensions.json").write_text(json.dumps(entries), encoding="utf-8")
    result = configure.prune_extensions(tmp_path, {"keep.ext"})
    assert "drop.ext" in result["removed"]
    assert "keep.ext" in result["kept"]
    assert (ext_dir / "keep.ext-1.0").exists()
    assert not (ext_dir / "drop.ext-2.0").exists()
    remaining = json.loads((ext_dir / "extensions.json").read_text(encoding="utf-8"))
    assert [entry["identifier"]["id"] for entry in remaining] == ["keep.ext"]


def test_backup_profile_archives_configs_and_manifest(tmp_path: Path) -> None:
    user_dir = tmp_path / ".vscode-server/data/User"
    user_dir.mkdir(parents=True)
    (user_dir / "settings.json").write_text('{"old": true}\n', encoding="utf-8")
    manifest = configure.backup_profile(
        tmp_path, tmp_path / "backups", timestamp="20260101T000000Z"
    )
    archive = Path(manifest["archive"])
    assert archive.is_file()
    assert oct(archive.stat().st_mode & 0o777) == "0o600"
    assert manifest["timestamp"] == "20260101T000000Z"
    assert "manifest.json" in {path.name for path in archive.parent.iterdir()}
    assert ".vscode-server/data/User/settings.json" in manifest["checksums"]


def test_apply_profile_writes_fresh_config_and_env(tmp_path: Path) -> None:
    home = tmp_path
    existing_user = home / ".vscode-server/data/User"
    existing_user.mkdir(parents=True)
    (existing_user / "settings.json").write_text('{"stale": true}\n', encoding="utf-8")
    template = TEMPLATE_PATH
    report = configure.apply_profile(
        home,
        {"OPENCODE_GO_API_KEY": "test-direct-key", "EXTRA_TOKEN": "value with space"},
        template,
        home / "backups",
        prune=False,
        restart=False,
        timestamp="20260101T000001Z",
    )
    saved = json.loads((existing_user / "settings.json").read_text(encoding="utf-8"))
    assert saved["workbench.activityBar.location"] == "top"
    assert saved["chat.agentHost.byokModels.enabled"] is True
    assert saved["github.copilot.clientByokEnabled"] is True
    assert "stale" not in saved
    providers = json.loads(
        (existing_user / "chatLanguageModels.json").read_text(encoding="utf-8")
    )
    assert any(provider.get("apiKey") == "test-direct-key" for provider in providers)
    env_text = (existing_user / "vscode.env").read_text(encoding="utf-8")
    assert 'EXTRA_TOKEN="value with space"' in env_text
    assert oct((existing_user / "vscode.env").stat().st_mode & 0o777) == "0o600"
    dropin = home / ".config/systemd/user/vscode-web.service.d/10-vscode-env.conf"
    assert dropin.is_file()
    assert report["env_keys"] == 2
    assert report["direct_byok_providers"] == ["OpenCode Go (Direct BYOK)"]
    assert Path(report["backup"]["archive"]).is_file()


def test_template_has_layout_and_native_byok_settings() -> None:
    template = json.loads(TEMPLATE_PATH.read_text(encoding="utf-8"))
    assert template["workbench.activityBar.location"] == "top"
    assert (
        template["workbench.secondarySideBar.defaultVisibility"] == "visibleInWorkspace"
    )
    assert template["chat.agentHost.byokModels.enabled"] is True
    assert template["chat.agentHost.byokModels.directEndpoints.enabled"] is True
    assert template["github.copilot.clientByokEnabled"] is True
    assert template["remote.SSH.defaultExtensions"] == ["github.copilot-chat"]
    assert template["chat.editor.wordWrap"] == "on"


def test_default_env_paths_include_unified_and_hermes(
    monkeypatch, tmp_path: Path
) -> None:
    home = tmp_path / "home"
    (home / ".config/ai").mkdir(parents=True)
    (home / ".hermes").mkdir(parents=True)
    (home / ".secrets").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    paths = configure._default_env_paths(None)
    names = [path.name for path in paths]
    assert "unified.env" in names
    assert ".env" in names
    assert paths[0].parents[0].name == "ai"
    assert os.environ.get("HOME") == str(home)
