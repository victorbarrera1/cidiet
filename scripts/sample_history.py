"""Generate examples/sample-history.json: a made-up but realistic month of CI runs.

The demo and the README use it so anyone can try `cidiet waste` without a token:

    cidiet waste --load examples/sample-history.json

The shape matches what `cidiet waste OWNER/REPO --save FILE` writes. Numbers are
synthetic: a small team, ~25 pull requests a month, CI on push *and* pull_request,
no concurrency group, no dependency cache, and one flaky end-to-end job.
"""

from __future__ import annotations

import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from cidiet.github import History  # noqa: E402

START = datetime(2026, 11, 10, 9, 0, tzinfo=timezone.utc)
RNG = random.Random(7)
IDS = iter(range(9_000_000, 99_000_000, 7))

JOBS = [
    # name, labels, median minutes, steps
    ("lint", ["ubuntu-latest"], 1.6, [("Install dependencies", 0.55), ("Lint", 0.35)]),
    ("test (20)", ["ubuntu-latest"], 7.5, [("Install dependencies", 0.2), ("Run tests", 0.7)]),
    ("test (22)", ["ubuntu-latest"], 7.2, [("Install dependencies", 0.2), ("Run tests", 0.7)]),
    ("e2e", ["ubuntu-latest"], 11.0, [("Install dependencies", 0.15), ("Playwright", 0.75)]),
    ("build-macos", ["macos-latest"], 9.0, [("Install dependencies", 0.25), ("Build app", 0.6)]),
]


def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def make_run(history: History, *, sha, branch, event, at, attempt_fails=False):
    run_id = next(IDS)
    queue = timedelta(seconds=RNG.uniform(4, 40))
    jobs, attempts = [], [False, True] if attempt_fails else [True]
    begin = at
    end = at
    for number, final in enumerate(attempts, start=1):
        for name, labels, median, steps in JOBS:
            minutes = max(0.4, RNG.gauss(median, median * 0.12))
            outcome = "success"
            if name == "e2e" and not final:
                outcome, minutes = "failure", minutes * 0.9
            start = begin + queue
            finish = start + timedelta(minutes=minutes)
            cursor = start + timedelta(seconds=8)
            step_rows = [
                {
                    "name": "Set up job",
                    "number": 1,
                    "conclusion": "success",
                    "started_at": stamp(start),
                    "completed_at": stamp(cursor),
                }
            ]
            for index, (step, share) in enumerate(steps, start=2):
                step_end = cursor + timedelta(minutes=minutes * share)
                step_rows.append(
                    {
                        "name": step,
                        "number": index,
                        "conclusion": outcome if index == len(steps) + 1 else "success",
                        "started_at": stamp(cursor),
                        "completed_at": stamp(min(step_end, finish)),
                    }
                )
                cursor = step_end
            jobs.append(
                {
                    "id": next(IDS),
                    "run_id": run_id,
                    "name": name,
                    "status": "completed",
                    "conclusion": outcome,
                    "created_at": stamp(begin),
                    "started_at": stamp(start),
                    "completed_at": stamp(finish),
                    "labels": labels,
                    "run_attempt": number,
                    "steps": step_rows,
                }
            )
            end = max(end, finish)
        begin = end + timedelta(minutes=RNG.uniform(3, 20))
    history.runs.append(
        {
            "id": run_id,
            "name": "CI",
            "path": ".github/workflows/ci.yml",
            "event": event,
            "status": "completed",
            "conclusion": "success",
            "head_branch": branch,
            "head_sha": sha,
            "run_attempt": len(attempts),
            "created_at": stamp(at),
            "run_started_at": stamp(at),
            "updated_at": stamp(end),
            "html_url": f"https://github.com/acme/webshop/actions/runs/{run_id}",
        }
    )
    history.jobs[str(run_id)] = jobs


def main() -> None:
    history = History("acme/webshop", "main", True, since=START.date().isoformat())
    for pr in range(1, 27):
        branch = f"feature/{pr}"
        moment = START + timedelta(days=pr * 1.12, hours=RNG.uniform(0, 8))
        for push in range(RNG.randint(2, 6)):
            sha = f"{pr:03d}{push:02d}" + "".join(RNG.choices("0123456789abcdef", k=35))
            flaky = RNG.random() < 0.12
            # push and pull_request both fire for the same commit, except for
            # pull requests from forks, where only pull_request runs here
            from_fork = pr % 2 == 0
            if not from_fork:
                make_run(history, sha=sha, branch=branch, event="push", at=moment)
            make_run(
                history,
                sha=sha,
                branch=branch,
                event="pull_request",
                at=moment + timedelta(seconds=2),
                attempt_fails=flaky,
            )
            # quick follow-up pushes land while CI is still running
            moment += timedelta(minutes=RNG.choice([4, 7, 15, 40, 90, 180, 240]))
        merge = "".join(RNG.choices("0123456789abcdef", k=40))
        make_run(history, sha=merge, branch="main", event="push", at=moment + timedelta(hours=2))
    out = ROOT / "examples" / "sample-history.json"
    out.parent.mkdir(exist_ok=True)
    history.save(out)
    print(f"wrote {out.relative_to(ROOT)}: {len(history.runs)} runs")


if __name__ == "__main__":
    main()
