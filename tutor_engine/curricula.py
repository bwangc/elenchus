"""Starter curricula loader for Jane Street-caliber technical and quantitative topics."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .graph import validate_dag
from .models import Session, Subskill, utc_now_iso
from .storage import sanitize_slug

DEFAULT_CURRICULA_DIR = Path(__file__).resolve().parent.parent / "curricula"


def list_curricula(curricula_dir: Path | str | None = None) -> list[dict[str, Any]]:
    cdir = Path(curricula_dir) if curricula_dir is not None else DEFAULT_CURRICULA_DIR
    if not cdir.exists():
        return []
    out: list[dict[str, Any]] = []
    for path in sorted(cdir.glob("*.json")):
        try:
            with path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            out.append(
                {
                    "id": path.stem,
                    "topic": data.get("topic", path.stem),
                    "mode": data.get("mode", "exact"),
                    "description": data.get("description", ""),
                    "branches": data.get("branches", {}),
                    "subskill_count": len(data.get("subskills", [])),
                    "path": str(path),
                }
            )
        except (json.JSONDecodeError, OSError):
            continue
    return out


def load_curriculum_session(
    curriculum_id: str,
    slug: str | None = None,
    target_level: int = 4,
    mode: str | None = None,
    active_branch: str | None = None,
    curricula_dir: Path | str | None = None,
) -> Session:
    cdir = Path(curricula_dir) if curricula_dir is not None else DEFAULT_CURRICULA_DIR
    path = cdir / f"{curriculum_id}.json"
    if not path.exists():
        available = [c["id"] for c in list_curricula(cdir)]
        raise FileNotFoundError(
            f"Unknown curriculum '{curriculum_id}'. Available: {', '.join(available) or '(none)'}"
        )
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)

    now = utc_now_iso()
    branches: dict[str, str] = data.get("branches", {})
    chosen_branch = active_branch
    if branches and chosen_branch is None:
        chosen_branch = next(iter(branches.keys()))
    if chosen_branch and chosen_branch not in branches:
        raise ValueError(f"Unknown branch '{chosen_branch}'. Available: {list(branches.keys())}")

    subskills = [
        Subskill(
            id=item["id"],
            name=item["name"],
            branch=item.get("branch"),
            description=item.get("description", ""),
            level5_criteria=item.get("level5_criteria", ""),
            prereqs=list(item.get("prereqs", [])),
            encompasses={k: float(v) for k, v in dict(item.get("encompasses", {})).items()},
            facets=dict(item.get("facets", {})),
        )
        for item in data["subskills"]
    ]

    validate_dag(subskills)
    resolved_mode = mode if mode is not None else data.get("mode", "exact")

    return Session(
        slug=sanitize_slug(slug or curriculum_id),
        topic=data["topic"],
        created_at=now,
        updated_at=now,
        mode=resolved_mode,
        target_level=target_level,
        phase="diagnostic",
        difficulty="normal",
        active_branch=chosen_branch,
        branches=branches,
        external_prereqs=list(data.get("external_prereqs", [])),
        subskills=subskills,
    )
