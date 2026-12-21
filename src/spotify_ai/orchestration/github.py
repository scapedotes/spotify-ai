"""Read-only GitHub REST API client for pull request context."""

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


class GitHubApiError(RuntimeError):
    """Raised when a GitHub API request fails."""


class GitHubClient:
    """Minimal GitHub REST client using stdlib HTTP (read-only by default)."""

    def __init__(
        self,
        token: str = "",
        *,
        base_url: str = "https://api.github.com",
        timeout: float = 30.0,
        user_agent: str = "codebase-orchestrator/1.0",
    ) -> None:
        self.token = token.strip()
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.user_agent = user_agent

    def _request_json(
        self, path: str, params: dict[str, Any] | None = None
    ) -> tuple[Any, dict[str, str]]:
        url = f"{self.base_url}{path}"
        if params:
            query = urllib.parse.urlencode(
                {key: value for key, value in params.items() if value is not None}
            )
            url = f"{url}?{query}"
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": self.user_agent,
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8") or "null")
                return payload, dict(response.headers.items())
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="replace")[:300]
            except Exception:
                body = ""
            raise GitHubApiError(
                f"GitHub API GET {path} failed with HTTP {exc.code}: {body}"
            ) from exc
        except urllib.error.URLError as exc:
            raise GitHubApiError(f"GitHub API GET {path} failed: {exc.reason}") from exc

    def _get_list(self, path: str, *, max_pages: int = 5) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        params: dict[str, Any] = {"per_page": 100, "page": 1}
        for _ in range(max_pages):
            payload, headers = self._request_json(path, params)
            if not isinstance(payload, list):
                break
            results.extend(item for item in payload if isinstance(item, dict))
            link = headers.get("Link") or headers.get("link") or ""
            if 'rel="next"' not in link and len(payload) < 100:
                break
            params["page"] = int(params["page"]) + 1
        return results

    def fetch_pull_request_context(self, repo: str, number: int) -> dict[str, Any]:
        """Fetch PR metadata, changed files, commits, and check runs."""
        pr, _ = self._request_json(f"/repos/{repo}/pulls/{number}")
        if not isinstance(pr, dict):
            raise GitHubApiError(f"Unexpected PR payload for {repo}#{number}")
        files = self._get_list(f"/repos/{repo}/pulls/{number}/files")
        commits: list[dict[str, Any]] = []
        checks: list[dict[str, Any]] = []
        check_error: str | None = None
        try:
            commits = self._get_list(f"/repos/{repo}/pulls/{number}/commits")
        except GitHubApiError as exc:
            check_error = str(exc)
        head_sha = str(((pr.get("head") or {}).get("sha") or ""))
        if head_sha:
            try:
                payload, _ = self._request_json(
                    f"/repos/{repo}/commits/{head_sha}/check-runs",
                    {"per_page": 100},
                )
                if isinstance(payload, dict):
                    checks = [
                        item
                        for item in payload.get("check_runs", [])
                        if isinstance(item, dict)
                    ]
            except GitHubApiError as exc:
                check_error = str(exc)
        head = pr.get("head") or {}
        base = pr.get("base") or {}
        user = pr.get("user") or {}
        return {
            "repo": repo,
            "number": number,
            "title": str(pr.get("title") or ""),
            "body": str(pr.get("body") or ""),
            "state": str(pr.get("state") or ""),
            "draft": bool(pr.get("draft", False)),
            "html_url": str(pr.get("html_url") or ""),
            "author": str(user.get("login") or ""),
            "head_sha": head_sha,
            "base_sha": str(base.get("sha") or ""),
            "head_ref": str(head.get("ref") or ""),
            "base_ref": str(base.get("ref") or ""),
            "files": [
                {
                    "filename": str(item.get("filename") or ""),
                    "status": str(item.get("status") or ""),
                    "additions": int(item.get("additions") or 0),
                    "deletions": int(item.get("deletions") or 0),
                    "patch": str(item.get("patch") or ""),
                }
                for item in files
            ],
            "commits": [
                {
                    "sha": str(item.get("sha") or ""),
                    "message": str(((item.get("commit") or {}).get("message") or ""))[
                        :500
                    ],
                }
                for item in commits
            ],
            "checks": [
                {
                    "name": str(item.get("name") or ""),
                    "status": str(item.get("status") or ""),
                    "conclusion": item.get("conclusion"),
                }
                for item in checks
            ],
            "check_error": check_error,
        }
