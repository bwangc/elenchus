"""Atomic session saves, conflict detection, and previous-version recovery."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .files import atomic_write, exclusive_lock
from .models import (
    VALID_LANGUAGE_GOALS,
    VALID_LANGUAGE_PHASES,
    VALID_MODES,
    VALID_PHASES,
    VALID_STRATEGIES,
    Session,
    utc_now_iso,
)

DEFAULT_STATE_DIR = Path(__file__).resolve().parent.parent / "state"


def sanitize_slug(raw: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", raw.strip().lower()).strip("-")
    if not slug:
        raise ValueError(f"Invalid slug: {raw!r}")
    return slug


def _decode_session(data: bytes, slug: str) -> Session:
    try:
        session = Session.from_dict(json.loads(data))
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f"Invalid session data for '{slug}': {exc}") from exc
    if session.slug != slug:
        raise ValueError(f"Expected session '{slug}', found '{session.slug}'.")
    if session.phase not in VALID_PHASES or session.mode not in VALID_MODES:
        raise ValueError(f"Invalid course phase or mode for '{slug}'.")
    if not isinstance(session.embodied, bool):
        raise ValueError(f"Invalid embodied flag for '{slug}'.")
    if session.strategy is not None and (
        not isinstance(session.strategy, str) or session.strategy not in VALID_STRATEGIES
    ):
        raise ValueError(f"Invalid strategy for '{slug}': {session.strategy!r}.")
    if session.language_plan is not None:
        if not isinstance(session.language_plan, dict):
            raise ValueError(f"Invalid language_plan for '{slug}'.")
        lgoal = session.language_plan.get("goal")
        lphase = session.language_plan.get("phase")
        if lgoal is not None and lgoal not in VALID_LANGUAGE_GOALS:
            raise ValueError(f"Invalid language_plan goal for '{slug}': {lgoal!r}.")
        if lphase is not None and lphase not in VALID_LANGUAGE_PHASES:
            raise ValueError(f"Invalid language_plan phase for '{slug}': {lphase!r}.")
    if (
        isinstance(session.target_level, bool)
        or session.target_level not in (4, 5)
        or any(
            isinstance(s.level, bool) or not isinstance(s.level, int) or not 0 <= s.level <= 5
            for s in session.subskills
        )
    ):
        raise ValueError(f"Invalid skill or target level for '{slug}'.")
    session._loaded_digest = hashlib.sha256(data).digest()
    return session


def _sync_link(session: Session) -> None:
    if not session.graph_artifact:
        return
    from .graph_widget import sync_graph_artifact

    try:
        sync_graph_artifact(session, create_if_missing=False)
    except (OSError, ValueError) as exc:
        # Never report an already committed check as failed or invite a duplicate.
        print(f"Warning: session saved, but graph sync failed: {exc}", file=sys.stderr)


class SessionStore:
    def __init__(self, state_dir: Path | str | None = None) -> None:
        self.state_dir = Path(state_dir) if state_dir is not None else DEFAULT_STATE_DIR
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()

    def session_path(self, slug: str) -> Path:
        return self.state_dir / f"{sanitize_slug(slug)}.json"

    def _lock_path(self, slug: str) -> Path:
        return self.state_dir / ".locks" / f"{sanitize_slug(slug)}.lock"

    def exists(self, slug: str) -> bool:
        return self.session_path(slug).exists()

    @contextmanager
    def transaction(self, slug: str) -> Iterator[None]:
        """Lock a whole CLI read/modify/write, also allowing save() on its own."""
        path = self.session_path(slug)
        previous = getattr(self._local, "locked", None)
        if previous == path:
            yield
            return
        with exclusive_lock(self._lock_path(slug)):
            self._local.locked = path
            try:
                yield
            finally:
                self._local.locked = previous

    def load(self, slug: str) -> Session:
        path = self.session_path(slug)
        if not path.exists():
            raise FileNotFoundError(
                f"No session found for '{slug}' in {self.state_dir}. "
                f"Run './tutor list' to see existing sessions."
            )
        try:
            return _decode_session(path.read_bytes(), path.stem)
        except ValueError as exc:
            raise ValueError(f"{exc} To restore the previous save, run './tutor recover {path.stem}'.") from exc

    def save(self, session: Session, *, overwrite: bool = False) -> Path:
        path = self.session_path(session.slug)
        with self.transaction(session.slug):
            previous = path.read_bytes() if path.exists() else None
            digest = hashlib.sha256(previous).digest() if previous is not None else None
            if not overwrite and session._loaded_digest != digest:
                raise ValueError(f"Session '{session.slug}' changed on disk. Reload before saving.")

            backup = self.state_dir / ".backups" / path.name
            rotate_previous = previous is not None
            if overwrite and previous is not None:
                # Never rotate a damaged file into the last good backup; quarantine it instead.
                try:
                    _decode_session(previous, path.stem)
                except ValueError:
                    atomic_write(backup.with_suffix(".damaged"), previous)
                    rotate_previous = False

            session.updated_at = utc_now_iso()
            payload = (json.dumps(session.to_dict(), indent=2, ensure_ascii=False) + "\n").encode("utf-8")
            if previous is not None and rotate_previous:
                pending_backup = backup.with_suffix(".pending")
                try:
                    atomic_write(pending_backup, previous)
                    atomic_write(path, payload)
                    os.replace(pending_backup, backup)
                finally:
                    pending_backup.unlink(missing_ok=True)
            else:
                atomic_write(path, payload)
                if not backup.exists():
                    atomic_write(backup, payload)
            session._loaded_digest = hashlib.sha256(payload).digest()
            _sync_link(session)
        return path

    def recover(self, slug: str, *, replace: bool = False) -> Path:
        """Restore exact backup bytes. A valid live course requires explicit rollback."""
        path = self.session_path(slug)
        backup = self.state_dir / ".backups" / path.name
        with self.transaction(slug):
            if not backup.is_file():
                raise FileNotFoundError(f"No recovery copy for '{slug}'.")
            payload = backup.read_bytes()
            restored = _decode_session(payload, path.stem)
            if not restored.active_subskills():
                raise ValueError(f"Recovery copy for '{slug}' has no active skills.")
            rplan = restored.language_plan
            if replace and isinstance(rplan, dict) and rplan.get("goal") in ("full_plan", "deadline"):
                for other in self.list_sessions():
                    if other.slug != restored.slug and isinstance(other.language_plan, dict):
                        if other.language_plan.get("goal") in ("full_plan", "deadline"):
                            raise ValueError(
                                f"PRIMARY_CONFLICT: cannot roll back '{restored.slug}' into primary "
                                f"'{rplan['goal']}' while '{other.slug}' is already active primary."
                            )
            rollback = None
            if path.exists():
                current = path.read_bytes()
                try:
                    _decode_session(current, path.stem)
                except ValueError:
                    atomic_write(backup.with_suffix(".damaged"), current)
                else:
                    if not replace:
                        raise ValueError("The live session is readable. Use --replace to roll back one save.")
                    # Stage the live version first so even a failed restore keeps both copies.
                    rollback = backup.with_suffix(".rollback")
                    atomic_write(rollback, current)
            atomic_write(path, payload)
            if rollback is not None:
                os.replace(rollback, backup)
            _sync_link(restored)
        return path

    def scan_sessions(self) -> tuple[list[Session], list[tuple[str, str]]]:
        sessions: list[Session] = []
        damaged: list[tuple[str, str]] = []
        for path in sorted(self.state_dir.glob("*.json")):
            try:
                sessions.append(_decode_session(path.read_bytes(), path.stem))
            except FileNotFoundError:
                continue
            except ValueError as exc:
                damaged.append((path.stem, str(exc)))
        sessions.sort(key=lambda s: s.updated_at, reverse=True)
        return sessions, damaged

    def list_sessions(self) -> list[Session]:
        sessions, _ = self.scan_sessions()
        return sessions
