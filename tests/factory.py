"""Build small, readable Actions histories for tests and the demo."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from itertools import count

from cidiet.github import History

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
_ids = count(1000)


def at(minutes: float) -> str:
    return (T0 + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


class Builder:
    def __init__(self, repo: str = "acme/shop", default_branch: str = "main", private=False):
        self.history = History(repo, default_branch, private, since="2026-11-15")

    def run(
        self,
        *,
        sha: str,
        branch: str = "feature",
        event: str = "pull_request",
        start: float = 0,
        jobs: list[tuple] = (("test", 5, "success"),),
        attempt: int = 1,
        conclusion: str | None = None,
        workflow: str = "CI",
        labels: tuple = ("ubuntu-latest",),
        earlier_attempts: list[list[tuple]] = (),
    ) -> dict:
        run_id = next(_ids)
        end = start + max((d for _, d, _ in jobs), default=0)
        run = {
            "id": run_id,
            "name": workflow,
            "path": f".github/workflows/{workflow.lower()}.yml",
            "event": event,
            "status": "completed",
            "conclusion": conclusion or jobs[-1][2],
            "head_branch": branch,
            "head_sha": sha,
            "run_attempt": attempt,
            "created_at": at(start),
            "run_started_at": at(start),
            "updated_at": at(end),
            "html_url": f"https://github.com/acme/shop/actions/runs/{run_id}",
        }
        all_jobs = []
        for number, attempt_jobs in enumerate([*earlier_attempts, jobs], start=1):
            for name, duration, outcome in attempt_jobs:
                all_jobs.append(
                    {
                        "id": next(_ids),
                        "run_id": run_id,
                        "name": name,
                        "status": "completed",
                        "conclusion": outcome,
                        "created_at": at(start),
                        "started_at": at(start + 0.5),
                        "completed_at": at(start + 0.5 + duration),
                        "labels": list(labels),
                        "run_attempt": number,
                        "steps": [
                            {
                                "name": "Set up job",
                                "number": 1,
                                "conclusion": "success",
                                "started_at": at(start + 0.5),
                                "completed_at": at(start + 0.6),
                            },
                            {
                                "name": "Install dependencies",
                                "number": 2,
                                "conclusion": "success",
                                "started_at": at(start + 0.6),
                                "completed_at": at(start + 0.6 + duration / 2),
                            },
                            {
                                "name": "Run tests",
                                "number": 3,
                                "conclusion": outcome,
                                "started_at": at(start + 0.6 + duration / 2),
                                "completed_at": at(start + 0.5 + duration),
                            },
                        ],
                    }
                )
        self.history.runs.append(run)
        self.history.jobs[str(run_id)] = all_jobs
        return run
