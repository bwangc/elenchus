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
from .models import VALID_MODES, VALID_PHASES, Session, utc_now_iso

DEFAULT_STATE_DIR = Path(__file__).resolve().parent.parent / "state"
# Shared by every thread of a Claude project, while the machine a cloud thread runs on gets wiped.
PROJECT_FILES = Path("/mnt/project-files")


def project_state_dir() -> Path | None:
    """Where courses go in a Claude project, unless this checkout already has its own."""
    if not PROJECT_FILES.is_dir() or any(DEFAULT_STATE_DIR.glob("*.json")):
        return None
    return PROJECT_FILES / "elenchus" / "state"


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
    if isinstance(session.turn, bool) or not isinstance(session.turn, int) or session.turn < 0:
        raise ValueError(f"Invalid turn count for '{slug}'.")
    if not isinstance(session.branches, dict):
        raise ValueError(f"Invalid branches for '{slug}'.")
    if not all(
        isinstance(log, list) and all(isinstance(entry, dict) for entry in log)
        for log in (session.overrides, session.diagnostic_log)
    ):
        raise ValueError(f"Invalid override or diagnostic log for '{slug}'.")
    if not isinstance(session.embodied, bool):
        raise ValueError(f"Invalid embodied flag for '{slug}'.")
    if (
        not isinstance(session.review_active, bool)
        or not all(
            isinstance(times, dict) and all(isinstance(at, str) for at in times.values())
            for times in (session.review_skips, session.explained_at, session.destination)
        )
    ):
        raise ValueError(f"Invalid review settings for '{slug}'.")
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
        sync_graph_artifact(session)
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
        path = self._lock_path(slug)
        held: set[Path] = self._local.__dict__.setdefault("held", set())
        if path in held:
            yield
            return
        with exclusive_lock(path):
            held.add(path)
            try:
                yield
            finally:
                held.remove(path)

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
            backup_payload = previous
            if overwrite and previous is not None:
                # Never rotate a damaged file into the last good backup; quarantine it instead.
                try:
                    _decode_session(previous, path.stem)
                except ValueError:
                    atomic_write(backup.with_suffix(".damaged"), previous)
                    backup_payload = None

            session.updated_at = utc_now_iso()
            payload = (json.dumps(session.to_dict(), indent=2, ensure_ascii=False) + "\n").encode("utf-8")
            atomic_write(path, payload)
            session._loaded_digest = hashlib.sha256(payload).digest()
            if backup_payload is None and not backup.exists():
                backup_payload = payload
            if backup_payload is not None:
                try:
                    atomic_write(backup, backup_payload)
                except OSError as exc:
                    # The course is already saved, so an error here would invite a duplicate answer.
                    print(f"Warning: session saved, but its backup failed: {exc}", file=sys.stderr)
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
            rollback = None
            if path.exists():
                try:
                    current = path.read_bytes()
                except OSError as exc:
                    raise ValueError(
                        f"Cannot read '{path}' before restoring ({exc}). Fix its permissions or move it aside first."
                    ) from exc
                try:
                    _decode_session(current, path.stem)
                except ValueError:
                    atomic_write(backup.with_suffix(".damaged"), current)
                else:
                    if not replace:
                        raise ValueError("The live session is readable. Use --replace to roll back one save.")
                    rollback = current
            if rollback is not None:
                stage = backup.with_suffix(".rollback")
                atomic_write(stage, rollback)
                try:
                    atomic_write(path, payload)
                except BaseException:
                    stage.unlink(missing_ok=True)
                    raise
                os.replace(stage, backup)
            else:
                atomic_write(path, payload)
            _sync_link(restored)
        return path

    def scan_sessions(self, skip: str | None = None) -> tuple[list[Session], list[tuple[str, str]]]:
        """Every readable course except `skip`, newest first, and what is wrong with the damaged ones."""
        sessions: list[Session] = []
        damaged: list[tuple[str, str]] = []
        for path in sorted(self.state_dir.glob("*.json")):
            if path.stem == skip:
                continue
            try:
                sessions.append(_decode_session(path.read_bytes(), path.stem))
            except FileNotFoundError:
                continue
            except OSError as exc:
                damaged.append((path.stem, f"cannot read file: {exc}"))
            except ValueError as exc:
                damaged.append((path.stem, str(exc)))
        sessions.sort(key=lambda s: s.updated_at, reverse=True)
        return sessions, damaged

    def list_sessions(self) -> list[Session]:
        sessions, _ = self.scan_sessions()
        return sessions
