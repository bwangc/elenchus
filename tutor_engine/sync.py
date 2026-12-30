"""Keep lesson files in step across computers through a private git repo.

The lesson folders stay where they are. Their history lives beside the code in `.lessons.git`, so the public repo
never sees it. A fresh checkout takes that history from a clone named `elenchus-lessons` next to this folder.
Without either, nothing here runs.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from .files import exclusive_lock

ROOT = Path(__file__).resolve().parent.parent
FOLDERS = ("state", "exercises", "music-audio")
# Locks and one-step backups belong to one computer, and graphs can be drawn again.
SKIP = (".DS_Store", ".gitkeep", ".locks/**", ".backups/**", "__pycache__/**", "*.tmp")
OFFLINE = "Progress is saved on this computer but not synced yet. The next command tries again."


class SyncConflict(ValueError):
    """The same file changed in two places, and only the learner knows which one to keep."""


class Lessons:
    def __init__(self, root: Path = ROOT) -> None:
        self.root = root
        self.git_dir = root / ".lessons.git"

    def _git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")}
        env["GIT_TERMINAL_PROMPT"] = "0"
        env.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes -o ConnectTimeout=5")
        identity = ["-c", "user.name=Elenchus", "-c", "user.email=elenchus@localhost", "-c", "commit.gpgsign=false"]
        command = ["git", *identity, f"--git-dir={self.git_dir}", f"--work-tree={self.root}", *args]
        done = subprocess.run(command, cwd=self.root, env=env, capture_output=True, text=True, timeout=30)
        if check and done.returncode:
            raise OSError((done.stderr or done.stdout).strip() or f"git {args[0]} failed")
        return done

    def ready(self) -> bool:
        """True when this checkout syncs. Sets up a fresh one that has no lessons of its own."""
        if self.git_dir.is_dir():
            return True
        clone = self.root.parent / "elenchus-lessons" / ".git"
        if not clone.is_dir() or any((self.root / "state").glob("*.json")):
            return False
        with exclusive_lock(self.root / "state" / ".locks" / "sync-setup.lock"):
            if self.git_dir.is_dir():
                return True
            stage = self.root / ".lessons.git.tmp"
            shutil.rmtree(stage, ignore_errors=True)
            shutil.copytree(clone, stage)  # A copy keeps the clone's own sign-in settings.
            stage.rename(self.git_dir)
            try:
                self._git("fetch", "-q", "origin", "+refs/heads/main:refs/remotes/origin/main")
                self._git("checkout", "-q", "-f", "-B", "main", "refs/remotes/origin/main")
            except BaseException:
                shutil.rmtree(self.git_dir, ignore_errors=True)
                raise
        return True

    def _commit(self) -> None:
        folders = [name for name in FOLDERS if (self.root / name).is_dir()]
        skip = [f":(exclude,glob)**/{pattern}" for pattern in SKIP] + [":(exclude,glob)state/*.html"]
        self._git("add", "-A", "-f", "--", *folders, *skip)
        if self._git("diff", "--cached", "--quiet", check=False).returncode:
            self._git("commit", "-q", "-m", "Lesson progress")

    def _merge(self, keep: str | None) -> None:
        if not self._git("merge-base", "--is-ancestor", "refs/remotes/origin/main", "HEAD", check=False).returncode:
            return
        # Whole files only: splicing two versions of a course line by line could invent a history.
        info = self.git_dir / "info" / "attributes"
        info.parent.mkdir(exist_ok=True)
        info.write_text("* -merge\n", encoding="utf-8")
        choice = {"here": ["-X", "ours"], "remote": ["-X", "theirs"]}.get(keep or "", [])
        merged = self._git(
            "merge", "-q", "--no-edit", "-m", "Merge lesson progress", *choice, "refs/remotes/origin/main", check=False
        )
        if not merged.returncode:
            return
        files = self._git("diff", "--name-only", "--diff-filter=U", check=False).stdout.split("\n")
        files = [name for name in files if name]
        if not files:
            raise OSError(merged.stderr.strip() or "git merge failed")
        if keep:  # One side deleted the file, which -X does not settle.
            for name in files:
                if self._git("checkout", "--ours" if keep == "here" else "--theirs", "--", name, check=False).returncode:
                    self._git("rm", "-q", "-f", "--", name)
                else:
                    self._git("add", "-f", "--", name)
            self._git("commit", "-q", "-m", "Merge lesson progress")
            return
        self._git("merge", "--abort")
        raise SyncConflict(
            f"Changed both here and on another computer: {', '.join(files)}. Nothing was lost. Ask the learner which "
            "version to keep, then run './tutor sync --keep here' or './tutor sync --keep remote'."
        )

    def sync(self, *, keep: str | None = None, pull: bool = True) -> None:
        """Save local changes, take in remote ones, and push. Raises OSError when it can't reach the remote."""
        with exclusive_lock(self.git_dir / "tutor.lock"):
            try:
                self._commit()
                for attempt in range(2):
                    if pull or attempt:
                        self._git("fetch", "-q", "origin", "+refs/heads/main:refs/remotes/origin/main")
                        self._merge(keep)
                    if not int(self._git("rev-list", "--count", "refs/remotes/origin/main..HEAD").stdout):
                        return
                    pushed = self._git("push", "-q", "origin", "HEAD:refs/heads/main", check=False)
                    if not pushed.returncode:
                        return
                raise OSError(pushed.stderr.strip() or "git push failed")
            except subprocess.TimeoutExpired as exc:
                raise OSError("git took too long") from exc
