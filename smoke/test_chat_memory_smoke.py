"""Opt-in live browser smoke for a configured test deployment (TASK-010).

Run only when explicitly configured:

    CHAT_SMOKE_BASE_URL=https://your-test-deployment.example \\
      uv run pytest -q smoke/test_chat_memory_smoke.py

Without ``CHAT_SMOKE_BASE_URL`` (or ``--local-fixture`` CLI), the script runs
its hermetic local fixture instead; this pytest wrapper skips loudly rather
than hitting production implicitly.
"""

import os

import pytest

from scripts.chat_memory_smoke import run_smoke

BASE_URL = os.environ.get("CHAT_SMOKE_BASE_URL", "").strip()


@pytest.mark.live
@pytest.mark.skipif(
    not BASE_URL,
    reason="CHAT_SMOKE_BASE_URL is not set to a configured test deployment",
)
def test_chat_and_memory_smoke_against_configured_deployment() -> None:
    result = run_smoke(
        BASE_URL,
        question=os.environ.get(
            "CHAT_SMOKE_QUESTION", "What are my top tracks this month?"
        ),
    )
    assert result["ok"], result
    assert all(result["checks"].values()), result["checks"]
