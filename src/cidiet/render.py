"""Terminal, Markdown, JSON and GitHub-annotation output."""

from __future__ import annotations

import json
from collections import defaultdict

from rich import box
from rich.console import Console, Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from cidiet.history import Report
from cidiet.rules import RULES, Finding, Severity

WASTE_FIX = {
    "superseded": ("CD101", "cancel stale runs with a concurrency group"),
    "duplicate": ("CD104", "build each commit once: limit `push` to the default branch"),
    "re-run": (None, "fix the flaky jobs listed below"),
}
WASTE_LABEL = {
    "superseded": "kept running after a newer push",
    "duplicate": "same commit built twice",
    "re-run": "attempts thrown away by re-runs",
}
SEVERITY_STYLE = {Severity.WARNING: "yellow", Severity.INFO: "cyan"}


def _money(value: float) -> str:
    return f"${value:,.2f}"


def _minutes(value: float) -> str:
    return f"{value:,.0f}"


# --------------------------------------------------------------------------- check


def check_text(console: Console, findings: list[Finding], files: int) -> None:
    if not findings:
        console.print(f"[green]✓[/] {files} workflow file(s), nothing to trim.")
        return
    by_path: dict[str, list[Finding]] = defaultdict(list)
    for finding in findings:
        by_path[finding.path].append(finding)
    for path, items in by_path.items():
        console.print(Text(path, style="bold underline"))
        grid = Table.grid(padding=(0, 1))
        grid.add_column(justify="right", style="dim", min_width=5)
        grid.add_column(no_wrap=True)
        grid.add_column(ratio=1)
        for f in items:
            color = SEVERITY_STYLE[f.severity]
            head = Text(RULES[f.rule].title, style=f"bold {color}")
            if f.fixable:
                head.append("  fixable", style="green")
            body = Text.assemble(head, "\n", f.message)
            grid.add_row(f"{f.line}", Text(f.rule, style=f"bold {color}"), body)
        console.print(grid)
        console.print()
    warnings = sum(f.severity is Severity.WARNING for f in findings)
    infos = len(findings) - warnings
    fixable = sum(f.fixable for f in findings)
    summary = Text(f"{warnings} warning(s), {infos} info · ")
    summary.append(f"{fixable} fixable", style="bold green")
    if fixable:
        summary.append(" → run ")
        summary.append("cidiet fix --write", style="bold")
    console.print(summary)


def check_json(findings: list[Finding]) -> str:
    return json.dumps([f.to_dict() for f in findings], indent=2)


def _escape(value: str, *, property_: bool = False) -> str:
    value = value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    if property_:
        value = value.replace(":", "%3A").replace(",", "%2C")
    return value


def check_github(findings: list[Finding]) -> str:
    """GitHub workflow commands: each finding becomes an annotation on the PR."""
    lines = []
    for f in findings:
        level = "warning" if f.severity is Severity.WARNING else "notice"
        title = _escape(f"cidiet {f.rule} {RULES[f.rule].title}", property_=True)
        path = _escape(f.path, property_=True)
        lines.append(f"::{level} file={path},line={f.line},title={title}::{_escape(f.message)}")
    return "\n".join(lines)


def diff(console: Console, text: str) -> None:
    """Print a unified diff in color, never wrapped, so it can be saved as a patch."""
    for line in text.splitlines():
        if line.startswith(("+++", "---")):
            style = "bold"
        elif line.startswith("+"):
            style = "green"
        elif line.startswith("-"):
            style = "red"
        elif line.startswith("@@"):
            style = "cyan"
        else:
            style = ""
        console.print(Text(line, style=style), soft_wrap=True)


# --------------------------------------------------------------------------- waste


def _headline(report: Report) -> Group:
    top = Table.grid(padding=(0, 4))
    for _ in range(4):
        top.add_column(justify="left")
    top.add_row(
        Text.assemble((f"{report.runs:,}", "bold"), "\nruns"),
        Text.assemble((_minutes(report.billable), "bold"), "\nbillable min"),
        Text.assemble((_money(report.cost), "bold"), "\nat list price"),
        Text.assemble((f"{report.queue_p50:,.0f}s", "bold"), "\nmedian queue"),
    )
    share = report.waste_share
    style = "bold red" if share >= 0.2 else "bold yellow" if share >= 0.05 else "bold green"
    waste = Text.assemble(
        ("Wasted: ", "bold"),
        (f"{_minutes(report.waste_minutes)} min ({share:.0%})", style),
        " · ",
        (_money(report.waste_cost), style),
        f"  ≈ {_money(report.monthly(report.waste_cost))}/month"
        f", {_minutes(report.monthly(report.waste_minutes))} min/month",
    )
    return Group(top, Text(), waste)


def waste_text(console: Console, report: Report) -> None:
    title = f"[bold]cidiet[/] · {report.repo} · last {report.days} days"
    console.print(Panel(_headline(report), title=title, title_align="left", expand=False))

    table = Table(box=box.SIMPLE_HEAD, title="Where the minutes go", title_justify="left")
    table.add_column("waste")
    table.add_column("min", justify="right")
    table.add_column("$", justify="right")
    table.add_column("jobs", justify="right")
    table.add_column("fix")
    for kind, bucket in sorted(report.waste.items(), key=lambda kv: -kv[1].minutes):
        if not bucket.jobs:
            continue
        rule_id, how = WASTE_FIX[kind]
        fix = f"{how} ({rule_id})" if rule_id else how
        table.add_row(
            f"[bold]{kind}[/]\n[dim]{WASTE_LABEL[kind]}[/]",
            _minutes(bucket.minutes),
            _money(bucket.cost),
            str(bucket.jobs),
            fix,
        )
    if report.timed_out.jobs:
        table.add_row(
            "[bold]timed out[/]\n[dim]jobs that hit their time limit[/]",
            _minutes(report.timed_out.minutes),
            _money(report.timed_out.cost),
            str(report.timed_out.jobs),
            "set a tighter timeout-minutes (CD102)",
        )
    if table.row_count:
        console.print(table)
    else:
        console.print("[green]✓ No duplicate, superseded or re-run minutes found.[/]\n")

    wf = Table(box=box.SIMPLE_HEAD, title="Workflows", title_justify="left")
    wf.add_column("workflow")
    for name in ("runs", "min", "$", "wasted", "median run"):
        wf.add_column(name, justify="right")
    for stat in report.workflows[:8]:
        wasted = stat.waste_minutes / stat.minutes if stat.minutes else 0
        wf.add_row(
            stat.name,
            str(stat.runs),
            _minutes(stat.billable),
            _money(stat.cost),
            f"[{'red' if wasted >= 0.2 else 'default'}]{wasted:.0%}[/]",
            f"{stat.median_run_minutes:.1f} min",
        )
    console.print(wf)

    if report.steps:
        steps = Table(box=box.SIMPLE_HEAD, title="Slowest steps", title_justify="left")
        steps.add_column("step", ratio=1)
        steps.add_column("total min", justify="right")
        steps.add_column("avg", justify="right")
        steps.add_column("", no_wrap=True)
        for stat in report.steps[:6]:
            steps.add_row(
                f"{stat.job} › {stat.step}",
                _minutes(stat.seconds / 60),
                f"{stat.seconds / max(stat.count, 1):.0f}s",
                "[yellow]cache it?[/]" if stat.install_like else "",
            )
        console.print(steps)

    if report.flaky:
        console.print("[bold]Flaky jobs[/] [dim](failed, then passed on the same commit)[/]")
        for item in report.flaky[:5]:
            console.print(f"  {item.count}×  {item.workflow} › {item.job}")
        console.print()

    if not report.private:
        console.print(
            "[dim]Public repository: standard GitHub-hosted runners are free, so $ is the list "
            "price. The minutes are still time your contributors wait.[/]"
        )
    console.print(
        f"Next: [bold]cidiet fix --repo {report.repo} --write[/] adds concurrency, caching and "
        "timeouts sized from your real run times."
    )


def waste_markdown(report: Report) -> str:
    out = [
        f"## cidiet · {report.repo} · last {report.days} days",
        "",
        f"**{report.runs:,} runs · {_minutes(report.billable)} billable minutes · "
        f"{_money(report.cost)} at list price**",
        "",
        f"**Wasted: {_minutes(report.waste_minutes)} min ({report.waste_share:.0%}) · "
        f"{_money(report.waste_cost)}** (≈ {_money(report.monthly(report.waste_cost))} a month)",
        "",
        "| waste | minutes | $ | jobs | fix |",
        "|---|---:|---:|---:|---|",
    ]
    for kind, bucket in sorted(report.waste.items(), key=lambda kv: -kv[1].minutes):
        if bucket.jobs:
            rule_id, how = WASTE_FIX[kind]
            fix = f"{how} (`{rule_id}`)" if rule_id else how
            out.append(
                f"| {kind}: {WASTE_LABEL[kind]} | {_minutes(bucket.minutes)} | "
                f"{_money(bucket.cost)} | {bucket.jobs} | {fix} |"
            )
    if report.timed_out.jobs:
        out.append(
            f"| timed out | {_minutes(report.timed_out.minutes)} | "
            f"{_money(report.timed_out.cost)} | {report.timed_out.jobs} | "
            "tighter `timeout-minutes` |"
        )
    out += ["", "| workflow | runs | minutes | $ | wasted |", "|---|---:|---:|---:|---:|"]
    for stat in report.workflows[:8]:
        wasted = stat.waste_minutes / stat.minutes if stat.minutes else 0
        out.append(
            f"| {stat.name} | {stat.runs} | {_minutes(stat.billable)} | "
            f"{_money(stat.cost)} | {wasted:.0%} |"
        )
    if report.flaky:
        out += ["", "**Flaky jobs:** " + ", ".join(f"{f.job} ({f.count}×)" for f in report.flaky)]
    out += ["", "_Generated by [cidiet](https://github.com/victorbarrera1/cidiet)._"]
    return "\n".join(out) + "\n"


def waste_json(report: Report) -> str:
    return json.dumps(report.to_dict(), indent=2, default=str)
