"""Load GitHub Actions workflow files and give rules a small, typed view of them.

Parsing uses ruamel.yaml in round-trip mode so every node keeps its line and
column; that is what lets findings point at exact lines and lets fixes insert
text without re-dumping (and reformatting) the whole file.
"""

from __future__ import annotations

import io
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.error import YAMLError

WORKFLOW_DIR = Path(".github") / "workflows"

PR_EVENTS = frozenset({"pull_request", "pull_request_target"})


class WorkflowError(Exception):
    """A workflow file could not be read or parsed."""


def _yaml() -> YAML:
    yaml = YAML(typ="rt")
    yaml.preserve_quotes = True
    return yaml


@dataclass
class Step:
    index: int
    node: CommentedMap

    @property
    def uses(self) -> str | None:
        value = self.node.get("uses")
        return str(value) if value is not None else None

    @property
    def action(self) -> str | None:
        """`actions/setup-node@v4` -> `actions/setup-node`."""
        if not self.uses:
            return None
        return self.uses.split("@", 1)[0].lower()

    @property
    def version(self) -> int | None:
        """Major version of the action ref, when it is a plain `vN` tag."""
        if not self.uses or "@" not in self.uses:
            return None
        match = re.match(r"v?(\d+)", self.uses.split("@", 1)[1])
        return int(match.group(1)) if match else None

    @property
    def with_(self) -> dict[str, Any]:
        value = self.node.get("with")
        return dict(value) if isinstance(value, dict) else {}

    @property
    def run(self) -> str:
        value = self.node.get("run")
        return str(value) if value is not None else ""

    @property
    def line(self) -> int:
        """1-based line of the step."""
        return self.node.lc.line + 1


@dataclass
class Job:
    id: str
    node: CommentedMap
    workflow: Workflow

    @property
    def name(self) -> str:
        value = self.node.get("name")
        return str(value) if value is not None else self.id

    @property
    def line(self) -> int:
        return self.workflow.data["jobs"].lc.key(self.id)[0] + 1

    @property
    def is_reusable_call(self) -> bool:
        """`jobs.<id>.uses` calls another workflow; it takes no steps or timeout."""
        return "uses" in self.node

    @property
    def steps(self) -> list[Step]:
        raw = self.node.get("steps")
        if not isinstance(raw, list):
            return []
        return [Step(i, s) for i, s in enumerate(raw) if isinstance(s, CommentedMap)]

    @property
    def runner_labels(self) -> list[str]:
        """Every runner label this job can land on, matrix values included."""
        runs_on = self.node.get("runs-on")
        labels: list[str] = []
        for value in _flatten(runs_on):
            text = str(value)
            if "matrix." in text:
                labels.extend(self._matrix_values(text))
            else:
                labels.append(text)
        return labels

    def _matrix_values(self, expression: str) -> list[str]:
        match = re.search(r"matrix\.([A-Za-z0-9_-]+)", expression)
        strategy = self.node.get("strategy")
        if not match or not isinstance(strategy, dict):
            return [expression]
        matrix = strategy.get("matrix")
        if not isinstance(matrix, dict):
            return [expression]
        key = match.group(1)
        values = [str(v) for v in _flatten(matrix.get(key))]
        for extra in _flatten(matrix.get("include")):
            if isinstance(extra, dict) and key in extra:
                values.append(str(extra[key]))
        return values or [expression]


@dataclass
class Workflow:
    path: Path
    text: str
    data: CommentedMap
    repo_root: Path | None = None
    _jobs: list[Job] | None = field(default=None, repr=False)

    @property
    def display_path(self) -> str:
        if self.repo_root is not None:
            try:
                return self.path.resolve().relative_to(self.repo_root.resolve()).as_posix()
            except ValueError:
                pass
        return self.path.as_posix()

    @property
    def name(self) -> str:
        value = self.data.get("name")
        return str(value) if value is not None else self.path.name

    @property
    def triggers(self) -> dict[str, Any]:
        """The `on:` block normalised to a dict of event -> config (or None)."""
        raw = self.data.get("on")
        if raw is None:
            # YAML 1.1 loaders turn a bare `on` into True; be forgiving.
            raw = self.data.get(True)
        if isinstance(raw, str):
            return {raw: None}
        if isinstance(raw, list):
            return {str(event): None for event in raw}
        if isinstance(raw, dict):
            return {str(event): config for event, config in raw.items()}
        return {}

    @property
    def jobs(self) -> list[Job]:
        if self._jobs is None:
            raw = self.data.get("jobs")
            self._jobs = (
                [Job(str(k), v, self) for k, v in raw.items() if isinstance(v, CommentedMap)]
                if isinstance(raw, dict)
                else []
            )
        return self._jobs

    def key_line(self, key: str) -> int:
        """1-based line of a top-level key, or 1 if missing."""
        try:
            return self.data.lc.key(key)[0] + 1
        except (KeyError, TypeError):
            return 1

    def has_file(self, *names: str) -> str | None:
        """Return the first of `names` that exists at the repository root."""
        if self.repo_root is None:
            return None
        for name in names:
            if (self.repo_root / name).exists():
                return name
        return None

    def glob(self, pattern: str) -> bool:
        if self.repo_root is None:
            return False
        return any(self.repo_root.glob(pattern))


def _flatten(value: Any) -> Iterator[Any]:
    if value is None:
        return
    if isinstance(value, (list, CommentedSeq)):
        for item in value:
            yield from _flatten(item)
    elif isinstance(value, dict):
        # `runs-on: {group: ..., labels: [...]}`
        if "labels" in value:
            yield from _flatten(value["labels"])
        elif "group" in value:
            yield value["group"]
        else:
            yield value
    else:
        yield value


def parse_workflow(text: str, path: Path, repo_root: Path | None = None) -> Workflow:
    try:
        data = _yaml().load(io.StringIO(text))
    except YAMLError as exc:
        raise WorkflowError(f"{path}: invalid YAML: {exc}") from exc
    if not isinstance(data, CommentedMap):
        raise WorkflowError(f"{path}: not a workflow (top level is not a mapping)")
    return Workflow(path=path, text=text, data=data, repo_root=repo_root)


def find_repo_root(start: Path) -> Path | None:
    """Walk up from `start` to the directory that holds `.github` or `.git`."""
    current = start.resolve()
    if current.is_file():
        current = current.parent
    for candidate in (current, *current.parents):
        if (candidate / ".git").exists() or (candidate / WORKFLOW_DIR).is_dir():
            return candidate
    return None


def discover(target: Path) -> list[Path]:
    """Workflow files under `target`: a repo root, a workflows dir, or a single file."""
    if target.is_file():
        return [target]
    if not target.exists():
        raise WorkflowError(f"{target}: no such file or directory")
    candidates = [target / WORKFLOW_DIR, target]
    for directory in candidates:
        if directory.is_dir():
            files = sorted(
                p for p in directory.iterdir() if p.suffix in {".yml", ".yaml"} and p.is_file()
            )
            if files:
                return files
    return []


def load(target: Path) -> tuple[list[Workflow], list[WorkflowError]]:
    """Parse every workflow under `target`; parse errors are returned, not raised."""
    root = find_repo_root(target)
    workflows: list[Workflow] = []
    errors: list[WorkflowError] = []
    for path in discover(target):
        try:
            with path.open(encoding="utf-8", newline="") as handle:
                text = handle.read()
            workflows.append(parse_workflow(text, path, root))
        except (OSError, UnicodeDecodeError) as exc:
            errors.append(WorkflowError(f"{path}: {exc}"))
        except WorkflowError as exc:
            errors.append(exc)
    return workflows, errors
