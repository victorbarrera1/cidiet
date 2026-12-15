from __future__ import annotations

import textwrap
from collections.abc import Callable
from pathlib import Path

import pytest


@pytest.fixture
def make_repo(tmp_path: Path) -> Callable[..., Path]:
    """Create a fake repository with workflow files and other root files."""

    def _make(workflows: dict[str, str], files: dict[str, str] | None = None) -> Path:
        wf_dir = tmp_path / ".github" / "workflows"
        wf_dir.mkdir(parents=True, exist_ok=True)
        for name, body in workflows.items():
            (wf_dir / name).write_text(textwrap.dedent(body).lstrip(), encoding="utf-8", newline="")
        for name, body in (files or {}).items():
            target = tmp_path / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(body, encoding="utf-8", newline="")
        return tmp_path

    return _make
