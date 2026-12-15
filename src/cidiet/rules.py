"""Static checks that find wasted CI minutes by reading workflow files only.

Every rule is cheap, offline and explains *why* it costs minutes. Rules that
have a safe mechanical fix say so; `cidiet fix` applies those.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from enum import Enum

from cidiet.workflows import PR_EVENTS, Job, Step, Workflow


class Severity(str, Enum):
    WARNING = "warning"
    INFO = "info"

    @property
    def rank(self) -> int:
        return {"warning": 2, "info": 1}[self.value]


@dataclass(frozen=True)
class Finding:
    rule: str
    severity: Severity
    path: str
    line: int
    message: str
    job: str | None = None
    fixable: bool = False
    fix_hint: str | None = None
    data: dict = field(default_factory=dict, compare=False, hash=False)

    def to_dict(self) -> dict:
        return {
            "rule": self.rule,
            "title": RULES[self.rule].title,
            "severity": self.severity.value,
            "path": self.path,
            "line": self.line,
            "job": self.job,
            "message": self.message,
            "fixable": self.fixable,
            "fix_hint": self.fix_hint,
        }


@dataclass(frozen=True)
class Rule:
    id: str
    title: str
    check: Callable[[Workflow], Iterator[Finding]]
    why: str


RULES: dict[str, Rule] = {}


def rule(rule_id: str, title: str, why: str):
    def register(func: Callable[[Workflow], Iterator[Finding]]):
        RULES[rule_id] = Rule(rule_id, title, func, why)
        return func

    return register


# --------------------------------------------------------------------------- helpers

# Only pull request runs share a group; every other run (pushes, tags, releases,
# deploys) gets its own group through run_id, so nothing outside a PR is ever
# cancelled or queued behind another run.
CONCURRENCY_SNIPPET = (
    "concurrency:\n"
    "  group: ${{ github.workflow }}-${{ github.event.pull_request.number || github.run_id }}\n"
    "  cancel-in-progress: true"
)

PR_CODE_TYPES = {"opened", "synchronize", "reopened"}

NODE_LOCKFILES = {
    "package-lock.json": "npm",
    "npm-shrinkwrap.json": "npm",
    "pnpm-lock.yaml": "pnpm",
    "yarn.lock": "yarn",
}


def _is_triggered_by_code_changes(wf: Workflow) -> bool:
    return bool(set(wf.triggers) & ({"push"} | PR_EVENTS))


def _runs_on_pr_pushes(wf: Workflow) -> bool:
    """True when new commits on a pull request start this workflow again."""
    for event in PR_EVENTS & set(wf.triggers):
        config = wf.triggers[event]
        types = config.get("types") if isinstance(config, dict) else None
        if types is None:
            return True  # default types include synchronize
        types = [types] if isinstance(types, str) else list(types)
        if "synchronize" in types:
            return True
    return False


INSTALL_COMMANDS = {
    "npm": re.compile(r"\b(npm\s+(ci|install|i)\b|npx\s)"),
    "yarn": re.compile(r"\byarn(\s+install)?\s*($|&&|;|\n|--)", re.M),
    "pnpm": re.compile(r"\bpnpm\s+(install|i)\b"),
    "pip": re.compile(r"\b(pip3?\s+install|python3?\s+-m\s+pip\s+install)\b"),
    "poetry": re.compile(r"\bpoetry\s+(install|sync)\b"),
    "pipenv": re.compile(r"\bpipenv\s+(install|sync)\b"),
    "maven": re.compile(r"(\bmvn\b|mvnw)"),
    "gradle": re.compile(r"(\bgradle\b|gradlew)"),
}


def _job_installs(job: Job, after: int, kind: str) -> bool:
    """Does a step after `after` download packages with this package manager?"""
    pattern = INSTALL_COMMANDS[kind]
    return any(pattern.search(step.run) for step in job.steps[after + 1 :])


def _job_has_cache_step(job: Job) -> bool:
    return any(s.action in {"actions/cache", "actions/cache/restore"} for s in job.steps)


def _package_manager_field(wf: Workflow) -> str | None:
    if wf.repo_root is None:
        return None
    package_json = wf.repo_root / "package.json"
    try:
        value = json.loads(package_json.read_text(encoding="utf-8")).get("packageManager")
    except (OSError, ValueError, AttributeError):
        return None
    return value if isinstance(value, str) else None


def _node_cache_kind(wf: Workflow, job: Job, step: Step) -> tuple[str | None, bool]:
    """Which `cache:` value setup-node should get, and whether adding it is safe."""
    lockfile = wf.has_file(*NODE_LOCKFILES)
    if lockfile is None:
        return None, False
    kind = NODE_LOCKFILES[lockfile]
    if kind == "pnpm":
        # `cache: pnpm` fails unless pnpm is installed *before* setup-node.
        earlier = job.steps[: step.index]
        return kind, any(s.action == "pnpm/action-setup" for s in earlier)
    if kind == "yarn":
        manager = _package_manager_field(wf) or ""
        return kind, not re.match(r"yarn@[2-9]", manager)
    return kind, True


def _python_cache_kind(wf: Workflow, job: Job) -> tuple[str | None, bool]:
    if any(s.action == "astral-sh/setup-uv" for s in job.steps):
        return None, False  # uv brings its own cache
    if wf.has_file("poetry.lock"):
        return "poetry", False  # needs poetry installed before setup-python
    if wf.has_file("Pipfile.lock"):
        return "pipenv", False
    if wf.glob("requirements*.txt") or wf.has_file("pyproject.toml"):
        return "pip", True
    return None, False


def _java_cache_kind(wf: Workflow, job: Job) -> tuple[str | None, bool]:
    if any(s.action == "gradle/actions/setup-gradle" for s in job.steps):
        return None, False
    if wf.has_file("pom.xml"):
        return "maven", True
    if wf.has_file("build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts"):
        return "gradle", True
    return None, False


HISTORY_WORDS = re.compile(
    r"git\s+(describe|log|rev-list|shortlog|tag|diff|merge-base|blame)|changelog|"
    r"semantic-release|release-please|setuptools[_-]scm|versioneer|gitversion|"
    r"nbgv|commitlint|lerna|nx\s+affected|turbo.*--filter|changesets|"
    r"sonar|codecov|gitleaks|trufflehog|danger",
    re.IGNORECASE,
)


# --------------------------------------------------------------------------- rules


@rule(
    "CD101",
    "no-concurrency",
    "Without a concurrency group, pushing three commits to a pull request runs CI three "
    "times in full. Cancelling the stale runs is the single biggest saving in most repos.",
)
def check_concurrency(wf: Workflow) -> Iterator[Finding]:
    if not _runs_on_pr_pushes(wf) or "concurrency" in wf.data:
        return
    if "workflow_call" in wf.triggers:
        # A reusable workflow shares `github.workflow` with its caller; a group here
        # can cancel or deadlock the caller. Leave it to the caller.
        return
    if wf.jobs and all("concurrency" in job.node for job in wf.jobs):
        return
    yield Finding(
        rule="CD101",
        severity=Severity.WARNING,
        path=wf.display_path,
        line=wf.key_line("jobs"),
        message="Superseded runs keep running: add a concurrency group that cancels the "
        "older run when a pull request gets a new commit.",
        fixable=True,
        fix_hint=CONCURRENCY_SNIPPET,
    )


@rule(
    "CD102",
    "no-timeout",
    "A job with no `timeout-minutes` can hang for GitHub's default of 360 minutes. One "
    "stuck test run then burns 6 hours of runner time.",
)
def check_timeout(wf: Workflow) -> Iterator[Finding]:
    for job in wf.jobs:
        if job.is_reusable_call or "timeout-minutes" in job.node:
            continue
        yield Finding(
            rule="CD102",
            severity=Severity.WARNING,
            path=wf.display_path,
            line=job.line,
            job=job.id,
            message=f"Job `{job.id}` has no timeout-minutes; a hung run can bill 360 minutes.",
            fixable=True,
            fix_hint="timeout-minutes: 30",
        )


@rule(
    "CD103",
    "setup-without-cache",
    "setup-node, setup-python and setup-java can cache downloaded packages with one input. "
    "Without it every run downloads every dependency again.",
)
def check_setup_cache(wf: Workflow) -> Iterator[Finding]:
    for job in wf.jobs:
        if _job_has_cache_step(job):
            continue
        for step in job.steps:
            action = step.action
            if action not in {"actions/setup-node", "actions/setup-python", "actions/setup-java"}:
                continue
            options = step.with_
            if "cache" in options or "package-manager-cache" in options:
                continue
            if action == "actions/setup-node":
                kind, safe = _node_cache_kind(wf, job, step)
                manager = _package_manager_field(wf) or ""
                if (step.version or 0) >= 5 and kind == "npm" and manager.startswith("npm"):
                    continue  # setup-node v5+ caches npm by itself when packageManager is set
            elif action == "actions/setup-python":
                kind, safe = _python_cache_kind(wf, job)
            else:
                kind, safe = _java_cache_kind(wf, job)
            if kind is None or not _job_installs(job, step.index, kind):
                continue
            note = "" if safe else " (install the package manager before this step first)"
            yield Finding(
                rule="CD103",
                severity=Severity.WARNING,
                path=wf.display_path,
                line=step.line,
                job=job.id,
                message=f"`{step.uses}` in job `{job.id}` downloads dependencies on every "
                f"run; add `cache: {kind}`{note}.",
                fixable=safe,
                fix_hint=f"cache: {kind}",
                data={"cache": kind, "step": step.index},
            )


@rule(
    "CD104",
    "push-and-pull-request",
    "A workflow on both `push` (any branch) and `pull_request` runs twice for every commit "
    "pushed to a pull request: once for the push and once for the pull request.",
)
def check_double_trigger(wf: Workflow) -> Iterator[Finding]:
    triggers = wf.triggers
    if "push" not in triggers or "pull_request" not in triggers:
        return
    push = triggers["push"]
    if isinstance(push, dict) and any(
        key in push for key in ("branches", "branches-ignore", "tags", "tags-ignore")
    ):
        branches = push.get("branches")
        if not (isinstance(branches, list) and any(str(b) in {"*", "**"} for b in branches)):
            return
    yield Finding(
        rule="CD104",
        severity=Severity.WARNING,
        path=wf.display_path,
        line=wf.key_line("on"),
        message="Runs on every push *and* every pull request, so each commit on a PR "
        "branch is built twice. Limit `push` to your default branch.",
        fix_hint="push:\n  branches: [main]",
    )


@rule(
    "CD105",
    "full-history-checkout",
    "`fetch-depth: 0` downloads the whole git history. On large repositories that is "
    "minutes per job, and most jobs never look at history.",
)
def check_fetch_depth(wf: Workflow) -> Iterator[Finding]:
    for job in wf.jobs:
        scripts = " ".join(s.run + " " + (s.uses or "") for s in job.steps)
        if HISTORY_WORDS.search(scripts):
            continue
        for step in job.steps:
            if step.action != "actions/checkout":
                continue
            if str(step.with_.get("fetch-depth", "")) == "0":
                yield Finding(
                    rule="CD105",
                    severity=Severity.INFO,
                    path=wf.display_path,
                    line=step.line,
                    job=job.id,
                    message=f"Job `{job.id}` clones the full history (`fetch-depth: 0`) but "
                    "no step seems to use it.",
                    fix_hint="Remove `fetch-depth: 0`, or set the depth you need.",
                )


RUNNER_PRICE_NOTE = {
    "macos": "macOS minutes cost about 10x Linux ($0.062 vs $0.006 per minute)",
    "windows": "Windows minutes cost about 1.7x Linux ($0.010 vs $0.006 per minute)",
}


@rule(
    "CD106",
    "expensive-runner-on-pull-request",
    "macOS and Windows runners cost more per minute. Running the full matrix on them for "
    "every pull request is often more than you need before merge.",
)
def check_expensive_runners(wf: Workflow) -> Iterator[Finding]:
    if not set(wf.triggers) & PR_EVENTS:
        return
    for job in wf.jobs:
        kinds = {
            kind
            for label in job.runner_labels
            for kind in ("macos", "windows")
            if kind in label.lower()
        }
        for kind in sorted(kinds):
            yield Finding(
                rule="CD106",
                severity=Severity.INFO,
                path=wf.display_path,
                line=job.line,
                job=job.id,
                message=f"Job `{job.id}` runs on {kind} for pull requests; "
                f"{RUNNER_PRICE_NOTE[kind]}.",
                fix_hint="Run this platform on the default branch only, or on a smaller matrix "
                "for pull requests.",
            )


def check(workflows: list[Workflow], select: set[str] | None = None) -> list[Finding]:
    findings: list[Finding] = []
    for wf in workflows:
        for rule_id, item in RULES.items():
            if select and rule_id not in select:
                continue
            findings.extend(item.check(wf))
    return sorted(findings, key=lambda f: (f.path, f.line, f.rule))
