"""Atomic JSON state persistence and append-only JSONL event log."""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from .models import Session, utc_now_iso

DEFAULT_STATE_DIR = Path(__file__).resolve().parent.parent / "state"


def sanitize_slug(raw: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", raw.strip().lower()).strip("-")
    if not slug:
        raise ValueError(f"Invalid slug: {raw!r}")
    return slug


class SessionStore:
    def __init__(self, state_dir: Path | str | None = None) -> None:
        self.state_dir = Path(state_dir) if state_dir is not None else DEFAULT_STATE_DIR
        self.state_dir.mkdir(parents=True, exist_ok=True)

    def session_path(self, slug: str) -> Path:
        return self.state_dir / f"{sanitize_slug(slug)}.json"

    def log_path(self, slug: str) -> Path:
        return self.state_dir / f"{sanitize_slug(slug)}.jsonl"

    def exists(self, slug: str) -> bool:
        return self.session_path(slug).exists()

    def load(self, slug: str) -> Session:
        path = self.session_path(slug)
        if not path.exists():
            raise FileNotFoundError(
                f"No session found for '{slug}' in {self.state_dir}. "
                f"Run './tutor list' to see existing sessions."
            )
        with path.open("r", encoding="utf-8") as fh:
            return Session.from_dict(json.load(fh))

    def save(self, session: Session, event: dict[str, Any] | None = None) -> Path:
        session.updated_at = utc_now_iso()
        path = self.session_path(session.slug)
        payload = json.dumps(session.to_dict(), indent=2, ensure_ascii=False) + "\n"

        fd, tmp_name = tempfile.mkstemp(prefix=f".{session.slug}.", suffix=".tmp", dir=str(self.state_dir))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as tmp_fh:
                tmp_fh.write(payload)
            os.replace(tmp_name, path)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise

        if event is not None:
            record = {"timestamp": session.updated_at, "turn": session.turn, **event}
            with self.log_path(session.slug).open("a", encoding="utf-8") as log_fh:
                log_fh.write(json.dumps(record, ensure_ascii=False) + "\n")

        if session.graph_artifact:
            try:
                from .graph_widget import sync_graph_artifact

                sync_graph_artifact(session, create_if_missing=False)
            except OSError:
                pass

        return path

    def list_sessions(self) -> list[Session]:
        sessions: list[Session] = []
        for path in sorted(self.state_dir.glob("*.json")):
            try:
                with path.open("r", encoding="utf-8") as fh:
                    sessions.append(Session.from_dict(json.load(fh)))
            except (json.JSONDecodeError, KeyError):
                continue
        sessions.sort(key=lambda s: s.updated_at, reverse=True)
        return sessions
