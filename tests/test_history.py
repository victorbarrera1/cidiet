import pytest
from factory import Builder

from cidiet.history import PRICES, analyze, base_job_name, runner_sku


@pytest.mark.parametrize(
    ("labels", "sku"),
    [
        (["ubuntu-latest"], "linux"),
        (["ubuntu-24.04-arm"], "linux_arm"),
        (["windows-2025"], "windows"),
        (["macos-15"], "macos"),
        (["macos-15-xlarge"], "macos_xl"),
        (["macos-15-large"], "macos_l"),
        (["self-hosted", "linux"], "self-hosted"),
        (["my-big-runner"], "custom"),
        ([], "custom"),
    ],
)
def test_runner_sku(labels, sku):
    assert runner_sku(labels) == sku


def test_base_job_name():
    assert base_job_name("test (ubuntu-latest, 3.12)") == "test"
    assert base_job_name("lint") == "lint"


def test_billing_rounds_each_job_up_to_the_minute():
    b = Builder()
    b.run(sha="a", jobs=[("test", 1.2, "success"), ("lint", 0.3, "success")])
    b.run(sha="b", start=30, labels=("macos-15",), jobs=[("test", 2, "success")])
    report = analyze(b.history)
    assert report.billable == 2 + 1 + 2
    assert report.cost == pytest.approx(3 * PRICES["linux"] + 2 * PRICES["macos"])
    assert report.waste_minutes == 0


def test_duplicate_push_and_pull_request_for_same_commit():
    b = Builder()
    b.run(sha="abc", event="push", start=0)
    b.run(sha="abc", event="pull_request", start=0.2)
    report = analyze(b.history)
    assert report.waste["duplicate"].jobs == 1
    assert report.waste["duplicate"].minutes == pytest.approx(5)


def test_superseded_counts_only_time_after_the_newer_push():
    b = Builder()
    b.run(sha="one", start=0, jobs=[("test", 10, "success")])
    b.run(sha="two", start=4, jobs=[("test", 10, "success")])
    report = analyze(b.history)
    # older job ran 0.5 -> 10.5; newer run started at 4 -> 6.5 minutes wasted
    assert report.waste["superseded"].minutes == pytest.approx(6.5)


def test_superseded_ignores_default_branch_and_cancelled_runs():
    b = Builder()
    b.run(sha="one", branch="main", event="push", start=0, jobs=[("test", 10, "success")])
    b.run(sha="two", branch="main", event="push", start=4, jobs=[("test", 10, "success")])
    b.run(sha="x", start=0, jobs=[("test", 10, "cancelled")], conclusion="cancelled")
    b.run(sha="y", start=4, jobs=[("test", 10, "success")])
    assert analyze(b.history).waste["superseded"].minutes == 0


def test_rerun_attempts_are_waste_and_flaky():
    b = Builder()
    b.run(
        sha="f",
        attempt=2,
        jobs=[("e2e", 6, "success")],
        earlier_attempts=[[("e2e", 4, "failure")]],
    )
    report = analyze(b.history)
    assert report.waste["re-run"].minutes == pytest.approx(4)
    assert [(f.job, f.count) for f in report.flaky] == [("e2e", 1)]


def test_each_job_is_counted_once():
    b = Builder()
    b.run(sha="s", event="push", start=0, jobs=[("test", 10, "success")])
    b.run(sha="s", event="pull_request", start=1, jobs=[("test", 10, "success")])
    b.run(sha="t", event="pull_request", start=3, jobs=[("test", 10, "success")])
    report = analyze(b.history)
    assert report.waste["duplicate"].jobs == 1
    assert report.waste["superseded"].jobs == 0  # the PR run was already counted


def test_timeouts_steps_and_workflows():
    b = Builder()
    for i, minutes in enumerate([4, 5, 6, 5]):
        b.run(
            sha=f"m{i}",
            branch="main",
            event="push",
            start=i * 60,
            jobs=[("build", minutes, "success")],
        )
    b.run(sha="z", branch="main", event="push", start=500, jobs=[("build", 360, "timed_out")])
    report = analyze(b.history)
    assert report.timeouts == {".github/workflows/ci.yml": {"build": 15}}
    assert report.timed_out.jobs == 1
    assert report.steps[0].step == "Install dependencies"
    assert report.steps[0].install_like
    (wf,) = report.workflows
    assert wf.runs == 5 and wf.median_run_minutes == pytest.approx(5)


def test_save_and_load_roundtrip(tmp_path):
    b = Builder()
    b.run(sha="a")
    path = tmp_path / "h.json"
    b.history.save(path)
    from cidiet.github import History

    assert History.load(path) == b.history


def test_report_to_dict_is_json_ready():
    import json

    b = Builder()
    b.run(sha="a", event="push")
    b.run(sha="a", event="pull_request", start=1)
    data = analyze(b.history).to_dict()
    json.dumps(data)
    assert data["waste_minutes"] == pytest.approx(5)
    assert data["workflows"][0]["runs"] == 2
