import asyncio
from datetime import datetime, timezone

import httpx
import pytest

from cidiet.github import GitHubError, fetch_history


def fake_api(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path == "/repos/acme/shop":
        return httpx.Response(200, json={"full_name": "acme/shop", "default_branch": "main"})
    if path == "/repos/acme/shop/actions/runs":
        assert request.url.params["created"] == ">=2026-11-15"
        runs = [
            {"id": 1, "status": "completed", "name": "CI", "extra": "dropped"},
            {"id": 2, "status": "in_progress", "name": "CI"},
        ]
        return httpx.Response(200, json={"workflow_runs": runs})
    if path == "/repos/acme/shop/actions/runs/1/jobs":
        assert request.url.params["filter"] == "all"
        job = {"id": 9, "name": "test", "labels": ["ubuntu-latest"], "steps": [{"name": "x"}]}
        return httpx.Response(200, json={"jobs": [job]})
    return httpx.Response(404, json={"message": "Not Found"})


def run(repo: str, handler=fake_api):
    return asyncio.run(
        fetch_history(
            repo,
            days=15,
            transport=httpx.MockTransport(handler),
            now=datetime(2026, 11, 30, tzinfo=timezone.utc),
        )
    )


def test_fetch_history_keeps_completed_runs_and_slims_payloads():
    history = run("acme/shop")
    assert history.default_branch == "main"
    assert [r["id"] for r in history.runs] == [1]
    assert "extra" not in history.runs[0]
    assert history.jobs["1"][0]["steps"][0]["name"] == "x"


def test_bad_repo_name():
    with pytest.raises(GitHubError):
        run("no-slash")


def test_not_found_mentions_token():
    with pytest.raises(GitHubError, match="GITHUB_TOKEN"):
        run("acme/missing")


def test_rate_limit_message():
    def limited(request):
        return httpx.Response(
            403, headers={"retry-after": "999"}, json={"message": "API rate limit exceeded"}
        )

    with pytest.raises(GitHubError, match="rate limit"):
        run("acme/shop", limited)
