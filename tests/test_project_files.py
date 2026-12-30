"""Courses kept in a Claude project's shared files, where the next thread's fresh checkout finds them."""

import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tutor_engine import cli, storage
from tutor_engine.sync import Lessons

INIT = ["init", "tides", "--topic", "Tides", "--mode", "exact", "--subskill", "s1:Moon pull|Moon"]


class TestProjectFiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.files = self.tmp / "project-files"
        self.saved = self.files / "elenchus" / "state" / "tides.json"

    def tutor(self, checkout, *args) -> str:
        root = self.tmp / checkout / "elenchus"
        (root / "state").mkdir(parents=True, exist_ok=True)
        out = io.StringIO()
        with (
            patch.object(storage, "PROJECT_FILES", self.files),
            patch.object(storage, "DEFAULT_STATE_DIR", root / "state"),
            patch.object(cli, "Lessons", lambda: Lessons(root)),
            redirect_stdout(out),
            redirect_stderr(out),
        ):
            self.assertEqual(cli.main(list(args)), 0, out.getvalue())
        return out.getvalue()

    def test_next_thread_continues_the_course(self):
        self.files.mkdir()
        self.assertIn(str(self.files / "elenchus"), self.tutor("first", "start"))
        self.tutor("first", *INIT)
        self.assertTrue(self.saved.is_file())
        self.assertIn("RESUMING tides", self.tutor("second", "start", "tides"))

    def test_outside_a_project_courses_stay_in_the_checkout(self):
        self.assertNotIn("project's files", self.tutor("mac", "start"))
        self.tutor("mac", *INIT)
        self.assertTrue((self.tmp / "mac/elenchus/state/tides.json").is_file())

    def test_a_checkout_with_its_own_courses_keeps_using_them(self):
        self.tutor("mac", *INIT)
        self.files.mkdir()
        self.assertIn("RESUMING tides", self.tutor("mac", "start", "tides"))
        self.assertFalse(self.saved.exists())


if __name__ == "__main__":
    unittest.main()
