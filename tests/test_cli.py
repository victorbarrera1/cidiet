import json

import pytest
from factory import Builder

from cidiet.cli import main

NAIVE = """
name: CI
on: [push, pull_request]
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        with:
          node-version: 22
      - run: npm ci
"""

CLEAN = """
name: CI
on:
  pull_request:
concurrency:
  group: ci-${{ github.ref }}
  cancel-in-progress: true
jobs:
  test:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - run: echo ok
"""


def test_check_exit_codes(make_repo, capsys):
    repo = make_repo({"ci.yml": NAIVE}, {"package-lock.json": "{}"})
    assert main(["check", str(repo)]) == 1
    out = capsys.readouterr().out
    assert "CD101" in out and "cidiet fix --write" in out
    assert main(["check", str(repo), "--fail-on", "never"]) == 0


def test_check_clean_repo(make_repo, capsys):
    repo = make_repo({"ci.yml": CLEAN})
    assert main(["check", str(repo)]) == 0
    assert "nothing to trim" in capsys.readouterr().out


def test_check_json_and_select(make_repo, capsys):
    repo = make_repo({"ci.yml": NAIVE}, {"package-lock.json": "{}"})
    main(["check", str(repo), "--format", "json", "--select", "cd102"])
    data = json.loads(capsys.readouterr().out)
    assert [f["rule"] for f in data] == ["CD102"]


def test_check_github_annotations(make_repo, capsys):
    repo = make_repo({"ci.yml": NAIVE}, {"package-lock.json": "{}"})
    main(["check", str(repo), "--format", "github"])
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("::warning file=.github/workflows/ci.yml,line=")
    assert all("%2C" not in line.split("::")[2] for line in lines)


def test_unknown_rule_is_an_error(make_repo):
    repo = make_repo({"ci.yml": CLEAN})
    with pytest.raises(SystemExit, match="CD999"):
        main(["check", str(repo), "--select", "CD999"])


def test_fix_dry_run_then_write(make_repo, capsys):
    repo = make_repo({"ci.yml": NAIVE}, {"package-lock.json": "{}"})
    path = repo / ".github" / "workflows" / "ci.yml"
    before = path.read_text()

    assert main(["fix", str(repo)]) == 0
    assert "+concurrency:" in capsys.readouterr().out
    assert path.read_text() == before
    assert main(["fix", str(repo), "--check"]) == 1

    assert main(["fix", str(repo), "--write", "--timeout", "30"]) == 0
    after = path.read_text()
    assert "timeout-minutes: 30" in after and "cache: npm" in after
    capsys.readouterr()
    assert main(["fix", str(repo), "--check"]) == 0
    assert "Nothing to fix" in capsys.readouterr().out


def test_fix_uses_measured_timeouts(make_repo, tmp_path):
    repo = make_repo({"ci.yml": NAIVE}, {"package-lock.json": "{}"})
    b = Builder()
    for i in range(5):
        b.run(
            sha=f"s{i}", branch="main", event="push", start=i * 100, jobs=[("test", 6, "success")]
        )
    saved = tmp_path / "history.json"
    b.history.save(saved)

    assert main(["fix", str(repo), "--write", "--load", str(saved)]) == 0
    text = (repo / ".github" / "workflows" / "ci.yml").read_text()
    assert "timeout-minutes: 15" in text


def test_waste_from_saved_history(tmp_path, capsys, monkeypatch):
    b = Builder()
    b.run(sha="a", start=0, jobs=[("test", 10, "success")])
    b.run(sha="b", start=2, jobs=[("test", 10, "success")])
    saved = tmp_path / "history.json"
    b.history.save(saved)
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))

    assert main(["waste", "--load", str(saved), "--summary"]) == 0
    out = capsys.readouterr().out
    assert "superseded" in out and "Wasted" in out
    assert summary.read_text().startswith("## cidiet")

    main(["waste", "--load", str(saved), "--format", "json"])
    data = json.loads(capsys.readouterr().out)
    assert data["waste"]["superseded"]["jobs"] == 1


def test_waste_needs_a_repo(capsys):
    assert main(["waste"]) == 2


def test_rules_lists_every_rule(capsys):
    main(["rules"])
    out = capsys.readouterr().out
    assert all(f"CD10{i}" in out for i in range(1, 7))


def test_fix_diff_is_a_valid_patch(make_repo, capsys):
    long_line = "name: CI  # " + "x" * 120
    repo = make_repo({"ci.yml": NAIVE.replace("name: CI", long_line)})
    main(["fix", str(repo)])
    out = capsys.readouterr().out
    assert long_line in out
    assert out.startswith("--- a/.github/workflows/ci.yml")
