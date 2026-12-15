"""Apply the safe fixes as small text insertions.

Re-dumping YAML would reformat the whole file and bury the change in noise. So
each fix is a few inserted lines at a position taken from the parser, and the
result is parsed again: every original key must still hold the same value, and
the only new keys must be the ones we meant to add. If not, the file is left
untouched.
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass, field
from typing import Any

from ruamel.yaml.comments import CommentedMap

from cidiet.rules import CONCURRENCY_SNIPPET, Finding
from cidiet.workflows import Workflow, WorkflowError, parse_workflow

FIXABLE = ("CD101", "CD102", "CD103")


@dataclass
class _Insert:
    before: int  # 0-based line index to insert before
    lines: list[str]
    order: int = 0


@dataclass
class FileFix:
    workflow: Workflow
    fixed_text: str
    applied: list[Finding] = field(default_factory=list)
    skipped: list[tuple[Finding, str]] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return self.fixed_text != self.workflow.text

    def diff(self) -> str:
        name = self.workflow.display_path
        return "".join(
            difflib.unified_diff(
                self.workflow.text.splitlines(keepends=True),
                self.fixed_text.splitlines(keepends=True),
                fromfile=f"a/{name}",
                tofile=f"b/{name}",
            )
        )


NO_TIMEOUT_DATA = (
    "no run history for this job; use --repo OWNER/REPO to size it from real runs "
    "or --timeout N to set it yourself"
)


def _is_flow(node: Any) -> bool:
    fa = getattr(node, "fa", None)
    return bool(fa and fa.flow_style())


def _concurrency_insert(wf: Workflow) -> _Insert | str:
    if "jobs" not in wf.data:
        return "workflow has no `jobs:` key"
    line, col = wf.data.lc.key("jobs")
    if col != 0:
        return "top-level keys are indented"
    return _Insert(before=line, lines=[*CONCURRENCY_SNIPPET.splitlines(), ""], order=0)


def _timeout_insert(wf: Workflow, job_id: str, minutes: int) -> _Insert | str:
    job = wf.data["jobs"].get(job_id)
    if not isinstance(job, CommentedMap) or _is_flow(job) or not job:
        return "job is not a block mapping"
    runs_on = job.get("runs-on")
    if "runs-on" in job and not isinstance(runs_on, (dict, list)):
        line, col = job.lc.key("runs-on")
        value_line = job.lc.value("runs-on")[0]
        if value_line == line:
            return _Insert(before=line + 1, lines=[" " * col + f"timeout-minutes: {minutes}"])
    first = next(iter(job))
    line, col = job.lc.key(first)
    return _Insert(before=line, lines=[" " * col + f"timeout-minutes: {minutes}"])


def _cache_insert(wf: Workflow, job_id: str, step_index: int, kind: str) -> _Insert | str:
    job = wf.data["jobs"][job_id]
    step = job["steps"][step_index]
    if _is_flow(step):
        return "step is written in flow style"
    options = step.get("with")
    if isinstance(options, CommentedMap) and options:
        if _is_flow(options):
            return "`with:` is written in flow style"
        first = next(iter(options))
        line, col = options.lc.key(first)
        return _Insert(before=line, lines=[" " * col + f"cache: {kind}"])
    if "with" in step:
        return "`with:` is present but empty"
    line, col = step.lc.key("uses")
    if step.lc.value("uses")[0] != line:
        return "`uses:` value spans several lines"
    return _Insert(
        before=line + 1,
        lines=[" " * col + "with:", " " * (col + 2) + f"cache: {kind}"],
    )


def _plain(node: Any) -> Any:
    if isinstance(node, dict):
        return {str(k): _plain(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_plain(v) for v in node]
    return node if isinstance(node, (int, float, bool)) or node is None else str(node)


def _expected(original: Any, applied: list[Finding], timeouts: dict[str, int]) -> Any:
    expected = _plain(original)
    for finding in applied:
        if finding.rule == "CD101":
            expected["concurrency"] = "<added>"
        elif finding.rule == "CD102":
            expected["jobs"][finding.job]["timeout-minutes"] = timeouts[finding.job]
        elif finding.rule == "CD103":
            step = expected["jobs"][finding.job]["steps"][finding.data["step"]]
            step.setdefault("with", {})["cache"] = finding.data["cache"]
    return expected


def plan(
    wf: Workflow,
    findings: list[Finding],
    timeouts: dict[str, int] | None = None,
    default_timeout: int | None = None,
) -> FileFix:
    """Build the fixed text for one workflow from its fixable findings."""
    result = FileFix(workflow=wf, fixed_text=wf.text)
    minutes = {}
    inserts: list[_Insert] = []
    for finding in findings:
        if finding.path != wf.display_path or finding.rule not in FIXABLE:
            continue
        if not finding.fixable:
            result.skipped.append((finding, "needs a manual change"))
            continue
        if finding.rule == "CD101":
            outcome = _concurrency_insert(wf)
        elif finding.rule == "CD102":
            value = (timeouts or {}).get(finding.job, default_timeout)
            if value is None:
                result.skipped.append((finding, NO_TIMEOUT_DATA))
                continue
            minutes[finding.job] = value
            outcome = _timeout_insert(wf, finding.job, value)
        else:
            outcome = _cache_insert(wf, finding.job, finding.data["step"], finding.data["cache"])
        if isinstance(outcome, str):
            result.skipped.append((finding, outcome))
            continue
        inserts.append(outcome)
        result.applied.append(finding)

    if not inserts:
        return result

    lines = wf.text.splitlines(keepends=True)
    newline = "\r\n" if lines and lines[0].endswith("\r\n") else "\n"
    # Only touch a missing final newline when inserting after the last line: adding
    # one would change the value of a trailing `run: |` block.
    if (
        lines
        and not lines[-1].endswith(("\n", "\r"))
        and any(i.before >= len(lines) for i in inserts)
    ):
        lines[-1] += newline
    for insert in sorted(inserts, key=lambda i: (i.before, i.order), reverse=True):
        lines[insert.before : insert.before] = [line + newline for line in insert.lines]
    fixed = "".join(lines)

    try:
        reparsed = parse_workflow(fixed, wf.path, wf.repo_root)
    except WorkflowError:
        return _rollback(result, "the fixed file did not parse")
    actual = _plain(reparsed.data)
    if "concurrency" in actual and "concurrency" not in wf.data:
        actual["concurrency"] = "<added>"
    if actual != _expected(wf.data, result.applied, minutes):
        return _rollback(result, "the fix would change more than intended")
    result.fixed_text = fixed
    return result


def _rollback(result: FileFix, reason: str) -> FileFix:
    result.skipped.extend((finding, reason) for finding in result.applied)
    result.applied = []
    result.fixed_text = result.workflow.text
    return result


def suggest_timeout(durations_minutes: list[float]) -> int | None:
    """Twice the 95th percentile, rounded up to 5 minutes, never under 10."""
    if len(durations_minutes) < 3:
        return None
    ordered = sorted(durations_minutes)
    p95 = ordered[min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))]
    value = max(10, -(-p95 * 2 // 5) * 5)
    return int(min(value, 360))
