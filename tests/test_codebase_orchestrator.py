"""Tests for the Codebase Orchestrator queue, analyzer, webhook, worker and MCP bridge."""

import hashlib
import hmac
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from spotify_ai.orchestration.analyzer import investigate_pull_request
from spotify_ai.orchestration.config import OrchestratorSettings
from spotify_ai.orchestration.github import GitHubClient
from spotify_ai.orchestration.mcp_bridge import (
    McpStdioProxy,
    create_mcp_bridge_app,
)
from spotify_ai.orchestration.store import OrchestratorStore
from spotify_ai.orchestration.webhook import create_orchestrator_app
from spotify_ai.orchestration.worker import OrchestratorWorker


def _sample_context() -> dict[str, Any]:
    return {
        "repo": "phoenixclever69550/spotify-ai",
        "number": 42,
        "title": "Update auth handling",
        "body": "Test PR",
        "state": "open",
        "draft": False,
        "html_url": "https://github.com/phoenixclever69550/spotify-ai/pull/42",
        "author": "dev",
        "head_sha": "abc123",
        "base_sha": "def456",
        "head_ref": "feature/auth",
        "base_ref": "master",
        "files": [
            {
                "filename": "src/spotify_ai/api/security.py",
                "status": "modified",
                "additions": 10,
                "deletions": 2,
                "patch": "@@ -1,2 +1,4 @@\n+password = 'hunter2'\n+eval(user_input)\n",
            },
            {
                "filename": "src/spotify_ai/api/main.py",
                "status": "modified",
                "additions": 40,
                "deletions": 5,
                "patch": "@@ -1,1 +1,2 @@\n+print('hello')\n",
            },
            {
                "filename": ".github/workflows/tests.yml",
                "status": "modified",
                "additions": 5,
                "deletions": 1,
                "patch": "@@ -1,1 +1,2 @@\n+  shell: bash\n",
            },
            {
                "filename": "deploy/aws/deploy.sh",
                "status": "modified",
                "additions": 20,
                "deletions": 3,
                "patch": "@@ -1,1 +1,2 @@\n echo deploy\n",
            },
        ],
        "commits": [{"sha": "abc123", "message": "Update auth"}],
        "checks": [{"name": "tests", "status": "completed", "conclusion": "success"}],
        "check_error": None,
    }


def _sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


class _FakeGitHubClient:
    def __init__(
        self, context: dict[str, Any] | None = None, *, error: Exception | None = None
    ) -> None:
        self.context = context or _sample_context()
        self.error = error

    def fetch_pull_request_context(self, repo: str, number: int) -> dict[str, Any]:
        if self.error is not None:
            raise self.error
        result = dict(self.context)
        result["repo"] = repo
        result["number"] = number
        return result


class _FakeProxy:
    def __init__(self) -> None:
        self.running = True
        self.notifications: list[tuple[str, dict[str, Any] | None]] = []

    @property
    def is_running(self) -> bool:
        return self.running

    def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        client_id: Any = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": client_id,
            "result": {"method": method, "params": params},
        }

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        self.notifications.append((method, params))

    def close(self) -> None:
        self.running = False


def test_analyzer_produces_read_only_security_and_task_evidence() -> None:
    result = investigate_pull_request(_sample_context())
    assert result["read_only"] is True
    assert result["complexity"] in {"medium", "large"}
    categories = {finding["category"] for finding in result["findings"]}
    assert {"codebase_research", "security", "testing", "architecture"} <= categories
    assert any(finding["severity"] == "critical" for finding in result["findings"])
    assert result["affected_components"]
    assert result["tasks"]
    assert all(task["status"] == "proposed" for task in result["tasks"])
    assert any("tests" in task["title"].lower() for task in result["tasks"])


def test_store_enqueue_is_idempotent_and_audits(tmp_path: Path) -> None:
    store = OrchestratorStore(tmp_path / "orchestrator.db")
    job, created = store.enqueue_job(
        repo="owner/repo",
        event="pull_request",
        action="opened",
        pr_number=1,
        commit_sha="sha1",
        delivery_id="delivery-1",
    )
    same, created_again = store.enqueue_job(
        repo="owner/repo",
        event="pull_request",
        action="opened",
        pr_number=1,
        commit_sha="sha1",
        delivery_id="delivery-1",
    )
    assert created is True
    assert created_again is False
    assert same["id"] == job["id"]
    assert job["status"] == "queued"
    actions = [event["action"] for event in store.list_audit()]
    assert "job_enqueued" in actions
    store.close()


def test_store_claim_respects_repo_concurrency_and_retries(tmp_path: Path) -> None:
    store = OrchestratorStore(tmp_path / "orchestrator.db")
    job1, _ = store.enqueue_job(
        repo="owner/repo", event="pull_request", pr_number=1, delivery_id="d1"
    )
    job2, _ = store.enqueue_job(
        repo="owner/repo", event="pull_request", pr_number=2, delivery_id="d2"
    )
    claimed = store.claim_job(
        worker_id="w1", max_repo_concurrency=1, max_concurrent_jobs=5
    )
    assert claimed is not None
    assert claimed["id"] == job1["id"]
    assert (
        store.claim_job(worker_id="w2", max_repo_concurrency=1, max_concurrent_jobs=5)
        is None
    )
    failed = store.fail_job(
        job1["id"], "temporary error", retry=True, backoff_seconds=0
    )
    assert failed is not None
    assert failed["status"] == "queued"
    reclaimed = store.claim_job(
        worker_id="w2", max_repo_concurrency=1, max_concurrent_jobs=5
    )
    assert reclaimed is not None
    assert reclaimed["id"] == job1["id"]
    store.fail_job(job1["id"], "permanent", retry=False)
    final = store.get_job(job1["id"])
    assert final is not None
    assert final["status"] == "failed"
    assert store.get_job(job2["id"]) is not None
    store.close()


def test_worker_runs_investigation_and_persists_knowledge(tmp_path: Path) -> None:
    store = OrchestratorStore(tmp_path / "orchestrator.db")
    store.enqueue_job(
        repo="phoenixclever69550/spotify-ai",
        event="pull_request",
        action="opened",
        pr_number=42,
        commit_sha="abc123",
        delivery_id="del-42",
    )
    worker = OrchestratorWorker(store, github_client=_FakeGitHubClient())
    assert worker.run_once() is True
    assert worker.run_once() is False
    jobs = store.list_jobs()
    assert len(jobs) == 1
    job = jobs[0]
    assert job["status"] == "succeeded"
    assert job["result"]["read_only"] is True
    assert job["result"]["head_sha"] == "abc123"
    findings = store.get_job_findings(job["id"])
    tasks = store.get_job_tasks(job["id"])
    assert findings and tasks
    snapshots = store.get_knowledge("phoenixclever69550/spotify-ai")
    assert snapshots and snapshots[0]["commit_sha"] == "abc123"
    assert snapshots[0]["architecture"]["components"]
    actions = [event["action"] for event in store.list_audit()]
    assert "job_claimed" in actions
    assert "investigation_saved" in actions
    assert "job_succeeded" in actions
    store.close()


def test_worker_retries_on_github_error(tmp_path: Path) -> None:
    store = OrchestratorStore(tmp_path / "orchestrator.db")
    store.enqueue_job(
        repo="owner/repo", event="pull_request", pr_number=1, delivery_id="del-error"
    )
    worker = OrchestratorWorker(
        store,
        github_client=_FakeGitHubClient(error=RuntimeError("boom")),
        retry_backoff_seconds=0,
    )
    assert worker.run_once() is True
    job = store.list_jobs()[0]
    assert job["status"] == "queued"
    assert job["attempts"] == 1
    assert "boom" in (job["error"] or "")
    store.close()


def test_github_client_fetches_context(monkeypatch: pytest.MonkeyPatch) -> None:
    pr_payload = {
        "number": 7,
        "title": "PR title",
        "body": "body",
        "state": "open",
        "draft": False,
        "html_url": "https://example.test/pr/7",
        "user": {"login": "alice"},
        "head": {"sha": "headsha", "ref": "feature"},
        "base": {"sha": "basesha", "ref": "main"},
    }
    files_payload = [
        {
            "filename": "src/a.py",
            "status": "modified",
            "additions": 2,
            "deletions": 0,
            "patch": "+x",
        },
    ]
    commits_payload = [{"sha": "headsha", "commit": {"message": "msg"}}]
    checks_payload = {
        "check_runs": [
            {"name": "tests", "status": "completed", "conclusion": "success"}
        ]
    }
    requested_urls: list[str] = []

    class _Response:
        def __init__(self, payload: Any) -> None:
            self.payload = payload
            self.headers: dict[str, str] = {}

        def read(self) -> bytes:
            return json.dumps(self.payload).encode()

        def __enter__(self) -> "_Response":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    def fake_urlopen(request: Any, timeout: float = 0.0) -> _Response:
        url = request.full_url
        requested_urls.append(url)
        if "/pulls/7/files" in url:
            return _Response(files_payload)
        if "/pulls/7/commits" in url:
            return _Response(commits_payload)
        if "/check-runs" in url:
            return _Response(checks_payload)
        return _Response(pr_payload)

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    client = GitHubClient(token="tok")
    context = client.fetch_pull_request_context("owner/repo", 7)
    assert context["title"] == "PR title"
    assert context["head_sha"] == "headsha"
    assert context["files"][0]["filename"] == "src/a.py"
    assert context["checks"][0]["name"] == "tests"
    assert any("pulls/7/files" in url for url in requested_urls)


def test_webhook_signature_enqueue_and_worker_api(tmp_path: Path) -> None:
    store = OrchestratorStore(tmp_path / "orchestrator.db")
    secret = "webhook-secret"
    token = "worker-secret"
    app = create_orchestrator_app(store, webhook_secret=secret, worker_token=token)
    client = TestClient(app)
    payload = {
        "action": "opened",
        "repository": {"full_name": "owner/repo"},
        "pull_request": {
            "number": 5,
            "title": "Test PR",
            "html_url": "https://example.test/pr/5",
            "user": {"login": "bob"},
            "head": {"sha": "headsha", "ref": "feature"},
            "base": {"sha": "basesha", "ref": "main"},
        },
    }
    body = json.dumps(payload).encode()
    headers = {
        "X-GitHub-Event": "pull_request",
        "X-GitHub-Delivery": "delivery-5",
        "X-Hub-Signature-256": _sign(secret, body),
        "Content-Type": "application/json",
    }
    response = client.post("/webhooks/github", content=body, headers=headers)
    assert response.status_code == 202
    job_id = response.json()["job_id"]
    duplicate = client.post("/webhooks/github", content=body, headers=headers)
    assert duplicate.status_code == 202
    assert duplicate.json()["duplicate"] is True
    bad = client.post(
        "/webhooks/github",
        content=body,
        headers={**headers, "X-Hub-Signature-256": "sha256=deadbeef"},
    )
    assert bad.status_code == 401
    no_auth = client.get("/api/jobs")
    assert no_auth.status_code == 401
    auth = {"Authorization": f"Bearer {token}"}
    listed = client.get("/api/jobs", headers=auth)
    assert listed.status_code == 200
    assert listed.json()["jobs"][0]["id"] == job_id
    claimed = client.post(
        "/api/worker/claim",
        headers=auth,
        json={
            "worker_id": "external-1",
            "lease_seconds": 60,
            "repo_concurrency": 1,
            "max_concurrent_jobs": 5,
        },
    )
    assert claimed.status_code == 200
    claimed_job = claimed.json()["job"]
    assert claimed_job["id"] == job_id
    completed = client.post(
        f"/api/worker/jobs/{job_id}/complete",
        headers={**auth, "X-Worker-Id": "external-1"},
        json={"result": {"read_only": True, "summary": "ok"}, "cost_units": 0.2},
    )
    assert completed.status_code == 200
    assert completed.json()["job"]["status"] == "succeeded"
    detail = client.get(f"/api/jobs/{job_id}", headers=auth)
    assert detail.status_code == 200
    audit = client.get("/api/audit", headers=auth)
    assert audit.status_code == 200
    actions = {event["action"] for event in audit.json()["events"]}
    assert {
        "webhook_received",
        "job_enqueued",
        "job_claimed",
        "job_succeeded",
    } <= actions
    knowledge = client.get("/api/knowledge/owner/repo", headers=auth)
    assert knowledge.status_code == 200
    assert "snapshots" in knowledge.json()
    store.close()


def test_webhook_ignores_unsupported_events_and_actions(tmp_path: Path) -> None:
    store = OrchestratorStore(tmp_path / "orchestrator.db")
    app = create_orchestrator_app(store, webhook_secret="s", worker_token="t")
    client = TestClient(app)
    body = json.dumps({"action": "closed"}).encode()
    response = client.post(
        "/webhooks/github",
        content=body,
        headers={
            "X-GitHub-Event": "pull_request",
            "X-Hub-Signature-256": _sign("s", body),
        },
    )
    assert response.status_code == 200
    assert response.json()["ignored"] is True
    body2 = json.dumps({"zen": "keep it logically awesome"}).encode()
    response2 = client.post(
        "/webhooks/github",
        content=body2,
        headers={"X-GitHub-Event": "ping", "X-Hub-Signature-256": _sign("s", body2)},
    )
    assert response2.status_code == 200
    assert response2.json()["ignored"] is True
    store.close()


def test_mcp_bridge_auth_and_forwarding(tmp_path: Path) -> None:
    store = OrchestratorStore(tmp_path / "orchestrator.db")
    proxy = _FakeProxy()
    app = create_mcp_bridge_app(proxy=proxy, token="bridge-secret", store=store)
    client = TestClient(app)
    assert client.get("/healthz").json()["mcp_child_running"] is True
    assert (
        client.post(
            "/v1/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        ).status_code
        == 401
    )
    auth = {"Authorization": "Bearer bridge-secret"}
    response = client.post(
        "/v1/mcp",
        headers=auth,
        json={"jsonrpc": "2.0", "id": 10, "method": "tools/list", "params": {}},
    )
    assert response.status_code == 200
    assert response.json()["id"] == 10
    assert response.json()["result"]["method"] == "tools/list"
    notification = client.post(
        "/v1/mcp",
        headers=auth,
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
    )
    assert notification.status_code == 202
    assert (
        proxy.notifications and proxy.notifications[0][0] == "notifications/initialized"
    )
    audit = store.list_audit()
    assert any(event["action"] == "mcp_bridge_request" for event in audit)
    store.close()


def test_mcp_stdio_proxy_round_trip(tmp_path: Path) -> None:
    script = tmp_path / "fake_mcp.py"
    script.write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    if 'id' in msg:\n"
        "        print(json.dumps({'jsonrpc': '2.0', 'id': msg['id'], "
        "'result': {'method': msg.get('method'), 'params': msg.get('params', {})}}), flush=True)\n"
    )
    proxy = McpStdioProxy([sys.executable, "-u", str(script)], request_timeout=5.0)
    try:
        response = proxy.request("tools/list", {"x": 1}, client_id="client-1")
        assert response["id"] == "client-1"
        assert response["result"]["method"] == "tools/list"
        assert response["result"]["params"] == {"x": 1}
        proxy.notify("notifications/initialized", None)
        assert proxy.is_running is True
    finally:
        proxy.close()
    assert proxy.is_running is False


def test_github_trigger_enable_disable_controls_webhook(tmp_path: Path) -> None:
    store = OrchestratorStore(tmp_path / "orchestrator.db")
    secret = "webhook-secret"
    token = "worker-secret"
    app = create_orchestrator_app(store, webhook_secret=secret, worker_token=token)
    client = TestClient(app)
    auth = {"Authorization": f"Bearer {token}"}
    status = client.get("/api/triggers/github", headers=auth)
    assert status.status_code == 200
    assert status.json()["trigger"]["enabled"] is True
    disabled = client.post(
        "/api/triggers/github/state",
        headers=auth,
        json={"enabled": False, "actor": "tester"},
    )
    assert disabled.status_code == 200
    assert disabled.json()["trigger"]["enabled"] is False
    payload = {
        "action": "opened",
        "repository": {"full_name": "owner/repo"},
        "pull_request": {
            "number": 9,
            "title": "Disabled PR",
            "html_url": "https://example.test/pr/9",
            "user": {"login": "bob"},
            "head": {"sha": "head9", "ref": "feature"},
            "base": {"sha": "base9", "ref": "main"},
        },
    }
    body = json.dumps(payload).encode()
    headers = {
        "X-GitHub-Event": "pull_request",
        "X-GitHub-Delivery": "delivery-9",
        "X-Hub-Signature-256": _sign(secret, body),
        "Content-Type": "application/json",
    }
    ignored = client.post("/webhooks/github", content=body, headers=headers)
    assert ignored.status_code == 200
    assert ignored.json()["ignored"] is True
    assert store.list_jobs() == []
    enabled = client.post(
        "/api/triggers/github/state",
        headers=auth,
        json={"enabled": True, "actor": "tester"},
    )
    assert enabled.status_code == 200
    assert enabled.json()["trigger"]["enabled"] is True
    accepted = client.post("/webhooks/github", content=body, headers=headers)
    assert accepted.status_code == 202
    assert len(store.list_jobs()) == 1
    actions = [event["action"] for event in store.list_audit()]
    assert "trigger_disabled" in actions
    assert "trigger_enabled" in actions
    assert "webhook_ignored_disabled" in actions
    store.close()


def test_store_trigger_state_defaults_and_audit(tmp_path: Path) -> None:
    store = OrchestratorStore(tmp_path / "orchestrator.db")
    state = store.get_trigger("github")
    assert state["enabled"] is True
    updated = store.set_trigger("github", False, actor="pytest")
    assert updated["enabled"] is False
    assert updated["updated_by"] == "pytest"
    audit = store.list_audit()
    assert audit[0]["action"] == "trigger_disabled"
    store.close()


def test_settings_from_env_defaults_are_concrete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in (
        "ORCHESTRATOR_DB_PATH",
        "GITHUB_TOKEN",
        "GH_TOKEN",
        "GITHUB_WEBHOOK_SECRET",
        "ORCHESTRATOR_WORKER_TOKEN",
        "VSCODE_MCP_BRIDGE_TOKEN",
        "VSCODE_MCP_COMMAND",
        "ORCHESTRATOR_REPO_CONCURRENCY",
        "ORCHESTRATOR_MAX_CONCURRENT_JOBS",
        "ORCHESTRATOR_LEASE_SECONDS",
        "ORCHESTRATOR_RETRY_BACKOFF_SECONDS",
        "ORCHESTRATOR_COST_BUDGET_UNITS",
    ):
        monkeypatch.delenv(name, raising=False)
    settings = OrchestratorSettings.from_env()
    assert settings.db_path == "data/orchestrator/orchestrator.db"
    assert settings.github_token == ""
    assert settings.github_webhook_secret == ""
    assert settings.worker_token == ""
    assert settings.mcp_bridge_token == ""
    assert settings.mcp_command == (
        "npx",
        "-y",
        "@microsoft/copilot-studio-mcp@latest",
    )
    assert settings.repo_concurrency == 1
    assert settings.max_concurrent_jobs == 2
    assert settings.lease_seconds == 300
    assert settings.retry_backoff_seconds == 60
    assert settings.cost_budget_units == 50.0


def test_orchestrator_settings_from_env_applies_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ORCHESTRATOR_DB_PATH", "/tmp/orch.db")
    monkeypatch.setenv("ORCHESTRATOR_WORKER_TOKEN", "tok")
    monkeypatch.setenv("ORCHESTRATOR_REPO_CONCURRENCY", "4")
    monkeypatch.setenv("ORCHESTRATOR_COST_BUDGET_UNITS", "12.5")
    monkeypatch.setenv("VSCODE_MCP_COMMAND", "npx demo-mcp --flag")
    settings = OrchestratorSettings.from_env()
    assert settings.db_path == "/tmp/orch.db"
    assert settings.worker_token == "tok"
    assert settings.repo_concurrency == 4
    assert settings.cost_budget_units == 12.5
    assert settings.mcp_command == ("npx", "demo-mcp", "--flag")
