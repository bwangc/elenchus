"""Practical verifiable exercise scaffolding and execution harness."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path
from typing import Any

from .models import Session, utc_now_iso
from .storage import sanitize_slug

DEFAULT_EXERCISES_DIR = Path(__file__).resolve().parent.parent / "exercises"

LANG_TEMPLATES: dict[str, tuple[str, str, str]] = {
    "python": (
        "solution.py",
        "# Write your solution below. Run `./tutor exercise run <slug> <name>` to verify.\n\n",
        "#!/usr/bin/env python3\n"
        "\"\"\"Verifier script for this exercise. Exit 0 on pass, non-zero on failure.\"\"\"\n"
        "import solution  # noqa: F401\n\n"
        "def main() -> None:\n"
        "    raise NotImplementedError('Tutor should add assertions/tests here.')\n\n"
        "if __name__ == '__main__':\n"
        "    main()\n",
    ),
    "sh": (
        "solution.sh",
        "#!/usr/bin/env bash\nset -euo pipefail\n# Write your commands below.\n",
        "#!/usr/bin/env bash\nset -euo pipefail\n# Verifier script: execute solution.sh and assert outputs.\n"
        "bash ./solution.sh\n",
    ),
    "sql": (
        "solution.sql",
        "-- Write your SQL query below.\n",
        "#!/usr/bin/env python3\n"
        "\"\"\"SQLite verifier for solution.sql.\"\"\"\n"
        "import sqlite3\nfrom pathlib import Path\n\n"
        "conn = sqlite3.connect(':memory:')\n"
        "# Tutor: seed schema/data, run Path('solution.sql').read_text(), assert rows.\n"
        "query = Path('solution.sql').read_text(encoding='utf-8').strip()\n"
        "assert query, 'solution.sql is empty'\n"
        "print('Loaded query:', query)\n",
    ),
    "c": (
        "solution.c",
        "#include <stdio.h>\n\nint main(void) {\n    return 0;\n}\n",
        "#!/usr/bin/env bash\nset -euo pipefail\ncc -Wall -Wextra -O2 solution.c -o solution_bin\n./solution_bin\n",
    ),
    "ocaml": (
        "solution.ml",
        "(* Write your OCaml solution below. *)\n",
        "#!/usr/bin/env bash\nset -euo pipefail\nocaml solution.ml\n",
    ),
    "txt": (
        "answer.txt",
        "# Write your prediction / derivation / proof below.\n",
        "#!/usr/bin/env python3\nfrom pathlib import Path\n"
        "text = Path('answer.txt').read_text(encoding='utf-8').strip()\n"
        "assert text and not text.startswith('# Write your'), 'answer.txt has no response yet'\n"
        "print(text)\n",
    ),
    "essay": (
        "response.md",
        "# Thesis / Steelman Response\n\n"
        "## Claim\n\n"
        "## Key Evidence & Mechanism\n\n"
        "## Strongest Counter-Argument\n\n"
        "## Confidence & Crux (what would change my mind)\n\n",
        "#!/usr/bin/env python3\nfrom pathlib import Path\n"
        "text = Path('response.md').read_text(encoding='utf-8').strip()\n"
        "body = [l for l in text.splitlines() if l.strip() and not l.strip().startswith('#')]\n"
        "assert body, 'response.md has no written content yet'\n"
        "print(f'Loaded essay response ({len(\" \".join(body).split())} words)')\n"
        "print(text)\n",
    ),
    "debrief": (
        "debrief.md",
        "# Field Debrief\n\n"
        "## Prior Prediction (before trying it)\n\n"
        "## What Actually Happened\n\n"
        "## Surprise / Update\n\n",
        "#!/usr/bin/env python3\nfrom pathlib import Path\n"
        "text = Path('debrief.md').read_text(encoding='utf-8').strip()\n"
        "body = [l for l in text.splitlines() if l.strip() and not l.strip().startswith('#')]\n"
        "assert body, 'debrief.md has no written content yet'\n"
        "print(text)\n",
    ),
}


def create_exercise(
    session: Session,
    subskill_id: str,
    name: str,
    lang: str = "python",
    prompt: str = "",
    exercises_dir: Path | str | None = None,
) -> dict[str, Any]:
    session.get_subskill(subskill_id)
    if lang not in LANG_TEMPLATES:
        raise ValueError(f"Unsupported language '{lang}'. Choose from {sorted(LANG_TEMPLATES)}.")

    ex_slug = sanitize_slug(name)
    base = Path(exercises_dir) if exercises_dir is not None else DEFAULT_EXERCISES_DIR
    ex_dir = base / session.slug / ex_slug
    ex_dir.mkdir(parents=True, exist_ok=True)

    starter_name, starter_body, verifier_body = LANG_TEMPLATES[lang]
    starter_path = ex_dir / starter_name
    verifier_name = "verify.py" if verifier_body.startswith("#!/usr/bin/env python3") else "verify.sh"
    verifier_path = ex_dir / verifier_name
    prompt_path = ex_dir / "PROMPT.md"

    if not starter_path.exists():
        starter_path.write_text(starter_body, encoding="utf-8")
    if not verifier_path.exists():
        verifier_path.write_text(verifier_body, encoding="utf-8")
        verifier_path.chmod(verifier_path.stat().st_mode | stat.S_IEXEC)

    prompt_content = (
        f"# Exercise: {name}\n\n"
        f"- **Topic:** {session.topic}\n"
        f"- **Subskill:** `{subskill_id}`\n"
        f"- **Language:** `{lang}`\n"
        f"- **File:** `{starter_name}`\n\n"
        f"## Prompt\n\n{prompt or '(Tutor: describe the exact prediction, flaw, or task here.)'}\n"
    )
    prompt_path.write_text(prompt_content, encoding="utf-8")

    record = {
        "name": ex_slug,
        "subskill_id": subskill_id,
        "lang": lang,
        "dir": str(ex_dir),
        "starter": str(starter_path),
        "verifier": str(verifier_path),
        "created_at": utc_now_iso(),
        "runs": [],
    }
    # Replace existing entry of same name or append
    session.exercises = [e for e in session.exercises if e.get("name") != ex_slug]
    session.exercises.append(record)
    return record


def run_exercise(
    session: Session,
    name: str,
    timeout_seconds: int = 15,
    exercises_dir: Path | str | None = None,
) -> dict[str, Any]:
    ex_slug = sanitize_slug(name)
    base = Path(exercises_dir) if exercises_dir is not None else DEFAULT_EXERCISES_DIR
    ex_dir = base / session.slug / ex_slug
    if not ex_dir.exists():
        raise FileNotFoundError(f"Exercise directory not found: {ex_dir}")

    verifier = ex_dir / "verify.py"
    cmd: list[str]
    if verifier.exists():
        cmd = ["python3", str(verifier)]
    else:
        verifier = ex_dir / "verify.sh"
        if not verifier.exists():
            raise FileNotFoundError(f"No verify.py or verify.sh found in {ex_dir}")
        cmd = ["bash", str(verifier)]

    try:
        proc = subprocess.run(
            cmd,
            cwd=str(ex_dir),
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            env={**os.environ, "PYTHONUNBUFFERED": "1"},
        )
        result = {
            "timestamp": utc_now_iso(),
            "exit_code": proc.returncode,
            "passed": proc.returncode == 0,
            "stdout": proc.stdout,
            "stderr": proc.stderr,
        }
    except subprocess.TimeoutExpired as exc:
        result = {
            "timestamp": utc_now_iso(),
            "exit_code": 124,
            "passed": False,
            "stdout": exc.stdout or "",
            "stderr": f"Timed out after {timeout_seconds}s.",
        }

    for entry in session.exercises:
        if entry.get("name") == ex_slug:
            entry.setdefault("runs", []).append(
                {"timestamp": result["timestamp"], "passed": result["passed"], "exit_code": result["exit_code"]}
            )
            break

    return result
