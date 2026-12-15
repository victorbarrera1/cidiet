# Changelog

All notable changes to this project are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.0] - 2026-12-15

### Added

- `cidiet check`: six rules (CD101–CD106) for wasted GitHub Actions minutes, with text, JSON and GitHub annotation output.
- `cidiet fix`: safe, verified insertion of concurrency groups, `timeout-minutes` and package caching, shown as a diff or written with `--write`.
- `cidiet waste`: minutes, dollars and share wasted on duplicate, superseded and re-run jobs, plus slowest steps, flaky jobs and queue time, from the GitHub API or a saved history.
- Timeouts sized from real run history (`--repo` or `--load`).
- Composite GitHub Action for pull request annotations and job summaries.
- Example repository and a sample month of runs to try cidiet without a token.

[Unreleased]: https://github.com/victorbarrera1/cidiet/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/victorbarrera1/cidiet/releases/tag/v0.1.0
