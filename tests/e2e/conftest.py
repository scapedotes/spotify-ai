"""Shared fixtures for Playwright end-to-end tests.

Starts a dev server once per session and provides a Chromium browser
instance per module with a fresh context per test.
"""

import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from playwright.sync_api import Browser, BrowserContext, Page, sync_playwright

# ── Paths ──────────────────────────────────────────────────────────────────
CHROMIUM_PATH = "/home/ubuntu/.cache/ms-playwright/chromium-1234/chrome-linux/chrome"
BASE_URL = "http://localhost:8765"
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent

SERVER_PORT = 8765


def _free_port() -> None:
    """Kill any existing process on the test port to avoid EADDRINUSE."""
    try:
        pid_str = (
            subprocess.check_output(
                ["lsof", "-ti", f":{SERVER_PORT}"], stderr=subprocess.DEVNULL
            )
            .decode()
            .strip()
        )
        if pid_str:
            for pid in pid_str.split():
                try:
                    os.kill(int(pid), signal.SIGKILL)
                except OSError, ValueError:
                    pass
            time.sleep(1)
    except subprocess.CalledProcessError, OSError:
        pass  # No process on the port


@pytest.fixture(scope="session")
def server() -> None:
    """Start the uvicorn dev server for the test session.

    Spawns the server as a background subprocess and waits for the
    /health endpoint to respond before yielding.
    """
    _free_port()

    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "spotify_ai.api.main:create_app",
            "--factory",
            "--port",
            str(SERVER_PORT),
            "--host",
            "0.0.0.0",
        ],
        cwd=str(PROJECT_ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    # Wait for the server to become ready (up to 60 seconds)
    for _ in range(60):
        try:
            resp = urllib.request.urlopen(f"{BASE_URL}/health", timeout=2)
            if resp.getcode() in (200, 503):
                break
        except urllib.error.HTTPError as exc:
            # 503 means the server is running in degraded mode (DB offline)
            if exc.code == 503:
                break
            time.sleep(1)
        except urllib.error.URLError, ConnectionRefusedError, OSError:
            time.sleep(1)
    else:
        proc.kill()
        proc.wait()
        pytest.fail("Server failed to start within 60 seconds")

    yield

    # Teardown: terminate the server process
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


@pytest.fixture(scope="module")
def browser() -> Browser:
    """Launch a single Chromium instance for the module.

    Uses the pre-installed Playwright Chromium binary with headless
    configuration suitable for CI/headless environments.
    """
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            executable_path=CHROMIUM_PATH,
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        yield browser
        browser.close()


@pytest.fixture()
def context(browser: Browser) -> BrowserContext:
    """Fresh browser context (isolated cookies/storage) per test."""
    ctx = browser.new_context(
        ignore_https_errors=True,
        user_agent=(
            "Mozilla/5.0 (X11; Linux aarch64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/149.0.0.0 Safari/537.36"
        ),
    )
    yield ctx
    ctx.close()


@pytest.fixture()
def page(context: BrowserContext) -> Page:
    """Convenience fixture: a single new page from the shared context."""
    page = context.new_page()
    page.set_default_timeout(15000)
    yield page
    page.close()
