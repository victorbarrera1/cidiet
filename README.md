# cidiet

**Find and fix the wasted minutes in your GitHub Actions.**
cidiet reads your real run history, tells you how many minutes (and dollars) went to runs nobody needed, and fixes the workflow files that caused them, with a minimal diff you can review.

[![ci](https://github.com/victorbarrera1/cidiet/actions/workflows/ci.yml/badge.svg)](https://github.com/victorbarrera1/cidiet/actions/workflows/ci.yml)
[![license MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![python](https://img.shields.io/badge/python-3.10%2B-blue)

![cidiet measuring waste, finding the causes and fixing them](docs/demo.gif)

```bash
uv tool install git+https://github.com/victorbarrera1/cidiet
cidiet check            # lint .github/workflows (no token, no network)
cidiet waste OWNER/REPO # measure the last 30 days of real runs
cidiet fix --repo OWNER/REPO --write
```

cidiet is not on PyPI yet, so it installs from GitHub. To try it once without installing: `uvx --from git+https://github.com/victorbarrera1/cidiet cidiet check`.
The demo above runs on a [sample month of runs](examples/sample-history.json) so you can try it without a token: `cidiet waste --load examples/sample-history.json`.

## Why?

Most CI bills are not big because the tests are slow. They are big because the same work runs again and again:

- **Duplicate runs.** `on: [push, pull_request]` builds every commit on a PR branch twice.
- **Superseded runs.** You push three quick fixes; all three runs go to the end, but only the last one matters.
- **Re-runs.** A flaky job fails, someone clicks *Re-run*, and the whole run is paid again.
- **No cache.** `setup-node`, `setup-python` and `setup-java` can cache packages with one line; without it every run downloads the internet.
- **No timeout.** A hung job bills GitHub's default of **360 minutes**.

Linters tell you *what might* be wrong. cidiet also tells you *what it cost you last month*, and then fixes it.

## What it does

| command | what you get | needs |
|---|---|---|
| `cidiet check [PATH]` | findings with file and line, in text, JSON or GitHub annotations | nothing |
| `cidiet waste OWNER/REPO` | minutes, dollars and % wasted, by cause, workflow, slow step and flaky job | a token with `actions: read` for private repos |
| `cidiet fix [PATH]` | a reviewable diff; `--write` applies it | nothing; `--repo` sizes timeouts from real runs |
| `cidiet rules` | every rule and why it exists | nothing |

Dollar amounts use [GitHub's per-minute prices](https://docs.github.com/en/billing/reference/actions-runner-pricing) (Linux $0.006, Windows $0.010, macOS $0.062) and round each job up to a whole minute, as GitHub does. Standard runners are free for public repositories, so there the dollars are list price, but the minutes are still time your contributors wait.

## Rules

| id | name | auto-fix | what it catches |
|---|---|:---:|---|
| CD101 | no-concurrency | ✅ | PR workflows without a concurrency group, so stale runs keep running |
| CD102 | no-timeout | ✅ | jobs that can hang for 360 minutes |
| CD103 | setup-without-cache | ✅ | `setup-node` / `setup-python` / `setup-java` that install packages with no cache |
| CD104 | push-and-pull-request | | every PR commit built twice |
| CD105 | full-history-checkout | | `fetch-depth: 0` when nothing reads the history |
| CD106 | expensive-runner-on-pull-request | | macOS and Windows jobs on every PR |

## Fixes you can trust

`cidiet fix` never reformats your file. It inserts lines, keeps every comment, keeps CRLF line endings, then parses the result again and checks that **only** the intended keys changed. If anything else would change, the fix is skipped and reported.

- **Concurrency** only ever cancels runs of the *same pull request*. Pushes to `main`, tags, releases and deploys each get their own group, so they are never cancelled or queued:

  ```yaml
  concurrency:
    group: ${{ github.workflow }}-${{ github.event.pull_request.number || github.run_id }}
    cancel-in-progress: true
  ```

- **Caching** is only added when a later step really installs packages (`npm ci`, `pip install`, `mvn`…), and only when it is safe (for example, `cache: pnpm` needs pnpm installed first, so cidiet tells you instead of breaking the job).
- **Timeouts are never guessed.** With `--repo OWNER/REPO` (or `--load`), each job gets twice its 95th-percentile duration, rounded up to 5 minutes. Without history, cidiet leaves timeouts alone unless you pass `--timeout N`.

### Tried on 16 popular repositories

On 15 December 2026 we ran `cidiet check` and `cidiet fix --write --timeout 60` on the default branch of axios, chalk, django, express, fastapi, flask, got, httpx, langchain, playwright-python, prettier, pydantic, requests, transformers, typer and vite:

- **427 findings, 378 auto-fixable**, in 160 workflow files.
- 14 of the 16 have at least one pull-request workflow without a concurrency group.
- Every fixed file parsed again with no other change, and **no existing line was removed or edited**.

These are static findings, not a judgment of those projects: some workflows skip concurrency on purpose. That is why `fix` shows a diff first.

## In GitHub Actions

Annotate pull requests with findings:

```yaml
- uses: actions/checkout@v4
- uses: victorbarrera1/cidiet@v0.1.0
```

Write a monthly waste report to the job summary:

```yaml
on:
  schedule:
    - cron: "0 8 1 * *"
permissions:
  actions: read
jobs:
  waste:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - uses: victorbarrera1/cidiet@v0.1.0
        with:
          command: waste
          days: 30
```

## Tokens and privacy

`cidiet check` and `cidiet fix` never touch the network. `cidiet waste` reads runs and jobs from the GitHub API using `GITHUB_TOKEN`, `GH_TOKEN` or `gh auth token`, whichever it finds first. It only reads, and it only stores something when you pass `--save`.

## Development

```bash
git clone https://github.com/victorbarrera1/cidiet && cd cidiet
uv run --group dev pytest
uv run --group demo python scripts/demo_gif.py   # rebuild docs/demo.gif
```

See [CONTRIBUTING.md](CONTRIBUTING.md). Ideas for new rules are very welcome: open an issue with a workflow that wastes minutes.

## License

[MIT](LICENSE)
