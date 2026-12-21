"""FastAPI GitHub webhook receiver and worker queue API for Codebase Orchestrator."""

import hashlib
import hmac
import json
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from spotify_ai.orchestration.config import OrchestratorSettings
from spotify_ai.orchestration.store import OrchestratorStore

SUPPORTED_ACTIONS = frozenset({"opened", "synchronize", "reopened", "ready_for_review"})


def verify_github_signature(
    secret: str, payload: bytes, signature_header: str | None
) -> bool:
    """Validate GitHub X-Hub-Signature-256 using constant-time comparison."""
    if not secret or not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = (
        "sha256="
        + hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    )
    return hmac.compare_digest(expected, signature_header)


class WorkerClaimRequest(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128)
    lease_seconds: int = Field(default=300, ge=1, le=86400)
    repo_concurrency: int = Field(default=1, ge=1, le=100)
    max_concurrent_jobs: int = Field(default=2, ge=1, le=1000)


class WorkerCompleteRequest(BaseModel):
    result: dict[str, Any]
    cost_units: float = Field(default=0.1, ge=0)


class WorkerFailRequest(BaseModel):
    error: str = Field(min_length=1, max_length=4000)
    retry: bool = True
    backoff_seconds: int = Field(default=60, ge=0, le=86400)


class TriggerStateRequest(BaseModel):
    enabled: bool
    actor: str = Field(default="api", min_length=1, max_length=128)


def _require_worker(request: Request) -> None:
    expected = str(getattr(request.app.state, "worker_token", "") or "")
    if not expected:
        raise HTTPException(
            status_code=503, detail="ORCHESTRATOR_WORKER_TOKEN is not configured"
        )
    header = request.headers.get("authorization", "")
    if not header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token")
    provided = header[7:].strip()
    if not hmac.compare_digest(provided, expected):
        raise HTTPException(status_code=401, detail="Invalid worker token")


def create_orchestrator_app(
    store: OrchestratorStore | None = None,
    *,
    webhook_secret: str | None = None,
    worker_token: str | None = None,
    cost_budget_units: float | None = None,
    repo_concurrency: int | None = None,
    max_concurrent_jobs: int | None = None,
) -> FastAPI:
    """Create the FastAPI app for webhook ingestion and worker queue APIs."""
    settings = OrchestratorSettings.from_env()
    active_store = store or OrchestratorStore(settings.db_path)
    app = FastAPI(title="Codebase Orchestrator", version="1.0.0")
    app.state.store = active_store
    app.state.webhook_secret = (
        webhook_secret if webhook_secret is not None else settings.github_webhook_secret
    )
    app.state.worker_token = (
        worker_token if worker_token is not None else settings.worker_token
    )
    app.state.cost_budget_units = (
        cost_budget_units
        if cost_budget_units is not None
        else settings.cost_budget_units
    )
    app.state.repo_concurrency = (
        repo_concurrency if repo_concurrency is not None else settings.repo_concurrency
    )
    app.state.max_concurrent_jobs = (
        max_concurrent_jobs
        if max_concurrent_jobs is not None
        else settings.max_concurrent_jobs
    )

    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        return {"status": "ok", "stats": active_store.stats()}

    @app.post("/webhooks/github")
    async def github_webhook(request: Request) -> JSONResponse:
        secret = str(app.state.webhook_secret or "")
        if not secret:
            raise HTTPException(
                status_code=503, detail="GITHUB_WEBHOOK_SECRET is not configured"
            )
        body = await request.body()
        signature = request.headers.get("x-hub-signature-256")
        if not verify_github_signature(secret, body, signature):
            active_store.record_audit(
                "webhook_rejected",
                actor="github-webhook",
                status="unauthorized",
                metadata={"reason": "invalid signature"},
            )
            raise HTTPException(
                status_code=401, detail="Invalid GitHub webhook signature"
            )
        try:
            payload = json.loads(body.decode("utf-8") or "{}")
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON payload") from exc
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="Payload must be an object")
        event_name = request.headers.get("x-github-event", "")
        delivery_id = request.headers.get("x-github-delivery", "")
        repo = str(((payload.get("repository") or {}).get("full_name") or ""))
        action = str(payload.get("action") or "")
        active_store.record_audit(
            "webhook_received",
            actor="github-webhook",
            repo=repo or None,
            entity_type="webhook",
            entity_id=delivery_id or None,
            status="received",
            correlation_id=delivery_id or None,
            metadata={"event": event_name, "action": action},
        )
        if event_name != "pull_request":
            return JSONResponse(
                status_code=200,
                content={
                    "ignored": True,
                    "reason": f"unsupported event {event_name!r}",
                },
            )
        trigger = active_store.get_trigger("github", default_enabled=True)
        if not trigger["enabled"]:
            active_store.record_audit(
                "webhook_ignored_disabled",
                actor="github-webhook",
                repo=repo or None,
                entity_type="webhook",
                entity_id=delivery_id or None,
                status="disabled",
                correlation_id=delivery_id or None,
                metadata={"event": event_name, "action": action},
            )
            return JSONResponse(
                status_code=200,
                content={"ignored": True, "reason": "github trigger disabled"},
            )
        if action not in SUPPORTED_ACTIONS:
            return JSONResponse(
                status_code=200,
                content={"ignored": True, "reason": f"unsupported action {action!r}"},
            )
        pr = payload.get("pull_request") or {}
        if not isinstance(pr, dict) or not repo:
            raise HTTPException(
                status_code=400, detail="Missing repository or pull_request"
            )
        number = pr.get("number")
        if not isinstance(number, int):
            raise HTTPException(status_code=400, detail="Missing pull_request.number")
        head = pr.get("head") or {}
        base = pr.get("base") or {}
        user = pr.get("user") or {}
        job, created = active_store.enqueue_job(
            repo=repo,
            event=event_name,
            action=action,
            pr_number=number,
            commit_sha=str(head.get("sha") or ""),
            base_sha=str(base.get("sha") or ""),
            delivery_id=delivery_id,
            payload={
                "action": action,
                "repo": repo,
                "pr_number": number,
                "title": str(pr.get("title") or ""),
                "html_url": str(pr.get("html_url") or ""),
                "author": str(user.get("login") or ""),
                "head_ref": str(head.get("ref") or ""),
                "base_ref": str(base.get("ref") or ""),
            },
            idempotency_key=delivery_id
            or f"{repo}:{number}:{head.get('sha')}:{action}",
        )
        return JSONResponse(
            status_code=202,
            content={
                "job_id": job.get("id"),
                "status": job.get("status"),
                "duplicate": not created,
                "repo": repo,
                "pr_number": number,
            },
        )

    @app.get("/api/jobs")
    def list_jobs(
        request: Request,
        status: str | None = None,
        repo: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        _require_worker(request)
        return {"jobs": active_store.list_jobs(status=status, repo=repo, limit=limit)}

    @app.get("/api/jobs/{job_id}")
    def get_job(request: Request, job_id: str) -> dict[str, Any]:
        _require_worker(request)
        job = active_store.get_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")
        job["findings"] = active_store.get_job_findings(job_id)
        job["tasks"] = active_store.get_job_tasks(job_id)
        return {"job": job}

    @app.get("/api/audit")
    def list_audit(
        request: Request, repo: str | None = None, limit: int = 100
    ) -> dict[str, Any]:
        _require_worker(request)
        return {"events": active_store.list_audit(repo=repo, limit=limit)}

    @app.get("/api/triggers/github")
    def get_github_trigger(request: Request) -> dict[str, Any]:
        _require_worker(request)
        state = active_store.get_trigger("github", default_enabled=True)
        state["secret_configured"] = bool(app.state.webhook_secret)
        return {"trigger": state}

    @app.post("/api/triggers/github/state")
    def set_github_trigger(
        request: Request, body: TriggerStateRequest
    ) -> dict[str, Any]:
        _require_worker(request)
        state = active_store.set_trigger(
            "github",
            body.enabled,
            actor=body.actor,
            metadata={"source": "api"},
        )
        state["secret_configured"] = bool(app.state.webhook_secret)
        return {"trigger": state}

    @app.get("/api/knowledge/{repo:path}")
    def get_knowledge(request: Request, repo: str, limit: int = 20) -> dict[str, Any]:
        _require_worker(request)
        return {
            "repo": repo,
            "snapshots": active_store.get_knowledge(repo, limit=limit),
        }

    @app.post("/api/worker/claim")
    def worker_claim(request: Request, body: WorkerClaimRequest) -> dict[str, Any]:
        _require_worker(request)
        job = active_store.claim_job(
            worker_id=body.worker_id,
            lease_seconds=body.lease_seconds,
            max_repo_concurrency=body.repo_concurrency
            or int(app.state.repo_concurrency),
            max_concurrent_jobs=body.max_concurrent_jobs
            or int(app.state.max_concurrent_jobs),
            cost_budget_units=float(app.state.cost_budget_units),
        )
        return {"job": job}

    @app.post("/api/worker/jobs/{job_id}/complete")
    def worker_complete(
        request: Request, job_id: str, body: WorkerCompleteRequest
    ) -> dict[str, Any]:
        _require_worker(request)
        job = active_store.complete_job(
            job_id,
            body.result,
            cost_units=body.cost_units,
            actor=request.headers.get("x-worker-id", "worker"),
        )
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")
        return {"job": job}

    @app.post("/api/worker/jobs/{job_id}/fail")
    def worker_fail(
        request: Request, job_id: str, body: WorkerFailRequest
    ) -> dict[str, Any]:
        _require_worker(request)
        job = active_store.fail_job(
            job_id,
            body.error,
            retry=body.retry,
            backoff_seconds=body.backoff_seconds,
            actor=request.headers.get("x-worker-id", "worker"),
        )
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")
        return {"job": job}

    return app


def create_app() -> FastAPI:
    """Zero-argument factory for uvicorn."""
    return create_orchestrator_app()
