from cidiet.rules import RULES, Severity, check
from cidiet.workflows import load

PR_CI = """
on:
  pull_request:
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        with:
          node-version: 22
      - run: npm ci && npm test
"""


def findings(make_repo, workflows, files=None, select=None):
    root = make_repo(workflows, files)
    loaded, errors = load(root)
    assert errors == []
    return check(loaded, select)


def ids(items):
    return [f.rule for f in items]


def test_every_rule_has_a_title_and_reason():
    assert len(RULES) >= 6
    for item in RULES.values():
        assert item.title and len(item.why) > 40


def test_naive_pull_request_workflow(make_repo):
    result = findings(make_repo, {"ci.yml": PR_CI}, {"package-lock.json": "{}"})
    assert ids(result) == ["CD101", "CD102", "CD103"]
    cache = result[2]
    assert cache.fix_hint == "cache: npm"
    assert cache.fixable
    assert cache.line == 8


def test_concurrency_present_is_fine(make_repo):
    body = PR_CI.replace("jobs:", "concurrency: ci-${{ github.ref }}\njobs:")
    assert "CD101" not in ids(findings(make_repo, {"ci.yml": body}))


def test_concurrency_skipped_for_reusable_and_scheduled(make_repo):
    reusable = "on:\n  workflow_call:\n  pull_request:\njobs: {}\n"
    nightly = "on:\n  schedule:\n    - cron: '0 3 * * *'\njobs: {}\n"
    result = findings(make_repo, {"r.yml": reusable, "n.yml": nightly}, select={"CD101"})
    assert result == []


def test_timeout_not_required_for_reusable_call(make_repo):
    body = "on: push\njobs:\n  call:\n    uses: ./.github/workflows/x.yml\n"
    assert findings(make_repo, {"ci.yml": body}, select={"CD102"}) == []


def test_cache_kinds(make_repo):
    py = (
        PR_CI.replace("actions/setup-node@v4", "actions/setup-python@v5")
        .replace("node-version: 22", "python-version: '3.13'")
        .replace("npm ci && npm test", "python -m pip install -r requirements.txt")
    )
    java = PR_CI.replace("actions/setup-node@v4", "actions/setup-java@v4").replace(
        "npm ci && npm test", "./mvnw -B verify"
    )
    result = findings(
        make_repo,
        {"py.yml": py, "java.yml": java},
        {"requirements.txt": "httpx\n", "pom.xml": "<project/>"},
        select={"CD103"},
    )
    assert sorted(f.fix_hint for f in result) == ["cache: maven", "cache: pip"]


def test_no_lockfile_no_cache_finding(make_repo):
    assert findings(make_repo, {"ci.yml": PR_CI}, select={"CD103"}) == []


def test_no_install_step_no_cache_finding(make_repo):
    body = PR_CI.replace("npm ci && npm test", "node --version")
    result = findings(make_repo, {"ci.yml": body}, {"package-lock.json": ""}, select={"CD103"})
    assert result == []


def test_concurrency_only_where_pr_commits_rerun_the_workflow(make_repo):
    push_only = "on:\n  push:\n    branches: [main]\njobs: {}\n"
    labels = "on:\n  pull_request_target:\n    types: [labeled, closed]\njobs: {}\n"
    sync = "on:\n  pull_request:\n    types: [opened, synchronize]\njobs: {}\n"
    result = findings(
        make_repo, {"p.yml": push_only, "l.yml": labels, "s.yml": sync}, select={"CD101"}
    )
    assert [f.path for f in result] == [".github/workflows/s.yml"]


def test_concurrency_fix_never_cancels_outside_pull_requests():
    from cidiet.rules import CONCURRENCY_SNIPPET

    assert "github.event.pull_request.number || github.run_id" in CONCURRENCY_SNIPPET


def test_pnpm_without_action_setup_is_not_auto_fixable(make_repo):
    body = PR_CI.replace("npm ci && npm test", "pnpm install --frozen-lockfile")
    (finding,) = findings(make_repo, {"ci.yml": body}, {"pnpm-lock.yaml": ""}, select={"CD103"})
    assert finding.fix_hint == "cache: pnpm"
    assert not finding.fixable


def test_existing_cache_step_counts(make_repo):
    body = PR_CI.replace(
        "      - run: npm ci", "      - uses: actions/cache@v4\n      - run: npm ci"
    )
    result = findings(make_repo, {"ci.yml": body}, {"package-lock.json": ""}, select={"CD103"})
    assert result == []


def test_setup_node_v5_with_package_manager_caches_itself(make_repo):
    body = PR_CI.replace("setup-node@v4", "setup-node@v5")
    files = {"package-lock.json": "", "package.json": '{"packageManager": "npm@11.0.0"}'}
    assert findings(make_repo, {"ci.yml": body}, files, select={"CD103"}) == []


def test_push_and_pull_request(make_repo):
    both = "on: [push, pull_request]\njobs: {}\n"
    star = "on:\n  push:\n    branches: ['**']\n  pull_request:\njobs: {}\n"
    main_only = "on:\n  push:\n    branches: [main]\n  pull_request:\njobs: {}\n"
    result = findings(
        make_repo, {"a.yml": both, "b.yml": star, "c.yml": main_only}, select={"CD104"}
    )
    assert [f.path for f in result] == [".github/workflows/a.yml", ".github/workflows/b.yml"]


def test_full_history_only_flagged_when_unused(make_repo):
    unused = PR_CI.replace(
        "      - uses: actions/checkout@v4",
        "      - uses: actions/checkout@v4\n        with:\n          fetch-depth: 0",
    )
    used = unused.replace("npm ci && npm test", "git describe --tags")
    result = findings(make_repo, {"a.yml": unused, "b.yml": used}, select={"CD105"})
    assert [f.path for f in result] == [".github/workflows/a.yml"]
    assert result[0].severity is Severity.INFO


def test_expensive_runners_from_matrix(make_repo):
    body = """
    on: pull_request
    jobs:
      test:
        runs-on: ${{ matrix.os }}
        strategy:
          matrix:
            os: [ubuntu-latest, macos-14, windows-latest]
        steps: []
    """
    result = findings(make_repo, {"ci.yml": body}, select={"CD106"})
    assert ["macos" in f.message for f in result] == [True, False]
