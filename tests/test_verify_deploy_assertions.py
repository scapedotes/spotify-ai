"""A-5, offline half: ``deploy/gcp/verify_deploy.sh`` must fail loudly, provably.

The deployed-URL half of A-5 is owner-gated (no cloud calls from this
repository's tests), so these tests pin the assertion script itself against a
local fake HTTP target and a stubbed ``gcloud``: the passing case plus each
deliberately stale or broken case, with the exact reason each failure names.

What is *not* faked: the HTTP checks run through the real ``curl`` the script
uses in production, against a real loopback server, so the status-code
comparison and the marker grep are the production logic, not a re-implementation
of it.  Only the two cloud calls — ``gcloud run services describe`` and
``gcloud auth print-identity-token`` — are stubbed, for the same reason
``tests/test_deploy_smoke_assertions.py`` stubs them: the script's own logic is
what runs and no ``gcloud`` binary is ever invoked.

Two structural pins keep the item honest between runs:

* the marker the script greps for is the one the source ``chat.js`` carries, so
  renaming the marker in the source cannot silently make the assertion vacuous;
* ``scripts/deploy.sh`` calls the script unconditionally — no ``--skip`` flag
  guards it, so the assertion cannot be skipped by the deploy path it is meant
  to gate.
"""

from __future__ import annotations

import http.server
import subprocess
import threading
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
VERIFY = REPO_ROOT / "deploy" / "gcp" / "verify_deploy.sh"
DEPLOY_SH = REPO_ROOT / "scripts" / "deploy.sh"
CHAT_JS_SOURCE = REPO_ROOT / "src" / "spotify_ai" / "web" / "static" / "chat.js"

#: The marker A-5's acceptance criterion names, as the source carries it.
MARKER = "failed to handle SSE event"

assert MARKER in CHAT_JS_SOURCE.read_text(), (
    f"the source chat.js no longer carries the A-5 fix marker {MARKER!r}; "
    "update MARKER and deploy/gcp/verify_deploy.sh together"
)

#: A chat.js that carries the marker, and one that does not (the KI-002 shape).
CHAT_JS_WITH_MARKER = f"/* engine */ function send() {{ /* {MARKER} */ }}\n"
CHAT_JS_WITHOUT_MARKER = "/* engine */ function send() { /* silently drops it */ }\n"

FAVICON_REDIRECT_TARGET = "/static/favicon.svg"


class FakeService:
    """A loopback target for the three assertions' HTTP half."""

    def __init__(
        self,
        *,
        favicon_status: int = 307,
        chat_js: str = CHAT_JS_WITH_MARKER,
    ) -> None:
        self.favicon_status = favicon_status
        self.chat_js = chat_js
        self.requests: list[str] = []
        self._server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), self._handler()
        )
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def _handler(self) -> type[http.server.BaseHTTPRequestHandler]:
        service = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 — the stdlib's name
                service.requests.append(self.path)
                if self.path == "/favicon.ico":
                    self.send_response(service.favicon_status)
                    if service.favicon_status == 307:
                        self.send_header("Location", FAVICON_REDIRECT_TARGET)
                    self.end_headers()
                    return
                if self.path == "/static/chat.js":
                    body = service.chat_js.encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/javascript")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                return

        return _Handler

    def __enter__(self) -> "FakeService":
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"


def _gcloud_stub(bin_dir: Path) -> None:
    """A ``gcloud`` that answers the two calls the script makes, and nothing else.

    ``FAKE_RUNNING_TAG`` is what the service is reported to be serving — the
    stale case is a target that kept the previous revision's tag.
    """
    bin_dir.mkdir(parents=True, exist_ok=True)
    stub = bin_dir / "gcloud"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        'case "$1 $2" in\n'
        "  \"auth print-identity-token\") echo 'fake-id-token' ;;\n"
        '  "run services")\n'
        '    echo "europe-north2-docker.pkg.dev/project/spotify-ai/app:${FAKE_RUNNING_TAG:-set-me}" ;;\n'
        '  *) echo "unexpected gcloud call: $*" >&2; exit 1 ;;\n'
        "esac\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)


def _run_verify(
    tmp_path: Path,
    url: str,
    *,
    tag: str = "abc1234",
    running_tag: str | None = None,
) -> "subprocess.CompletedProcess[str]":
    """Run the real ``verify_deploy.sh`` with ``gcloud`` stubbed and curl real."""
    bin_dir = tmp_path / "bin"
    _gcloud_stub(bin_dir)
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "TMPDIR": str(tmp_path),
        # What the stub's `gcloud run services describe` reports as the image
        # actually serving — by default the tag under test (the happy path).
        "FAKE_RUNNING_TAG": running_tag or tag,
    }
    return subprocess.run(
        ["bash", str(VERIFY), "--tag", tag, "--url", url],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(REPO_ROOT),
        check=False,
    )


# ── the passing case ─────────────────────────────────────────────────────────


def test_all_three_a5_assertions_pass_against_a_healthy_target(
    tmp_path: Path,
) -> None:
    with FakeService() as service:
        result = _run_verify(tmp_path, service.url, tag="abc1234")

    assert result.returncode == 0, result.stderr
    for name in (
        "deployed image tag matches HEAD's short SHA",
        "GET /favicon.ico answers 307",
        "the deployed chat.js contains its fix marker",
    ):
        assert f"PASS  {name}" in result.stdout, result.stdout
    assert "all A-5 assertions passed" in result.stdout
    # The token really was sent, and the two HTTP paths are the ones asked for.
    assert {"/favicon.ico", "/static/chat.js"} <= set(service.requests)


# ── each criterion fails loudly, with its reason ─────────────────────────────


def test_a_stale_image_tag_fails_with_both_tags_named(tmp_path: Path) -> None:
    with FakeService() as service:
        result = _run_verify(
            tmp_path, service.url, tag="abc1234", running_tag="oldc0de"
        )

    assert result.returncode == 1
    line = next(
        line
        for line in result.stdout.splitlines()
        if line.startswith("FAIL  deployed image tag")
    )
    assert "oldc0de" in line and "abc1234" in line


def test_a_favicon_that_is_not_307_fails(tmp_path: Path) -> None:
    """The stale revision answered 404; that must not pass."""
    with FakeService(favicon_status=404) as service:
        result = _run_verify(tmp_path, service.url)

    assert result.returncode == 1
    line = next(
        line
        for line in result.stdout.splitlines()
        if line.startswith("FAIL  GET /favicon.ico")
    )
    assert "HTTP 404" in line and "307" in line


def test_a_chat_js_without_the_fix_marker_fails(tmp_path: Path) -> None:
    """The KI-002 shape: a served renderer with 0 occurrences of the marker."""
    with FakeService(chat_js=CHAT_JS_WITHOUT_MARKER) as service:
        result = _run_verify(tmp_path, service.url)

    assert result.returncode == 1
    line = next(
        line
        for line in result.stdout.splitlines()
        if line.startswith("FAIL  the deployed chat.js")
    )
    assert "0 occurrence(s)" in line
    assert MARKER in line


def test_the_token_failure_is_loud_and_stops_before_the_http_checks(
    tmp_path: Path,
) -> None:
    """No identity token means no HTTP check can be trusted — fail, don't skip."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    stub = bin_dir / "gcloud"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        'case "$1 $2" in\n'
        "  \"auth print-identity-token\") echo 'no credentials' >&2; exit 1 ;;\n"
        '  "run services") echo "app:abc1234" ;;\n'
        "  *) exit 1 ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    with FakeService() as service:
        result = subprocess.run(
            ["bash", str(VERIFY), "--tag", "abc1234", "--url", service.url],
            capture_output=True,
            text=True,
            env={
                "PATH": f"{bin_dir}:/usr/bin:/bin",
                "HOME": str(tmp_path),
                "TMPDIR": str(tmp_path),
            },
            cwd=str(REPO_ROOT),
            check=False,
        )
    assert result.returncode == 1
    assert "could not mint an identity token" in result.stderr
    assert service.requests == []


# ── the script is read-only, and the deploy path cannot skip it ──────────────


def test_the_script_is_read_only_and_fails_loudly() -> None:
    source = VERIFY.read_text()
    assert "set -euo pipefail" in source
    assert "EXPECTED_FAVICON_STATUS=307" in source
    assert f'CHAT_JS_FIX_MARKER="{MARKER}"' in source
    # Read-only: it may deploy nothing and write nothing outside a temp file.
    assert "gcloud run deploy" not in source
    assert "gcloud builds submit" not in source


def test_deploy_script_runs_the_assertions_and_has_no_way_to_skip_them() -> None:
    source = DEPLOY_SH.read_text()
    assert "deploy/gcp/verify_deploy.sh" in source
    assert 'bash deploy/gcp/verify_deploy.sh --tag "$TAG"' in source
    # Unconditional: not guarded by a flag, and its failure aborts the deploy.
    assert "--skip-verify" not in source
    verify_block = source.split("A-5's assertions, run automatically")[1]
    assert verify_block.index("exit 1") < verify_block.index("RUN_SMOKE")
    assert "if ! bash deploy/gcp/verify_deploy.sh" in verify_block


@pytest.mark.parametrize("path", ["/favicon.ico", "/static/chat.js"])
def test_the_paths_a5_names_are_the_paths_checked(path: str) -> None:
    """The acceptance row names these two paths verbatim; the script uses them."""
    assert path in VERIFY.read_text()
