"""Shared helpers for in-process CLI tests."""

from __future__ import annotations

import io
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from tutor_engine.cli import main as cli_main


def run_cli(state_dir: Path, *args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli_main(["--state-dir", str(state_dir), *args])
    return code, out.getvalue(), err.getvalue()
