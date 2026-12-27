"""Contract tests for GitHub.com Remote Copilot, Devcontainer, and VPS Tunnel configs."""

import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_devcontainer_configures_stable_copilotd_and_full_uv_extras() -> None:
    path = REPO_ROOT / ".devcontainer" / "devcontainer.json"
    data = json.loads(path.read_text(encoding="utf-8"))

    assert data["image"] == "mcr.microsoft.com/devcontainers/python:3-3.14-bookworm"
    features = data["features"]
    assert "ghcr.io/github/copilot-host/copilotd:0" in features
    assert "ghcr.io/devcontainers-extra/features/uv:1" in features

    post_create = str(data["postCreateCommand"])
    assert "uv sync --frozen" in post_create
    for extra in ("aws", "oracle", "gcp", "alibaba", "ai"):
        assert f"--extra {extra}" in post_create, f"Missing --extra {extra}"

    vscode = data["customizations"]["vscode"]
    assert "GitHub.copilot-chat" in vscode["extensions"]
    assert vscode["settings"]["github.copilot.chat.cli.remote.enabled"] is True
    assert 8765 in data["forwardPorts"]


def test_vscode_settings_enables_remote_copilot_cli() -> None:
    path = REPO_ROOT / ".vscode" / "settings.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data.get("github.copilot.chat.cli.remote.enabled") is True


def test_remote_vscode_systemd_units_exist_and_target_correct_commands() -> None:
    agent_host = (
        REPO_ROOT / "config" / "systemd" / "vscode-agent-host.service"
    ).read_text(encoding="utf-8")
    assert "code agent host --github-environment" in agent_host
    assert "Restart=on-failure" in agent_host

    tunnel = (REPO_ROOT / "config" / "systemd" / "vscode-tunnel.service").read_text(
        encoding="utf-8"
    )
    assert "code tunnel --accept-server-license-terms" in tunnel
    assert "Restart=on-failure" in tunnel
