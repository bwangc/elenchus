"""Course backups, recovery, and concurrent access through the store and CLI."""

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tutor_engine.cli import main as cli_main
from tutor_engine.models import Session, Subskill
from tutor_engine.storage import SessionStore


class TestSessionStore(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = SessionStore(self.root)
        session = Session("demo", "Demo", "", "", phase="teaching",
                          subskills=[Subskill("a", "A", level=1)], current_focus="a")
        self.path = self.store.save(session)

    def cli(self, *args, code=0) -> str:
        """Run a command in this process and return its stderr."""
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            result = cli_main(["--state-dir", str(self.root), *args])
        self.assertEqual(result, code, err.getvalue())
        return err.getvalue()

    def test_overlapping_cli_checks_are_all_persisted(self):
        tutor = Path(__file__).resolve().parents[1] / "tutor"

        def check(note: str) -> None:
            result = subprocess.run(
                [sys.executable, str(tutor), "--state-dir", str(self.root),
                 "check", "demo", "a", "--outcome", "pass", "--note", note],
                text=True, capture_output=True, timeout=15,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

        notes = [f"attempt {i}" for i in range(8)]
        with ThreadPoolExecutor(max_workers=8) as executor:
            list(executor.map(check, notes))
        result = self.store.load("demo")
        self.assertCountEqual([c.note for c in result.checks], notes)
        self.assertEqual([c.turn for c in result.checks], list(range(1, 9)))
        self.assertEqual(len({c.id for c in result.checks}), len(notes))

    def test_stale_save_rejected_even_with_identical_timestamps(self):
        with patch("tutor_engine.storage.utc_now_iso", return_value="2026-01-01T00:00:00+00:00"):
            first = self.store.load("demo")
            self.store.save(first)
            stale = SessionStore(self.root).load("demo")
            first.turn = 1
            self.store.save(first)
            stale.topic = "Stale"
            with self.assertRaisesRegex(ValueError, "changed"):
                self.store.save(stale)
        self.assertEqual(self.store.load("demo").turn, 1)

    def test_failed_save_keeps_the_live_course_and_its_backup(self):
        v1 = self.path.read_bytes()
        self.cli("check", "demo", "a", "--outcome", "pass")  # v2 live, v1 backup
        v2 = self.path.read_bytes()
        backup = self.root / ".backups" / "demo.json"
        session = self.store.load("demo")
        session.turn += 1
        with self.fail_replacing(self.path), self.assertRaisesRegex(OSError, "Simulated"):
            self.store.save(session)
        self.assertEqual(self.path.read_bytes(), v2)
        self.assertEqual(backup.read_bytes(), v1)
        self.assertEqual(list(self.root.rglob("*.tmp")), [])
        self.store.save(session)
        self.assertEqual(self.store.load("demo").turn, 2)

    def fail_replacing(self, broken: Path):
        replace = os.replace

        def interrupt(source, target):
            if target == broken:
                raise OSError("Simulated write failure")
            replace(source, target)

        return patch("tutor_engine.files.os.replace", side_effect=interrupt)

    def test_failed_backup_does_not_report_a_saved_answer_as_failed(self) -> None:
        with self.fail_replacing(self.root / ".backups" / "demo.json"):
            self.assertIn("backup failed", self.cli("check", "demo", "a", "--outcome", "pass"))
        self.assertEqual(self.store.load("demo").turn, 1)

    def test_nested_transactions_on_several_courses_do_not_deadlock(self) -> None:
        # In its own process, so a deadlock fails the test instead of hanging it.
        code = (
            "import sys; from tutor_engine.storage import SessionStore; s = SessionStore(sys.argv[1])\n"
            "with s.transaction('a'), s.transaction('b'), s.transaction('a'): pass\n"
            "with s.transaction('a'), s.transaction('b'): pass\n"
        )
        subprocess.run([sys.executable, "-c", code, str(self.root)],
                       cwd=Path(__file__).resolve().parents[1], check=True, timeout=15)

    def test_legacy_session_is_backed_up_without_reserializing(self):
        data = json.loads(self.path.read_bytes())
        data.pop("branch_assessments", None)
        legacy = json.dumps(data, separators=(",", ":")).encode()
        self.path.write_bytes(legacy)
        self.cli("check", "demo", "a", "--outcome", "pass")
        self.assertEqual((self.root / ".backups" / "demo.json").read_bytes(), legacy)
        self.assertNotIn("_loaded_digest", json.loads(self.path.read_bytes()))

    def test_valid_rollback_requires_explicit_replace_and_is_reversible(self):
        original = self.path.read_bytes()
        self.cli("check", "demo", "a", "--outcome", "pass")
        checked = self.path.read_bytes()
        self.cli("recover", "demo", code=1)
        self.assertEqual(self.path.read_bytes(), checked)
        self.cli("recover", "demo", "--replace")
        self.assertEqual(self.path.read_bytes(), original)
        self.cli("recover", "demo", "--replace")
        self.assertEqual(self.path.read_bytes(), checked)
        self.assertEqual(len(self.store.list_sessions()), 1)

    def test_recover_missing_or_broken_session_from_previous_valid_copy(self):
        original = self.path.read_bytes()
        self.cli("check", "demo", "a", "--outcome", "pass")
        self.path.write_bytes(b'{"incomplete":')
        self.cli("recover", "demo")
        self.assertEqual((self.root / ".backups" / "demo.damaged").read_bytes(), b'{"incomplete":')
        self.assertEqual(self.path.read_bytes(), original)
        self.path.unlink()
        self.cli("recover", "demo")
        self.assertEqual(self.path.read_bytes(), original)

    def test_invalid_or_wrong_course_backup_never_replaces_live_data(self):
        original = self.path.read_bytes()
        backup = self.root / ".backups" / "demo.json"
        self.assertEqual(backup.read_bytes(), original)
        for invalid in (b"{", b"[]", original.replace(b'"demo"', b'"other"')):
            backup.write_bytes(invalid)
            self.cli("recover", "demo", "--replace", code=1)
            self.assertEqual(self.path.read_bytes(), original)

    def test_overwrite_backs_up_the_prior_course(self):
        original = self.path.read_bytes()
        self.cli("init", "demo", "--overwrite", "--mode", "exact", "--topic", "New", "--subskill", "b:B")
        self.assertEqual(self.store.load("demo").topic, "New")
        self.cli("recover", "demo", "--replace")
        self.assertEqual(self.path.read_bytes(), original)

    def test_existing_unsafe_graph_link_cannot_corrupt_other_sessions(self):
        target = self.root / "another.json"
        target.write_text("{}", encoding="utf-8")
        data = json.loads(self.path.read_bytes())
        data["graph_artifact"] = str(target)
        self.path.write_text(json.dumps(data), encoding="utf-8")
        self.assertIn("graph", self.cli("check", "demo", "a", "--outcome", "pass").lower())
        self.assertEqual(target.read_text(), "{}")
        self.assertEqual(self.store.load("demo").turn, 1)

    def test_recovery_refreshes_linked_graph_without_rotating_backup_again(self):
        graph = self.root / "linked.html"
        graph.touch()
        self.cli("graph", "demo", "--link", str(graph))
        before = graph.read_bytes()
        self.cli("check", "demo", "a", "--outcome", "fail", "--review")
        after = graph.read_bytes()
        self.assertNotEqual(after, before)
        self.cli("recover", "demo", "--replace")
        self.assertEqual(graph.read_bytes(), before)
        self.cli("recover", "demo", "--replace")
        self.assertEqual(graph.read_bytes(), after)

    def test_locks_live_under_dot_locks_not_top_level(self) -> None:
        self.cli("check", "demo", "a", "--outcome", "pass")
        self.assertEqual(list(self.root.glob("*.lock")), [])
        self.assertTrue((self.root / ".locks" / "demo.lock").exists())

    def test_overwrite_damaged_live_session_quarantines_and_keeps_backup(self) -> None:
        original = self.path.read_bytes()
        self.path.write_bytes(b"{corrupt")
        self.cli("init", "demo", "--overwrite", "--mode", "exact", "--topic", "Fresh", "--subskill", "b:B")
        self.assertEqual(self.store.load("demo").topic, "Fresh")
        self.assertEqual((self.root / ".backups" / "demo.damaged").read_bytes(), b"{corrupt")
        self.assertEqual((self.root / ".backups" / "demo.json").read_bytes(), original)

    def test_scan_sessions_and_cli_list_warn_on_damaged_session(self) -> None:
        self.path.write_bytes(b"{corrupt")
        sessions, damaged = self.store.scan_sessions()
        self.assertEqual(sessions, [])
        self.assertEqual(len(damaged), 1)
        self.assertEqual(damaged[0][0], "demo")
        warning = self.cli("list")
        self.assertIn("damaged session 'demo'", warning)
        self.assertIn("./tutor recover demo", warning)

    def test_damaged_values_are_rejected_on_load(self) -> None:
        data = json.loads(self.path.read_bytes())
        skill = data["subskills"][0]
        for bad in (
            {"embodied": "yes"}, {"phase": "resting"}, {"mode": "fuzzy"}, {"target_level": True}, {"target_level": 3},
            {"subskills": [{**skill, "level": True}]}, {"subskills": [{**skill, "level": 6}]},
            {"destination": {"question": 3}}, {"destination": "Why?"},
            {"turn": True}, {"turn": -1}, {"turn": "3"}, {"turn": None}, {"branches": []}, {"branches": None},
            {"overrides": {}}, {"overrides": ["x"]}, {"diagnostic_log": None}, {"diagnostic_log": [["x"]]},
        ):
            self.path.write_text(json.dumps({**data, **bad}), encoding="utf-8")
            with self.subTest(bad), self.assertRaisesRegex(ValueError, "Invalid .*'./tutor recover demo'"):
                self.store.load("demo")
        self.assertIn("./tutor recover demo", self.cli("next", "demo", code=1))
        self.cli("recover", "demo")
        self.assertEqual(self.store.load("demo").to_dict(), data)

    def test_recover_refuses_a_copy_without_active_skills(self) -> None:
        original = self.path.read_bytes()
        backup = self.root / ".backups" / "demo.json"
        backup.write_text(json.dumps({**json.loads(original), "subskills": []}), encoding="utf-8")
        self.assertIn("no active skills", self.cli("recover", "demo", "--replace", code=1))
        self.assertEqual(self.path.read_bytes(), original)

    def test_unknown_fields_from_a_newer_version_are_preserved(self) -> None:
        data = json.loads(self.path.read_bytes())
        data["future_top"] = {"v": 2}
        data["checks"] = [{
            "id": "chk-0001", "turn": 1, "timestamp": "2026-01-01T00:00:00+00:00",
            "subskill_id": "a", "phase": "teaching", "outcome": "pass", "kind": "explain",
            "recall": "unprompted", "from_the_future": "c",
        }]
        data["theses"] = [{"id": "t1", "subskill_id": "a", "claim": "C", "created_at": "", "created_turn": 1,
                           "updated_at": ""}]
        data["misconceptions"] = [{"id": "m1", "subskill_id": "a", "description": "D", "detected_at": "",
                                   "detected_turn": 1}]
        data["branch_assessments"] = {"b": {"attempt_number": 2}}
        for entry in (data["subskills"][0], data["theses"][0], data["misconceptions"][0],
                      data["final_assessment"], data["branch_assessments"]["b"]):
            entry["from_the_future"] = {"note": "important"}
        self.path.write_text(json.dumps(data), encoding="utf-8")
        session = self.store.load("demo")
        self.assertEqual((session.subskills[0].level, session.theses[0].claim, session.misconceptions[0].description,
                          session.branch_assessments["b"].attempt_number), (1, "C", "D", 2))

        # Saving twice (live + rotated backup) must keep every unknown field intact.
        self.store.save(session)
        session.turn += 1
        self.store.save(session)
        for saved_path in (self.path, self.root / ".backups" / "demo.json"):
            saved = json.loads(saved_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["future_top"], {"v": 2})
            self.assertEqual(saved["checks"][0]["from_the_future"], "c")
            for entry in (saved["subskills"][0], saved["theses"][0], saved["misconceptions"][0],
                          saved["final_assessment"], saved["branch_assessments"]["b"]):
                self.assertEqual(entry["from_the_future"], {"note": "important"})

        for bad in ({"subskills": ["x"]}, {"theses": [["x"]]}, {"misconceptions": [None]},
                    {"final_assessment": []}, {"branch_assessments": {"b": "x"}}):
            self.path.write_text(json.dumps({**data, **bad}), encoding="utf-8")
            with self.subTest(bad), self.assertRaisesRegex(ValueError, "Invalid session data"):
                self.store.load("demo")

    def assert_only_bad_is_damaged(self) -> None:
        sessions, damaged = self.store.scan_sessions()
        self.assertEqual([s.slug for s in sessions], ["demo"])
        self.assertEqual([slug for slug, _ in damaged], ["bad"])
        for command in ("list", "start", "review"):
            with self.subTest(command):
                stderr = self.cli(command)
                self.assertIn("damaged session 'bad'", stderr)
                self.assertNotIn("./tutor recover bad", stderr)

    def test_a_directory_named_like_a_course_does_not_block_the_others(self) -> None:
        (self.root / "bad.json").mkdir()
        self.assert_only_bad_is_damaged()
        (self.root / ".backups" / "bad.json").write_bytes(self.path.read_bytes().replace(b'"demo"', b'"bad"'))
        self.assertIn("move it aside", self.cli("recover", "bad", "--replace", code=1))

    def test_an_unreadable_course_does_not_block_the_others(self) -> None:
        bad = self.root / "bad.json"
        bad_bytes = self.path.read_text(encoding="utf-8").replace('"slug": "demo"', '"slug": "bad"').encode("utf-8")
        bad.write_bytes(bad_bytes)
        (self.root / ".backups" / "bad.json").write_bytes(bad_bytes)
        bad.chmod(0o000)
        try:
            if os.access(bad, os.R_OK):
                self.skipTest("file permissions are not enforced here")
            self.assert_only_bad_is_damaged()
            with self.assertRaisesRegex(ValueError, "Fix its permissions"):
                self.store.recover("bad")
        finally:
            bad.chmod(0o600)

    def test_recover_replace_keeps_both_copies_when_backup_dir_or_live_write_fails(self) -> None:
        v1 = self.path.read_bytes()
        self.cli("check", "demo", "a", "--outcome", "pass")
        v2 = self.path.read_bytes()
        backup_dir = self.root / ".backups"
        backup = backup_dir / "demo.json"

        with self.fail_replacing(self.path):
            self.cli("recover", "demo", "--replace", code=1)
        self.assertEqual(self.path.read_bytes(), v2)
        self.assertEqual(backup.read_bytes(), v1)
        self.assertFalse(backup.with_suffix(".rollback").exists())

        backup_dir.chmod(0o500)
        try:
            if os.access(backup_dir, os.W_OK):
                self.skipTest("directory permissions are not enforced here")
            self.cli("recover", "demo", "--replace", code=1)
            self.assertEqual(self.path.read_bytes(), v2)
            self.assertEqual(backup.read_bytes(), v1)
        finally:
            backup_dir.chmod(0o700)
