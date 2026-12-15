from cidiet.fixes import plan, suggest_timeout
from cidiet.rules import check
from cidiet.workflows import load, parse_workflow

NAIVE = """
name: CI   # keep this comment
on:
  pull_request:
  push:
    branches: [main]

jobs:
  # unit tests
  test:
    runs-on: ubuntu-latest
    steps:
    - uses: actions/checkout@v4
    - uses: actions/setup-node@v4
      with:
        node-version: 22   # LTS
    - run: npm ci
  lint:
    runs-on:
      - ubuntu-latest
    steps:
      - uses: actions/setup-python@v5
      - run: pip install ruff && ruff check .
"""


def fixed(make_repo, body, files=None, **kwargs):
    root = make_repo({"ci.yml": body}, files)
    (wf,), _ = load(root)
    return plan(wf, check([wf]), **kwargs)


def test_fixes_are_minimal_insertions(make_repo):
    result = fixed(
        make_repo,
        NAIVE,
        {"package-lock.json": "{}", "requirements.txt": "ruff\n"},
        default_timeout=30,
    )
    assert sorted(f.rule for f in result.applied) == ["CD101", "CD102", "CD102", "CD103", "CD103"]
    removed = [
        line
        for line in result.diff().splitlines()
        if line.startswith("-") and not line.startswith("---")
    ]
    assert removed == []
    text = result.fixed_text
    assert "name: CI   # keep this comment" in text
    assert "node-version: 22   # LTS" in text
    assert "  test:\n    runs-on: ubuntu-latest\n    timeout-minutes: 30\n" in text
    assert "    timeout-minutes: 30\n    runs-on:\n      - ubuntu-latest" in text
    assert "      with:\n        cache: npm\n        node-version: 22" in text
    assert "      - uses: actions/setup-python@v5\n        with:\n          cache: pip\n" in text
    assert text.index("concurrency:") < text.index("jobs:")
    # the result parses and has no fixable findings left
    again = parse_workflow(text, result.workflow.path, result.workflow.repo_root)
    assert [f for f in check([again]) if f.rule in {"CD101", "CD102", "CD103"}] == []


def test_timeouts_from_history(make_repo):
    result = fixed(make_repo, NAIVE, timeouts={"test": 15}, default_timeout=45)
    assert "    timeout-minutes: 15\n" in result.fixed_text
    assert "    timeout-minutes: 45\n" in result.fixed_text


def test_flow_style_jobs_are_skipped_not_mangled(make_repo):
    body = "on: pull_request\njobs:\n  test: {runs-on: ubuntu-latest, steps: [{run: echo hi}]}\n"
    result = fixed(make_repo, body, default_timeout=30)
    assert [f.rule for f in result.applied] == ["CD101"]
    assert [f.rule for f, _ in result.skipped] == ["CD102"]


def test_unfixable_findings_are_reported_as_skipped(make_repo):
    body = NAIVE.replace("- run: npm ci", "- run: pnpm install")
    result = fixed(make_repo, body, {"pnpm-lock.yaml": ""}, default_timeout=30)
    reasons = {f.rule: why for f, why in result.skipped}
    assert reasons == {"CD103": "needs a manual change"}


def test_timeouts_are_never_guessed(make_repo):
    result = fixed(make_repo, NAIVE, timeouts={"test": 15})
    assert "    timeout-minutes: 15\n" in result.fixed_text
    assert result.fixed_text.count("timeout-minutes") == 1
    (skipped, reason), *_ = result.skipped
    assert skipped.job == "lint" and "--repo" in reason


def test_crlf_and_missing_final_newline(make_repo):
    body = "on: pull_request\r\njobs:\r\n  a:\r\n    runs-on: ubuntu-latest\r\n    steps: []"
    root = make_repo({})
    path = root / ".github" / "workflows" / "ci.yml"
    path.write_bytes(body.encode())
    (wf,), _ = load(root)
    result = plan(wf, check([wf]), default_timeout=30)
    assert result.changed
    assert "\r\n    timeout-minutes: 30\r\n" in result.fixed_text
    assert "\n" not in result.fixed_text.replace("\r\n", "")


def test_nothing_to_fix(make_repo):
    body = NAIVE.replace("jobs:", "concurrency: x\njobs:").replace(
        "runs-on: ubuntu-latest", "runs-on: ubuntu-latest\n    timeout-minutes: 9"
    )
    result = fixed(
        make_repo,
        body.replace(
            "    runs-on:\n      - ubuntu-latest", "    runs-on: [x]\n    timeout-minutes: 5"
        ),
    )
    assert not result.changed


def test_suggest_timeout():
    assert suggest_timeout([1.0, 2.0]) is None
    assert suggest_timeout([1.0, 2.0, 3.0]) == 10
    assert suggest_timeout([10.0] * 18 + [22.0, 22.0]) == 45
    assert suggest_timeout([300.0] * 5) == 360


def test_missing_final_newline_in_run_block_is_kept(make_repo):
    body = (
        "on: pull_request\njobs:\n  a:\n    runs-on: x\n"
        "    steps:\n      - run: |\n          echo hi"
    )
    root = make_repo({})
    path = root / ".github" / "workflows" / "ci.yml"
    path.write_text(body, encoding="utf-8", newline="")
    (wf,), _ = load(root)
    result = plan(wf, check([wf]), default_timeout=30)
    assert result.skipped == []
    assert result.fixed_text.endswith("echo hi")
