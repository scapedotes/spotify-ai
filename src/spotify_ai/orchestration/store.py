"""Persistent SQLite store for jobs, findings, knowledge snapshots, and audit logs."""

import json
import sqlite3
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    repo TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'pr_investigation',
    event TEXT NOT NULL,
    action TEXT,
    pr_number INTEGER,
    commit_sha TEXT,
    base_sha TEXT,
    delivery_id TEXT,
    idempotency_key TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'queued',
    priority INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    worker_id TEXT,
    available_at TEXT,
    lease_expires_at TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    error TEXT,
    cost_units REAL NOT NULL DEFAULT 0,
    payload_json TEXT NOT NULL DEFAULT '{}',
    result_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_status_priority ON jobs(status, priority DESC, created_at);
CREATE INDEX IF NOT EXISTS idx_jobs_repo ON jobs(repo);

CREATE TABLE IF NOT EXISTS audit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    repo TEXT,
    entity_type TEXT,
    entity_id TEXT,
    status TEXT,
    correlation_id TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_audit_repo ON audit_events(repo, ts);

CREATE TABLE IF NOT EXISTS findings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    repo TEXT NOT NULL,
    pr_number INTEGER,
    commit_sha TEXT,
    category TEXT NOT NULL,
    severity TEXT NOT NULL,
    confidence TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    file_path TEXT,
    line INTEGER,
    evidence TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_findings_job ON findings(job_id);
CREATE INDEX IF NOT EXISTS idx_findings_repo_commit ON findings(repo, commit_sha);

CREATE TABLE IF NOT EXISTS implementation_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    repo TEXT NOT NULL,
    pr_number INTEGER,
    commit_sha TEXT,
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    priority TEXT NOT NULL,
    severity TEXT NOT NULL,
    depends_on_json TEXT NOT NULL DEFAULT '[]',
    files_json TEXT NOT NULL DEFAULT '[]',
    acceptance_criteria_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'proposed',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tasks_job ON implementation_tasks(job_id);

CREATE TABLE IF NOT EXISTS knowledge_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL UNIQUE,
    repo TEXT NOT NULL,
    pr_number INTEGER,
    commit_sha TEXT,
    summary TEXT NOT NULL,
    architecture_json TEXT NOT NULL,
    result_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_knowledge_repo_created ON knowledge_snapshots(repo, created_at DESC);

CREATE TABLE IF NOT EXISTS trigger_state (
    name TEXT PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);
"""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _dump(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str)


def _row(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    data = dict(row)
    for key in (
        "payload_json",
        "result_json",
        "metadata_json",
        "depends_on_json",
        "files_json",
        "acceptance_criteria_json",
        "architecture_json",
    ):
        if key in data and isinstance(data[key], str):
            try:
                data[key[:-5]] = json.loads(data[key])
            except json.JSONDecodeError:
                data[key[:-5]] = data[key]
    return data


class OrchestratorStore:
    """SQLite-backed durable job queue, knowledge store, and audit log."""

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._memory_conn: sqlite3.Connection | None = None
        if self.path == ":memory:":
            self._memory_conn = self._connect()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        if self._memory_conn is not None:
            return self._memory_conn
        conn = sqlite3.connect(self.path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 30000")
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(_SCHEMA)
            conn.commit()

    def close(self) -> None:
        if self._memory_conn is not None:
            self._memory_conn.close()
            self._memory_conn = None

    def _audit(
        self,
        conn: sqlite3.Connection,
        action: str,
        *,
        actor: str,
        repo: str | None = None,
        entity_type: str | None = None,
        entity_id: str | None = None,
        status: str | None = None,
        correlation_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        conn.execute(
            "INSERT INTO audit_events (ts, actor, action, repo, entity_type, entity_id, status, correlation_id, metadata_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                _now(),
                actor,
                action,
                repo,
                entity_type,
                entity_id,
                status,
                correlation_id,
                _dump(metadata or {}),
            ),
        )

    def record_audit(
        self,
        action: str,
        *,
        actor: str,
        repo: str | None = None,
        entity_type: str | None = None,
        entity_id: str | None = None,
        status: str | None = None,
        correlation_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        with self._connect() as conn:
            self._audit(
                conn,
                action,
                actor=actor,
                repo=repo,
                entity_type=entity_type,
                entity_id=entity_id,
                status=status,
                correlation_id=correlation_id,
                metadata=metadata,
            )
            conn.commit()

    def enqueue_job(
        self,
        *,
        repo: str,
        event: str,
        action: str = "",
        pr_number: int | None = None,
        commit_sha: str = "",
        base_sha: str = "",
        delivery_id: str = "",
        payload: dict[str, Any] | None = None,
        priority: int = 0,
        kind: str = "pr_investigation",
        idempotency_key: str | None = None,
        actor: str = "github-webhook",
    ) -> tuple[dict[str, Any], bool]:
        key = (
            idempotency_key
            or delivery_id
            or f"{repo}:{pr_number}:{commit_sha}:{event}:{action}"
        )
        now = _now()
        job_id = uuid.uuid4().hex
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT * FROM jobs WHERE idempotency_key = ?", (key,)
            ).fetchone()
            if existing is not None:
                conn.commit()
                return _row(existing) or {}, False
            conn.execute(
                "INSERT INTO jobs (id, repo, kind, event, action, pr_number, commit_sha, base_sha, delivery_id, "
                "idempotency_key, status, priority, attempts, max_attempts, available_at, created_at, payload_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, 0, 3, ?, ?, ?)",
                (
                    job_id,
                    repo,
                    kind,
                    event,
                    action,
                    pr_number,
                    commit_sha,
                    base_sha,
                    delivery_id,
                    key,
                    priority,
                    now,
                    now,
                    _dump(payload or {}),
                ),
            )
            self._audit(
                conn,
                "job_enqueued",
                actor=actor,
                repo=repo,
                entity_type="job",
                entity_id=job_id,
                status="queued",
                correlation_id=delivery_id or job_id,
                metadata={
                    "kind": kind,
                    "pr_number": pr_number,
                    "commit_sha": commit_sha,
                    "event": event,
                    "action": action,
                },
            )
            conn.commit()
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            return _row(row) or {}, True

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            return _row(
                conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            )

    def list_jobs(
        self, *, status: str | None = None, repo: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM jobs"
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if repo:
            clauses.append("repo = ?")
            params.append(repo)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY created_at DESC LIMIT ?"
        params.append(max(1, min(limit, 1000)))
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
            return [_row(row) or {} for row in rows]

    def list_audit(
        self, *, repo: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM audit_events"
        params: list[Any] = []
        if repo:
            query += " WHERE repo = ?"
            params.append(repo)
        query += " ORDER BY id DESC LIMIT ?"
        params.append(max(1, min(limit, 1000)))
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
            return [_row(row) or {} for row in rows]

    def claim_job(
        self,
        *,
        worker_id: str,
        lease_seconds: int = 300,
        max_repo_concurrency: int = 1,
        max_concurrent_jobs: int = 2,
        cost_budget_units: float | None = None,
    ) -> dict[str, Any] | None:
        now_dt = datetime.now(UTC)
        now = now_dt.isoformat()
        lease = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "UPDATE jobs SET status = 'queued', worker_id = NULL, lease_expires_at = NULL, "
                "available_at = ? WHERE status = 'running' AND lease_expires_at IS NOT NULL AND lease_expires_at < ?",
                (now, now),
            )
            running_total = conn.execute(
                "SELECT COUNT(*) FROM jobs WHERE status = 'running'"
            ).fetchone()[0]
            if running_total >= max_concurrent_jobs:
                conn.commit()
                return None
            rows = conn.execute(
                "SELECT * FROM jobs WHERE status = 'queued' AND (available_at IS NULL OR available_at <= ?) "
                "ORDER BY priority DESC, created_at ASC",
                (now,),
            ).fetchall()
            for row in rows:
                repo = str(row["repo"])
                repo_running = conn.execute(
                    "SELECT COUNT(*) FROM jobs WHERE status = 'running' AND repo = ?",
                    (repo,),
                ).fetchone()[0]
                if repo_running >= max_repo_concurrency:
                    continue
                if cost_budget_units is not None:
                    spent = conn.execute(
                        "SELECT COALESCE(SUM(cost_units), 0) FROM jobs WHERE repo = ? AND status IN ('running', 'succeeded')",
                        (repo,),
                    ).fetchone()[0]
                    if float(spent) >= cost_budget_units:
                        continue
                updated = conn.execute(
                    "UPDATE jobs SET status = 'running', worker_id = ?, attempts = attempts + 1, "
                    "started_at = ?, lease_expires_at = ?, available_at = NULL "
                    "WHERE id = ? AND status = 'queued'",
                    (worker_id, now, lease, row["id"]),
                )
                if updated.rowcount != 1:
                    continue
                self._audit(
                    conn,
                    "job_claimed",
                    actor=worker_id,
                    repo=repo,
                    entity_type="job",
                    entity_id=str(row["id"]),
                    status="running",
                    metadata={"attempts": int(row["attempts"]) + 1},
                )
                conn.commit()
                claimed = conn.execute(
                    "SELECT * FROM jobs WHERE id = ?", (row["id"],)
                ).fetchone()
                return _row(claimed)
            conn.commit()
            return None

    def complete_job(
        self,
        job_id: str,
        result: dict[str, Any],
        *,
        cost_units: float = 0.1,
        actor: str = "worker",
    ) -> dict[str, Any] | None:
        now = _now()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                conn.commit()
                return None
            conn.execute(
                "UPDATE jobs SET status = 'succeeded', result_json = ?, finished_at = ?, "
                "lease_expires_at = NULL, cost_units = ?, error = NULL WHERE id = ?",
                (_dump(result), now, float(cost_units), job_id),
            )
            self._audit(
                conn,
                "job_succeeded",
                actor=actor,
                repo=str(row["repo"]),
                entity_type="job",
                entity_id=job_id,
                status="succeeded",
                metadata={
                    "cost_units": float(cost_units),
                    "pr_number": row["pr_number"],
                    "commit_sha": row["commit_sha"],
                },
            )
            conn.commit()
            return _row(
                conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            )

    def fail_job(
        self,
        job_id: str,
        error: str,
        *,
        retry: bool = True,
        backoff_seconds: int = 60,
        actor: str = "worker",
    ) -> dict[str, Any] | None:
        now_dt = datetime.now(UTC)
        now = now_dt.isoformat()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                conn.commit()
                return None
            attempts = int(row["attempts"])
            max_attempts = int(row["max_attempts"])
            can_retry = retry and attempts < max_attempts
            if can_retry:
                available = (
                    now_dt + timedelta(seconds=min(max(backoff_seconds, 0), 86400))
                ).isoformat()
                conn.execute(
                    "UPDATE jobs SET status = 'queued', error = ?, available_at = ?, lease_expires_at = NULL, "
                    "worker_id = NULL WHERE id = ?",
                    (error[:2000], available, job_id),
                )
                event = "job_retry_scheduled"
                status = "queued"
            else:
                conn.execute(
                    "UPDATE jobs SET status = 'failed', error = ?, finished_at = ?, lease_expires_at = NULL WHERE id = ?",
                    (error[:2000], now, job_id),
                )
                event = "job_failed"
                status = "failed"
            self._audit(
                conn,
                event,
                actor=actor,
                repo=str(row["repo"]),
                entity_type="job",
                entity_id=job_id,
                status=status,
                metadata={
                    "attempts": attempts,
                    "max_attempts": max_attempts,
                    "error": error[:500],
                },
            )
            conn.commit()
            return _row(
                conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            )

    def save_investigation(
        self,
        job: dict[str, Any],
        *,
        commit_sha: str,
        base_sha: str,
        result: dict[str, Any],
        actor: str = "worker",
    ) -> None:
        now = _now()
        job_id = str(job["id"])
        repo = str(job["repo"])
        pr_number = job.get("pr_number")
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM findings WHERE job_id = ?", (job_id,))
            conn.execute("DELETE FROM implementation_tasks WHERE job_id = ?", (job_id,))
            for finding in result.get("findings", []):
                conn.execute(
                    "INSERT INTO findings (job_id, repo, pr_number, commit_sha, category, severity, confidence, "
                    "title, description, file_path, line, evidence, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        job_id,
                        repo,
                        pr_number,
                        commit_sha,
                        str(finding.get("category", "")),
                        str(finding.get("severity", "")),
                        str(finding.get("confidence", "")),
                        str(finding.get("title", "")),
                        str(finding.get("description", "")),
                        finding.get("file_path"),
                        finding.get("line"),
                        str(finding.get("evidence", "")),
                        now,
                    ),
                )
            for task in result.get("tasks", []):
                conn.execute(
                    "INSERT INTO implementation_tasks (job_id, repo, pr_number, commit_sha, title, description, "
                    "priority, severity, depends_on_json, files_json, acceptance_criteria_json, status, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        job_id,
                        repo,
                        pr_number,
                        commit_sha,
                        str(task.get("title", "")),
                        str(task.get("description", "")),
                        str(task.get("priority", "medium")),
                        str(task.get("severity", "medium")),
                        _dump(task.get("depends_on", [])),
                        _dump(task.get("files", [])),
                        _dump(task.get("acceptance_criteria", [])),
                        str(task.get("status", "proposed")),
                        now,
                    ),
                )
            conn.execute(
                "INSERT OR REPLACE INTO knowledge_snapshots (job_id, repo, pr_number, commit_sha, summary, "
                "architecture_json, result_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    job_id,
                    repo,
                    pr_number,
                    commit_sha,
                    str(result.get("summary", "")),
                    _dump(result.get("architecture", {})),
                    _dump(result),
                    now,
                ),
            )
            self._audit(
                conn,
                "investigation_saved",
                actor=actor,
                repo=repo,
                entity_type="job",
                entity_id=job_id,
                status="stored",
                metadata={
                    "pr_number": pr_number,
                    "commit_sha": commit_sha,
                    "findings": len(result.get("findings", [])),
                    "tasks": len(result.get("tasks", [])),
                },
            )
            conn.commit()

    def get_job_findings(self, job_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM findings WHERE job_id = ? ORDER BY id ASC", (job_id,)
            ).fetchall()
            return [_row(row) or {} for row in rows]

    def get_job_tasks(self, job_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM implementation_tasks WHERE job_id = ? ORDER BY id ASC",
                (job_id,),
            ).fetchall()
            return [_row(row) or {} for row in rows]

    def get_knowledge(self, repo: str, *, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM knowledge_snapshots WHERE repo = ? ORDER BY created_at DESC LIMIT ?",
                (repo, max(1, min(limit, 200))),
            ).fetchall()
            return [_row(row) or {} for row in rows]

    def get_trigger(self, name: str, *, default_enabled: bool = True) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM trigger_state WHERE name = ?", (name,)
            ).fetchone()
            if row is None:
                return {
                    "name": name,
                    "enabled": default_enabled,
                    "updated_at": None,
                    "updated_by": None,
                    "metadata": {},
                }
            data = _row(row) or {}
            data["enabled"] = bool(row["enabled"])
            return data

    def set_trigger(
        self,
        name: str,
        enabled: bool,
        *,
        actor: str = "api",
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = _now()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO trigger_state (name, enabled, updated_at, updated_by, metadata_json) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(name) DO UPDATE SET enabled = excluded.enabled, updated_at = excluded.updated_at, "
                "updated_by = excluded.updated_by, metadata_json = excluded.metadata_json",
                (name, 1 if enabled else 0, now, actor, _dump(metadata or {})),
            )
            self._audit(
                conn,
                "trigger_enabled" if enabled else "trigger_disabled",
                actor=actor,
                entity_type="trigger",
                entity_id=name,
                status="enabled" if enabled else "disabled",
                metadata=metadata or {},
            )
            conn.commit()
            return self.get_trigger(name)

    def stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            by_status = {
                str(row["status"]): int(row["count"])
                for row in conn.execute(
                    "SELECT status, COUNT(*) AS count FROM jobs GROUP BY status"
                ).fetchall()
            }
            cost = conn.execute(
                "SELECT COALESCE(SUM(cost_units), 0) FROM jobs WHERE status = 'succeeded'"
            ).fetchone()[0]
            repos = conn.execute("SELECT COUNT(DISTINCT repo) FROM jobs").fetchone()[0]
            audits = conn.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]
            snapshots = conn.execute(
                "SELECT COUNT(*) FROM knowledge_snapshots"
            ).fetchone()[0]
            return {
                "jobs_by_status": by_status,
                "jobs_total": sum(by_status.values()),
                "repo_count": int(repos),
                "cost_units_spent": float(cost),
                "audit_events": int(audits),
                "knowledge_snapshots": int(snapshots),
                "timestamp": time.time(),
            }
