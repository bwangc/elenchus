"""Lesson files moving between two computers through a shared remote."""

import io
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tutor_engine import cli
from tutor_engine.sync import Lessons, SyncConflict


def git(*args) -> str:
    return subprocess.run(["git", *map(str, args)], check=True, capture_output=True, text=True).stdout


class TestSync(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.remote = self.tmp / "remote.git"
        git("init", "-q", "--bare", "-b", "main", self.remote)
        self.mac = self.checkout("mac")
        git("init", "-q", "--bare", "-b", "main", self.mac.git_dir)
        git("--git-dir", self.mac.git_dir, "remote", "add", "origin", self.remote)
        self.write(self.mac, "state/algebra.json", "1")
        self.write(self.mac, "exercises/algebra/task.md", "try this")
        self.mac._commit()
        self.mac._git("push", "-q", "origin", "HEAD:refs/heads/main")
        self.cloud = self.checkout("cloud")
        git("clone", "-q", self.remote, self.cloud.root.parent / "elenchus-lessons")
        self.assertTrue(self.cloud.ready())

    def checkout(self, name) -> Lessons:
        root = self.tmp / name / "Elenchus"
        (root / "state").mkdir(parents=True)
        (root / ".gitignore").write_text("state/*\nexercises/*\n")
        return Lessons(root)

    def write(self, lessons, name, text):
        path = lessons.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def read(self, lessons, name) -> str:
        return (lessons.root / name).read_text()

    def test_fresh_checkout_gets_every_folder_and_sends_changes_back(self):
        self.assertEqual(self.read(self.cloud, "state/algebra.json"), "1")
        self.assertEqual(self.read(self.cloud, "exercises/algebra/task.md"), "try this")
        self.write(self.cloud, "state/algebra.json", "2")
        self.cloud.sync(pull=False)
        self.mac.sync()
        self.assertEqual(self.read(self.mac, "state/algebra.json"), "2")

    def test_only_lesson_files_are_shared(self):
        for name in ("README.md", "state/.backups/algebra.json", "state/algebra-skills.html", "state/.locks/algebra.lock"):
            self.write(self.mac, name, "private to this computer")
        self.mac.sync()
        files = git("--git-dir", self.remote, "ls-tree", "-r", "--name-only", "main").split()
        self.assertEqual(files, ["exercises/algebra/task.md", "state/algebra.json"])

    def test_different_courses_merge(self):
        self.write(self.mac, "state/guitar.json", "mac")
        self.write(self.cloud, "state/physics.json", "cloud")
        self.mac.sync()
        self.cloud.sync(pull=False)  # The refused push pulls and tries again.
        self.mac.sync()
        for lessons in (self.mac, self.cloud):
            self.assertEqual(self.read(lessons, "state/guitar.json"), "mac")
            self.assertEqual(self.read(lessons, "state/physics.json"), "cloud")

    def diverge(self):
        # Far-apart edits, which a line merge would splice together without asking.
        self.write(self.mac, "state/algebra.json", "\n".join("abcdefghij"))
        self.mac.sync()
        self.cloud.sync()
        self.write(self.mac, "state/algebra.json", "\n".join("Xbcdefghij"))
        self.write(self.cloud, "state/algebra.json", "\n".join("abcdefghiY"))
        self.mac.sync()

    def test_same_course_in_both_places_waits_for_a_choice(self):
        for keep, expected in (("here", "abcdefghiY"), ("remote", "Xbcdefghij")):
            with self.subTest(keep=keep):
                self.diverge()
                with self.assertRaisesRegex(SyncConflict, "state/algebra.json"):
                    self.cloud.sync()
                self.assertEqual(self.read(self.cloud, "state/algebra.json"), "\n".join("abcdefghiY"))
                self.cloud.sync(keep=keep)
                self.mac.sync()
                for lessons in (self.mac, self.cloud):
                    self.assertEqual(self.read(lessons, "state/algebra.json"), "\n".join(expected))

    def test_choice_covers_a_course_deleted_on_one_side(self):
        (self.mac.root / "state/algebra.json").unlink()
        self.write(self.cloud, "state/algebra.json", "2")
        self.mac.sync()
        with self.assertRaises(SyncConflict):
            self.cloud.sync()
        self.cloud.sync(keep="remote")
        self.assertFalse((self.cloud.root / "state/algebra.json").exists())

    def test_setup_leaves_existing_lessons_alone(self):
        other = self.checkout("other")
        self.write(other, "state/own.json", "mine")
        git("clone", "-q", self.remote, other.root.parent / "elenchus-lessons")
        self.assertFalse(other.ready())

    def test_commands_keep_working_offline(self):
        self.remote.rename(self.tmp / "gone.git")
        out, err = io.StringIO(), io.StringIO()
        with patch.object(cli, "Lessons", lambda: self.mac), patch.object(cli, "_run", lambda args, store: 0):
            with redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(cli.main(["list"]), 0)
        self.assertIn("not synced yet", err.getvalue())
