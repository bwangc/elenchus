"""Course backups, recovery, and concurrent access through the store and CLI."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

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

    def cli(self, *args, code=0):
        tutor = Path(__file__).resolve().parents[1] / "tutor"
        result = subprocess.run([sys.executable, str(tutor), "--state-dir", str(self.root), *args],
                                text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        return result

    def test_overlapping_cli_checks_are_all_persisted(self):
        notes = [f"attempt {i}" for i in range(8)]
        with ThreadPoolExecutor(max_workers=8) as executor:
            list(executor.map(lambda note: self.cli("check", "demo", "a", "--outcome", "pass", "--note", note), notes))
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

    def test_failed_atomic_replacement_keeps_live_course_and_cleans_temporary_files(self):
        original = self.path.read_bytes()
        session = self.store.load("demo")
        session.turn += 1
        replace = os.replace

        def interrupt(source, target):
            if target == self.path:
                raise OSError("Simulated write failure")
            replace(source, target)

        with patch("tutor_engine.files.os.replace", side_effect=interrupt):
            with self.assertRaisesRegex(OSError, "Simulated"):
                self.store.save(session)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(list(self.root.rglob("*.tmp")), [])
        self.store.save(session)
        self.assertEqual(self.store.load("demo").turn, 1)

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
        result = self.cli("check", "demo", "a", "--outcome", "pass")
        self.assertIn("graph", result.stderr.lower())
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

    def test_failed_save_preserves_prior_backup(self) -> None:
        v1 = self.path.read_bytes()
        self.cli("check", "demo", "a", "--outcome", "pass")  # v2 live, v1 backup
        backup_path = self.root / ".backups" / "demo.json"
        self.assertEqual(backup_path.read_bytes(), v1)
        session = self.store.load("demo")
        session.turn += 1  # v3
        replace = os.replace

        def fail_live(source, target):
            if target == self.path:
                raise OSError("Simulated write failure")
            replace(source, target)

        with patch("tutor_engine.files.os.replace", side_effect=fail_live):
            with self.assertRaisesRegex(OSError, "Simulated"):
                self.store.save(session)
        self.assertEqual(backup_path.read_bytes(), v1)
        self.assertEqual(list((self.root / ".backups").glob("*.pending")), [])
        self.assertEqual(list(self.root.rglob("*.tmp")), [])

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
        result = self.cli("list")
        self.assertIn("damaged session 'demo'", result.stderr)
        self.assertIn("./tutor recover demo", result.stderr)

    def test_non_boolean_embodied_flag_is_rejected_on_load(self) -> None:
        data = json.loads(self.path.read_bytes())
        data["embodied"] = "yes"
        self.path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Invalid embodied flag"):
            self.store.load("demo")

    def test_invalid_strategy_is_rejected_on_load(self) -> None:
        data = json.loads(self.path.read_bytes())
        data["strategy"] = "unknown-strategy"
        self.path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Invalid strategy"):
            self.store.load("demo")
