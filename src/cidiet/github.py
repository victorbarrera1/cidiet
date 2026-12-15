"""A small read-only client for the GitHub Actions REST API.

Only three endpoints are used: the repository (for its default branch and
visibility), the list of workflow runs, and the jobs of each run (all
attempts, so re-runs are counted). Everything can be saved to a JSON file and
replayed later, which is how the tests and the demo work offline.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

API = "https://api.github.com"


class GitHubError(Exception):
    pass


@dataclass
class History:
    """Raw Actions history of one repository."""

    repo: str
    default_branch: str
    private: bool
    since: str
    runs: list[dict[str, Any]] = field(default_factory=list)
    jobs: dict[str, list[dict[str, Any]]] = field(default_factory=dict)

    def save(self, path: Path) -> None:
        path.write_text(json.dumps(self.__dict__, indent=1, sort_keys=True), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> History:
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(**data)


def find_token() -> str | None:
    """GITHUB_TOKEN, then GH_TOKEN, then `gh auth token` if the GitHub CLI is set up."""
    for name in ("GITHUB_TOKEN", "GH_TOKEN"):
        if os.environ.get(name):
            return os.environ[name]
    if shutil.which("gh"):
        try:
            out = subprocess.run(
                ["gh", "auth", "token"], capture_output=True, text=True, timeout=10, check=False
            )
        except (OSError, subprocess.SubprocessError):
            return None
        token = out.stdout.strip()
        return token or None
    return None


def _slim_run(run: dict[str, Any]) -> dict[str, Any]:
    keep = (
        "id", "name", "path", "event", "status", "conclusion", "head_branch", "head_sha",
        "run_attempt", "run_number", "created_at", "run_started_at", "updated_at", "html_url",
    )  # fmt: skip
    return {k: run.get(k) for k in keep}


def _slim_job(job: dict[str, Any]) -> dict[str, Any]:
    keep = (
        "id", "run_id", "name", "status", "conclusion", "created_at", "started_at",
        "completed_at", "labels", "run_attempt", "runner_name", "html_url",
    )  # fmt: skip
    slim = {k: job.get(k) for k in keep}
    slim["steps"] = [
        {k: s.get(k) for k in ("name", "number", "conclusion", "started_at", "completed_at")}
        for s in job.get("steps") or []
    ]
    return slim


class Client:
    def __init__(
        self, token: str | None = None, *, transport: httpx.AsyncBaseTransport | None = None
    ):
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "cidiet",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self._client = httpx.AsyncClient(
            base_url=API, headers=headers, timeout=30, transport=transport
        )

    async def __aenter__(self) -> Client:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._client.aclose()

    async def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        for attempt in range(4):
            response = await self._client.get(path, params=params)
            if response.status_code in (403, 429) and "rate limit" in response.text.lower():
                wait = float(response.headers.get("retry-after", 2 ** (attempt + 2)))
                if attempt == 3 or wait > 120:
                    raise GitHubError(
                        "GitHub API rate limit reached. Set GITHUB_TOKEN to get 5,000 "
                        "requests an hour instead of 60."
                    )
                await asyncio.sleep(wait)
                continue
            if response.status_code >= 500 and attempt < 3:
                await asyncio.sleep(2**attempt)
                continue
            if response.status_code == 404:
                raise GitHubError(
                    f"{path}: not found (is the repository private? set GITHUB_TOKEN)"
                )
            if response.status_code >= 400:
                message = response.json().get("message", response.text) if response.content else ""
                raise GitHubError(f"{path}: HTTP {response.status_code}: {message}")
            return response.json()
        raise GitHubError(f"{path}: gave up after retries")


async def fetch_history(
    repo: str,
    *,
    days: int = 30,
    max_runs: int = 500,
    token: str | None = None,
    concurrency: int = 8,
    transport: httpx.AsyncBaseTransport | None = None,
    now: datetime | None = None,
    progress: Any = None,
) -> History:
    if repo.count("/") != 1:
        raise GitHubError(f"expected OWNER/REPO, got {repo!r}")
    since = ((now or datetime.now(timezone.utc)) - timedelta(days=days)).date().isoformat()
    async with Client(token, transport=transport) as client:
        meta = await client.get(f"/repos/{repo}")
        history = History(
            repo=meta.get("full_name", repo),
            default_branch=meta.get("default_branch", "main"),
            private=bool(meta.get("private")),
            since=since,
        )
        page = 1
        while len(history.runs) < max_runs:
            data = await client.get(
                f"/repos/{repo}/actions/runs",
                {"per_page": 100, "page": page, "created": f">={since}"},
            )
            batch = data.get("workflow_runs", [])
            history.runs.extend(_slim_run(r) for r in batch if r.get("status") == "completed")
            if len(batch) < 100:
                break
            page += 1
        history.runs = history.runs[:max_runs]

        semaphore = asyncio.Semaphore(concurrency)

        async def jobs_of(run_id: int) -> None:
            async with semaphore:
                jobs: list[dict[str, Any]] = []
                page = 1
                while True:
                    data = await client.get(
                        f"/repos/{repo}/actions/runs/{run_id}/jobs",
                        {"filter": "all", "per_page": 100, "page": page},
                    )
                    batch = data.get("jobs", [])
                    jobs.extend(_slim_job(j) for j in batch)
                    if len(batch) < 100:
                        break
                    page += 1
                history.jobs[str(run_id)] = jobs
                if progress:
                    progress()

        await asyncio.gather(*(jobs_of(r["id"]) for r in history.runs))
    return history
