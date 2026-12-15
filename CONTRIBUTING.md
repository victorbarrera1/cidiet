# Contributing to cidiet

Thanks for helping CI waste less! Bug reports, new rules and real-world workflow files that fool cidiet are all welcome.

## Setup

```bash
git clone https://github.com/victorbarrera1/cidiet && cd cidiet
uv run --group dev pytest        # tests
uvx ruff check . && uvx ruff format --check .
```

## Branches

We use git flow:

- `main` holds released versions only, each with a `vX.Y.Z` tag.
- `develop` is where work is integrated.
- Create `feature/<topic>` or `fix/<topic>` from `develop` and open your pull request against `develop`.
- Releases go through `release/X.Y.Z`, which is merged into `main` and back into `develop`.

## Commits

Small commits, one topic each, in the form `type(scope): description` (`feat`, `fix`, `docs`, `test`, `refactor`, `chore`, `ci`). If a message needs "and" to describe two things, it is two commits.

## Adding a rule

1. Add a function decorated with `@rule("CD1xx", "short-name", "why it matters")` in `src/cidiet/rules.py`.
2. Add tests in `tests/test_rules.py`, including a case where the rule must **not** fire.
3. If it can be fixed safely, add the fix in `src/cidiet/fixes.py`. A fix must only insert lines, and `plan()` must be able to verify that nothing else changed.
4. Add the rule to the table in the README.

## Testing against real repositories

```bash
git clone --depth 1 --filter=blob:none --sparse https://github.com/OWNER/REPO /tmp/repo
git -C /tmp/repo sparse-checkout set .github
cidiet check /tmp/repo && cidiet fix /tmp/repo
```

If cidiet is wrong about a real workflow, please open an issue with the file (or a link to it).
