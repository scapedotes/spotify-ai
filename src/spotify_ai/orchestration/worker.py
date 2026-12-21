"""External execution worker for queued Codebase Orchestrator PR investigations."""

import time
import uuid
from threading import Event
from typing import Any

from spotify_ai.orchestration.analyzer import investigate_pull_request
from spotify_ai.orchestration.github import GitHubClient
from spotify_ai.orchestration.store import OrchestratorStore


class OrchestratorWorker:
    """Claims queued jobs, performs read-only PR investigations, and records evidence."""

    def __init__(
        self,
        store: OrchestratorStore,
        *,
        github_client: GitHubClient | None = None,
        worker_id: str | None = None,
        repo_concurrency: int = 1,
        max_concurrent_jobs: int = 2,
        lease_seconds: int = 300,
        retry_backoff_seconds: int = 60,
        cost_budget_units: float | None = 50.0,
        cost_per_job: float = 0.1,
    ) -> None:
        self.store = store
        self.github_client = github_client or GitHubClient()
        self.worker_id = worker_id or f"worker-{uuid.uuid4().hex[:12]}"
        self.repo_concurrency = repo_concurrency
        self.max_concurrent_jobs = max_concurrent_jobs
        self.lease_seconds = lease_seconds
        self.retry_backoff_seconds = retry_backoff_seconds
        self.cost_budget_units = cost_budget_units
        self.cost_per_job = cost_per_job

    def execute_job(self, job: dict[str, Any]) -> dict[str, Any]:
        kind = str(job.get("kind") or "")
        if kind != "pr_investigation":
            raise ValueError(f"Unsupported job kind: {kind}")
        repo = str(job.get("repo") or "")
        pr_number = job.get("pr_number")
        if not repo or pr_number is None:
            raise ValueError("PR investigation job requires repo and pr_number")
        context = self.github_client.fetch_pull_request_context(repo, int(pr_number))
        analysis = investigate_pull_request(context)
        head_sha = str(context.get("head_sha") or job.get("commit_sha") or "")
        base_sha = str(context.get("base_sha") or job.get("base_sha") or "")
        self.store.save_investigation(
            job,
            commit_sha=head_sha,
            base_sha=base_sha,
            result=analysis,
            actor=self.worker_id,
        )
        result: dict[str, Any] = dict(analysis)
        result["job_id"] = job.get("id")
        result["head_sha"] = head_sha
        result["base_sha"] = base_sha
        result["cost_units"] = self.cost_per_job
        self.store.complete_job(
            str(job["id"]),
            result,
            cost_units=self.cost_per_job,
            actor=self.worker_id,
        )
        return result

    def run_once(self) -> bool:
        job = self.store.claim_job(
            worker_id=self.worker_id,
            lease_seconds=self.lease_seconds,
            max_repo_concurrency=self.repo_concurrency,
            max_concurrent_jobs=self.max_concurrent_jobs,
            cost_budget_units=self.cost_budget_units,
        )
        if job is None:
            return False
        try:
            self.execute_job(job)
        except Exception as exc:
            self.store.fail_job(
                str(job["id"]),
                f"{type(exc).__name__}: {exc}",
                retry=True,
                backoff_seconds=self.retry_backoff_seconds,
                actor=self.worker_id,
            )
        return True

    def run_forever(
        self,
        *,
        poll_interval: float = 1.0,
        max_iterations: int | None = None,
        stop_event: Event | None = None,
    ) -> int:
        processed = 0
        iterations = 0
        while True:
            if stop_event is not None and stop_event.is_set():
                break
            if max_iterations is not None and iterations >= max_iterations:
                break
            iterations += 1
            did_work = self.run_once()
            if did_work:
                processed += 1
            elif poll_interval > 0:
                time.sleep(poll_interval)
        return processed
