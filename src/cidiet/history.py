"""Turn raw Actions history into minutes, dollars and the minutes you did not need.

Waste is counted once per job, in this order:

1. duplicate   - the same commit built again by the same workflow, e.g. once for
                 the push and once for the pull request, or pushed to two branches.
2. superseded  - a run on a feature branch or pull request that kept going after
                 a newer commit had started a new run. Only the time after the
                 newer run started counts.
3. re-run      - earlier attempts of a run that was re-run (often flaky tests).

Runs on the default branch are never counted as superseded: many teams want every
commit there built, and cidiet's concurrency fix keeps doing that.
"""

from __future__ import annotations

import math
import re
import statistics
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from cidiet.fixes import suggest_timeout
from cidiet.github import History

# USD per minute, GitHub-hosted runners, from docs.github.com
# ("Actions runner pricing", read December 2026).
PRICES = {
    "linux": 0.006,
    "linux_arm": 0.005,
    "windows": 0.010,
    "macos": 0.062,
    "macos_l": 0.077,
    "macos_xl": 0.102,
    "self-hosted": 0.0,
    "custom": 0.006,
}

CODE_EVENTS = {"push", "pull_request", "pull_request_target"}
INSTALL_WORDS = re.compile(
    r"install|npm ci|pnpm i|yarn|pip |poetry|bundle|restore|dependenc|cache|setup-|"
    r"download|cargo fetch|go mod",
    re.IGNORECASE,
)
MATRIX_SUFFIX = re.compile(r"\s*\(.*\)\s*$")


def runner_sku(labels: list[str] | None) -> str:
    text = " ".join(labels or []).lower()
    if "self-hosted" in text:
        return "self-hosted"
    if "macos" in text:
        if "xlarge" in text:
            return "macos_xl"
        if "large" in text:
            return "macos_l"
        return "macos"
    if "windows" in text:
        return "windows"
    if "ubuntu" in text or "linux" in text:
        return "linux_arm" if "arm" in text else "linux"
    return "custom"


def _time(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _seconds(start: str | None, end: str | None) -> float:
    a, b = _time(start), _time(end)
    if a is None or b is None:
        return 0.0
    return max(0.0, (b - a).total_seconds())


def base_job_name(name: str) -> str:
    """`test (ubuntu-latest, 3.12)` -> `test`."""
    return MATRIX_SUFFIX.sub("", name) or name


@dataclass
class JobRecord:
    run: dict[str, Any]
    job: dict[str, Any]
    seconds: float
    billable: int
    sku: str

    @property
    def cost(self) -> float:
        return self.billable * PRICES[self.sku]

    @property
    def is_latest_attempt(self) -> bool:
        return (self.job.get("run_attempt") or 1) >= (self.run.get("run_attempt") or 1)


@dataclass
class Bucket:
    minutes: float = 0.0
    cost: float = 0.0
    jobs: int = 0
    examples: list[str] = field(default_factory=list)

    def add(self, minutes: float, rate: float, example: str | None = None) -> None:
        self.minutes += minutes
        self.cost += minutes * rate
        self.jobs += 1
        if example and example not in self.examples and len(self.examples) < 3:
            self.examples.append(example)


@dataclass
class WorkflowStat:
    name: str
    path: str
    runs: int = 0
    minutes: float = 0.0
    billable: int = 0
    cost: float = 0.0
    waste_minutes: float = 0.0
    run_seconds: list[float] = field(default_factory=list)

    @property
    def median_run_minutes(self) -> float:
        return statistics.median(self.run_seconds) / 60 if self.run_seconds else 0.0


@dataclass
class StepStat:
    workflow: str
    job: str
    step: str
    seconds: float = 0.0
    count: int = 0

    @property
    def install_like(self) -> bool:
        return bool(INSTALL_WORDS.search(self.step))


@dataclass
class FlakyJob:
    workflow: str
    job: str
    count: int = 0
    example: str | None = None


@dataclass
class Report:
    repo: str
    private: bool
    since: str
    days: int
    runs: int = 0
    jobs: int = 0
    minutes: float = 0.0
    billable: int = 0
    cost: float = 0.0
    cost_by_sku: dict[str, float] = field(default_factory=dict)
    waste: dict[str, Bucket] = field(default_factory=dict)
    timed_out: Bucket = field(default_factory=Bucket)
    workflows: list[WorkflowStat] = field(default_factory=list)
    steps: list[StepStat] = field(default_factory=list)
    flaky: list[FlakyJob] = field(default_factory=list)
    queue_p50: float = 0.0
    queue_p95: float = 0.0
    timeouts: dict[str, dict[str, int]] = field(default_factory=dict)

    @property
    def waste_minutes(self) -> float:
        return sum(b.minutes for b in self.waste.values())

    @property
    def waste_cost(self) -> float:
        return sum(b.cost for b in self.waste.values())

    @property
    def waste_share(self) -> float:
        return self.waste_minutes / self.minutes if self.minutes else 0.0

    def monthly(self, value: float) -> float:
        return value * 30 / self.days if self.days else value

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["waste_minutes"] = round(self.waste_minutes, 1)
        data["waste_cost"] = round(self.waste_cost, 2)
        data["waste_share"] = round(self.waste_share, 4)
        data["workflows"] = [
            {**asdict(w), "median_run_minutes": round(w.median_run_minutes, 2)}
            for w in self.workflows
        ]
        for w in data["workflows"]:
            w.pop("run_seconds")
        data["steps"] = [{**asdict(s), "install_like": s.install_like} for s in self.steps]
        return data


def _records(history: History) -> list[JobRecord]:
    records = []
    for run in history.runs:
        for job in history.jobs.get(str(run["id"]), []):
            if job.get("conclusion") == "skipped":
                continue
            seconds = _seconds(job.get("started_at"), job.get("completed_at"))
            billable = math.ceil(seconds / 60) if seconds > 0 else 0
            records.append(JobRecord(run, job, seconds, billable, runner_sku(job.get("labels"))))
    return records


def _label(record: JobRecord) -> str:
    run = record.run
    return f"{run.get('name')} · {record.job.get('name')} · {run.get('html_url', '')}"


def analyze(history: History, days: int = 30, top: int = 10) -> Report:
    report = Report(repo=history.repo, private=history.private, since=history.since, days=days)
    report.waste = {"duplicate": Bucket(), "superseded": Bucket(), "re-run": Bucket()}
    records = _records(history)
    report.runs = len(history.runs)
    report.jobs = len(records)

    by_run: dict[int, list[JobRecord]] = defaultdict(list)
    for record in records:
        by_run[record.run["id"]].append(record)
        report.minutes += record.seconds / 60
        report.billable += record.billable
        report.cost += record.cost
        report.cost_by_sku[record.sku] = report.cost_by_sku.get(record.sku, 0.0) + record.cost
        if record.job.get("conclusion") == "timed_out":
            report.timed_out.add(record.seconds / 60, PRICES[record.sku], _label(record))

    counted: set[int] = set()
    waste_by_run: dict[int, float] = defaultdict(float)

    def charge(kind: str, record: JobRecord, minutes: float) -> None:
        if record.job["id"] in counted or minutes <= 0:
            return
        counted.add(record.job["id"])
        report.waste[kind].add(minutes, PRICES[record.sku], _label(record))
        waste_by_run[record.run["id"]] += minutes

    code_runs = [r for r in history.runs if r.get("event") in CODE_EVENTS]

    # 1. duplicate: same workflow, same commit, built more than once
    same_commit: dict[tuple, list[dict]] = defaultdict(list)
    for run in code_runs:
        same_commit[(run.get("path"), run.get("head_sha"))].append(run)
    for group in same_commit.values():
        group.sort(key=lambda r: r["created_at"])
        for run in group[1:]:
            for record in by_run[run["id"]]:
                charge("duplicate", record, record.seconds / 60)

    # 2. superseded: newer commit on the same branch while this run was still going
    same_branch: dict[tuple, list[dict]] = defaultdict(list)
    for run in code_runs:
        if run.get("head_branch") == history.default_branch:
            continue
        group_event = (
            "pr" if run.get("event") in ("pull_request", "pull_request_target") else "push"
        )
        same_branch[(run.get("path"), run.get("head_branch"), group_event)].append(run)
    for group in same_branch.values():
        group.sort(key=lambda r: r["created_at"])
        for older, newer in zip(group, group[1:], strict=False):
            if older.get("conclusion") == "cancelled" or older["head_sha"] == newer["head_sha"]:
                continue
            cutoff = _time(newer["created_at"])
            for record in by_run[older["id"]]:
                start, end = (
                    _time(record.job.get("started_at")),
                    _time(record.job.get("completed_at")),
                )
                if start is None or end is None or end <= cutoff:
                    continue
                overlap = (end - max(start, cutoff)).total_seconds() / 60
                charge("superseded", record, overlap)

    # 3. re-run: every attempt before the last one
    for record in records:
        if not record.is_latest_attempt:
            charge("re-run", record, record.seconds / 60)

    # flaky: a job that failed and then passed on the same commit
    outcomes: dict[tuple, list[tuple[str, str, str]]] = defaultdict(list)
    for record in records:
        key = (
            record.run.get("name"),
            record.run.get("head_sha"),
            base_job_name(record.job["name"]),
        )
        stamp = record.job.get("completed_at") or ""
        outcomes[key].append((stamp, record.job.get("conclusion") or "", _label(record)))
    flaky: dict[tuple, FlakyJob] = {}
    for (workflow, _sha, job), results in outcomes.items():
        results.sort()
        conclusions = [c for _, c, _ in results]
        if "failure" in conclusions and "success" in conclusions[conclusions.index("failure") :]:
            item = flaky.setdefault((workflow, job), FlakyJob(workflow, job))
            item.count += 1
            item.example = item.example or results[conclusions.index("failure")][2]
    report.flaky = sorted(flaky.values(), key=lambda f: -f.count)[:top]

    # per workflow
    workflows: dict[str, WorkflowStat] = {}
    for run in history.runs:
        stat = workflows.setdefault(
            run.get("path") or run.get("name"),
            WorkflowStat(name=run.get("name") or "?", path=run.get("path") or ""),
        )
        stat.runs += 1
        jobs = by_run[run["id"]]
        stat.minutes += sum(r.seconds for r in jobs) / 60
        stat.billable += sum(r.billable for r in jobs)
        stat.cost += sum(r.cost for r in jobs)
        stat.waste_minutes += waste_by_run[run["id"]]
        if run.get("conclusion") == "success":
            stat.run_seconds.append(_seconds(run.get("run_started_at"), run.get("updated_at")))
    report.workflows = sorted(workflows.values(), key=lambda w: -w.minutes)

    # slowest steps, latest attempts only
    steps: dict[tuple, StepStat] = {}
    durations: dict[tuple, list[float]] = defaultdict(list)
    queue: list[float] = []
    for record in records:
        if not record.is_latest_attempt:
            continue
        job_name = base_job_name(record.job["name"])
        if record.job.get("conclusion") == "success":
            durations[(record.run.get("path") or "", job_name)].append(record.seconds / 60)
        wait = _seconds(record.job.get("created_at"), record.job.get("started_at"))
        if record.job.get("created_at"):
            queue.append(wait)
        for step in record.job.get("steps") or []:
            name = step.get("name") or ""
            if name in ("Complete job",) or name.startswith("Post "):
                continue
            key = (record.run.get("name") or "", job_name, name)
            stat = steps.setdefault(key, StepStat(*key))
            stat.seconds += _seconds(step.get("started_at"), step.get("completed_at"))
            stat.count += 1
    report.steps = sorted(steps.values(), key=lambda s: -s.seconds)[:top]
    if queue:
        queue.sort()
        report.queue_p50 = statistics.median(queue)
        report.queue_p95 = queue[min(len(queue) - 1, int(round(0.95 * (len(queue) - 1))))]
    for (path, job_name), values in durations.items():
        suggestion = suggest_timeout(values)
        if suggestion is not None:
            report.timeouts.setdefault(path, {})[job_name] = suggestion
    return report
