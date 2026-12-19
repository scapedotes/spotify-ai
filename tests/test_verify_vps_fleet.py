"""Tests for scripts/verify_vps_fleet.py."""

import importlib.util
import subprocess
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "verify_vps_fleet.py"
SPEC = importlib.util.spec_from_file_location("verify_vps_fleet", SCRIPT_PATH)
assert SPEC is not None and SPEC.loader is not None
verify_vps_fleet = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(verify_vps_fleet)


def test_evaluate_http_passes_only_on_expected_status() -> None:
    probe = verify_vps_fleet.HttpProbe("health", "https://example.test/health", 200)
    assert verify_vps_fleet.evaluate_http(probe, 200).ok is True
    assert verify_vps_fleet.evaluate_http(probe, 502).ok is False
    assert verify_vps_fleet.evaluate_http(probe, None).ok is False


def test_evaluate_ssh_reports_exit_code_and_output() -> None:
    ok = subprocess.CompletedProcess(["ssh"], 0, stdout="active\n", stderr="")
    failed = subprocess.CompletedProcess(["ssh"], 3, stdout="inactive\n", stderr="")
    assert verify_vps_fleet.evaluate_ssh("new-vps", ok).ok is True
    result = verify_vps_fleet.evaluate_ssh("new-vps", failed)
    assert result.ok is False
    assert "inactive" in result.detail


def test_run_checks_uses_injected_probes() -> None:
    statuses = {"https://spotrecap.com/health": 200}
    results = verify_vps_fleet.run_checks(
        status_fn=lambda url: statuses.get(url, 200),
        ssh_runner=lambda host, command: subprocess.CompletedProcess(
            [host], 0, stdout="active"
        ),
        include_ssh=True,
    )
    assert results
    assert all(result.ok for result in results)
    assert any(result.name.startswith("ssh ") for result in results)
    names = {result.name for result in results}
    assert "cloudy n8n fleet-status" in names
    assert "cloudy n8n ai-stack-health" in names
    ssh_map = dict(verify_vps_fleet.SSH_PROBES)
    assert "litellm" in ssh_map["new-vps"]
