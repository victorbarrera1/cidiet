"""cidiet command line: check, fix and waste."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

from rich.console import Console

from cidiet import __version__, render
from cidiet.fixes import FIXABLE, plan
from cidiet.github import GitHubError, History, fetch_history, find_token
from cidiet.history import analyze
from cidiet.rules import RULES, Severity, check
from cidiet.workflows import load

EXIT_OK, EXIT_FINDINGS, EXIT_ERROR = 0, 1, 2


def _console(stream=None) -> Console:
    return Console(file=stream or sys.stdout, highlight=False, soft_wrap=False)


def _select(value: str | None) -> set[str] | None:
    if not value:
        return None
    ids = {part.strip().upper() for part in value.split(",") if part.strip()}
    unknown = ids - set(RULES)
    if unknown:
        raise SystemExit(f"cidiet: unknown rule(s): {', '.join(sorted(unknown))}")
    return ids


def _load(path: Path, err: Console):
    workflows, errors = load(path)
    for error in errors:
        err.print(f"[red]error[/] {error}")
    if not workflows and not errors:
        err.print(f"[yellow]No GitHub Actions workflows found under {path}[/]")
    return workflows, errors


# --------------------------------------------------------------------------- commands


def cmd_check(args: argparse.Namespace) -> int:
    out, err = _console(), _console(sys.stderr)
    workflows, errors = _load(args.path, err)
    findings = check(workflows, select=_select(args.select))
    if args.format == "json":
        print(render.check_json(findings))
    elif args.format == "github":
        text = render.check_github(findings)
        if text:
            print(text)
    else:
        render.check_text(out, findings, len(workflows))
    if errors:
        return EXIT_ERROR
    levels = {"warning": {Severity.WARNING}, "info": {Severity.WARNING, Severity.INFO}}
    failing = levels.get(args.fail_on, set())
    return EXIT_FINDINGS if any(f.severity in failing for f in findings) else EXIT_OK


def _history(args: argparse.Namespace, err: Console) -> History:
    if args.load:
        return History.load(args.load)
    token = find_token()
    with err.status(f"Reading the last {args.days} days of runs for {args.repo}…"):
        history = asyncio.run(
            fetch_history(args.repo, days=args.days, max_runs=args.max_runs, token=token)
        )
    if args.save:
        history.save(args.save)
        err.print(f"[dim]Saved {len(history.runs)} runs to {args.save}[/]")
    return history


def cmd_fix(args: argparse.Namespace) -> int:
    out, err = _console(), _console(sys.stderr)
    workflows, errors = _load(args.path, err)
    selected = _select(args.select) or set(FIXABLE)
    findings = check(workflows, select=selected & set(FIXABLE))

    measured: dict[str, dict[str, int]] = {}
    if args.repo or args.load:
        try:
            report = analyze(_history(args, err), days=args.days)
        except GitHubError as exc:
            err.print(f"[red]error[/] {exc}")
            return EXIT_ERROR
        measured = report.timeouts

    changed = 0
    for wf in workflows:
        by_name = measured.get(wf.display_path, {})
        timeouts = {job.id: by_name[job.name] for job in wf.jobs if job.name in by_name}
        fix = plan(wf, findings, timeouts=timeouts, default_timeout=args.timeout)
        for finding, reason in fix.skipped:
            err.print(f"[yellow]skip[/] {finding.path}:{finding.line} {finding.rule}: {reason}")
        if not fix.changed:
            continue
        changed += 1
        if args.write:
            with wf.path.open("w", encoding="utf-8", newline="") as handle:
                handle.write(fix.fixed_text)
            rules = ", ".join(sorted({f.rule for f in fix.applied}))
            out.print(f"[green]fixed[/] {wf.display_path} ({len(fix.applied)}: {rules})")
        else:
            out.print(fix.diff(), markup=False, highlight=False, end="")
            if not fix.diff().endswith("\n"):
                out.print()
    if not changed:
        out.print("[green]✓[/] Nothing to fix.")
    elif not args.write:
        err.print(f"\n{changed} file(s) would change. Run again with [bold]--write[/] to apply.")
    if errors:
        return EXIT_ERROR
    return EXIT_FINDINGS if changed and args.check else EXIT_OK


def cmd_waste(args: argparse.Namespace) -> int:
    out, err = _console(), _console(sys.stderr)
    if not args.repo and not args.load:
        err.print("[red]error[/] give OWNER/REPO or --load FILE")
        return EXIT_ERROR
    try:
        history = _history(args, err)
    except GitHubError as exc:
        err.print(f"[red]error[/] {exc}")
        return EXIT_ERROR
    report = analyze(history, days=args.days, top=args.top)
    if args.format == "json":
        print(render.waste_json(report))
        return EXIT_OK
    markdown = render.waste_markdown(report)
    if args.format == "markdown":
        print(markdown, end="")
    else:
        render.waste_text(out, report)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if args.summary and summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(markdown)
    return EXIT_OK


def cmd_rules(args: argparse.Namespace) -> int:
    out = _console()
    for rule in RULES.values():
        fix = " [green](auto-fix)[/]" if rule.id in FIXABLE else ""
        out.print(f"[bold]{rule.id}[/] {rule.title}{fix}\n    [dim]{rule.why}[/]")
    return EXIT_OK


# --------------------------------------------------------------------------- parser


def _history_args(parser: argparse.ArgumentParser, *, repo_required: bool) -> None:
    if repo_required:
        parser.add_argument("repo", nargs="?", help="OWNER/REPO on GitHub")
    else:
        parser.add_argument("--repo", help="OWNER/REPO: size timeouts from real run times")
    parser.add_argument("--days", type=int, default=30, help="history window (default 30)")
    parser.add_argument("--max-runs", type=int, default=500, help="runs to read (default 500)")
    parser.add_argument("--save", type=Path, help="save the fetched history to a JSON file")
    parser.add_argument("--load", type=Path, help="analyze a saved history instead of the API")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cidiet",
        description="Find and fix the wasted minutes in your GitHub Actions.",
    )
    parser.add_argument("--version", action="version", version=f"cidiet {__version__}")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    p = sub.add_parser("check", help="lint workflow files for wasted minutes")
    p.add_argument("path", nargs="?", type=Path, default=Path("."))
    p.add_argument("--select", help="comma-separated rule ids, e.g. CD101,CD103")
    p.add_argument("--format", choices=["text", "json", "github"], default="text")
    p.add_argument("--fail-on", choices=["warning", "info", "never"], default="warning")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("fix", help="add concurrency, timeouts and caching (shows a diff)")
    p.add_argument("path", nargs="?", type=Path, default=Path("."))
    p.add_argument("--write", action="store_true", help="edit the files in place")
    p.add_argument("--check", action="store_true", help="exit 1 if anything would change")
    p.add_argument("--select", help="only these fixable rules (CD101, CD102, CD103)")
    p.add_argument(
        "--timeout",
        type=int,
        help="timeout-minutes for jobs with no run history (default: leave them alone)",
    )
    _history_args(p, repo_required=False)
    p.set_defaults(func=cmd_fix)

    p = sub.add_parser("waste", help="measure minutes and dollars wasted in real runs")
    _history_args(p, repo_required=True)
    p.add_argument("--format", choices=["text", "markdown", "json"], default="text")
    p.add_argument("--top", type=int, default=10, help="rows in the slowest-steps table")
    p.add_argument(
        "--summary", action="store_true", help="also append Markdown to $GITHUB_STEP_SUMMARY"
    )
    p.set_defaults(func=cmd_waste)

    p = sub.add_parser("rules", help="list the rules")
    p.set_defaults(func=cmd_rules)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
