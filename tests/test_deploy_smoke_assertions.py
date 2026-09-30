"""A-10, offline half: the smoke assertions must fail loudly, provably.

The deployed-URL half of ``smoke/test_deployed.py`` is owner-gated (no cloud
calls from this repository's tests), so these tests prove the assertions
themselves against a local fake HTTP target: the passing case and each
deliberately stale or broken case, with the exact reason each failure names.

Two things are driven at the bash level as well:

* the pre-flight revision check in ``scripts/deploy.sh`` (a --tag that is not
  an ancestor of HEAD must abort before anything is built or deployed) —
  exercised through a shim that stubs every cloud command, so the script's
  own branch logic is what runs, and no ``gcloud`` is ever called;
* the smoke test's exit code being checked (not swallowed) by the deploy
  script's smoke step.

The 380 px check is exercised with real headless Chromium against the local
fake target when a browser is available (the same binary the deployed run
uses); without one the layout criterion cannot be measured anywhere, and the
test states that plainly instead of passing vacuously.
"""

from __future__ import annotations

import json
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from smoke import test_deployed  # noqa: E402  (import after the path pin)

# The 380 px layout criterion is the roadmap's own number, so the smoke module
# must still carry it even if someone rewrites this suite.
assert test_deployed.MOBILE_VIEWPORT_WIDTH == 380

DEPLOY_SH = REPO_ROOT / "scripts" / "deploy.sh"


# ─────────────────────────────────────────────────────────────────────────────
# The fake target
# ─────────────────────────────────────────────────────────────────────────────


def _sse(*events: dict[str, str]) -> str:
    """An ``/api/chat/query`` SSE body from *events*.

    Each event is JSON-encoded exactly as the deployed ``_sse_event``
    (ai/routes.py) writes it — ``data: {json}`` — so the smoke parser sees the
    bytes it sees in production, not a Python ``repr`` it would reject.
    """
    return "".join(f"data: {json.dumps(event)}\n\n" for event in events)


HEALTH = '{"status":"ok"}'

#: A plausible dashboard: >20 000 bytes, with a play count above the smoke
#: test's MIN_PLAYS floor.  The filler is CSS noise, like a real page.  The
#: viewport meta is what a real mobile page carries, and what makes Chromium
#: lay the document out at 380 px instead of its 980 px default — without it
#: the layout check would be measuring the wrong width.
DASHBOARD = (
    "<!doctype html><html><head>"
    '<meta name="viewport" content="width=device-width, initial-scale=1">'
    "<title>Dashboard — Spotify AI Analytics</title>"
    "<style>"
    + ".card{padding:1rem;border:1px solid #333;border-radius:8px;}"
    * 400
    + "</style></head><body>"
    "<h1>Dashboard</h1>"
    '<div class="stat">Total Plays</div><div class="stat-value">2,347,891</div>'
    '<div class="stat">Total Hours</div><div class="stat-value">12,345.6</div>'
    "</body></html>"
)

#: The same page carrying a 1500 px fixed-width block — what an unresponsive
#: desktop layout does at 380 px: real numbers, horizontal scroll anyway.
DASHBOARD_OVERFLOWING = DASHBOARD.replace(
    "<h1>Dashboard</h1>",
    '<h1>Dashboard</h1><div style="width:1500px">wide</div>',
)

GOOD_CHAT = _sse(
    {"type": "intent", "content": "query_db"},
    {
        "type": "sql",
        "content": "SELECT SUM(plays) AS total_plays FROM daily_listening;",
    },
    {"type": "text", "content": "You have 2,347,891 total plays."},
    {"type": "done", "content": ""},
)

#: The KI-001 broken rail: the stream "answers" with adapter error text.
BROKEN_CHAT = _sse(
    {"type": "intent", "content": "query_db"},
    {"type": "error", "content": "Traceback (most recent call last): boto3 …"},
)


class FakeTarget:
    """Route table for :func:`httpx.MockTransport`, one scenario per instance.

    ``running_tag`` is what ``gcloud run services describe`` is expected to
    report for the image the service is actually serving — the stale case is
    a target that kept the previous revision's tag.
    """

    def __init__(
        self,
        *,
        running_tag: str = "abc1234",
        health_status: int = 200,
        health_body: str = HEALTH,
        dashboard_status: int = 200,
        dashboard_body: str = DASHBOARD,
        chat_status: int = 200,
        chat_body: str = GOOD_CHAT,
        anonymous_status: int = 403,
    ) -> None:
        self.running_tag = running_tag
        self.health_status = health_status
        self.health_body = health_body
        self.dashboard_status = dashboard_status
        self.dashboard_body = dashboard_body
        self.chat_status = chat_status
        self.chat_body = chat_body
        self.anonymous_status = anonymous_status
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path == "/health":
            # The anonymous-refusal check hits /health with no auth header.
            if self.anonymous_status >= 400 and "authorization" not in request.headers:
                return httpx.Response(self.anonymous_status, text="forbidden")
            return httpx.Response(self.health_status, text=self.health_body)
        if path == "/dashboard":
            # text/html so Chromium renders the page (and measures its layout)
            # instead of wrapping the bytes in a <pre> as plain text — a
            # text/plain body would make the 380 px check pass vacuously.
            return httpx.Response(
                self.dashboard_status,
                text=self.dashboard_body,
                headers={"content-type": "text/html; charset=utf-8"},
            )
        if path == "/api/chat/query":
            return httpx.Response(
                self.chat_status,
                text=self.chat_body,
                headers={"content-type": "text/event-stream"},
            )
        return httpx.Response(404, text=f"no route {path}")


def recording_transport(
    smoke: "RecordingSmoke", target: FakeTarget
) -> httpx.MockTransport:
    """A transport that logs every request on *smoke* and answers from *target*.

    This is how the tests read what the smoke run actually sent — the request
    shape (show_sql, the question) and the layout document fetch alike.
    """

    def _handle(request: httpx.Request) -> httpx.Response:
        smoke.request_log.append(request)
        return target.handler(request)

    return httpx.MockTransport(_handle)


class RecordingSmoke(test_deployed.Smoke):
    """A Smoke that remembers every check's detail and every request made.

    Recording is how the tests read a failure's *reason* — the detail text
    the production ``check()`` printed — without re-parsing stdout.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.detail_log: list[tuple[str, str]] = []
        self.request_log: list[httpx.Request] = []

    def check(self, name: str, ok: bool, detail: str = "") -> None:
        self.detail_log.append((name, detail))
        super().check(name, ok, detail)


def run_smoke(
    target: FakeTarget,
    *,
    tag: str | None = "abc1234",
    url: str = "http://fake.test",
) -> tuple[int, RecordingSmoke, list[str]]:
    """Run the *production* ``Smoke.run()`` against *target* without gcloud.

    The gcloud subprocesses and the HTTP transports are replaced at the seams
    the module already exposes — ``_identity_token`` (the fake target never
    validates the bearer), ``deployed_image_tag`` (the running_tag the scenario
    wants Cloud Run to report), ``_client``, ``_anonymous_client`` and
    ``layout_transport``.  Everything else — the checks, their printed PASS/FAIL
    reasons, the ``all checks passed`` / ``N check(s) failed`` footer and the
    exit code — is the production code in ``smoke/test_deployed.py``, so these
    tests exercise the real summary and the real 380 px browser check.
    """
    smoke = RecordingSmoke(url, tag, "fake-api-key")
    smoke._identity_token = lambda: "fake-id-token"
    smoke.deployed_image_tag = lambda: target.running_tag
    smoke._client = lambda: httpx.Client(  # noqa: B010 — the seam under test
        transport=recording_transport(smoke, target),
        headers={"Authorization": "Bearer fake-token"},
        timeout=10.0,
        follow_redirects=True,
    )
    smoke._anonymous_client = (  # noqa: B010 — the seam under test
        lambda: httpx.Client(
            transport=httpx.MockTransport(target.handler),
            timeout=10.0,
            follow_redirects=True,
        )
    )
    smoke.layout_transport = recording_transport(smoke, target)
    exit_code = smoke.run()
    return exit_code, smoke, list(smoke.failures)


def failures_of(smoke: test_deployed.Smoke) -> list[str]:
    """The check names that failed — the "which assertion caught it" answer."""
    return list(smoke.failures)


def check_lines(smoke: RecordingSmoke, name: str) -> str:
    """The detail text recorded for one named check (its reason)."""
    for entry in smoke.detail_log:
        if entry[0] == name:
            return entry[1]
    raise AssertionError(f"check {name!r} never ran")


# ─────────────────────────────────────────────────────────────────────────────
# The passing case
# ─────────────────────────────────────────────────────────────────────────────


def test_passing_target_exits_zero_and_names_every_check(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A healthy target passes every assertion and prints each PASS line."""
    exit_code, smoke, failures = run_smoke(FakeTarget())
    out = capsys.readouterr().out
    assert exit_code == 0
    assert failures == []
    for name in (
        "deployed image tag matches HEAD's short SHA",
        "GET /health",
        "anonymous access is refused",
        "GET /dashboard renders real figures",
        "POST /api/chat/query answers with a real number",
        "the stream names the SQL that produced the answer",
        "the stream contains no rail error text",
        "dashboard renders at 380px with no horizontal scroll",
    ):
        assert f"PASS  {name}" in out, name
    assert "all checks passed" in out
    # The chat request really carried the A-6 request shape.
    chat_requests = [r for r in smoke.request_log if r.url.path == "/api/chat/query"]
    assert chat_requests, "the smoke run never asked the chat"
    body = json.loads(chat_requests[0].content)
    assert body["show_sql"] is True
    assert body["question"]


# ─────────────────────────────────────────────────────────────────────────────
# The stale target: every assertion must fail loudly, with the reason
# ─────────────────────────────────────────────────────────────────────────────


def test_stale_revision_fails_the_tag_check_with_both_tags() -> None:
    """A revision still serving the previous image fails with both tags named."""
    stale = FakeTarget(running_tag="0009999")
    exit_code, smoke, failures = run_smoke(stale, tag="abc1234")
    assert exit_code == 1
    assert "deployed image tag matches HEAD's short SHA" in failures
    detail = check_lines(smoke, "deployed image tag matches HEAD's short SHA")
    assert "0009999" in detail and "abc1234" in detail


def test_dead_health_fails_loudly() -> None:
    """/health answering 502 (a crashed revision) fails with the status."""
    dead = FakeTarget(health_status=502)
    exit_code, smoke, failures = run_smoke(dead)
    assert exit_code == 1
    assert "GET /health" in failures
    assert "502" in check_lines(smoke, "GET /health")


def test_empty_dashboard_fails_loudly() -> None:
    """A dashboard without real numbers (empty DB / error page) fails."""
    empty = FakeTarget(dashboard_body="<html><body><p>no data</p></body></html>")
    exit_code, smoke, failures = run_smoke(empty)
    assert exit_code == 1
    assert "GET /dashboard renders real figures" in failures
    detail = check_lines(smoke, "GET /dashboard renders real figures")
    assert "largest number 0" in detail


def test_chat_without_a_number_fails_loudly() -> None:
    """A chat answer that never carries the number fails the round-trip."""
    vague = FakeTarget(
        chat_body=_sse(
            {"type": "intent", "content": "query_db"},
            {"type": "text", "content": "You have plenty of plays."},
            {"type": "done", "content": ""},
        )
    )
    exit_code, smoke, failures = run_smoke(vague)
    assert exit_code == 1
    assert "POST /api/chat/query answers with a real number" in failures


def test_broken_rail_text_fails_loudly() -> None:
    """The KI-001 shape — error text instead of an answer — fails by name."""
    broken = FakeTarget(chat_body=BROKEN_CHAT)
    exit_code, smoke, failures = run_smoke(broken)
    assert exit_code == 1
    assert "POST /api/chat/query answers with a real number" in failures
    assert "the stream contains no rail error text" in failures


def test_anonymous_access_allowed_fails_loudly() -> None:
    """A target that answers anonymous /health with 200 fails closed-check."""
    open_target = FakeTarget(anonymous_status=200)
    exit_code, smoke, failures = run_smoke(open_target)
    assert exit_code == 1
    assert "anonymous access is refused" in failures
    assert "200" in check_lines(smoke, "anonymous access is refused")


def test_overflowing_dashboard_fails_the_380px_check() -> None:
    """A page wider than 380 px fails the layout assertion with the overflow."""
    wide = FakeTarget(dashboard_body=DASHBOARD_OVERFLOWING)
    exit_code, smoke, failures = run_smoke(wide)
    assert exit_code == 1
    assert "dashboard renders at 380px with no horizontal scroll" in failures
    detail = check_lines(smoke, "dashboard renders at 380px with no horizontal scroll")
    match = re.search(r"overflows by (\d+)px", detail)
    assert match, f"no overflow reason in: {detail}"
    assert int(match.group(1)) >= 1000


def test_every_failure_names_its_check_in_the_output(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Loudly means: every failing check prints a FAIL line, exit code is 1."""
    stale_and_broken = FakeTarget(
        running_tag="0009999",
        health_status=500,
        dashboard_body="<p>down</p>",
        chat_body=BROKEN_CHAT,
        anonymous_status=200,
        dashboard_status=500,
    )
    exit_code, smoke, failures = run_smoke(stale_and_broken)
    out = capsys.readouterr().out
    assert exit_code == 1
    assert failures, "a broken target must fail at least one check"
    for name in failures:
        assert f"FAIL  {name}" in out
    assert f"{len(failures)} check(s) failed" in out


# ─────────────────────────────────────────────────────────────────────────────
# The deploy script: pre-flight revision check and smoke exit code
# ─────────────────────────────────────────────────────────────────────────────


def _git_env(home: Path) -> dict[str, str]:
    """A clean git environment for the probe repo — and never an ambient GIT_DIR.

    Every git call in this section passes its own environment, so a stray
    ``GIT_DIR``/``GIT_WORK_TREE`` exported into the orchestrator's shell can
    never silently re-point the probe at some other repository.
    """
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": str(home),
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
    }


def _head_short_sha(repo: Path, tmp_path: Path) -> str:
    """HEAD's short SHA in the probe repo, under a clean git environment."""
    return subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
        env=_git_env(tmp_path),
    ).stdout.strip()


def _shim_dir(bin_dir: Path, log: Path, *, uv_exit_code: int = 0) -> None:
    """Write the gcloud/uv stubs *deploy.sh* would reach into *bin_dir*.

    Every cloud command is a stub that records its invocation and answers
    canned text, so the script's own branch logic is what runs and no gcloud
    binary is ever invoked.
    """
    bin_dir.mkdir(parents=True, exist_ok=True)
    (bin_dir / "gcloud").write_text(
        "#!/usr/bin/env bash\n"
        f'echo "gcloud $*" >> {shlex.quote(str(log))}\n'
        'case "$1 $2" in\n'
        "  \"builds submit\") echo 'build finished' ;;\n"
        '  "run services")\n'
        "    if [[ \"$*\" == *'status.conditions'* ]]; then echo True; else\n"
        '      echo "registry/project/spotify-ai:${FAKE_RUNNING_TAG:-set-me}"; fi ;;\n'
        '  *) echo "unexpected gcloud call: $*" >&2; exit 1 ;;\n'
        "esac\n",
        encoding="utf-8",
    )
    (bin_dir / "uv").write_text(
        "#!/usr/bin/env bash\n"
        f'echo "uv $*" >> {shlex.quote(str(log))}\n'
        f"exit {uv_exit_code}\n",
        encoding="utf-8",
    )
    for stub in bin_dir.iterdir():
        stub.chmod(0o755)


def _run_deploy(
    git_repo: Path,
    tmp_path: Path,
    tag: str | None,
    *,
    uv_exit_code: int = 0,
    verify_exit_code: int = 0,
) -> subprocess.CompletedProcess[str]:
    """Run the probe's own copy of scripts/deploy.sh with every cloud call stubbed.

    ``deploy.sh`` resolves its project root from the location of the script
    itself, so the probe repo must own the script — the fixture copies the real
    ``scripts/deploy.sh`` into ``<probe>/scripts/``.  Running that copy means
    the git commands (``rev-parse``, ``merge-base --is-ancestor``) execute
    inside the probe with no ``GIT_DIR`` override at all, and the deploy
    script's own pre-flight and smoke branch logic is exactly what runs.

    The shim's gcloud answers like Cloud Build and Cloud Run on the happy path
    (build finishes, service reports Ready and serves the expected image), a
    stub ``deploy/gcp/verify_deploy.sh`` stands in for A-5's assertions, and a
    stub ``deploy/gcp/jobs.sh`` stands in for the Cloud Run Jobs step, so no
    gcloud binary is ever invoked.
    """
    log = git_repo / "shim.log"
    bin_dir = tmp_path / "bin"
    _shim_dir(bin_dir, log, uv_exit_code=uv_exit_code)
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        # What the shim's `gcloud run services describe` reports as the image
        # actually serving — by default the tag under test (the happy path).
        "FAKE_RUNNING_TAG": tag or "unknown-tag",
        # A-5's assertion stub: 0 = the assertions pass (the deploy is green).
        "FAKE_VERIFY_EXIT": str(verify_exit_code),
    }
    argv = ["bash", str(git_repo / "scripts" / "deploy.sh")]
    if tag is not None:
        argv += ["--tag", tag]
    return subprocess.run(
        argv,
        capture_output=True,
        text=True,
        env=env,
        cwd=str(git_repo),
        check=False,
    )


@pytest.fixture()
def git_repo(tmp_path: Path) -> Path:
    """A minimal git repo that is a complete project root for the deploy script.

    It carries a copy of the real ``scripts/deploy.sh`` (the script resolves
    its root from its own location, so the probe must own it), a stub
    ``deploy/gcp/jobs.sh`` for the jobs step, and one committed file so HEAD
    has a short SHA to deploy and an ancestor to test against.
    """
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / "smoke").mkdir()
    (repo / "deploy" / "gcp").mkdir(parents=True)

    deploy_copy = repo / "scripts" / "deploy.sh"
    shutil.copyfile(DEPLOY_SH, deploy_copy)
    deploy_copy.chmod(0o755)
    (repo / "deploy" / "gcp" / "jobs.sh").write_text(
        '#!/usr/bin/env bash\necho "stub jobs.sh: $*"\n', encoding="utf-8"
    )
    # A-5's assertion script is stubbed too: this suite proves the deploy
    # script's *wiring* (it runs unconditionally and a failure aborts the
    # deploy); the assertions' own logic is pinned by
    # tests/test_verify_deploy_assertions.py.
    (repo / "deploy" / "gcp" / "verify_deploy.sh").write_text(
        '#!/usr/bin/env bash\necho "stub verify_deploy.sh: $*"\n'
        'exit "${FAKE_VERIFY_EXIT:-0}"\n',
        encoding="utf-8",
    )
    (repo / "f.txt").write_text("x", encoding="utf-8")

    env = _git_env(tmp_path)

    def git(*args: str) -> None:
        subprocess.run(
            ["git", *args], cwd=repo, check=True, env=env, capture_output=True
        )

    git("init", "-q")
    git("config", "user.email", "t@t")
    git("config", "user.name", "t")
    git("add", "-A")
    git("commit", "-qm", "init")
    return repo


def test_deploy_sh_accepts_head_tag(git_repo: Path, tmp_path: Path) -> None:
    """--tag HEAD's short SHA passes pre-flight and reaches the build."""
    head = _head_short_sha(git_repo, tmp_path)
    result = _run_deploy(git_repo, tmp_path, head)
    assert "building and deploying" in result.stdout
    assert "FAIL" not in result.stderr
    assert result.returncode == 0, result.stderr


def test_deploy_sh_refuses_non_ancestor_tag(git_repo: Path, tmp_path: Path) -> None:
    """--tag pointing at an unknown revision aborts before anything runs."""
    result = _run_deploy(git_repo, tmp_path, "deadbee")
    assert result.returncode == 1
    assert "FAIL: pre-flight revision check" in result.stderr
    assert "deadbee" in result.stderr
    # Nothing may have been built or deployed: the pre-flight aborts before the
    # first gcloud/uv stub is ever reached, so the shim log is never created.
    assert "building and deploying" not in result.stdout
    assert not (git_repo / "shim.log").exists()


def test_deploy_sh_refuses_a_real_commit_that_is_not_an_ancestor(
    git_repo: Path, tmp_path: Path
) -> None:
    """A --tag naming a real, existing commit off HEAD's line is still refused.

    ``deadbee`` proves an *unknown* revision is refused; this proves the check
    is the ancestry relation itself, not merely "does the rev exist": the tag
    names a commit present in this very repository (on a sibling branch) that
    is not an ancestor of HEAD.
    """
    env = _git_env(tmp_path)

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args],
            cwd=git_repo,
            capture_output=True,
            text=True,
            check=True,
            env=env,
        )

    branch = git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    git("checkout", "-q", "-b", "side")
    (git_repo / "f.txt").write_text("side", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "side")
    side = git("rev-parse", "--short", "HEAD").stdout.strip()
    git("checkout", "-q", branch)

    result = _run_deploy(git_repo, tmp_path, side)
    assert result.returncode == 1
    assert "FAIL: pre-flight revision check" in result.stderr
    assert side in result.stderr
    assert "building and deploying" not in result.stdout
    assert not (git_repo / "shim.log").exists()


def test_deploy_sh_surfaces_smoke_failure_exit_code(
    git_repo: Path, tmp_path: Path
) -> None:
    """A failing smoke run makes the deploy script itself exit non-zero."""
    head = _head_short_sha(git_repo, tmp_path)
    result = _run_deploy(
        git_repo,
        tmp_path,
        head,
        uv_exit_code=1,  # the smoke run fails
    )
    assert result.returncode == 1
    assert "FAIL: smoke/test_deployed.py reported failures" in result.stderr
    # And the jobs step must never run after a failed smoke test.
    assert "pointing the Cloud Run Jobs" not in result.stdout


def test_deploy_sh_surfaces_a5_assertion_failure_and_stops(
    git_repo: Path, tmp_path: Path
) -> None:
    """A-5's assertions failing makes the deploy exit non-zero, before the rest.

    The assertion step has no skip flag, so the only way past it is passing it:
    a failing ``deploy/gcp/verify_deploy.sh`` aborts the deploy before the smoke
    run and before the Cloud Run Jobs are re-pointed at a revision nobody has
    verified.
    """
    head = _head_short_sha(git_repo, tmp_path)
    result = _run_deploy(git_repo, tmp_path, head, verify_exit_code=1)
    assert result.returncode == 1
    assert "FAIL: deploy/gcp/verify_deploy.sh's A-5 assertions failed" in result.stderr
    assert "smoke test against" not in result.stdout
    assert "pointing the Cloud Run Jobs" not in result.stdout


def test_deploy_sh_runs_the_a5_assertions_before_the_smoke_run(
    git_repo: Path, tmp_path: Path
) -> None:
    """On the happy path the A-5 assertions run, unconditionally, before smoke."""
    head = _head_short_sha(git_repo, tmp_path)
    result = _run_deploy(git_repo, tmp_path, head)
    assert result.returncode == 0, result.stderr
    assert "stub verify_deploy.sh:" in result.stdout
    assert f"--tag {head}" in result.stdout
    assert result.stdout.index("stub verify_deploy.sh:") < result.stdout.index(
        "smoke test against"
    )
