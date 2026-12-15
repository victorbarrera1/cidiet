from pathlib import Path

import pytest

from cidiet.workflows import WorkflowError, find_repo_root, load, parse_workflow

CI = """
name: CI
on:
  push:
    branches: [main]
  pull_request:
jobs:
  test:
    name: Tests
    runs-on: ${{ matrix.os }}
    strategy:
      matrix:
        os: [ubuntu-latest, macos-latest]
        include:
          - os: windows-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        with:
          node-version: 20
      - run: npm ci
  call:
    uses: ./.github/workflows/reusable.yml
"""


def test_load_reads_every_workflow(make_repo):
    root = make_repo({"ci.yml": CI, "other.yaml": "on: push\njobs: {}\n"})
    workflows, errors = load(root)
    assert errors == []
    assert [w.display_path for w in workflows] == [
        ".github/workflows/ci.yml",
        ".github/workflows/other.yaml",
    ]


def test_triggers_are_normalised(make_repo):
    root = make_repo({"a.yml": "on: push\n", "b.yml": "on: [push, pull_request]\n"})
    workflows, _ = load(root)
    assert workflows[0].triggers == {"push": None}
    assert set(workflows[1].triggers) == {"push", "pull_request"}


def test_jobs_steps_and_matrix_runners(make_repo):
    root = make_repo({"ci.yml": CI})
    (wf,), _ = load(root)
    test, call = wf.jobs
    assert test.name == "Tests"
    assert test.line == 7
    assert sorted(test.runner_labels) == ["macos-latest", "ubuntu-latest", "windows-latest"]
    setup = test.steps[1]
    assert setup.action == "actions/setup-node"
    assert setup.version == 4
    assert setup.with_ == {"node-version": 20}
    assert call.is_reusable_call
    assert not test.is_reusable_call


def test_invalid_yaml_is_reported_not_raised(make_repo):
    root = make_repo({"bad.yml": "on: [push\n"})
    workflows, errors = load(root)
    assert workflows == []
    assert len(errors) == 1


def test_parse_rejects_non_mapping():
    with pytest.raises(WorkflowError):
        parse_workflow("- just a list\n", Path("x.yml"))


def test_find_repo_root_from_workflow_file(make_repo):
    root = make_repo({"ci.yml": CI})
    assert find_repo_root(root / ".github" / "workflows" / "ci.yml") == root.resolve()
