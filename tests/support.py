"""Shared helpers for in-process CLI tests."""

from __future__ import annotations

import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from tutor_engine.cli import main as cli_main


def run_cli(state_dir: Path, *args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli_main(["--state-dir", str(state_dir), *args])
    return code, out.getvalue(), err.getvalue()


def embedded_json(page: str, name: str) -> dict:
    raw = page.split(f"\nconst {name} = JSON.parse(", 1)[1].split(");\n", 1)[0]
    return json.loads(json.loads(raw))
