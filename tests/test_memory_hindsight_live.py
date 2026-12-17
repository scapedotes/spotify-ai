"""Opt-in live Hindsight persistence/recall check.

Skipped by default and has no CI/network dependency. Enable explicitly with::

    RUN_HINDSIGHT_INTEGRATION=1 \
    HINDSIGHT_LIVE_URL=http://127.0.0.1:8888 \
    uv run pytest -q tests/test_memory_hindsight_live.py -s
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

RUN_LIVE = os.environ.get("RUN_HINDSIGHT_INTEGRATION") == "1" and bool(
    os.environ.get("HINDSIGHT_LIVE_URL")
)
REPO = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(
    not RUN_LIVE,
    reason="live Hindsight integration is opt-in (RUN_HINDSIGHT_INTEGRATION=1 + HINDSIGHT_LIVE_URL)",
)
def test_live_hindsight_write_and_recall_records_revision_and_source() -> None:
    proc = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "verify_hindsight_recall.py")],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert '"revision"' in proc.stdout
    assert '"recall_source": "hindsight"' in proc.stdout
    assert '"token_found": true' in proc.stdout
