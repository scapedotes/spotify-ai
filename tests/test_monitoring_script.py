"""A-9, offline half: the monitoring script must say what it claims to do.

The live half of A-9 (a killed job producing a notification) is owner-gated —
no cloud calls from this repository's tests — so these tests assert the
*content* of ``deploy/gcp/monitoring.sh``: that every surface the row names is
created, that the filters reference the right resource type, labels, markers and
path, that the script is idempotent-looking (no create that is not preceded by a
lookup and a delete), and that the H-5 false-alarm guard is present in the
filter rather than in a comment someone has to remember.

Style follows ``tests/test_deploy_smoke_assertions.py``: the bash script is
driven as data here, and ``bash -n`` is run for real so a syntax error cannot
hide behind a string assertion.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
MONITORING_SH = REPO_ROOT / "deploy" / "gcp" / "monitoring.sh"

#: The one project and service this script exists for.
PROJECT = "project-a6cd5f66-cb83-4cbd-a21"
SERVICE = "spotify-ai"

#: The markers the jobs actually write (FAILURE_MARKER in
#: ``jobs/archive_automations.py`` and ``jobs/discover_daily.py``).
ARCHIVE_MARKER = "ARCHIVE_AUTOMATION_FAILED"
DISCOVER_MARKER = "DISCOVER_DAILY_FAILED"

#: H-5's expected-failure marker, the thing the guard excludes.
EXPECTED_MARKER = "EXPECTED_DB_STOP"


@pytest.fixture(scope="module")
def script() -> str:
    assert MONITORING_SH.is_file(), f"missing {MONITORING_SH}"
    return MONITORING_SH.read_text(encoding="utf-8")


# ─────────────────────────────────────────────────────────────────────────────
# It is a real script
# ─────────────────────────────────────────────────────────────────────────────


def test_script_is_a_bash_script_that_parses(script: str) -> None:
    """``bash -n`` is the cheapest proof the file is runnable at all."""
    bash = shutil.which("bash")
    if bash is None:  # pragma: no cover — bash is the deploy target
        pytest.skip("bash not available to syntax-check the script")
    assert script.startswith("#!/usr/bin/env bash")
    assert "set -euo pipefail" in script
    result = subprocess.run(
        [bash, "-n", str(MONITORING_SH)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_script_is_executable() -> None:
    """The other deploy scripts are executable; this one is run the same way."""
    assert MONITORING_SH.stat().st_mode & 0o111, "monitoring.sh is not executable"


def test_no_personal_address_is_hardcoded(script: str) -> None:
    """The channel's address comes from ``ALERT_EMAIL`` — never guessed here."""
    assert 'ALERT_EMAIL="${ALERT_EMAIL:-}"' in script
    # Strip comments: the header legitimately explains *why* there is no address.
    code = "\n".join(
        line for line in script.splitlines() if not line.lstrip().startswith("#")
    )
    # ``service-account-email`` style identifiers are not people; a bare @domain
    # in code would be a guessed recipient.
    assert not re.search(r"[\w.+-]+@[\w-]+\.[a-z]{2,}", code), (
        "the script hardcodes an email address; the recipient must come from "
        "ALERT_EMAIL"
    )


# ─────────────────────────────────────────────────────────────────────────────
# (a) the errored-learning-run log alert
# ─────────────────────────────────────────────────────────────────────────────


def test_job_alert_policy_is_created(script: str) -> None:
    assert "spotify-ai: learning job errored" in script


def test_job_filter_targets_cloud_run_job_and_this_project(script: str) -> None:
    """A job alert must scope to the job resource and the project, not the world."""
    assert 'resource.type=\\"cloud_run_job\\"' in script
    assert 'resource.labels.project_id=\\"${PROJECT}\\"' in script
    assert f'PROJECT="${{GCP_PROJECT:-{PROJECT}}}"' in script


def test_job_filter_matches_every_error_marker(script: str) -> None:
    """The filter names the markers and the CLI's recorded line, both payloads.

    ``FAILURE_MARKER`` is written by the jobs and the status line by the
    headless entrypoint (``reported status=error``); a job's stdout can land in
    ``textPayload`` or ``jsonPayload.message`` depending on the runtime, so the
    filter has to cover both or it silently misses half the failures.
    """
    for needle in (ARCHIVE_MARKER, DISCOVER_MARKER, "reported status=error"):
        assert needle in script, f"job filter does not mention {needle!r}"
        assert f'textPayload:\\"{needle}\\"' in script
        assert f'jsonPayload.message:\\"{needle}\\"' in script


def test_job_alert_is_a_log_based_condition(script: str) -> None:
    """A log-based policy is ``conditionMatchedLog``, not a metric threshold."""
    assert "conditionMatchedLog" in script
    # The API rejects a log-based policy with no notification rate limit.
    assert "notificationRateLimit" in script


# ─────────────────────────────────────────────────────────────────────────────
# (b) the HTTP 5xx log alert
# ─────────────────────────────────────────────────────────────────────────────


def test_http_5xx_policy_is_created(script: str) -> None:
    assert "spotify-ai: HTTP 5xx" in script


def test_http_filter_reads_the_request_status(script: str) -> None:
    """5xx lives on the Cloud Run *request* log, keyed to this service."""
    assert "httpRequest.status>=500" in script
    assert 'resource.type=\\"cloud_run_revision\\"' in script
    assert 'resource.labels.service_name=\\"${SERVICE}\\"' in script


# ─────────────────────────────────────────────────────────────────────────────
# (c) the /health uptime check
# ─────────────────────────────────────────────────────────────────────────────


def test_uptime_check_probes_health(script: str) -> None:
    assert "spotify-ai /health" in script
    assert "--resource-type=uptime-url" in script
    assert "--path=/health" in script
    assert "--protocol=https" in script


def test_uptime_check_accepts_2xx(script: str) -> None:
    """The check's status classes are what "red" means; they must be stated."""
    assert "--status-classes=2xx" in script


def test_uptime_alert_policy_alerts_on_the_check_metric(script: str) -> None:
    """A check alone notifies nobody — the policy on ``check_passed`` is the alert."""
    assert "spotify-ai: /health uptime check failed" in script
    assert "monitoring.googleapis.com/uptime_check/check_passed" in script
    assert "metric.labels.check_id" in script
    assert "conditionThreshold" in script


def test_script_refuses_a_check_it_cannot_measure(script: str) -> None:
    """The row's own instruction: verify /health answers before relying on it.

    The probe is unauthenticated — the same way Monitoring's probers arrive —
    and a non-2xx answer stops the check from being created unless the operator
    forces it, because a check that is red on arrival is a false alarm storm,
    not an alert.
    """
    assert "probe_health()" in script
    assert '--max-time 10 "$url"' in script
    assert "code=\"$(curl -sS -o /dev/null -w '%{http_code}'" in script
    assert "--force-uptime" in script
    assert "refusing to" in script


# ─────────────────────────────────────────────────────────────────────────────
# (d) the notification channel
# ─────────────────────────────────────────────────────────────────────────────


def test_notification_channel_is_email_and_variable_driven(script: str) -> None:
    assert "notificationChannels" in script or "channels create" in script
    assert "--type=email" in script
    assert '"email_address=${ALERT_EMAIL}"' in script
    assert "spotify-ai owner alerts" in script


def test_policies_get_the_channel(script: str) -> None:
    """The channel is attached to every policy it can be attached to."""
    assert "--notification-channels=" in script
    assert script.count("--notification-channels") >= 1
    # Every ensure_policy call passes the channel resource through.
    assert script.count('ensure_policy "') >= 3
    assert script.count('"$CHANNEL_RESOURCE"') >= 3


# ─────────────────────────────────────────────────────────────────────────────
# (2) the false-alarm guard (H-5)
# ─────────────────────────────────────────────────────────────────────────────


def test_job_filter_excludes_the_expected_failure(script: str) -> None:
    """The guard is an ``AND NOT`` in the filter, not a promise in a comment.

    Compared with the escapes stripped: the file carries the filter in bash
    double quotes, so ``\\"`` is how a ``"`` reaches the API, and the assertion
    is about the filter's meaning, not about the quoting that delivers it.
    """
    compact = "\n".join(
        line for line in script.splitlines() if not line.lstrip().startswith("#")
    ).replace("\\", "")
    guard = (
        'AND NOT ( textPayload:"${EXPECTED_DB_STOP_MARKER}" '
        'OR jsonPayload.message:"${EXPECTED_DB_STOP_MARKER}" )'
    )
    assert guard in compact, "the H-5 exclusion is missing from the job filter"
    # And the marker the filter excludes is a real value, not a placeholder.
    assert f'{EXPECTED_MARKER}_MARKER="{EXPECTED_MARKER}"' in script


def test_the_guard_is_documented_with_its_reason(script: str) -> None:
    """Which choice was made, and why, has to be readable in the file."""
    header = script.split('PROJECT="', 1)[0]
    assert "H-5" in header
    assert EXPECTED_MARKER in header
    # The rejected alternatives are named, so a later reader cannot "simplify"
    # the guard back into a disabled policy.
    assert "disabling the" in header


# ─────────────────────────────────────────────────────────────────────────────
# Idempotency: no unguarded create
# ─────────────────────────────────────────────────────────────────────────────


def test_every_create_is_guarded_by_a_lookup(script: str) -> None:
    """Nothing is created twice: no create runs without a preceding lookup.

    The channel is guarded by ``channel_name`` and then **updated in place**;
    the policies and the uptime check are deleted and recreated (their
    conditions cannot be replaced in place).  Either way a create is never the
    first thing that happens.
    """
    code = "\n".join(
        line for line in script.splitlines() if not line.lstrip().startswith("#")
    )
    creates = [
        line
        for line in code.splitlines()
        if "gcloud" in line and re.search(r"\bcreate\b", line)
    ]
    assert len(creates) >= 3, f"expected three creates, found {creates}"
    for line in creates:
        stripped = line.strip()
        assert stripped.startswith("run ") or stripped.startswith("local args=("), (
            f"unguarded create: {stripped!r}"
        )
    # Each create's helper resolves the display name first.
    assert re.search(r"ensure_channel[\s\S]*?channel_name", script)
    assert re.search(r"ensure_policy[\s\S]*?policy_name", script)
    assert re.search(r"ensure_uptime_check[\s\S]*?uptime_name", script)


def test_channel_is_updated_in_place_not_recreated(script: str) -> None:
    """A policy references its channel; deleting one that is referenced fails.

    The API answers FAILED_PRECONDITION, and a delete-first version silently
    leaves a duplicate channel behind — so the channel is updated, never
    deleted.
    """
    assert "channels update" in script
    assert "channels delete" not in script
    assert "FAILED_PRECONDITION" in script
    # The one flag that actually edits an existing channel's address.
    assert '--update-channel-labels="email_address=${ALERT_EMAIL}"' in script


def test_a_policy_without_a_channel_is_refused(script: str) -> None:
    """An alert policy with no channel notifies nobody — the failure A-9 fixes."""
    assert "refusing to" in script
    assert "cannot reach anyone" in script
    assert re.search(r"if ensure_channel; then[\s\S]*?exit 1", script)


def test_lookups_precede_deletes(script: str) -> None:
    """Each surface is found by display name before it is deleted or recreated."""
    for helper in ("channel_name()", "policy_name()", "uptime_name()"):
        assert helper in script, f"missing lookup {helper}"


def test_deletes_are_quiet_and_not_fatal_when_missing(script: str) -> None:
    """A missing resource is normal on a first run; the delete must not abort it."""
    assert "--quiet" in script
    # ``|| head -1`` on every lookup keeps an empty result from tripping set -e.
    assert script.count("| head -1") >= 3


def test_dry_run_never_calls_gcloud(script: str) -> None:
    """``--dry-run`` is the safe way to show a reviewer what would change."""
    assert "--dry-run" in script
    assert "printf 'would run: %s\\n' \"$*\" >&2" in script


def test_unknown_arguments_are_refused(script: str) -> None:
    assert "unknown argument" in script
